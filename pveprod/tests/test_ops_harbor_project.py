"""Offline contract tests for the Harbor plan, API guards and credential recovery."""

from contextlib import redirect_stderr, redirect_stdout
import copy
import io
import json
import os
from pathlib import Path
import runpy
import stat
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from lib import harbor, secrets


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "ops/harbor-project.py"
FAKE_SECRET = "test-only-body-secret"


class FakeHarbor:
    def __init__(self):
        self.projects = {}
        self.rules = {}
        self.robots = {}
        self.changes = []
        self.healthy_scanner = True

    def get_json(self, path):
        status, raw = self.request("GET", path, None)
        return status, json.loads(raw) if raw else None

    def request(self, method, path, body=None):
        if method != "GET":
            self.changes.append((method, path, copy.deepcopy(body)))
        parts = urlsplit(path)
        fields = parts.path.split("/")
        if path.startswith("projects?"):
            name = parse_qs(parts.query)["name"][0]
            return 200, json.dumps([self.projects[name]] if name in self.projects else [])
        if path == "projects" and method == "POST":
            name = body["project_name"]
            self.projects[name] = {"project_id": len(self.projects) + 1, "name": name, **body}
            return 201, ""
        if fields[0] == "projects" and len(fields) > 1:
            identifier = int(fields[1])
            if fields[-1] == "immutabletagrules":
                current = self.rules.setdefault(identifier, [])
                if method == "POST":
                    current.append(body)
                    return 201, ""
                return 200, json.dumps(current)
            if fields[-1] == "scanner":
                return 200, json.dumps({"health": "healthy" if self.healthy_scanner else "unavailable"})
            if method == "PUT":
                next(p for p in self.projects.values() if p["project_id"] == identifier)["metadata"].update(body["metadata"])
                return 200, ""
        if path.startswith("robots?"):
            return 200, json.dumps(list(self.robots.values()))
        if path == "robots" and method == "POST":
            identifier = len(self.robots) + 1
            namespace = body["permissions"][0]["namespace"]
            prefix = f"robot${namespace}+" if body["level"] == "project" else "robot$"
            name = prefix + body["name"]
            self.robots[identifier] = {**body, "name": name, "disable": False}
            return 201, json.dumps({"id": identifier, "name": name, "secret": FAKE_SECRET, "expires_at": 123})
        if fields[0] == "robots" and len(fields) == 2:
            return 200, json.dumps(self.robots[int(fields[1])])
        raise AssertionError(f"Unexpected mock request: {method} {path}")


