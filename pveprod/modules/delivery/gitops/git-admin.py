#!/usr/bin/env python3
"""Run Git against the three registered private Demo repositories on admin."""

import argparse
import json
import os
import re
import subprocess
from pathlib import Path

from control import GITLAB, read_controlled

BRANCHES = {"main", "dev", "master", "feature/unprotected-test"}
CREDENTIAL = (
    'credential.helper=!f() { printf "username=oauth2\\npassword=%s\\n" '
    '"$CNPL_DEMO_GIT_TOKEN"; }; f'
)


def git(repository, cwd, *args, writer=False):
    auth = json.loads(read_controlled("pveprod11-gitlab.json"))
    project = auth[f"baseline-{repository}"]
    url = f"{GITLAB}/root/baseline-{repository}.git"
    assert url == project["url"]
    token = project["operator"]["token"]
    if writer:
        assert repository == "gitops"
        token = json.loads(read_controlled("pveprod11-gitops-publish.json"))["java"]["token"]
    return subprocess.check_output([
        "git", "-C", str(cwd), "-c", "credential.helper=", "-c", CREDENTIAL,
        "-c", "user.name=Platform Delivery", "-c", "user.email=platform-delivery@internal.egon.top",
        *(url if arg == "DEMO_ORIGIN" else arg for arg in args),
    ], text=True, env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "CNPL_DEMO_GIT_TOKEN": token}).strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repository", choices=("java", "spa", "gitops"))
    parser.add_argument("checkout", type=Path)
    parser.add_argument("action", choices=("clone", "push", "fetch", "release-revert"))
    parser.add_argument("branch", choices=sorted(BRANCHES))
    parser.add_argument("commits", nargs="*")
    args = parser.parse_args()
    project = args.repository
    path = args.checkout.resolve()
    branch = args.branch
    if args.action == "clone":
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        git(project, path, "clone", "--quiet", "-b", branch, "DEMO_ORIGIN", ".")
    if args.action == "fetch":
        git(project, path, "fetch", "--quiet", "DEMO_ORIGIN", f"refs/heads/{branch}")
    if args.action == "release-revert":
        assert (project, branch) == ("gitops", "main") and 1 <= len(args.commits) <= 2
        paths = set()
        for commit in args.commits:
            if not re.fullmatch(r"[a-f0-9]{40}", commit):
                raise RuntimeError("Use the full GitOps release commit SHA")
            git(project, path, "merge-base", "--is-ancestor", commit, "HEAD")
            files = git(project, path, "diff-tree", "--no-commit-id", "--name-only", "-r", commit).splitlines()
            if not files or any(not re.fullmatch(r"(apps|releases|values)/prod/(java|spa)\.json", f) for f in files):
                raise RuntimeError(f"Refusing to revert non-release paths in {commit}")
            paths.update(files)
        print(f"Revert prod release declaration files {sorted(paths)}", flush=True)
        git(project, path, "revert", "--no-edit", *args.commits)
    if args.action in {"push", "release-revert"}:
        assert branch in ({"main"} if project == "gitops" else BRANCHES - {"main"})
        git(project, path, "push", "--porcelain", "DEMO_ORIGIN", f"HEAD:refs/heads/{branch}")
    local = git(project, path, "rev-parse", "HEAD")
    remote = git(project, path, "ls-remote", "--exit-code", "DEMO_ORIGIN", f"refs/heads/{branch}").split()[0]
    if args.action != "fetch":
        assert local == remote, f"{local} != {remote}"
    print(f"baseline-{project} {branch} {remote}")


if __name__ == "__main__":
    main()
