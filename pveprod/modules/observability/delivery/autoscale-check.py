#!/usr/bin/env python3
"""Measure the production Demo HPA and a single PDB-governed eviction."""

import argparse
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
WORKLOAD = "baseline-java"


def kube(*args, payload=None):
    return subprocess.check_output(["kubectl", "--request-timeout=8s", *args], input=payload, text=True)


def get(kind, *names):
    return json.loads(kube("-n", NAMESPACE, "get", kind, *names, "-o", "json"))


def loop_requests(path, header, interval, stop, deadline, codes):
    while not stop.is_set() and time.monotonic() < deadline:
        started = time.monotonic()
        connection = http.client.HTTPSConnection(HOST, timeout=3)
        try:
            connection.request("GET", path, headers={"X-CNPL-Stage12-Probe": header})
            response = connection.getresponse()
            codes[str(response.status)] += 1
            response.read(32768)
        except (OSError, http.client.HTTPException):
            codes["transport-error"] += 1
        finally:
            connection.close()
        stop.wait(max(0.05, interval - (time.monotonic() - started)))


def wait_replicas(condition, deadline):
    while time.monotonic() < deadline:
        rollout = get("rollout", WORKLOAD)
        status = rollout["status"]
        desired, ready = rollout["spec"]["replicas"], status.get("readyReplicas", 0)
        if status["phase"] == "Healthy" and condition(desired, ready):
            return rollout
        time.sleep(2)
    raise RuntimeError("The requested rollout replica count was not reached")


def autoscale():
    for name in ("baseline-java", "baseline-spa"):
        hpa, pdb = get("hpa", name), get("pdb", name)
        if (hpa["spec"]["minReplicas"], hpa["spec"]["maxReplicas"], pdb["spec"]["minAvailable"]) != (2, 5, 1):
            raise RuntimeError(f"Unexpected HPA/PDB bounds for {name}")
    wait_replicas(lambda desired, ready: desired == ready == 2, time.monotonic() + 30)
    stop = threading.Event()
    started = time.monotonic()
    results = [Counter() for _ in range(4)]
    workers = [threading.Thread(target=loop_requests,
                args=("/api/stage12/load", "load-drill", 0.2, stop, started + 150, result)) for result in results]
    for worker in workers:
        worker.start()
    try:
        grown = wait_replicas(lambda desired, ready: 3 <= desired <= 5 and ready == desired, started + 150)
        upscale_time = time.monotonic() - started
    finally:
        stop.set()
        for worker in workers:
            worker.join()
    hpa = get("hpa", WORKLOAD)
    scaling = [{key: entry[key] for key in ("type", "status", "reason") if key in entry}
               for entry in hpa["status"].get("conditions", [])]
    codes = sum(results, Counter())
    if codes.get("200", 0) < 50 or any(key == "transport-error" or key.startswith("5") for key in codes):
        raise RuntimeError(f"Load probe response acceptance failed: {dict(codes)}")
    event = {"maxReadyDuringLoad": grown["status"]["readyReplicas"], "upscaleSeconds": round(upscale_time, 2),
             "loadResponses": dict(codes), "hpaConditions": scaling}
    print(json.dumps(event), flush=True)
    released = time.monotonic()
    wait_replicas(lambda desired, ready: desired == ready == 2, released + 360)
    print(json.dumps({"downscaleSeconds": round(time.monotonic() - released, 2), "ready": 2}), flush=True)


def eviction():
    if get("pdb", WORKLOAD)["status"]["disruptionsAllowed"] < 1:
        raise RuntimeError("PDB does not permit the single-pod drill")
    stable_hash = get("rollout", WORKLOAD)["status"]["stableRS"]
    selector = f"app.kubernetes.io/name={WORKLOAD},rollouts-pod-template-hash={stable_hash}"
    pods = get("pod", "-l", selector)["items"]
    ready = [pod for pod in pods if not pod["metadata"].get("deletionTimestamp") and
             any(cond["type"] == "Ready" and cond["status"] == "True"
                 for cond in pod["status"].get("conditions", []))]
    if len(ready) != 2:
        raise RuntimeError("Expected two ready production Java Pods")
    target = ready[0]["metadata"]
    stop, codes = threading.Event(), Counter()
    worker = threading.Thread(target=loop_requests,
              args=("/api/version", "", 0.15, stop, time.monotonic() + 110, codes))
    worker.start()
    try:
        time.sleep(2)
        submitted = time.monotonic()
        kube("create", "--raw", f"/api/v1/namespaces/{NAMESPACE}/pods/{target['name']}/eviction", "-f", "-",
             payload=json.dumps({"apiVersion": "policy/v1", "kind": "Eviction",
                                 "metadata": {"name": target["name"], "namespace": NAMESPACE},
                                 "deleteOptions": {"preconditions": {"uid": target["uid"]}}}))
        while time.monotonic() - submitted < 90:
            current = get("pod", "-l", selector)["items"]
            if len(current) == 2 and all(pod["metadata"]["uid"] != target["uid"] for pod in current):
                wait_replicas(lambda desired, ready: desired == ready == 2, submitted + 95)
                elapsed = time.monotonic() - submitted
                time.sleep(3)
                break
            time.sleep(1)
        else:
            raise RuntimeError("Evicted replica did not converge in 90 seconds")
    except (RuntimeError, OSError, subprocess.CalledProcessError):
        print(json.dumps({"evictionAttempt": target["name"], "probeResponses": dict(codes)}), flush=True)
        raise
    finally:
        stop.set()
        worker.join()
    print(json.dumps({"evicted": target["name"], "replacementReadySeconds": round(elapsed, 2),
                      "responses": dict(codes)}))
    if codes.get("200", 0) < 10 or len(codes) != 1:
        raise RuntimeError("The PDB drill observed non-200 traffic")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--eviction-only", action="store_true")
    args = parser.parse_args()
    os.environ["KUBECONFIG"] = str(Path.home() / ".kube/pveprod-07-04.conf")
    if os.uname().nodename.split(".")[0] != "admin":
        raise SystemExit("Run on the registered admin VM")
    if kube("get", "ns", "kube-system", "-o", "jsonpath={.metadata.uid}") != "d0273516-a649-4372-8292-01e7b69f9b79":
        raise SystemExit("Unexpected cluster")
    if not args.eviction_only:
        autoscale()
    eviction()