class HarborFacadeTest(unittest.TestCase):
    def setUp(self):
        with patch.dict(os.environ, {}, clear=True):
            self.role = harbor.load_harbor_role(ROOT)
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name) / "secrets"
        self.directory.mkdir(mode=0o700)
        self.client = FakeHarbor()

    def test_dry_run_and_help_never_load_role_or_contact_harbor(self):
        with patch.object(harbor.socket, "gethostbyname_ex") as dns, \
                patch.object(harbor.secrets, "read_text") as credentials, \
                patch.object(harbor, "load_harbor_role") as loader:
            cli = runpy.run_path(str(CLI))["main"]
            stdout = io.StringIO()
            with redirect_stdout(stdout), self.assertRaises(SystemExit) as help_exit:
                cli(["--help"])
            self.assertEqual(help_exit.exception.code, 0)
            for args in (["--stage", "11", "--dry-run"], ["--project", "ops-example"]):
                with self.subTest(args=args):
                    stdout = io.StringIO()
                    with redirect_stdout(stdout):
                        self.assertEqual(cli(args), 0)
                    receipt = json.loads(stdout.getvalue())
                    self.assertEqual(receipt["mode"], "dry-run")
                    if receipt["stage"] is None:
                        self.assertEqual(receipt["robots"], [])
                        self.assertIsNone(receipt["robot_credentials_file"])
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as refusal:
                cli(["--stage", "11", "--execute"])
            self.assertEqual(refusal.exception.code, 2)
            for mocked in (dns, credentials, loader):
                mocked.assert_not_called()

    def test_exact_stage_11_projects_roles_rules_and_retry(self):
        plan = harbor.stage_plan(11)
        harbor.apply_plan(self.client, self.role, plan, self.directory)
        self.assertEqual(list(self.client.projects), ["stage11-platform", "stage11-smoke", "baseline-java", "baseline-spa"])
        self.assertEqual({p["metadata"].get("public") for p in self.client.projects.values()}, {"false"})
        rules = {p["name"]: self.client.rules[p["project_id"]][0]["scope_selectors"]["repository"][0]["pattern"]
                 for p in self.client.projects.values() if p["project_id"] in self.client.rules}
        self.assertEqual(rules, {"stage11-platform": "charts/**", "baseline-java": "charts/**", "baseline-spa": "charts/**"})
        self.assertEqual({name for name, p in self.client.projects.items() if p["metadata"].get("auto_scan") == "true"},
                         {"baseline-java", "baseline-spa"})
        robots = {r["name"].rsplit("+", 1)[-1].rsplit("$", 1)[-1]: r for r in self.client.robots.values()}
        project_scopes = {
            "platform-import": ("stage11-platform", {"pull", "push"}),
            "platform-runner": ("stage11-platform", {"pull"}), "platform-argocd": ("stage11-platform", {"pull"}),
            "java-runtime": ("baseline-java", {"pull"}), "spa-runtime": ("baseline-spa", {"pull"}),
            "java-argocd": ("baseline-java", {"pull"}), "spa-argocd": ("baseline-spa", {"pull"}),
        }
        release_scopes = {"ci-smoke-release": "stage11-smoke", "ci-java-release": "baseline-java", "ci-spa-release": "baseline-spa"}
        self.assertEqual(set(robots), set(project_scopes) | set(release_scopes))
        for name, (namespace, actions) in project_scopes.items():
            self.assertEqual(robots[name]["level"], "project")
            self.assertEqual(harbor.grants(robots[name]["permissions"]), {("project", namespace, "repository", a) for a in actions})
        for name, namespace in release_scopes.items():
            self.assertEqual(robots[name]["level"], "system")
            self.assertEqual(harbor.grants(robots[name]["permissions"]), {
                ("project", "stage11-platform", "repository", "pull"),
                ("project", namespace, "repository", "pull"), ("project", namespace, "repository", "push"),
            })
        self.assertTrue(all(r["duration"] == 365 for r in robots.values()))
        path = self.directory / "stage11-harbor-robots.json"
        saved = secrets.read_json(path, root=self.directory)
        self.assertEqual(set(saved), set(robots))
        self.assertTrue(all(set(r) == {"id", "name", "secret", "expires_at"} for r in saved.values()))
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(path.with_suffix(".lock").stat().st_mode), 0o600)
        self.client.changes.clear()
        harbor.apply_plan(self.client, self.role, plan, self.directory)
        self.assertEqual(self.client.changes, [])

    def test_stage_12_and_13_separate_credentials_and_refusal_on_drift(self):
        for stage, name in ((12, "stage12-observability"), (13, "stage13-recovery")):
            with self.subTest(stage=stage):
                plan = harbor.stage_plan(stage)
                harbor.apply_plan(self.client, self.role, plan, self.directory)
                path = self.directory / f"stage{stage}-harbor-robots.json"
                saved = secrets.read_json(path, root=self.directory)
                self.assertEqual(set(saved), {"import", "read"})
                self.assertTrue(all(set(r) == {"id", "name", "secret"} for r in saved.values()))
                project_id = self.client.projects[name]["project_id"]
                self.assertEqual(self.client.rules[project_id][0]["scope_selectors"]["repository"][0]["pattern"], "**")
                self.assertEqual(harbor.grants(self.client.robots[saved["import"]["id"]]["permissions"]), {
                    ("project", name, "repository", "pull"), ("project", name, "repository", "push"),
                })
                reader = self.client.robots[saved["read"]["id"]]
                self.assertEqual(harbor.grants(reader["permissions"]), {("project", name, "repository", "pull")})
                reader["permissions"][0]["access"].append({"resource": "repository", "action": "push"})
                self.client.changes.clear()
                with self.assertRaisesRegex(harbor.HarborError, "differs from its declared"):
                    harbor.apply_plan(self.client, self.role, plan, self.directory)
                self.assertEqual(self.client.changes, [])

    def test_failed_local_save_stops_and_retry_refuses_existing_robot(self):
        plan = harbor.stage_plan(13)
        with patch.object(harbor.secrets, "write_json", side_effect=RuntimeError(FAKE_SECRET)):
            with self.assertRaisesRegex(harbor.HarborError, "credential save failed") as failure:
                harbor.apply_plan(self.client, self.role, plan, self.directory)
        self.assertNotIn(FAKE_SECRET, str(failure.exception))
        self.assertEqual(len(self.client.robots), 1)
        self.client.changes.clear()
        with self.assertRaisesRegex(harbor.HarborError, "local credential is missing"):
            harbor.apply_plan(self.client, self.role, plan, self.directory)
        self.assertEqual(self.client.changes, [])

    def test_generic_project_creates_no_robot_or_policy(self):
        harbor.apply_plan(self.client, self.role, harbor.private_project_plan("ops-example"), self.directory)
        self.assertEqual([c[:2] for c in self.client.changes], [("POST", "projects")])
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_admin_guard_rejects_endpoint_override_before_dns(self):
        with patch.object(harbor.pwd, "getpwuid", return_value=SimpleNamespace(pw_name="ops", pw_dir="/home/ops")), \
                patch.object(harbor.Path, "home", return_value=Path("/home/ops")), \
                patch.object(harbor.socket, "gethostname", return_value="admin.example"), \
                patch.object(harbor.socket, "gethostbyname_ex") as dns:
            with patch.dict(os.environ, {"CNPL_HARBOR_API_URL": "https://fixture.invalid"}, clear=True):
                with self.assertRaisesRegex(harbor.HarborError, "Unset CNPL_HARBOR_API_URL"):
                    harbor.check_admin()
                dns.assert_not_called()
            with patch.dict(os.environ, {}, clear=True):
                dns.return_value = (harbor.REGISTRY, [], ["127.0.0.1"])
                with self.assertRaisesRegex(harbor.HarborError, "differs"):
                    harbor.check_admin()
                dns.return_value = (harbor.REGISTRY, [], [harbor.REGISTRY_IP])
                harbor.check_admin()

    def test_remote_error_body_does_not_escape_project_boundary(self):
        client = Mock()
        client.get_json.return_value = (200, [])
        client.request.return_value = (403, FAKE_SECRET)
        with self.assertRaisesRegex(harbor.HarborError, "setup for private project") as failure:
            harbor.apply_plan(client, self.role, harbor.private_project_plan("ops-example"), self.directory)
        self.assertNotIn(FAKE_SECRET, str(failure.exception))

    def test_transport_uses_registered_direct_endpoint_and_discards_http_error_body(self):
        opener = Mock()
        body = io.BytesIO(FAKE_SECRET.encode())
        opener.open.side_effect = HTTPError(harbor.API_URL, 302, "redirect", {}, body)
        with patch.object(harbor, "build_opener", return_value=opener) as build:
            client = harbor.guarded_client(self.role, FAKE_SECRET)
            self.assertEqual(client.get_json("health"), (302, None))
        proxy, redirect = build.call_args.args
        self.assertEqual(proxy.proxies, {})
        self.assertIsNone(redirect.redirect_request(None, None, 302, None, None, "https://fixture.invalid"))
        request = opener.open.call_args.args[0]
        self.assertEqual(request.full_url, harbor.API_URL + "/health")
        self.assertTrue(body.closed)


if __name__ == "__main__":
    unittest.main()
