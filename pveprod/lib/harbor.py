"""Declared Harbor profiles and guarded execution for the Day-2 CLI."""

from __future__ import annotations

from dataclasses import dataclass
import importlib.util
import json
import os
from pathlib import Path
import pwd
import re
import socket
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from . import secrets
from .paths import PveprodPaths


REGISTRY = "harbor.k8s.internal.egon.top"
REGISTRY_IP = "172.22.92.12"
API_URL = f"https://{REGISTRY}/api/v2.0"
ROLE = Path("ansible/roles/harbor_server/files/configure_harbor.py")
MAX_RESPONSE = 4 * 1024 * 1024
ROBOT_DURATION = 365
PULL = ("pull",)
PUSH_PULL = ("pull", "push")


class HarborError(RuntimeError):
    """An operator-facing error that contains no remote body or credential."""


@dataclass(frozen=True)
class Project:
    name: str
    immutable_repositories: str | None = None
    auto_scan: bool = False


@dataclass(frozen=True)
class Robot:
    name: str
    level: str
    scopes: tuple[tuple[str, tuple[str, ...]], ...]

    def permissions(self) -> list[dict]:
        return [
            {"kind": "project", "namespace": namespace,
             "access": [{"resource": "repository", "action": action} for action in actions]}
            for namespace, actions in self.scopes
        ]


@dataclass(frozen=True)
class Plan:
    stage: int | None
    projects: tuple[Project, ...]
    robots: tuple[Robot, ...] = ()

    @property
    def credential_file(self) -> str | None:
        return f"stage{self.stage}-harbor-robots.json" if self.stage else None

    @property
    def credential_fields(self) -> tuple[str, ...]:
        return ("id", "name", "secret", "expires_at") if self.stage == 11 else ("id", "name", "secret")

    def receipt(self, dry_run: bool) -> dict:
        return {
            "mode": "dry-run" if dry_run else "applied",
            "registry": REGISTRY,
            "run_on": "admin as ops",
            "stage": self.stage,
            "projects": [
                {"name": p.name, "public": False, "registry_id": 0,
                 "immutable_repositories": p.immutable_repositories, "auto_scan": p.auto_scan or None}
                for p in self.projects
            ],
            "robot_credentials_file": self.credential_file,
            "robots": [
                {"name": r.name, "level": r.level, "duration": ROBOT_DURATION,
                 "permissions": r.permissions()}
                for r in self.robots
            ],
        }


def project_robot(name: str, namespace: str, actions: tuple[str, ...]) -> Robot:
    return Robot(name, "project", ((namespace, actions),))


def stage_plan(stage: int) -> Plan:
    if stage == 11:
        projects = (
            Project("stage11-platform", "charts/**"), Project("stage11-smoke"),
            Project("baseline-java", "charts/**", True), Project("baseline-spa", "charts/**", True),
        )
        release = tuple(
            Robot(name, "system", ((namespace, PUSH_PULL), ("stage11-platform", PULL)))
            for name, namespace in (
                ("ci-smoke-release", "stage11-smoke"),
                ("ci-java-release", "baseline-java"),
                ("ci-spa-release", "baseline-spa"),
            )
        )
        readers = tuple(project_robot(name, project, actions) for name, project, actions in (
            ("platform-import", "stage11-platform", PUSH_PULL),
            ("platform-runner", "stage11-platform", PULL),
            ("platform-argocd", "stage11-platform", PULL),
            ("java-runtime", "baseline-java", PULL), ("spa-runtime", "baseline-spa", PULL),
            ("java-argocd", "baseline-java", PULL), ("spa-argocd", "baseline-spa", PULL),
        ))
        return Plan(stage, projects, release + readers)
    name = {12: "stage12-observability", 13: "stage13-recovery"}.get(stage)
    if name is None:
        raise HarborError("Select stage 11, 12 or 13")
    return Plan(stage, (Project(name, "**"),), (
        project_robot("import", name, PUSH_PULL), project_robot("read", name, PULL),
    ))


def private_project_plan(name: str) -> Plan:
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,254}", name):
        raise HarborError("Project name must use lowercase letters, numbers, periods, underscores or hyphens")
    return Plan(None, (Project(name),))


def check_admin() -> None:
    account = pwd.getpwuid(os.geteuid())
    if (account.pw_name != "ops" or account.pw_dir != "/home/ops"
            or Path.home() != Path("/home/ops") or socket.gethostname().split(".")[0] != "admin"):
        raise HarborError("Run as ops on the registered PVE prod admin VM")
    if "CNPL_HARBOR_API_URL" in os.environ:
        raise HarborError("Unset CNPL_HARBOR_API_URL before running this tool")
    try:
        addresses = set(socket.gethostbyname_ex(REGISTRY)[2])
    except OSError:
        raise HarborError("Harbor DNS lookup failed") from None
    if addresses != {REGISTRY_IP}:
        raise HarborError("Harbor DNS differs from the PVE prod inventory")


