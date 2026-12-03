"""Exercise Day-2 adapter modes entirely through stubs and local fixtures."""

from contextlib import redirect_stderr, redirect_stdout
import fcntl
import importlib.util
import io
import json
from pathlib import Path
import runpy
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch


ROOT = Path(__file__).resolve().parents[1]
FIXTURE_PATHS = SimpleNamespace(root=ROOT, modules=ROOT / "modules",
                                kubeconfig=Path("/fixture/kubeconfig"),
                                pki_dir=Path("/fixture/pki"), secrets_dir=Path("/fixture/secrets"))


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "ops" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


PG = load("pg-tunnel")
TLS = load("rotate-tls")
RETIRE = load("retire-baseline")
DR = load("dr-status")


def capture(module, *args):
    with redirect_stdout(io.StringIO()) as output:
        result = module.main(args)
    return result, output.getvalue()


class PgTunnelTest(unittest.TestCase):
    def test_status_reuses_local_state_without_starting_the_legacy_cli(self):
        for action in ("status", "check"):
            show = Mock()
            with self.subTest(action=action), patch.object(PG.runpy, "run_path", return_value={
                "show_status": show,
            }) as load_legacy, patch.object(PG, "exec_legacy") as execute:
                self.assertEqual(capture(PG, action)[0], 0)
            self.assertEqual(load_legacy.call_args.args[0], str(ROOT / "modules/storage-data/pg-tunnel"))
            show.assert_called_once_with()
            execute.assert_not_called()

    def test_stale_or_malformed_supervisor_state_is_shown_as_stopped(self):
        source = runpy.run_path(str(ROOT / "modules/storage-data/pg-tunnel"))
        status = source["show_status"]
        for state in ({"pid": 123}, []):
            show = Mock()
            with self.subTest(state=state), patch.dict(status.__globals__, {
                "read_state": Mock(return_value=state), "show": show,
                "supervisor_lock_held": Mock(return_value=False),
            }), patch.object(subprocess, "check_output") as ps:
                status()
            show.assert_called_once_with({})
            ps.assert_not_called()

    def test_start_and_stop_previews_keep_legacy_verbs_and_identity(self):
        with patch.object(PG.runpy, "run_path") as load_legacy, patch.object(PG, "exec_legacy") as execute:
            for action, verb in (("start", "up"), ("stop", "down")):
                result, output = capture(PG, action, "--identity", "/fixture/key with space", "--dry-run")
                self.assertEqual(result, 0)
                self.assertIn(f"/pg-tunnel {verb} --identity '/fixture/key with space'", output)
            self.assertIn("no VPN or SSH", capture(PG, "status", "--dry-run")[1])
        load_legacy.assert_not_called()
        execute.assert_not_called()

    def test_previous_source_is_reported_and_refused_under_command_lock(self):
        source = runpy.run_path(str(ROOT / "modules/storage-data/pg-tunnel"))
        main = source["main"]
        instance = "1" * 32
        state = {"pid": 123, "instance": instance, "mode": "vpn", "endpoints": {}}
        command = f"/usr/bin/python3 /fixture/previous checkout/10-storage-and-data/pg-tunnel _serve --instance {instance}\n"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "state.json").write_text(json.dumps(state))
            with patch.dict(main.__globals__, {"STATE": root}), \
                 patch.object(subprocess, "check_output", return_value=command), \
                 patch("socket.socket") as bind, patch("os.kill") as signal, patch("os.umask"):
                with redirect_stdout(io.StringIO()) as output:
                    source["show_status"]()
                self.assertIn("Legacy PostgreSQL tunnel supervisor is running", output.getvalue())
                self.assertFalse((root / "command.lock").exists())
                for action in ("up", "down"):
                    with self.subTest(action=action), patch("sys.argv", ["pg-tunnel", action]):
                        with self.assertRaisesRegex(SystemExit, "original checkout"):
                            main()
                self.assertTrue((root / "command.lock").exists())
            bind.assert_not_called()
            signal.assert_not_called()

    def test_stale_pid_is_ignored_and_unidentified_active_lock_refuses(self):
        source = runpy.run_path(str(ROOT / "modules/storage-data/pg-tunnel"))
        main = source["main"]
        instance = "1" * 32
        state = {"pid": 123, "instance": instance}
        current = f'/usr/bin/python3 "{ROOT / "modules/storage-data/pg-tunnel"}" _serve --instance {instance}'
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "state.json").write_text(json.dumps(state))
            with patch.dict(main.__globals__, {"STATE": root}), \
                 patch.object(subprocess, "check_output", side_effect=[
                     "/fixture/unrelated _serve --instance " + instance,
                     current + "different",
                     current.replace('"', ''),
                     "/fixture/unrelated _serve --instance " + instance,
                 ]):
                self.assertIsNone(source["supervisor_identity"](state))
                self.assertIsNone(source["supervisor_identity"](state))
                self.assertEqual(source["supervisor_identity"](state), "current")
                with (root / "supervisor.lock").open("wb") as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    with self.assertRaisesRegex(SystemExit, "lock is active"):
                        source["show_status"]()


