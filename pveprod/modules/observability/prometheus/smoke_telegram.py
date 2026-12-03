#!/usr/bin/env python3
"""Exercise a time-bounded Prometheus alert and measure Telegram delivery counters."""

import contextlib
import datetime
import json
import re
import signal
import socket
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

import yaml


COMMAND = ["kubectl", "--kubeconfig", str(Path.home() / ".kube/pveprod-07-04.conf"), "-n", "observability"]
ALERT = "Stage12TelegramAcceptance"
RULE_FILE = "alerting_rules.yml"
RECEIVER = 'receiver_name="telegram-acceptance"'


def kube(*args, **kwargs):
    return subprocess.check_output([*COMMAND, *args], text=True, **kwargs)


def wait_for(description, function, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = function()
        if value is not None and value is not False:
            stamp = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
            print(f"{stamp} {description}: {value}", flush=True)
            return value
        time.sleep(2)
    raise RuntimeError(f"Timed out waiting for {description}")


@contextlib.contextmanager
def forward(service, port):
    with tempfile.TemporaryFile() as output:
        process = subprocess.Popen([*COMMAND, "port-forward", f"svc/{service}", f":{port}", "--address=127.0.0.1"], stdout=output, stderr=output)
        try:
            for _ in range(20):
                output.seek(0)
                match = re.search(rb"Forwarding from 127\.0\.0\.1:(\d+) ->", output.read())
                if process.poll() is not None:
                    raise RuntimeError(f"Port forwarding failed for {service}")
                if match:
                    yield f"http://127.0.0.1:{int(match[1])}"
                    return
                time.sleep(0.5)
            raise RuntimeError(f"Port forwarding timed out for {service}")
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def get(base, path):
    with urllib.request.urlopen(base + path, timeout=5) as response:
        return response.read().decode()


def counters(alertmanager):
    metrics = get(alertmanager, "/metrics").splitlines()
    counts = [sum(float(line.split()[1]) for line in metrics
                  if line.startswith(metric + "{") and 'integration="telegram"' in line and RECEIVER in line)
              for metric in ("alertmanager_notifications_total", "alertmanager_notifications_failed_total")]
    return counts[0] - counts[1], counts[1]


def firing(prometheus):
    payload = json.loads(get(prometheus, "/api/v1/alerts"))
    return any(alert["labels"].get("alertname") == ALERT and alert["state"] == "firing"
               for alert in payload["data"]["alerts"])


def patch(expected, content):
    live = json.loads(kube("get", "cm", "prometheus", "-o", "json"))
    metadata = live["metadata"]
    if (metadata["namespace"] != "observability"
            or metadata["annotations"]["meta.helm.sh/release-name"] != "stage12-prometheus"
            or live["data"][RULE_FILE] != expected):
        raise RuntimeError("Prometheus rule ownership or content changed during the smoke test")
    document = {"apiVersion": "v1", "kind": "ConfigMap",
                "metadata": {key: metadata[key] for key in ("name", "namespace", "labels", "annotations", "resourceVersion")},
                "data": {**live["data"], RULE_FILE: content}}
    kube("apply", "--server-side", "--field-manager=helm", "--force-conflicts",
         "-f", "-", input=json.dumps(document))


def check_target():
    if socket.gethostname().split(".")[0] != "admin" or kube("get", "ns", "kube-system", "-o", "jsonpath={.metadata.uid}") != "d0273516-a649-4372-8292-01e7b69f9b79":
        raise SystemExit("Run on the pinned production admin host")


def run():
    check_target()
    config = json.loads(kube("get", "cm", "prometheus", "-o", "json"))
    assert config["metadata"]["annotations"]["meta.helm.sh/release-name"] == "stage12-prometheus"
    original = config["data"][RULE_FILE]
    fixture = yaml.safe_load(original)
    matching = [rule for group in fixture["groups"] for rule in group["rules"] if rule.get("alert") == ALERT]
    if len(matching) != 1 or matching[0]["expr"] != "vector(0) > 0":
        raise RuntimeError("The fixture rule is not in its normal inactive state")
    matching[0]["expr"] = f"vector({int(time.time()) + 240}) - time() > 0"
    active = yaml.safe_dump(fixture, sort_keys=False, allow_unicode=True)
    with forward("prometheus", 9090) as prometheus, forward("alertmanager", 9093) as alertmanager:
        before, _ = counters(alertmanager)
        if firing(prometheus):
            raise RuntimeError("A previous acceptance alert is still firing")
        patch(original, active)
        try:
            wait_for("Prometheus firing", lambda: firing(prometheus), 145)
            wait_for("Telegram firing provider success count", lambda: delivered(alertmanager, before + 1), 60)
        finally:
            patch(active, original)
        wait_for("Prometheus resolved", lambda: not firing(prometheus), 145)
        wait_for("Telegram resolved provider success count", lambda: delivered(alertmanager, before + 2), 65)
        print("Telegram acceptance rule restored to its inactive state", flush=True)


def delivered(alertmanager, expected):
    success, failed = counters(alertmanager)
    return f"{success:g} successful, {failed:g} failed" if success >= expected else None


def interrupt(_signum, _frame):
    raise KeyboardInterrupt


if __name__ == "__main__":
    for item in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(item, interrupt)
    run()