def load_harbor_role(root: Path):
    root = root.resolve()
    candidate = root / ROLE
    try:
        source = candidate.resolve(strict=True)
        if source != candidate or not source.is_file():
            raise HarborError("Harbor role helper must be a regular file at its declared checkout path")
        spec = importlib.util.spec_from_file_location("_pveprod_ansible_harbor_role", source)
        if spec is None or spec.loader is None:
            raise HarborError("Harbor role helper cannot be loaded")
        module = importlib.util.module_from_spec(spec)
        # Load the checked-in source directly without a sys.path or bytecode cache entry.
        exec(compile(source.read_bytes(), str(source), "exec"), vars(module))
    except (OSError, ImportError, SyntaxError):
        raise HarborError("Harbor role helper cannot be loaded from the PVE prod checkout") from None
    if getattr(module, "BASE_URL", None) != API_URL:
        raise HarborError("Harbor role helper endpoint differs from the PVE prod inventory")
    if not all(callable(getattr(module, name, None)) for name in ("HarborClient", "ensure_project", "wait_healthy")):
        raise HarborError("Harbor role helper does not expose the required client and reconciliation functions")
    return module


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def guarded_client(role, password: str):
    # Reuse the role client's authentication and JSON decoder, with direct HTTPS
    # so a redirect or inherited proxy cannot receive the Authorization header.
    opener = build_opener(ProxyHandler({}), NoRedirect())

    class DirectHarborClient(role.HarborClient):
        def request(self, method, path, body=None):
            headers = {"Accept": "application/json", "Authorization": self.auth}
            data = None
            if body is not None:
                data = json.dumps(body).encode("utf-8")
                headers["Content-Type"] = "application/json"
            request = Request(f"{API_URL}/{path.lstrip('/')}", data=data, headers=headers, method=method)
            try:
                with opener.open(request, timeout=30) as response:
                    raw = response.read(MAX_RESPONSE + 1)
                    if len(raw) > MAX_RESPONSE:
                        raise HarborError("Harbor response exceeded the size limit")
                    return response.status, raw.decode("utf-8", errors="replace")
            except HTTPError as error:
                error.close()
                return error.code, ""
            except OSError:
                raise HarborError("Harbor HTTPS request failed") from None

    return DirectHarborClient("admin", password)


def read_object(client, path: str, expected_type: type, operation: str):
    status, value = client.get_json(path)
    if status != 200:
        raise HarborError(f"Harbor {operation} returned HTTP {status}")
    if not isinstance(value, expected_type):
        raise HarborError(f"Harbor {operation} returned an invalid response")
    return value


def project_record(client, name: str) -> dict:
    projects = read_object(client, "projects?" + urlencode({"name": name}), list, f"lookup for {name}")
    matches = [p for p in projects if isinstance(p, dict) and p.get("name") == name]
    if len(matches) != 1:
        raise HarborError(f"Expected exactly one Harbor project named {name}")
    project = matches[0]
    metadata = project.get("metadata")
    identifier = project.get("project_id")
    if (not isinstance(metadata, dict) or str(metadata.get("public")).lower() != "false"
            or project.get("registry_id") or type(identifier) is not int or identifier <= 0):
        raise HarborError(f"Expected a private local Harbor project named {name}")
    return project


def ensure_immutable(client, project: dict, pattern: str) -> None:
    path = f"projects/{project['project_id']}/immutabletagrules"
    rule = {
        "disabled": False,
        "action": "immutable",
        "template": "immutable_template",
        "tag_selectors": [{"kind": "doublestar", "decoration": "matches", "pattern": "**"}],
        "scope_selectors": {"repository": [{"kind": "doublestar", "decoration": "repoMatches", "pattern": pattern}]},
    }
    existing = read_object(client, path, list, "immutability lookup")
    if not all(isinstance(entry, dict) for entry in existing):
        raise HarborError("Harbor immutability lookup returned an invalid rule")
    if not any(all(entry.get(key, False) == value for key, value in rule.items()) for entry in existing):
        status, _ = client.request("POST", path, rule)
        if status != 201:
            raise HarborError(f"Harbor immutability creation returned HTTP {status}")


def ensure_auto_scan(client, project: dict, name: str) -> None:
    path = f"projects/{project['project_id']}"
    scanner = read_object(client, f"{path}/scanner", dict, f"scanner lookup for {name}")
    if scanner.get("health") != "healthy":
        raise HarborError(f"Expected a healthy Harbor scanner for {name}")
    if project["metadata"].get("auto_scan") != "true":
        status, _ = client.request("PUT", path, {"metadata": {"auto_scan": "true"}})
        if status != 200:
            raise HarborError(f"Harbor auto-scan update for {name} returned HTTP {status}")
    if project_record(client, name)["metadata"].get("auto_scan") != "true":
        raise HarborError(f"Harbor auto-scan readback failed for {name}")


def grants(permissions: list[dict]) -> set[tuple[str, str, str, str]]:
    return {
        (scope["kind"], scope["namespace"], access["resource"], access["action"])
        for scope in permissions for access in scope["access"]
    }