class TlsAdapterTest(unittest.TestCase):
    def test_offline_plans_use_the_original_delegation_arguments(self):
        with patch.object(TLS, "require_admin") as admin, patch.object(TLS, "endpoint_check") as network, \
             patch.object(TLS, "exec_legacy") as execute:
            self.assertIn("rotate-rgw-tls.py --approved-rgw-leaf-rotation", capture(TLS, "rgw", "--dry-run")[1])
            baseline = capture(TLS, "baseline", "--dry-run")[1]
            self.assertIn("rotate-baseline-tls.py --apply --collector", baseline)
            self.assertIn("modules/observability/notification/tls_probes.py", baseline)
        admin.assert_not_called()
        network.assert_not_called()
        execute.assert_not_called()

    def test_read_only_check_confirms_admin_and_cluster_before_handshake(self):
        context = Mock()
        with patch.object(TLS.PveprodPaths, "from_env", return_value=FIXTURE_PATHS), \
             patch.multiple(TLS, require_admin=context.admin, require_cluster=context.uid,
                            endpoint_check=context.tls, exec_legacy=context.execute):
            context.tls.return_value = [{"serial": "A1", "not_after": "fixture"}]
            result, output = capture(TLS, "baseline", "--check")
        self.assertEqual(result, 0)
        self.assertEqual(json.loads(output)["tls"][0]["serial"], "A1")
        self.assertEqual(context.mock_calls, [call.admin(), call.uid(FIXTURE_PATHS),
                                             call.tls(TLS.HOSTS["baseline"], Path("/fixture/pki/root/ca.crt"))])

    def test_rotation_requires_matching_confirmation(self):
        with patch.object(TLS, "require_admin") as admin, patch.object(TLS, "exec_legacy") as execute, \
             redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as failure:
                capture(TLS, "rgw", "--execute")
            self.assertEqual(failure.exception.code, 2)
        admin.assert_not_called()
        execute.assert_not_called()

    def test_explicit_rotation_keeps_legacy_rollback_in_the_same_process(self):
        context = Mock()
        with patch.object(TLS.PveprodPaths, "from_env", return_value=FIXTURE_PATHS), \
             patch.multiple(TLS, require_admin=context.admin, require_legacy_paths=context.paths,
                            exec_legacy=context.execute):
            self.assertEqual(capture(TLS, "rgw", "--execute", "--confirm", "rgw")[0], 0)
        command = context.execute.call_args.args[0]
        self.assertEqual(command[1:3], ("-E", "-B"))
        self.assertEqual(command[-1], "--approved-rgw-leaf-rotation")
        self.assertEqual(context.mock_calls, [call.admin(), call.paths(FIXTURE_PATHS, "kubeconfig", "secrets_dir", "pki_dir"),
                                             call.execute(command)])


class RetirementAdapterTest(unittest.TestCase):
    def test_offline_preview_never_delegates_the_networked_legacy_dry_run(self):
        with patch.object(RETIRE, "require_admin") as admin, patch.object(RETIRE, "exec_legacy") as execute:
            no_args, explicit = capture(RETIRE), capture(RETIRE, "--dry-run")
        self.assertEqual(no_args, explicit)
        self.assertIn("retire-baseline --dry-run", no_args[1])
        admin.assert_not_called()
        execute.assert_not_called()

    def test_approval_and_read_only_delegation_are_distinct(self):
        with patch.object(RETIRE, "require_admin"), patch.object(RETIRE, "require_legacy_paths"), \
             patch.object(RETIRE, "exec_legacy") as execute, redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                capture(RETIRE, "--apply")
            execute.assert_not_called()
            self.assertEqual(capture(RETIRE, "--check")[0], 0)
            self.assertEqual(execute.call_args.args[0][-1], "--dry-run")
            self.assertEqual(capture(RETIRE, "--apply", "--confirm", "retire-baseline")[0], 0)
            self.assertEqual(execute.call_args.args[0][-1], "--apply")


