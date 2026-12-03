#!/usr/bin/env python3
"""Verify CI release MRs, promote unchanged digests, and revert a promotion in Git."""

import argparse
import base64
import json
import os
import re
import subprocess
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path

from control import GITLAB, HARBOR, api, read_controlled

REPOSITORY = "https://gitlab.svc.internal.egon.top/root/baseline-gitops.git"
COMPONENTS = ("java", "spa")
DIGEST = r"sha256:[a-f0-9]{64}"


def quoted(value):
    return urllib.parse.quote(str(value), safe="")


def get_file(root, token, path, revision="main", missing=False):
    url = f"{root}/repository/files/{quoted(path)}?ref={quoted(revision)}"
    result = api("GET", url, token, missing=missing)
    return json.loads(base64.b64decode(result["content"])) if result else None


def merge(root, token, iid):
    for _ in range(24):
        mr = api("GET", f"{root}/merge_requests/{iid}", token)
        if mr["state"] == "merged":
            return mr
        if mr["state"] != "opened" or mr["target_branch"] != "main":
            raise RuntimeError(f"Unexpected merge request state for !{iid}")
        if mr.get("detailed_merge_status") == "mergeable":
            return api("PUT", f"{root}/merge_requests/{iid}/merge", token, {
                "sha": mr["sha"], "should_remove_source_branch": True, "squash": False,
            })
        time.sleep(5)
    raise RuntimeError(f'!{iid} did not become mergeable: {mr.get("detailed_merge_status")}')


def scan(component, digest):
    password = read_controlled("harbor-admin.password").strip()
    authorization = base64.b64encode(f"admin:{password}".encode()).decode()
    url = (f"https://{HARBOR}/api/v2.0/projects/baseline-{component}/repositories/{component}"
           f"/artifacts/{digest}?with_scan_overview=true")
    for _ in range(48):
        request = urllib.request.Request(url, headers={"Authorization": f"Basic {authorization}"})
        with urllib.request.urlopen(request, timeout=20) as response:
            result = json.load(response)
        if result["digest"] != digest:
            raise RuntimeError("Scan queried the wrong digest")
        for report in result.get("scan_overview", {}).values():
            status = report.get("scan_status")
            if status == "Success":
                print(json.dumps({"digest": digest, "scan": status, "severity": report.get("severity"),
                                  "summary": report.get("summary")}), flush=True)
                return
            if status in ("Error", "Stopped"):
                raise RuntimeError(f"Trivy reported {status} for {component}@{digest}")
        time.sleep(5)
    raise RuntimeError(f"No Trivy scan completed for {component}@{digest}")


def reviewed_ci(root, token, auth, component, iid):
    mr_url = f"{root}/merge_requests/{iid}"
    mr = api("GET", mr_url, token)
    if not mr["source_branch"].startswith(f"ci/{component}/") or mr["target_branch"] != "main":
        raise RuntimeError("Unexpected CI branches")
    prefix = f"test/{component}.json"
    files = {f"{directory}/{prefix}" for directory in ("values", "releases", "apps")}
    changes = api("GET", f"{mr_url}/diffs", token)
    if {item["new_path"] for item in changes if not item["deleted_file"]} != files or len(changes) != 3:
        raise RuntimeError("CI MR modifies unexpected paths")
    release = get_file(root, token, f"releases/{prefix}", mr["sha"])
    values = get_file(root, token, f"values/{prefix}", mr["sha"])
    application = get_file(root, token, f"apps/{prefix}", mr["sha"])
    image = re.fullmatch(rf"{re.escape(HARBOR)}/baseline-{component}/{component}@({DIGEST})", release["image"])
    chart = re.fullmatch(rf"oci://{re.escape(HARBOR)}/baseline-{component}/charts/baseline-{component}@({DIGEST})",
                         release["chart"])
    if not image or not chart or release["component"] != component:
        raise RuntimeError("Invalid release lock")
    if values["image"] != {"repository": release["image"].split("@")[0], "digest": image[1]}:
        raise RuntimeError("Values and release lock disagree")
    if application["spec"]["sources"][0]["targetRevision"] != chart[1]:
        raise RuntimeError("Application and release lock disagree")
    lineage = re.fullmatch(rf"{re.escape(GITLAB)}/root/baseline-{component}/-/pipelines/(\d+)", release["pipeline"])
    if not lineage:
        raise RuntimeError("Unexpected pipeline URL")
    project = auth[f"baseline-{component}"]
    pipeline = api("GET", f'/projects/{project["id"]}/pipelines/{lineage[1]}', project["operator"]["token"])
    if pipeline["sha"] != release["commit"] or pipeline["status"] != "success":
        raise RuntimeError(f"CI pipeline status is {pipeline['status']}")
    scan(component, image[1])
    result = merge(root, token, iid)
    print(json.dumps({"mr": result["web_url"], "mergeCommit": result["merge_commit_sha"], **release}))