def validate_robot_record(record, robot: Robot, fields: tuple[str, ...]) -> None:
    if (not isinstance(record, dict) or not all(field in record for field in fields)
            or type(record["id"]) is not int or record["id"] <= 0
            or not all(isinstance(record[key], str) and record[key].strip() for key in ("name", "secret"))):
        raise HarborError(f"Robot {robot.name} has an invalid credential record")


def ensure_robot(client, saved: dict, robot: Robot, plan: Plan, persist) -> None:
    permissions = robot.permissions()
    if robot.name not in saved:
        page_size = 100
        query = urlencode({"q": f"level={robot.level},name=~{robot.name}", "page_size": page_size})
        existing = read_object(client, f"robots?{query}", list, f"lookup for robot {robot.name}")
        suffixes = ((f"+{robot.name}", f"${robot.name}") if plan.stage == 11
                    else (f"${robot.scopes[0][0]}+{robot.name}",))
        for row in existing:
            if not isinstance(row, dict) or not isinstance(row.get("name"), str):
                raise HarborError(f"Robot {robot.name} lookup returned an invalid identity")
            if row["name"].endswith(suffixes):
                raise HarborError(f"Robot {robot.name} exists but its local credential is missing")
        if len(existing) >= page_size:
            raise HarborError(f"Robot {robot.name} lookup filled one page. Resolve it before creating a new account.")
        prefix = "CNPL Stage 11" if plan.stage == 11 else f"CNPL Stage {plan.stage} Harbor"
        status, raw = client.request("POST", "robots", {
            "name": robot.name, "description": f"{prefix} {robot.name}", "duration": ROBOT_DURATION,
            "level": robot.level, "permissions": permissions,
        })
        if status != 201:
            raise HarborError(f"Harbor creation for robot {robot.name} returned HTTP {status}")
        try:
            created = json.loads(raw)
        except (TypeError, ValueError):
            raise HarborError(f"Harbor robot {robot.name} creation succeeded with an invalid receipt") from None
        validate_robot_record(created, robot, plan.credential_fields)
        saved[robot.name] = {field: created[field] for field in plan.credential_fields}
        # Harbor returns the secret at creation only. Persist before readback.
        try:
            persist(saved)
        except (OSError, RuntimeError, ValueError):
            raise HarborError(f"Robot {robot.name} was created but its credential save failed. Inspect the account before retrying.") from None
    record = saved[robot.name]
    live = read_object(client, f"robots/{record['id']}", dict, f"readback for robot {robot.name}")
    try:
        verified = (live.get("name") == record["name"] and live.get("level") == robot.level
                    and live.get("disable") is False and grants(live["permissions"]) == grants(permissions))
    except (KeyError, TypeError):
        verified = False
    if not verified:
        raise HarborError(f"Robot {robot.name} differs from its declared repository permissions")


def apply_plan(client, role, plan: Plan, directory: Path) -> None:
    def ensure_projects() -> dict:
        projects = {}
        for project in plan.projects:
            try:
                role.ensure_project(client, project.name, public=False)
            except (RuntimeError, AttributeError, TypeError, ValueError):
                # The legacy helper can include an upstream response body.
                raise HarborError(f"Harbor setup for private project {project.name} failed") from None
            projects[project.name] = project_record(client, project.name)
        return projects

    if plan.credential_file is None:
        ensure_projects()
        return

    robot_file = directory / plan.credential_file
    with secrets.locked(robot_file.with_suffix(".lock"), root=directory):
        try:
            robot_file.lstat()
        except FileNotFoundError:
            saved = {}
        else:
            saved = secrets.read_json(robot_file, root=directory)
        if not isinstance(saved, dict):
            raise HarborError("The Harbor robot credential file must contain a JSON object")
        for robot in plan.robots:
            if robot.name in saved:
                validate_robot_record(saved[robot.name], robot, plan.credential_fields)
        projects = ensure_projects()

        def immutable_rules():
            for project in plan.projects:
                if project.immutable_repositories:
                    ensure_immutable(client, projects[project.name], project.immutable_repositories)

        def persist(value):
            secrets.write_json(robot_file, value, root=directory)

        # Match the original stage order: later stages install the rule before
        # granting import, while Stage 11 reconciles its existing robots first.
        if plan.stage != 11:
            immutable_rules()
        for robot in plan.robots:
            ensure_robot(client, saved, robot, plan, persist)
        if plan.stage == 11:
            immutable_rules()
        for project in plan.projects:
            if project.auto_scan:
                ensure_auto_scan(client, projects[project.name], project.name)


def execute(plan: Plan) -> None:
    check_admin()
    paths = PveprodPaths.from_env()
    role = load_harbor_role(paths.root)
    password = secrets.read_text(paths.secrets_dir / "harbor-admin.password", root=paths.secrets_dir).strip()
    if not password:
        raise HarborError("The Harbor admin credential file is empty")
    client = guarded_client(role, password)
    try:
        role.wait_healthy(client, timeout_s=45)
    except RuntimeError:
        raise HarborError("Harbor health check did not pass") from None
    apply_plan(client, role, plan, paths.secrets_dir)
