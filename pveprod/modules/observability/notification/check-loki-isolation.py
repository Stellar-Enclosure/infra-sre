#!/usr/bin/env python3
"""Check delayed log delivery and live Telegram while the observation write path is cut."""

import base64
import datetime as dt
import json
import os
import re
import runpy
import secrets
import subprocess
import sys
import time
import urllib.parse
import urllib.request
import urllib.error
from pathlib import Path


HERE = Path(__file__).resolve().parent
STATE = Path.home() / ".local/state/cnpl/pveprod-12"
GRAFANA = "https://grafana.k8s.internal.egon.top"
METRICS = "http://127.0.0.1:12345/metrics"


def find_marker(marker, authorization):
    query = '{origin="host",source="journal",service="cnpl-stage12-alloy-proof"} |= ' + json.dumps(marker)
    params = urllib.parse.urlencode({"query": query, "start": int((time.time() - 900) * 1e9), "limit": 10})
    request = urllib.request.Request(GRAFANA + "/api/datasources/proxy/uid/stage12-loki/loki/api/v1/query_range?" + params,
                                     headers={"Authorization": authorization})
    with urllib.request.urlopen(request, timeout=10) as response:
        streams = json.load(response)["data"]["result"]
    return sum(marker in line for s in streams for _, line in s["values"])


def alloy_counters():
    names = ("loki_write_batch_retries_total", "loki_write_dropped_entries_total", "loki_write_sent_entries_total",
             "loki_write_wal_watcher_records_read_total", "loki_write_wal_writer_last_written_timestamp",
             "loki_write_wal_watcher_running")
    with urllib.request.urlopen(METRICS, timeout=10) as response:
        lines = response.read().decode().splitlines()
    return {name: sum(float(line.split()[1]) for line in lines if line.startswith(name + "{")) for name in names}


