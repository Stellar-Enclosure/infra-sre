#!/usr/bin/env python3
"""Register tightly scoped stage 11 Runner IDs and their smoke-only CI inputs on admin."""

import argparse
import json
import os
from pathlib import Path
import secrets
import urllib.error
import urllib.request

origin = "https://gitlab.svc.internal.egon.top"
path = Path.home() / ".local/state/cnpl/stage11-runner"
credentials = Path.home() / ".cnpl-secrets"

parser = argparse.ArgumentParser()
parser.add_argument("--attach", type=int, nargs="*", default=[])
parser.add_argument("--revoke-bootstrap-pat", action="store_true")
args = parser.parse_args()


def api(method, endpoint, body=None, conflicts=()):
    token = (path / "bootstrap.pat").read_text().strip()
    if not token.startswith("glpat-"):
        raise RuntimeError("invalid bootstrap PAT")
    headers = {"PRIVATE-TOKEN": token, "Content-Type": "application/json"}
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(f"{origin}/api/v4{endpoint}", data, headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=25) as response:
            raw = response.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as error:
        if error.code in conflicts:
            return None
        raise RuntimeError(f"{method} {endpoint} returned HTTP {error.code}") from None


if args.revoke_bootstrap_pat:
    token_id = api("GET", "/personal_access_tokens/self")["id"]
    api("DELETE", "/personal_access_tokens/self")
    if api("GET", "/personal_access_tokens/self", conflicts=(401,)) is not None:
        raise RuntimeError("revoked bootstrap PAT still authenticates")
    (path / "bootstrap.pat").unlink()
    print(f"temporary GitLab bootstrap PAT {token_id} revoked and authentication returns 401")
    raise SystemExit(0)

os.umask(0o077)
project = api("GET", "/projects/root%2Fstage11-ci-smoke", conflicts=(404,))
if not project:
    project = api("POST", "/projects", {
        "name": "stage11-ci-smoke", "visibility": "private",
        "initialize_with_readme": True, "default_branch": "main",
        "shared_runners_enabled": False,
    })
if project["path_with_namespace"] != "root/stage11-ci-smoke" or project["visibility"] != "private":
    raise RuntimeError("unexpected smoke project identity")
project_id = project["id"]
main = api("GET", f"/projects/{project_id}/protected_branches/main", conflicts=(404,))
if not main:
    api("POST", f"/projects/{project_id}/protected_branches", {
        "name": "main", "push_access_level": 40, "merge_access_level": 40,
        "allow_force_push": False,
    })

for label, protected, locked in (
    ("stage11-release", True, False),
    ("stage11-unprotected-smoke", False, True),
):
    filename = path / (label + ".json")
    if filename.exists():
        record = json.loads(filename.read_text())
    else:
        record = api("POST", "/user/runners", {
            "runner_type": "project_type", "project_id": project_id,
            "description": label, "tag_list": [label], "run_untagged": False,
            "locked": locked, "access_level": "ref_protected" if protected else "not_protected",
            "maximum_timeout": 1800,
        })
        with filename.open("x") as output:
            json.dump(record, output)
    actual = api("GET", f"/runners/{record['id']}")
    if actual["access_level"] != ("ref_protected" if protected else "not_protected"):
        raise RuntimeError(f"unexpected GitLab access level for {label}")
    if protected:
        for target in args.attach:
            target_project = api("GET", f"/projects/{target}")
            if target_project["path_with_namespace"] not in {"root/baseline-java", "root/baseline-spa"}:
                raise RuntimeError(f"refusing runner assignment to project {target}")
            runners = api("GET", f"/projects/{target}/runners")
            if not any(item["id"] == record["id"] for item in runners):
                api("POST", f"/projects/{target}/runners", {"runner_id": record["id"]})
    print(f"{label} runner ID {record['id']}")

robot = json.loads((credentials / "stage11-harbor-robots.json").read_text())["ci-smoke-release"]
inputs = {
    "CNPL_NEXUS_PASSWORD": (credentials / "nexus-reader.password").read_text().strip(),
    "HARBOR_USERNAME": robot["name"],
    "HARBOR_PASSWORD": robot["secret"],
    "STAGE11_PROTECTED_SENTINEL": secrets.token_hex(24),
}
for key, value in inputs.items():
    item = {"key": key, "value": value, "protected": True, "masked": True, "raw": True}
    existing = api("GET", f"/projects/{project_id}/variables/{key}", conflicts=(404,))
    if existing:
        if not (existing["masked"] and existing["protected"] and existing["raw"]):
            raise RuntimeError(f"unsafe existing variable configuration for {key}")
        if key != "STAGE11_PROTECTED_SENTINEL" and existing["value"] != value:
            api("PUT", f"/projects/{project_id}/variables/{key}", item)
    else:
        api("POST", f"/projects/{project_id}/variables", item)
print(f"private protected smoke project ID {project_id}")
