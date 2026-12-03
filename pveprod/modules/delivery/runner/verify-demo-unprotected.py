#!/usr/bin/env python3
"""Run the pushed Demo credential-negative fixture using the isolated smoke Runner."""

import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import tempfile
import time
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

ORIGIN = "https://gitlab.svc.internal.egon.top/api/v4"
RUNNER_ID = 2
RUNNER_TAG = "stage11-unprotected-smoke"
SMOKE_PROJECT = 6
PROJECT_PATHS = {3: "root/baseline-java", 4: "root/baseline-spa", 6: "root/stage11-ci-smoke"}
REF = "feature/unprotected-test"
FIXTURE = "protected-variable-check"
MARKER = "stage11: protected release variables absent"
ACTIVE = ("created", "pending", "preparing", "running", "waiting_for_resource", "scheduled")
PAT_PREFIX = "cnpl-stage11-demo-negative-"


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def client(pat_file):
    with pat_file.open() as file:
        info = os.fstat(file.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) & 0o077):
            raise RuntimeError("PAT file must be owned by this user with no group or other permissions")
        token = file.read().strip()
    if not token.startswith("glpat-"):
        raise RuntimeError("Expected the temporary operator PAT")
    opener = build_opener(NoRedirects())

    def api(method, path, body=None, raw=False, unauthorized=False):
        headers = {"PRIVATE-TOKEN": token, "Content-Type": "application/json"}
        req = Request(ORIGIN + path, None if body is None else json.dumps(body).encode(),
                      headers, method=method)
        try:
            with opener.open(req, timeout=12) as response:
                data = response.read()
                if response.headers.get("X-Next-Page"):
                    raise RuntimeError(f"Unexpected paginated result for {method} {path}")
        except HTTPError as error:
            if unauthorized and error.code == 401:
                return None
            raise RuntimeError(f"GitLab {method} {path} returned HTTP {error.code}") from None
        return data.decode(errors="replace") if raw else json.loads(data) if data else None

    return api