def check_ingest_block():
    source = Path.home() / ".cnpl-secrets/stage12-lgt/ingest-auth.json"
    if source.stat().st_mode & 0o777 != 0o600:
        raise RuntimeError("Expected protected Ingest credential")
    credential = json.loads(source.read_text())["admin"]
    auth = base64.b64encode(f'{credential["username"]}:{credential["password"]}'.encode()).decode()
    probe = {"streams": [{"stream": {"job": "stage12-isolation-probe"},
                         "values": [[str(time.time_ns()), "stage12 isolated ingest probe"]]}]}
    request = urllib.request.Request("https://ingest.k8s.internal.egon.top/loki/api/v1/push",
                                     data=json.dumps(probe).encode(), headers={
                                         "Authorization": "Basic " + auth, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=12) as response:
            status = response.status
    except urllib.error.HTTPError as error:
        status = error.code
    except TimeoutError:
        print("Authenticated Loki push timed out during backend isolation", flush=True)
        return
    if status not in {502, 503, 504}:
        raise RuntimeError(f"Isolated authenticated Loki push returned HTTP {status}")
    print(f"Authenticated Loki push blocked by isolated backend (HTTP {status})", flush=True)


def check_rgw_block():
    name = "stage12-rgw-isolation-" + secrets.token_hex(5)
    kube = ["kubectl", "--kubeconfig", str(Path.home() / ".kube/pveprod-07-04.conf"),
            "--request-timeout=30s", "-n", "observability"]
    pod = {"apiVersion": "v1", "kind": "Pod",
           "metadata": {"name": name, "namespace": "observability",
                        "labels": {"observability.egon.top/component": "loki"}},
           "spec": {"automountServiceAccountToken": False, "restartPolicy": "Never",
                    "nodeSelector": {"kubernetes.io/hostname": "worker01"},
                    "imagePullSecrets": [{"name": "stage12-harbor-pull"}],
                    "securityContext": {"runAsNonRoot": True, "runAsUser": 1000,
                                        "seccompProfile": {"type": "RuntimeDefault"}},
                    "containers": [{"name": "probe",
                                   "image": "harbor.k8s.internal.egon.top/stage12-observability/curl:8.23.0@sha256:3b8fde20978e330b401837f24b871ebe2c8d14ff7f07b87990bcd832588a1a75",
                                   "command": ["curl"], "args": ["--silent", "--show-error", "--max-time", "6",
                                       "--cacert", "/ca/ca.crt", "--resolve", "s3.svc.internal.egon.top:443:172.22.92.107",
                                       "--output", "/dev/null", "https://s3.svc.internal.egon.top/"],
                                   "securityContext": {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True,
                                                       "capabilities": {"drop": ["ALL"]}},
                                   "resources": {"requests": {"cpu": "5m", "memory": "16Mi"},
                                                 "limits": {"cpu": "50m", "memory": "32Mi"}},
                                   "volumeMounts": [{"name": "ca", "mountPath": "/ca", "readOnly": True}]}],
                    "volumes": [{"name": "ca", "configMap": {"name": "stage12-internal-ca"}}]}}
    subprocess.run([*kube, "create", "-f", "-", "-o", "name"], input=json.dumps(pod), text=True, check=True)
    try:
        subprocess.run([*kube, "wait", "pod/" + name, "--for=jsonpath={.status.phase}=Failed", "--timeout=25s"], check=True)
        code = subprocess.check_output([*kube, "get", "pod", name,
                                       "-o", "jsonpath={.status.containerStatuses[0].state.terminated.exitCode}"], text=True)
        if code != "28":
            raise RuntimeError("Expected RGW transport timeout while the isolated node egress rule was active")
        print("Stage 12 RGW TLS probe timed out during scoped isolation", flush=True)
    finally:
        subprocess.run([*kube, "delete", "pod", name, "--wait=false", "--ignore-not-found"], check=True)


def wait_active(fault, log):
    for _ in range(20):
        if "test active for" in log.read_text():
            return dt.datetime.now(dt.timezone.utc)
        if fault.poll() is not None:
            raise RuntimeError("Loki isolation did not start")
        time.sleep(1)
    raise RuntimeError("Loki isolation start timed out")


def finish(process, timeout):
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def marker_during_isolation(marker, authorization):
    try:
        return find_marker(marker, authorization)
    except urllib.error.HTTPError as error:
        if error.code not in {500, 502, 503, 504}:
            raise
        print(f"Loki query unavailable during object-store isolation (HTTP {error.code})", flush=True)
    except TimeoutError:
        print("Loki query timed out during object-store isolation", flush=True)
    return None


def main():
    os.umask(0o077)
    if os.uname().nodename.split(".")[0] != "admin":
        raise SystemExit("Run on the registered admin VM")
    grafana_auth = runpy.run_path(str(HERE / "../demo-otel/check-correlation.py"))["grafana_auth"]
    authorization = "Basic " + grafana_auth()
    marker = "cnpl-stage12-host-proof-" + secrets.token_hex(8)
    if find_marker(marker, authorization):
        raise RuntimeError("Journal proof marker unexpectedly already exists")
    before = alloy_counters()
    window_log = STATE / "l5-loki-window.log"
    telegram_log = STATE / "l5-loki-telegram.log"
    telegram = None
    with window_log.open("w") as window, telegram_log.open("w") as notify_log:
        fault = subprocess.Popen(["bash", str(HERE / "fault-window"), "loki"], stdout=window, stderr=subprocess.STDOUT)
        try:
            started = wait_active(fault, window_log)
            telegram = subprocess.Popen([sys.executable, "-Bu", str(HERE / "../prometheus/smoke_telegram.py")],
                                        stdout=notify_log, stderr=subprocess.STDOUT)
            time.sleep(5)
            subprocess.run(["logger", "-t", "cnpl-stage12-alloy-proof", "--", marker], check=True)
            check_ingest_block()
            check_rgw_block()
            seen_during = marker_during_isolation(marker, authorization)
            if fault.poll() is not None or seen_during not in {0, None}:
                raise RuntimeError("Journal marker arrived while Loki ingress was isolated")
            if seen_during == 0:
                print("Journal marker absent while Loki/RGW paths isolated", flush=True)
            during = alloy_counters()
            if (during["loki_write_wal_watcher_running"] != 1 or
                    during["loki_write_wal_writer_last_written_timestamp"] < started.timestamp()):
                raise RuntimeError("Host Alloy WAL did not record new data during the fault")
            if fault.wait(timeout=160):
                raise RuntimeError("Loki fault window did not restore cleanly")
            restored = dt.datetime.now(dt.timezone.utc)
            print(window_log.read_text().strip(), flush=True)
            for _ in range(50):
                try:
                    replayed = find_marker(marker, authorization)
                except urllib.error.HTTPError as error:
                    if error.code not in {500, 502, 503, 504}:
                        raise
                    replayed = 0
                except TimeoutError:
                    replayed = 0
                if replayed == 1:
                    print(json.dumps({"journalMarker": marker, "replayed": 1,
                          "seenSecondsAfterRestore": round((dt.datetime.now(dt.timezone.utc) - restored).total_seconds(), 3),
                          "hostAlloyCountersDuringFault": {k: during[k] - before[k] for k in before},
                          "hostAlloyCountersSinceBaseline": {
                              k: v - before[k] for k, v in alloy_counters().items()}}), flush=True)
                    break
                time.sleep(4)
            else:
                raise RuntimeError("The buffered Alloy journal entry was not recovered")
            if telegram.wait(timeout=180):
                raise RuntimeError("Prometheus Telegram exercise failed during Loki isolation")
            messages = telegram_log.read_text()
            match = re.search(r"^(\S+) Telegram firing provider success count:", messages, re.MULTILINE)
            if not match or not started <= dt.datetime.fromisoformat(match[1]) <= restored:
                raise RuntimeError("Telegram notification was not observed inside the Loki fault window")
            print(messages.strip(), flush=True)
        finally:
            finish(fault, 180)
            finish(telegram, 8)


if __name__ == "__main__":
    main()
