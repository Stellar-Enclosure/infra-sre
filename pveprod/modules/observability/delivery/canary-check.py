#!/usr/bin/env python3
"""Drive a bounded Demo probe and measure the automatic canary abort."""

import argparse
import datetime as dt
import http.client
import json
import os
import subprocess
import threading
import time
from collections import Counter
from pathlib import Path


HOST = "baseline-prod.k8s.internal.egon.top"
NAMESPACE = "baseline-prod"


def kube(*args):
    return subprocess.check_output(["kubectl", "--request-timeout=8s", *args], text=True)


def get(kind, *names):
    return json.loads(kube("-n", NAMESPACE, "get", kind, *names, "-o", "json"))


def request(path, probe_header):
    connection = http.client.HTTPSConnection(HOST, timeout=3)
    try:
        connection.request("GET", path, headers={"X-CNPL-Stage12-Probe": probe_header})
        response = connection.getresponse()
        data = response.read(32768)
        return response.status, data
    finally:
        connection.close()


def load(path, header, stop, counters):
    while not stop.is_set():
        started = time.monotonic()
        try:
            status, _ = request(path, header)
        except (OSError, http.client.HTTPException):
            counters["transport-error"] += 1
        else:
            counters[str(status)] += 1
        stop.wait(max(0.02, 0.12 - (time.monotonic() - started)))


def weights():
    route = get("httproute", "baseline-java")
    refs = route["spec"]["rules"][0]["backendRefs"]
    return {entry["name"].removeprefix("baseline-java-"): entry["weight"] for entry in refs}


def runs(uid, launched_at):
    return [run for run in get("analysisruns")["items"]
            if any(ref["uid"] == uid for ref in run["metadata"].get("ownerReferences", []))
            and dt.datetime.fromisoformat(run["metadata"]["creationTimestamp"]) >= launched_at]


def violation(run):
    for metric in run.get("status", {}).get("metricResults", []):
        name = metric["name"]
        threshold = {"canary-request-rate-and-errors": 0.01, "canary-p99": 0.5}.get(name)
        if threshold is None:
            continue
        for value in metric.get("measurements", []):
            if value.get("phase") != "Failed":
                continue
            try:
                measured, = json.loads(value["value"])
            except (ValueError, KeyError, TypeError):
                continue
            if measured >= threshold:
                return {"metric": name, "measured": measured, "threshold": threshold,
                        "run": run["metadata"]["name"], "at": value.get("finishedAt")}
    return None


def observe(current, started, launched_at):
    uid = current["metadata"]["uid"]
    stable_hash = current["status"]["stableRS"]
    at_10 = None
    at_measurement = None
    finding = None
    returned = None
    while time.monotonic() - started < 900:
        current_weights = weights()
        if current_weights == {"stable": 90, "canary": 10} and at_10 is None:
            at_10 = time.monotonic()
            print("10% canary route observed", flush=True)
        if at_10 is not None:
            for run in runs(uid, launched_at):
                if finding is None:
                    finding = violation(run)
                    if finding:
                        at_measurement = time.monotonic()
            if current_weights == {"stable": 100, "canary": 0} and returned is None:
                returned = time.monotonic()
            live = get("rollout", "baseline-java")
            if returned and finding and live["status"].get("abort") is True:
                if live["status"]["stableRS"] != stable_hash:
                    raise RuntimeError("Stable ReplicaSet unexpectedly changed")
                return {**finding, "seconds10PercentToStable": round(returned - at_10, 3),
                        "secondsBetweenViolationAndStableObservations": round(returned - at_measurement, 3)}
        time.sleep(0.15 if at_10 else 0.8)
    raise RuntimeError("Timed out waiting for an automatic abort with a numeric SLO violation")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--path", default="/api/stage12/release-probe")
    args = parser.parse_args()
    os.environ["KUBECONFIG"] = str(Path.home() / ".kube/pveprod-07-04.conf")
    if os.uname().nodename.split(".")[0] != "admin":
        raise SystemExit("Run on the registered admin VM")
    if kube("get", "ns", "kube-system", "-o", "jsonpath={.metadata.uid}") != "d0273516-a649-4372-8292-01e7b69f9b79":
        raise SystemExit("Unexpected cluster")
    before = get("rollout", "baseline-java")
    header = "release-drill"
    if weights() != {"stable": 100, "canary": 0} or request(args.path, header)[0] != 200:
        raise SystemExit("Stable traffic or the probe endpoint is not ready")
    stop, counters = threading.Event(), Counter()
    started = time.monotonic()
    launched_at = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    thread = threading.Thread(target=load, args=(args.path, header, stop, counters))
    print("Baseline probe running with automatic abort monitor", flush=True)
    thread.start()
    try:
        result = observe(before, started, launched_at)
    finally:
        stop.set()
        thread.join()
    stable_codes = Counter(str(request(args.path, header)[0]) for _ in range(20))
    print(json.dumps({**result, "probeResponses": counters, "postAbortResponses": stable_codes}, sort_keys=True))
    if stable_codes != {"200": 20} or counters.get("503", 0) == 0:
        raise SystemExit("Canary or post-abort response acceptance failed")


if __name__ == "__main__":
    main()
