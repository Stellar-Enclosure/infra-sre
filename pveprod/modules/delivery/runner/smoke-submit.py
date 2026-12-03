#!/usr/bin/env python3
"""Publish only the inspected CI smoke files to the stage 11 smoke project."""

import argparse
import datetime
import json
from pathlib import Path
import urllib.error
import urllib.request

parser = argparse.ArgumentParser()
parser.add_argument("--message", required=True)
parser.add_argument("--fresh-run", action="store_true",
                    help="Create a fresh commit and Harbor tag for a repeated smoke test")
args = parser.parse_args()
path = Path.home() / ".local/state/cnpl/stage11-runner"
token = (path / "bootstrap.pat").read_text().strip()
origin = "https://gitlab.svc.internal.egon.top/api/v4/projects/root%2Fstage11-ci-smoke"


def api(method, resource, body=None):
    req = urllib.request.Request(
        origin + resource,
        None if body is None else json.dumps(body).encode(),
        {"Content-Type": "application/json", "PRIVATE-TOKEN": token},
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=25) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        raise RuntimeError(f"{method} {resource} returned HTTP {error.code}") from None


files = [
    ".gitlab-ci.yml", "buildkit-smoke.sh", "maven-settings.xml",
    "pveprod/ci/buildkit-source-policy.json", "pveprod/ci/dependencies.sh",
    "pveprod/ansible/roles/repo_client/files/configure_build_clients.py",
]
existing = {item["name"] for item in api("GET", "/repository/tree?ref=main")}
changes = [{
    "action": "update" if file in existing or file.startswith("pveprod/") and "pveprod" in existing else "create",
    "file_path": file,
    "content": (path / "smoke-source" / file).read_text(),
} for file in files]
if args.fresh_run:
    marker = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="microseconds")
    for change in changes:
        if change["file_path"] == ".gitlab-ci.yml":
            change["content"] += f"\n# Smoke acceptance run {marker}\n"
            break
result = api("POST", "/repository/commits", {
    "branch": "main", "commit_message": args.message, "actions": changes,
})
commit = result["id"]
print(f"main commit {commit}")
branch = f"unprotected-{commit[:12]}"
response = api("POST", "/repository/branches", {"branch": branch, "ref": commit})
if response["protected"]:
    raise RuntimeError("smoke negative branch is unexpectedly protected")
print(f"unprotected ref {branch}")
