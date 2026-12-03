import hashlib
from contextlib import contextmanager
from pathlib import Path
import re
import runpy
import sys
import unittest
from unittest.mock import MagicMock, patch

import yaml


ROOT = Path(__file__).resolve().parents[1]
MODULES = ROOT / "modules"


@contextmanager
def script_imports(*locations):
    """Exercise sibling imports in isolation from other standalone scripts."""
    with patch.object(sys, "path", [*map(str, locations), *sys.path]), patch.dict(sys.modules):
        for name in ("acceptance", "common", "control", "deploy", "metallb", "retention", "stellar_policy"):
            sys.modules.pop(name, None)
        yield


class ModuleImportTest(unittest.TestCase):
    def test_gateway_uses_the_metal_lb_probe_and_shared_helm_helper(self):
        with script_imports():
            gateway = runpy.run_path(str(MODULES / "gateway/check-gateway.py"))
            metal_lb = MODULES / "kubernetes/metallb"
            helm = MODULES / "kubernetes/control-plane/helm/common.py"
            self.assertEqual(Path(sys.modules["acceptance"].__file__), metal_lb / "acceptance.py")
            self.assertEqual(Path(sys.modules["metallb"].__file__), metal_lb / "metallb.py")
            self.assertEqual(Path(sys.modules["common"].__file__), helm)
            self.assertTrue(issubclass(gateway["GatewayProbe"], sys.modules["acceptance"].Probe))
            probe = object.__new__(gateway["GatewayProbe"])
            probe.name = gateway["NAMESPACE"]
            pod = probe.pod("infra01")
            self.assertEqual(pod["metadata"]["namespace"], "cnpl-0801")
            self.assertEqual(pod["spec"]["containers"][0]["image"], sys.modules["metallb"].LOCK["probe_image"])

    def test_csi_uses_the_same_helm_helper_and_keeps_its_lock_and_classes(self):
        with script_imports():
            storage = runpy.run_path(str(MODULES / "storage-data/csi/storage.py"))
            self.assertEqual(Path(sys.modules["common"].__file__), MODULES / "kubernetes/control-plane/helm/common.py")
            self.assertTrue(storage["LOCK"])
            self.assertEqual({(obj["kind"], obj["metadata"]["name"]) for obj in storage["classes"]()}, {
                (kind, name) for kind in ("StorageClass", "VolumeSnapshotClass") for name in ("ceph-rbd", "ceph-cephfs")
            })

    def test_control_plane_source_roots_find_unchanged_ansible_assets(self):
        stage = MODULES / "kubernetes/control-plane"
        ca = ROOT / "ansible/files/pki/cnpl-lab-root-ca.crt"
        with script_imports(stage / "helm"):
            self.assertEqual(runpy.run_path(str(stage / "helm/releases.py"))["ADDITIONAL_CA"], ca)
            self.assertEqual(runpy.run_path(str(stage / "access/cluster-access.py"))["CONSOLE_CA"], ca)
            self.assertEqual(runpy.run_path(str(stage / "checks/cluster.py"))["ANSIBLE"], ROOT / "ansible")
        shell = (stage / "run-07-04").read_text()
        ansible = re.search(r'ansible_dir=\$\(cd -- "\$stage_dir/([^\"]+)"', shell)[1]
        repo = re.search(r'repo_dir=\$\(cd(?: --)? "\$stage_dir/([^\"]+)"', shell)[1]
        self.assertEqual((stage / ansible).resolve(), ROOT / "ansible")
        self.assertEqual((stage / repo).resolve(), ROOT.parent)

    def test_delivery_reconciliation_loads_its_source_control_and_own_analysis(self):
        with script_imports():
            reconcile = runpy.run_path(str(MODULES / "observability/delivery/reconcile.py"))
            original_path = sys.path[:]
            admin = reconcile["load_release_admin"]()
            delivery = MODULES / "delivery/gitops"
            self.assertEqual(Path(admin["__file__"]), delivery / "release-admin.py")
            self.assertEqual(Path(sys.modules["control"].__file__), delivery / "control.py")
            self.assertEqual(sys.path, original_path)
            analysis = yaml.safe_load((reconcile["HERE"] / "analysis.yaml").read_text())
            self.assertEqual(analysis["metadata"]["name"], "baseline-java-prometheus")

    def test_rancher_audit_passes_the_new_source_to_the_same_readonly_check(self):
        with script_imports():
            audit = runpy.run_path(str(MODULES / "security-dr/audit/retire-rancher-bootstrap-admin.py"))
            source = MODULES / "delivery/gitops/data-boundary.py"
            self.assertTrue(source.is_file())
            self.assertEqual(audit["BOUNDARY"], source)
            platform = audit["platform"]
            opener = MagicMock()
            opener.open.return_value.__enter__.return_value.status = 200
            with patch("urllib.request.build_opener", return_value=opener), patch.dict(platform.__globals__, {
                "kube": MagicMock(return_value="ok"), "run": MagicMock(return_value="synthetic boundary"),
            }):
                self.assertEqual(platform(), hashlib.sha256(b"synthetic boundary").hexdigest())
                platform.__globals__["run"].assert_called_once_with(
                    "env", f'KUBECONFIG={audit["KUBE"][2]}', "python3", "-B", str(source),
                )

    def test_velero_alloy_loads_the_actual_renderer_and_adjacent_policy(self):
        with script_imports(MODULES / "security-dr/velero"):
            alloy = runpy.run_path(str(MODULES / "security-dr/velero/alloy.py"))
            original_path = sys.path[:]
            renderer = alloy["load_renderer"](alloy["DEFAULT_RENDERER"])
            directory = MODULES / "observability/cluster-alloy"
            self.assertEqual(Path(renderer.__file__), directory / "render.py")
            self.assertEqual(Path(sys.modules["stellar_policy"].__file__), directory / "stellar_policy.py")
            self.assertEqual(sys.path, original_path)
            rendered = renderer.velero_metrics_config()
            self.assertIn("velero-retention", rendered)
            self.assertIn("velero", rendered)

    def test_rules_installer_targets_the_same_assembler_used_by_observability(self):
        installer = MODULES / "security-dr/monitoring/install-rules"
        source = re.search(r'"\$source_dir/([^\"]+assemble-rules\.py)"', installer.read_text())[1]
        assembler = (installer.parent / source).resolve()
        self.assertEqual(assembler, MODULES / "observability/prometheus/assemble-rules.py")
        self.assertEqual(runpy.run_path(str(assembler))["RECOVERY"], installer.with_name("rules.yaml"))

    def test_credential_paths_are_resolved_without_opening_credentials(self):
        tools = MODULES / "observability/notification"
        telegram = runpy.run_path(str(tools / "telegram.py"))
        self.assertEqual(telegram["default_source"](tools / "telegram.py"), ROOT / ".env")
        installed = Path("/usr/local/libexec/cnpl-stage12-watchdog/telegram.py")
        self.assertEqual(telegram["default_source"](installed), Path("/usr/local/.env"))
        fetch = MODULES / "host-network/egress/fetch-clash-config.sh"
        default = re.search(r'ENV_FILE=\$\{ENV_FILE:-"\$SCRIPT_DIR/([^\"]+)"\}', fetch.read_text())[1]
        self.assertEqual((fetch.parent / default).resolve(), ROOT / ".env.egress")