def file_change(root, token, path, content):
    exists = get_file(root, token, path, missing=True)
    return {"action": "update" if exists else "create", "file_path": path,
            "content": json.dumps(content, indent=2) + "\n"}


def mr_for_branch(root, token, branch, title):
    mr = api("POST", f"{root}/merge_requests", token, {
        "source_branch": branch, "target_branch": "main", "title": title, "remove_source_branch": True,
    })
    return merge(root, token, mr["iid"])


def change(root, token, branch, title, actions):
    commit = api("POST", f"{root}/repository/commits", token, {
        "branch": branch, "start_branch": "main", "commit_message": title, "actions": actions,
    })
    result = mr_for_branch(root, token, branch, title)
    print(json.dumps({"mr": result["web_url"], "commit": commit["id"], "mergeCommit": result["merge_commit_sha"]}))


def promote(root, token, branch, components):
    actions = []
    for component in components:
        suffix = f"{component}.json"
        source = get_file(root, token, f"releases/test/{suffix}")
        application = get_file(root, token, f"apps/test/{suffix}")
        values = get_file(root, token, f"values/prod/{suffix}")
        image, digest = source["image"].split("@")
        values["image"] = {"repository": image, "digest": digest}
        application["metadata"]["name"] = f"baseline-{component}-prod"
        application["spec"]["destination"]["namespace"] = "baseline-prod"
        application["spec"]["sources"][0]["helm"]["valueFiles"] = [f"$values/values/prod/{suffix}"]
        for key, content in (("values", values), ("apps", application), ("releases", source)):
            actions.append(file_change(root, token, f"{key}/prod/{suffix}", content))
    change(root, token, branch, f'Promote validated Baseline {" and ".join(components)}', actions)


def revert(root, token, branch, commit):
    if not re.fullmatch(r"[a-f0-9]{40}", commit):
        raise RuntimeError("A complete Git commit ID is required")
    environment = {**os.environ, "STAGE11_OPERATOR_TOKEN": token, "GIT_TERMINAL_PROMPT": "0"}
    helper = ('credential.helper=!f() { printf "username=oauth2\\npassword=%s\\n" '
              '"$STAGE11_OPERATOR_TOKEN"; }; f')
    with tempfile.TemporaryDirectory() as path:
        def git(*args):
            return subprocess.check_output([
                "git", "-C", path, "-c", "credential.helper=", "-c", helper,
                "-c", "user.name=Platform Delivery", "-c", "user.email=platform-delivery@internal.egon.top", *args,
            ], env=environment, text=True).strip()

        git("clone", "--quiet", "--branch", "main", REPOSITORY, ".")
        git("merge-base", "--is-ancestor", commit, "origin/main")
        paths = set(git("diff", "--name-only", f"{commit}^1", commit).splitlines())
        if not paths or any(not re.fullmatch(r"(values|apps|releases)/(test|prod)/(java|spa)\.json", item)
                            for item in paths):
            raise RuntimeError("Commit affects resources outside Baseline release declarations")
        git("switch", "-c", branch)
        parents = git("show", "-s", "--format=%P", commit).split()
        mainline = ("-m", "1") if len(parents) > 1 else ()
        git("revert", "--no-edit", *mainline, commit)
        reverted = git("rev-parse", "HEAD")
        git("push", "--quiet", "origin", f"HEAD:refs/heads/{branch}")
    result = mr_for_branch(root, token, branch, f"Revert Baseline release {commit[:12]}")
    print(json.dumps({"mr": result["web_url"], "revertCommit": reverted, "mergeCommit": result["merge_commit_sha"]}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    review = actions.add_parser("merge-ci")
    review.add_argument("component", choices=COMPONENTS)
    review.add_argument("iid", type=int)
    promotion = actions.add_parser("promote")
    promotion.add_argument("branch")
    promotion.add_argument("components", nargs="+", choices=COMPONENTS)
    failure = actions.add_parser("fail-migration")
    failure.add_argument("branch")
    rollback = actions.add_parser("revert")
    rollback.add_argument("branch")
    rollback.add_argument("commit")
    args = parser.parse_args()
    auth = json.loads(read_controlled("pveprod11-gitlab.json"))
    project = auth["baseline-gitops"]
    root, token = f'/projects/{project["id"]}', project["operator"]["token"]
    if args.action == "merge-ci":
        reviewed_ci(root, token, auth, args.component, args.iid)
    elif args.action == "promote":
        promote(root, token, args.branch, args.components)
    elif args.action == "revert":
        revert(root, token, args.branch, args.commit)
    else:
        path = "values/test/java.json"
        values = get_file(root, token, path)
        values["migration"]["fail"] = True
        values["replicaCount"] = 3
        change(root, token, args.branch, "Exercise Baseline test migration failure",
               [file_change(root, token, path, values)])


if __name__ == "__main__":
    main()