class RecoveryAdapterTest(unittest.TestCase):
    NAME = "cnpl-stage13-daily-20261202030000"

    def test_offline_plans_run_zero_external_commands(self):
        with patch.object(DR, "run_cmd") as run, patch.object(DR, "kube_json") as kubectl, \
             patch.object(DR, "require_admin") as admin, patch.object(DR, "exec_legacy") as execute:
            self.assertIn("stage13-velero-retention-state", capture(DR)[1])
            self.assertIn("backup.py verify", capture(DR, "backup-verify", "--dry-run")[1])
            self.assertIn(f"verify.py --read-back {self.NAME}", capture(DR, "velero-read-back", "--backup", self.NAME)[1])
            self.assertIn("worker01", capture(DR, "node-preflight", "--dry-run")[1])
        for mock in (run, kubectl, admin, execute):
            mock.assert_not_called()

    def test_status_projects_only_registered_read_only_queries_and_safe_fields(self):
        context = Mock()
        context.kube.side_effect = [
            {"metadata": {"name": "cnpl-stage13-daily"}, "spec": {"template": {"includedNamespaces": ["argocd"]}}},
            {"items": [{"metadata": {"name": self.NAME}, "status": {"phase": "Completed"}}]},
            {"status": {"phase": "Available"}},
            {"data": {"backup": self.NAME, "objects": "90", "secretKey": "mock-must-not-be-shown"}},
        ]
        context.run.side_effect = [subprocess.CompletedProcess([], 0, stdout="ActiveState=active\n"),
                                   subprocess.CompletedProcess([], 0, stdout=b"Result=success\n")]
        with patch.object(DR.PveprodPaths, "from_env", return_value=FIXTURE_PATHS), \
             patch.multiple(DR, require_admin=context.admin, require_cluster=context.uid, kube_json=context.kube,
                            run_cmd=context.run, exec_legacy=context.execute):
            result, output = capture(DR, "status", "--check")
        self.assertEqual(result, 0)
        self.assertNotIn("mock-must-not-be-shown", output)
        self.assertEqual(json.loads(output)["admin_backup"]["last_service"], {"Result": "success"})
        self.assertEqual(context.mock_calls, [call.admin(), call.uid(FIXTURE_PATHS),
            *(call.kube(FIXTURE_PATHS, *query) for query in DR.STATUS_QUERIES),
            call.run(DR.TIMER_CMD, timeout=12), call.run(DR.SERVICE_CMD, timeout=12)])

    def test_cluster_mismatch_fails_closed_before_operation_queries(self):
        with patch.object(DR, "require_admin"), patch.object(DR, "kube_json") as kubectl, \
             patch("lib.legacy.kubectl_cmd", return_value=SimpleNamespace(stdout="fixture-other-cluster")):
            with self.assertRaisesRegex(DR.OperationsError, "Unexpected Kubernetes identity"):
                capture(DR, "status", "--check")
        kubectl.assert_not_called()

    def test_velero_readback_delegates_only_the_existing_backup_branch(self):
        with patch.object(DR, "require_admin"), patch.object(DR, "require_legacy_paths"), \
             patch.object(DR, "exec_legacy") as execute:
            self.assertEqual(capture(DR, "velero-read-back", "--backup", self.NAME, "--check")[0], 0)
            self.assertEqual(execute.call_args.args[0][-2:], ("--read-back", self.NAME))

    def test_node_metadata_detects_blocking_pdb_without_running_maintenance(self):
        nodes = [{"metadata": {"name": name}, "status": {"conditions": [{"type": "Ready", "status": "True"}]}}
                 for name in ["worker01", *(f"fixture{i}" for i in range(9))]]
        budgets = [{"metadata": {"name": name, "generation": 2}, "spec": {"minAvailable": 1},
                    "status": {"observedGeneration": 2, "currentHealthy": 2, "disruptionsAllowed": allowed}}
                   for name, allowed in (("baseline-java", 0), ("baseline-spa", 1))]
        with patch.object(DR, "require_admin"), patch.object(DR, "require_cluster"), \
             patch.object(DR, "kube_json", side_effect=[{"items": nodes}, {"items": budgets}]), \
             patch.object(DR, "exec_legacy") as execute:
            code, output = capture(DR, "node-preflight", "--check")
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(output)["pdb_allows_single_eviction"]["baseline-java"])
        execute.assert_not_called()


if __name__ == "__main__":
    unittest.main()