def gitlab_rails(source):
    key = Path.home() / ".ssh/cnpl_pve9_deploy"
    result = subprocess.run(
        ["ssh", "-i", str(key), "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
         "-o", "ConnectTimeout=8", "ops@172.22.92.13",
         "test \"$(hostname -s)\" = gitlab && sudo -n gitlab-rails runner -"],
        input=source, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    if result.returncode:
        raise RuntimeError(f"GitLab VM PAT operation exited {result.returncode}")
    return json.loads(result.stdout.splitlines()[-1])


def revoke_pat(api, issued):
    token = api("GET", "/personal_access_tokens/self", unauthorized=True)
    if token is None or any(token[key] != issued[key] for key in ("id", "name", "user_id")):
        raise RuntimeError("Current PAT identity does not match the issued negative-probe lease")
    api("DELETE", "/personal_access_tokens/self")
    if api("GET", "/personal_access_tokens/self", unauthorized=True) is not None:
        raise RuntimeError("Revoked negative-probe PAT still authenticates")
    print(f"GitLab PAT {issued['id']} revoked and old credentials returned HTTP 401")


def revoke_pat_on_vm(token_name, issued, pat_file):
    # An interrupted issuance or revocation may have committed on the server.
    # Revoke only the guarded owner/name pair, using its numeric ID when known.
    issued_id = issued.get("id") if isinstance(issued, dict) else None
    expected_id = str(issued_id) if type(issued_id) is int else "nil"
    revoked = gitlab_rails(f"""
require "json"
owner = User.find_by_username!("root")
token = owner.personal_access_tokens.find_by(name: {json.dumps(token_name)})
expected_id = {expected_id}
abort "lease ID mismatch" if expected_id && token&.id != expected_id
token.revoke! if token && !token.revoked?
puts JSON.generate(id: token&.id, revoked: token&.reload&.revoked?)
""")
    if revoked["id"] is not None and not revoked["revoked"]:
        raise RuntimeError(f"GitLab did not confirm revocation of PAT {revoked['id']}")
    if pat_file.is_file():
        if client(pat_file)("GET", "/personal_access_tokens/self", unauthorized=True) is not None:
            raise RuntimeError("Negative-probe PAT still authenticates after VM revocation")
        print(f"GitLab PAT {revoked['id']} revoked and old credentials returned HTTP 401")
        pat_file.unlink()


def run_with_temporary_admin_pat(shas):
    if os.uname().nodename.split(".")[0] != "admin" or Path.home() != Path("/home/ops"):
        raise RuntimeError("Temporary PAT issuance runs only as ops on admin")
    secrets_dir = Path.home() / ".cnpl-secrets"
    if secrets_dir.stat().st_mode & 0o077:
        raise RuntimeError("The admin credential directory must be private")
    lease_dir = Path(tempfile.mkdtemp(prefix=PAT_PREFIX, dir=secrets_dir))
    token_name = lease_dir.name
    pat_file = lease_dir / "operator.pat"
    issued = None
    try:
        issued = gitlab_rails(f"""
require "json"
owner = User.find_by_username!("root")
abort "operator identity mismatch" unless owner.admin?
name = {json.dumps(token_name)}
abort "lease name collision" if owner.personal_access_tokens.exists?(name: name)
token = owner.personal_access_tokens.create!(name: name, scopes: [:api], expires_at: Date.current + 1)
puts JSON.generate(id: token.id, user_id: owner.id, name: token.name, token: token.token)
""")
        if (issued["name"] != token_name or type(issued["id"]) is not int
            or type(issued["user_id"]) is not int or not issued["token"].startswith("glpat-")):
            raise RuntimeError("GitLab returned unexpected PAT lease metadata")
        with os.fdopen(os.open(pat_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
            file.write(issued.pop("token") + "\n")
        api = client(pat_file)
    except BaseException:
        revoke_pat_on_vm(token_name, issued, pat_file)
        lease_dir.rmdir()
        raise
    try:
        run(api, shas)
    finally:
        try:
            revoke_pat(api, issued)
        except Exception:
            revoke_pat_on_vm(token_name, issued, pat_file)
        else:
            pat_file.unlink()
        lease_dir.rmdir()


def runner_state(api):
    runner = api("GET", f"/runners/{RUNNER_ID}")
    if (runner["id"], runner["description"], runner["runner_type"], runner["access_level"],
        runner["tag_list"], runner["run_untagged"]) != (
        RUNNER_ID, RUNNER_TAG, "project_type", "not_protected", [RUNNER_TAG], False
    ):
        raise RuntimeError("Runner ID 2 no longer matches the isolated smoke Runner")
    projects = {item["id"]: item["path_with_namespace"] for item in runner["projects"]}
    if SMOKE_PROJECT not in projects or any(
        PROJECT_PATHS.get(ident) != path for ident, path in projects.items()
    ):
        raise RuntimeError("Smoke Runner has an unexpected project association")
    return runner, set(projects)


def check_pending_fixture(api, project_id, sha):
    project = f"/projects/{project_id}"
    details = api("GET", project)
    if details["path_with_namespace"] != PROJECT_PATHS[project_id] or details["visibility"] != "private":
        raise RuntimeError(f"Unexpected Demo project identity for {project_id}")
    branch = api("GET", f"{project}/repository/branches/{quote(REF, safe='')}")
    if branch["protected"] or branch["commit"]["id"] != sha:
        raise RuntimeError(f"Project {project_id} feature head must be the expected unprotected commit")
    query = urlencode({"ref": REF, "sha": sha, "source": "push", "per_page": 100})
    pipelines = api("GET", f"{project}/pipelines?{query}")
    if len(pipelines) != 1 or pipelines[0]["source"] != "push":
        raise RuntimeError(f"Expected exactly one push pipeline for project {project_id}")
    pipeline = pipelines[0]["id"]
    jobs = api("GET", f"{project}/pipelines/{pipeline}/jobs?per_page=100")
    if len(jobs) != 1 or api("GET", f"{project}/pipelines/{pipeline}/bridges?per_page=100"):
        raise RuntimeError(f"Pipeline {pipeline} must contain only the credential check")
    job = jobs[0]
    if (job["name"] != FIXTURE or job["tag_list"] != [RUNNER_TAG] or
        job["status"] not in ("created", "pending") or job["allow_failure"] or job["runner"]):
        raise RuntimeError(f"Pipeline {pipeline} has an unexpected fixture job")
    return pipeline, job["id"]


def check_no_other_jobs(api, expected):
    query = urlencode([("scope[]", status) for status in ACTIVE] + [("per_page", 100)])
    for project_id in sorted({SMOKE_PROJECT, *expected}):
        jobs = api("GET", f"/projects/{project_id}/jobs?{query}")
        forbidden = [job["id"] for job in jobs if job["id"] != expected.get(project_id)]
        if forbidden:
            raise RuntimeError(f"Project {project_id} has unfinished jobs outside the fixture: {forbidden}")


def set_runner(api, **settings):
    api("PUT", f"/runners/{RUNNER_ID}", settings)


def restore(api, fixtures):
    set_runner(api, paused=True)
    runner, projects = runner_state(api)
    if not runner["paused"]:
        raise RuntimeError("Failed to pause the smoke Runner before cleanup")
    try:
        for project_id, (_, job_id) in fixtures.items():
            path = f"/projects/{project_id}/jobs/{job_id}"
            if api("GET", path)["status"] in ACTIVE:
                api("POST", f"{path}/cancel")
    finally:
        try:
            if projects != {SMOKE_PROJECT}:
                set_runner(api, locked=False)
                for project_id in sorted(projects - {SMOKE_PROJECT}):
                    api("DELETE", f"/projects/{project_id}/runners/{RUNNER_ID}")
        finally:
            set_runner(api, locked=True)
        runner, projects = runner_state(api)
        if not runner["paused"] or not runner["locked"] or projects != {SMOKE_PROJECT}:
            raise RuntimeError("Smoke Runner cleanup did not restore its exact original association")
        print(f"Runner {RUNNER_ID} is paused, locked, and associated only to project {SMOKE_PROJECT}")


def wait_for_fixtures(api, fixtures):
    deadline = time.monotonic() + 180
    remaining = dict(fixtures)
    while remaining and time.monotonic() < deadline:
        for project_id, (pipeline, job_id) in list(remaining.items()):
            path = f"/projects/{project_id}/jobs/{job_id}"
            job = api("GET", path)
            if job["status"] in ACTIVE:
                continue
            if job["status"] != "success" or (job["runner"] or {}).get("id") != RUNNER_ID:
                raise RuntimeError(f"Pipeline {pipeline} fixture job {job_id}: {job['status']}")
            trace = api("GET", f"{path}/trace", raw=True)
            cleaned = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", trace)
            if not re.search(rf"^(?:\S+ \d\dO )?{re.escape(MARKER)}\s*$", cleaned, re.MULTILINE):
                raise RuntimeError(f"Successful fixture job {job_id} lacks the exact acceptance marker")
            print(f"{PROJECT_PATHS[project_id]} pipeline {pipeline}, job {job_id}: {MARKER}")
            del remaining[project_id]
        if remaining:
            time.sleep(4)
    if remaining:
        raise RuntimeError(f"Timed out waiting for fixture jobs in projects {sorted(remaining)}")


def run(api, sha_by_project):
    runner, projects = runner_state(api)
    if not runner["paused"] or not runner["locked"] or projects != {SMOKE_PROJECT}:
        raise RuntimeError("Start with Runner 2 paused and locked to its smoke project")
    fixtures = {project_id: check_pending_fixture(api, project_id, sha)
                for project_id, sha in sha_by_project.items()}
    expected_jobs = {project_id: job_id for project_id, (_, job_id) in fixtures.items()}
    check_no_other_jobs(api, expected_jobs)
    resumed = False
    try:
        set_runner(api, locked=False)
        for project_id in sorted(fixtures):
            api("POST", f"/projects/{project_id}/runners", {"runner_id": RUNNER_ID})
        set_runner(api, locked=True)
        runner, projects = runner_state(api)
        if not runner["paused"] or not runner["locked"] or projects != {SMOKE_PROJECT, *fixtures}:
            raise RuntimeError("Runner did not acquire exactly the intended paused associations")
        check_no_other_jobs(api, expected_jobs)
        resumed = True
        set_runner(api, paused=False)
        wait_for_fixtures(api, fixtures)
    finally:
        restore(api, fixtures if resumed else {})


def interrupt(signum, _frame):
    raise KeyboardInterrupt(f"Received signal {signum}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    identity = parser.add_mutually_exclusive_group(required=True)
    identity.add_argument("--pat-file", type=Path)
    identity.add_argument("--temporary-admin-pat", action="store_true")
    parser.add_argument("--java-sha")
    parser.add_argument("--spa-sha")
    parser.add_argument("--restore", action="store_true", help="Restore a previously interrupted lease")
    args = parser.parse_args()
    shas = {ident: sha for ident, sha in ((3, args.java_sha), (4, args.spa_sha)) if sha}
    if args.restore == bool(shas) or any(not re.fullmatch("[0-9a-f]{40}", sha) for sha in shas.values()):
        parser.error("Use --restore alone or give at least one full lowercase Demo commit SHA")
    if args.restore and args.temporary_admin_pat:
        parser.error("--restore requires an existing --pat-file")
    signal.signal(signal.SIGHUP, interrupt)
    signal.signal(signal.SIGTERM, interrupt)
    state = Path.home() / ".local/state/cnpl/stage11-runner"
    with (state / "demo-negative.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.restore:
            api = client(args.pat_file)
            runner_state(api)
            restore(api, {})
        elif args.temporary_admin_pat:
            run_with_temporary_admin_pat(shas)
        else:
            run(client(args.pat_file), shas)


if __name__ == "__main__":
    main()
