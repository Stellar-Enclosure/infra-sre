#!/usr/bin/env python3
"""Collect CI artifact and Argo operation evidence for an actual Demo push."""

import argparse
import json
import re
import time
import urllib.request

from control import GITLAB, api, kubectl, read_controlled

KINDS = {"test": "deploy", "prod": "rollout"}


def get_artifact(url, token):
    req = urllib.request.Request(f"{GITLAB}/api/v4{url}", headers={"PRIVATE-TOKEN": token})
    with urllib.request.urlopen(req, timeout=30) as response:
        return json.load(response)


def collect(component, branch, commit, project, timeout):
    environment = {"dev": "test", "master": "prod"}[branch]
    token = project["operator"]["token"]
    root = f'/projects/{project["id"]}'
    stop = time.monotonic() + timeout
    pipeline = None
    last = None
    while time.monotonic() < stop:
        pipelines = api("GET", f"{root}/pipelines?sha={commit}&ref={branch}", token)
        if pipelines:
            push = [row for row in pipelines if row.get("source") == "push"]
            assert push, "Expected push-created pipeline"
            pipeline = push[0]
            status = pipeline["status"]
            if status != last:
                print(f"{component} {branch} pipeline {pipeline['id']} {status}", flush=True)
                last = status
            if status in {"failed", "canceled", "skipped", "manual"}:
                jobs = api("GET", f"{root}/pipelines/{pipeline['id']}/jobs", token)
                raise RuntimeError(str([(j["id"], j["name"], j["status"]) for j in jobs]))
            if status == "success":
                break
        time.sleep(5)
    else:
        raise RuntimeError("Timed out waiting for the source push pipeline")
    jobs = api("GET", f"{root}/pipelines/{pipeline['id']}/jobs", token)
    publish, = [job for job in jobs if job["name"] == "publish-release" and job["status"] == "success"]
    evidence = get_artifact(f"{root}/jobs/{publish['id']}/artifacts/release.json", token)
    assert not evidence.get("superseded") and evidence["commit"] == commit
    assert re.search(r"@sha256:[a-f0-9]{64}$", evidence["chart"])
    assert re.search(r"@sha256:[a-f0-9]{64}$", evidence["image"])
    namespace = f"baseline-{environment}"
    name = f"baseline-{component}"
    app_name = f"{name}-{environment}"
    print(json.dumps(evidence, sort_keys=True), flush=True)
    while time.monotonic() < stop:
        app = kubectl("-n", "argocd", "get", "application", app_name, "--ignore-not-found", "-o", "json")
        if not app:
            time.sleep(5)
            continue
        app = json.loads(app)
        status = app.get("status", {})
        op = status.get("operationState", {})
        revisions = status.get("sync", {}).get("revisions", [])
        if app["spec"]["sources"][0]["targetRevision"] != evidence["chart"].split("@")[1]:
            time.sleep(5)
            continue
        if op.get("phase") in {"Error", "Failed"}:
            raise RuntimeError(f'{app_name} automatic sync {op["phase"]}: {op.get("message")}')
        if status.get("sync", {}).get("status") == "Synced" and op.get("phase") == "Succeeded":
            workload = json.loads(kubectl("-n", namespace, "get", KINDS[environment], name, "-o", "json"))
            image = workload["spec"]["template"]["spec"]["containers"][0]["image"]
            if image != evidence["image"]:
                time.sleep(4)
                continue
            assert op["operation"]["initiatedBy"].get("automated"), op["operation"].get("initiatedBy")
            print(json.dumps({"application": app_name, "autoSync": True, "argoRevisions": revisions,
                              "health": status["health"]["status"], "workloadImage": image,
                              "finishedAt": op.get("finishedAt")}), flush=True)
            return
        time.sleep(5)
    raise RuntimeError(f"{app_name} did not reach an automatic successful sync")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("component", choices=("java", "spa"))
    parser.add_argument("branch", choices=("dev", "master"))
    parser.add_argument("commit")
    parser.add_argument("--timeout", type=int, default=420)
    args = parser.parse_args()
    auth = json.loads(read_controlled("pveprod11-gitlab.json"))
    collect(args.component, args.branch, args.commit, auth[f"baseline-{args.component}"], args.timeout)


if __name__ == "__main__":
    main()
