#!/usr/bin/env python3
"""Validate routes, render Telegram fixtures and test real inhibition on loopback."""

import argparse
import copy
import datetime as dt
import json
from pathlib import Path
import socket
import subprocess
import tempfile
import time
from urllib.error import URLError
from urllib.request import Request, urlopen

import yaml

from notification_config import self_heal_route


HERE = Path(__file__).resolve().parent


def run(*command):
    result = subprocess.run(command, check=True, text=True, capture_output=True, timeout=30)
    return result.stdout


def request(url, data=None):
    body = json.dumps(data).encode() if data is not None else None
    with urlopen(Request(url, body, {"Content-Type": "application/json"}), timeout=3) as response:
        content = response.read()
        return json.loads(content) if content else None


def available_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def candidate(scratch):
    config = yaml.safe_load((HERE / "alertmanager.yaml").read_text())
    config["templates"] = [str(HERE / "stage12.tmpl")]
    # These stand-ins permit offline schema validation without reading any credential.
    for name, value in (("bot_token", "123456:isolated-fixture"), ("chat_id", "123456"), ("token", "isolated-fixture")):
        (scratch / name).write_text(value)
    for receiver in config["receivers"]:
        for telegram in receiver.get("telegram_configs", []):
            telegram["bot_token_file"] = str(scratch / "bot_token")
            telegram["chat_id_file"] = str(scratch / "chat_id")
    config["route"]["routes"][0]["receiver"] = "watchdog"
    config["route"]["routes"].insert(2, self_heal_route())
    for name in ("watchdog", "self-heal"):
        config["receivers"].append({"name": name, "webhook_configs": [{
            "url": "http://127.0.0.1:1/isolated-receiver", "send_resolved": name == "self-heal"}]})
    return config


def validate_routes(amtool, config_file):
    cases = [
        ({"alertname": "Watchdog", "severity": "none"}, {"watchdog"}),
        ({"alertname": "Stage12TelegramAcceptance", "severity": "warning", "env": "test"}, {"telegram-acceptance"}),
        ({"alertname": "RabbitMQDLQBacklog", "severity": "warning", "env": "prod", "namespace": "data-prod"}, {"self-heal", "telegram-warning"}),
        ({"alertname": "RabbitMQDLQBacklog", "severity": "warning", "env": "test", "namespace": "data-test"}, {"self-heal", "discard"}),
        ({"alertname": "Stage12SelfHealReceipt", "severity": "info", "env": "prod"}, {"telegram-self-heal-receipt"}),
        ({"alertname": "Stage12SelfHealReceipt", "severity": "warning", "env": "prod"}, {"telegram-self-heal-receipt"}),
        ({"alertname": "BaselineHTTP5xxSLO", "severity": "warning", "env": "test"}, {"discard"}),
        ({"alertname": "BaselineHTTP5xxSLO", "severity": "critical", "env": "prod"}, {"telegram-critical"}),
        ({"alertname": "PostgresMetricsCollectionError", "severity": "warning", "env": "prod"}, {"telegram-warning"}),
        ({"alertname": "PlatformScrapeTargetDown", "severity": "warning", "env": "platform"}, {"telegram-warning"}),
        ({"alertname": "Stage13DRBackupFailed", "severity": "critical", "env": "platform"}, {"telegram-critical"}),
        ({"alertname": "Stage13VeleroBackupStale", "severity": "critical", "env": "platform"}, {"telegram-critical"}),
        ({"alertname": "BaselineRolloutAnalysisFailed", "severity": "critical", "env": "prod"}, {"telegram-rollout-abort"}),
        ({"alertname": "StellarTestHTTP5xxHigh", "severity": "warning", "env": "test",
          "component": "stellar-enclosure"}, {"telegram-warning"}),
        ({"alertname": "StellarTestHTTP5xxHigh", "severity": "critical", "env": "test",
          "component": "stellar-enclosure"}, {"telegram-critical"}),
        ({"alertname": "StellarTestFlywayJobFailed", "severity": "critical", "env": "test",
          "component": "stellar-enclosure"}, {"telegram-critical"}),
        ({"alertname": "StellarTestJVMHeapHigh", "severity": "warning", "env": "test",
          "component": "other"}, {"discard"}),
        ({"alertname": "StellarTestUnlisted", "severity": "warning", "env": "test",
          "component": "stellar-enclosure"}, {"discard"}),
    ]
    for labels, expected in cases:
        output = run(amtool, "config", "routes", "test", "--config.file=" + str(config_file),
                     *(f"{key}={value}" for key, value in labels.items()))
        actual = set(output.strip().split(","))
        if actual != expected:
            raise AssertionError((labels, actual, expected))
    print(f"PASS {len(cases)} route cases, including Watchdog and test-only acceptance")


def render_templates(amtool, scratch):
    for severity, status, heading in (("critical", "firing", "[严重]"), ("warning", "firing", "[警告]"),
                                      ("info", "firing", "[信息]"), ("warning", "resolved", "[已恢复]")):
        alerts = [{"status": "firing" if status == "firing" and index < 12 else "resolved",
                   "labels": {"pod": "fixture-" + str(index), "severity": severity},
                   "annotations": {"summary": "摘要" * 200, "description": "诊断结果" * 200, "value": "123" * 30}}
                  for index in range(24)]
        fixture = {"receiver": "isolated", "status": status,
                   "commonLabels": {"alertname": "长名称" * 60 if severity == "info" else "Fixture", "cluster": "pveprod-07-04", "env": "prod", "severity": severity},
                   "groupLabels": {"alertname": "Fixture"}, "commonAnnotations": {}, "alerts": alerts}
        data_file = scratch / "telegram.json"
        data_file.write_text(json.dumps(fixture))
        rendered = run(amtool, "template", "render", "--template.glob=" + str(HERE / "stage12.tmpl"),
                       "--template.text={{ template \"cnpl.telegram\" . }}", "--template.data=" + str(data_file))
        assert rendered.startswith(heading), rendered[:80]
        assert "诊断结果" in rendered
        assert "本次恢复" in rendered and "https://alertmanager" in rendered
        assert ("filter=" in rendered) == (severity != "info")
        assert len(rendered) <= 4096, len(rendered)
        (scratch / f"telegram-{severity}-{status}.txt").write_text(rendered)
        print(f"PASS Telegram {severity}/{status} render, {len(rendered)} characters, firing and resolved counts")


def isolated_inhibition(alertmanager, config, scratch):
    # No real endpoints or credentials survive into the process fixture.
    config = copy.deepcopy(config)
    config["receivers"] = [{"name": "isolated"}]
    config["route"] = {"receiver": "isolated", "group_by": ["alertname"], "group_wait": "0s"}
    config["templates"] = []
    config_file = scratch / "isolated.yml"
    config_file.write_text(yaml.safe_dump(config, allow_unicode=True))
    port = available_port()
    base = f"http://127.0.0.1:{port}"
    with (scratch / "alertmanager.log").open("w") as log:
        process = subprocess.Popen([alertmanager, "--config.file=" + str(config_file),
                                    "--storage.path=" + str(scratch / "state"), "--cluster.listen-address=",
                                    "--web.listen-address=127.0.0.1:" + str(port)], stdout=log, stderr=log)
        try:
            deadline = time.monotonic() + 15
            while True:
                try:
                    with urlopen(base + "/-/ready", timeout=1) as response:
                        if response.status == 200:
                            break
                except (OSError, URLError):
                    if process.poll() is not None or time.monotonic() >= deadline:
                        raise RuntimeError("isolated Alertmanager failed to start")
                    time.sleep(0.1)
            now = dt.datetime.now(dt.timezone.utc)
            cases = [
                ("node-root", "KubernetesNodeNotReady", {"node": "worker01"}, False),
                ("node-child", "NodeCPUHigh", {"node": "worker01"}, True),
                ("node-other", "NodeCPUHigh", {"node": "worker02"}, False),
                ("node-missing", "NodeCPUHigh", {}, False),
                ("node-primary", "NodePermanentProblem", {"node": "worker01"}, False),
                ("ceph-root", "CephHealthError", {}, False),
                ("ceph-child", "CephHealthWarn", {}, True),
                ("ceph-other", "CephHealthWarn", {"cluster": "other"}, False),
                ("mon-root", "CephMonQuorumLost", {}, False),
                ("mon-child", "CephMonQuorumDegraded", {}, True),
                ("tls-root", "PlatformTLSProbeFailed", {"target": "one.example"}, False),
                ("tls-child", "PlatformTLSCertificateCritical", {"target": "one.example"}, True),
                ("tls-warn", "PlatformTLSCertificateExpiring", {"target": "one.example"}, True),
                ("tls-other", "PlatformTLSCertificateExpiring", {"target": "two.example"}, False),
                ("tls-missing", "PlatformTLSCertificateExpiring", {}, False),
                ("cert-root", "PlatformTLSCertificateCritical", {"target": "three.example"}, False),
                ("cert-child", "PlatformTLSCertificateExpiring", {"target": "three.example"}, True),
                ("empty-node-root", "KubernetesNodeNotReady", {"cluster": ""}, False),
                ("empty-ceph-root", "CephHealthError", {"cluster": ""}, False),
                ("empty-ceph-warn", "CephHealthWarn", {"cluster": ""}, False),
                ("dr-root", "Stage13DRBackupFailed", {"env": "platform"}, False),
                ("dr-stale", "Stage13DRBackupStale", {"env": "platform"}, True),
                ("velero-root", "Stage13VeleroBackupFailed", {"env": "platform"}, False),
                ("velero-stale", "Stage13VeleroBackupStale", {"env": "platform"}, True),
                ("dr-other-env", "Stage13DRBackupStale", {"env": "test"}, False),
                ("dr-other-cluster", "Stage13DRBackupStale", {"env": "platform", "cluster": "other"}, False),
                ("dr-empty-cluster-root", "Stage13DRBackupFailed", {"env": "platform", "cluster": ""}, False),
                ("dr-empty-cluster-stale", "Stage13DRBackupStale", {"env": "platform", "cluster": ""}, False),
                ("dr-only", "Stage13DRBackupFailed", {"env": "platform", "cluster": "dr-only"}, False),
                ("velero-stale-dr-only", "Stage13VeleroBackupStale", {"env": "platform", "cluster": "dr-only"}, False),
                ("velero-only", "Stage13VeleroBackupFailed", {"env": "platform", "cluster": "velero-only"}, False),
                ("dr-stale-velero-only", "Stage13DRBackupStale", {"env": "platform", "cluster": "velero-only"}, False),
            ]
            body = [{"labels": {"alertname": alertname, "cluster": "pveprod-07-04", "fixture": identity, **extra},
                     "startsAt": now.isoformat(), "endsAt": (now + dt.timedelta(minutes=2)).isoformat()}
                    for identity, alertname, extra, expected in cases]
            request(base + "/api/v2/alerts", body)
            deadline = time.monotonic() + 10
            while True:
                actual = {item["labels"]["fixture"]: bool(item["status"].get("inhibitedBy"))
                          for item in request(base + "/api/v2/alerts?active=true&inhibited=true")}
                if len(actual) == len(cases) and all(actual.get(identity) == expected for identity, _, _, expected in cases):
                    break
                if time.monotonic() >= deadline:
                    raise AssertionError({identity: (actual.get(identity), expected)
                                          for identity, _, _, expected in cases if actual.get(identity) != expected})
                time.sleep(0.1)
            print(f"PASS real isolated Alertmanager {len(cases)} inhibition assertions, including missing-label and cross-target negatives")
            resolved_at = dt.datetime.now(dt.timezone.utc) - dt.timedelta(milliseconds=1)
            request(base + "/api/v2/alerts", [
                {**alert, "endsAt": resolved_at.isoformat()} for alert in body
                if alert["labels"]["fixture"] in {"dr-root", "velero-root"}
            ])
            deadline = time.monotonic() + 10
            while True:
                stale = {item["labels"]["fixture"]: item["status"].get("inhibitedBy")
                         for item in request(base + "/api/v2/alerts?active=true&inhibited=true")
                         if item["labels"]["fixture"] in {"dr-stale", "velero-stale"}}
                if stale == {"dr-stale": [], "velero-stale": []}:
                    break
                if time.monotonic() >= deadline:
                    raise AssertionError(f"Stale backup alerts must resume after Failed resolves: {stale}")
                time.sleep(0.1)
            print("PASS both active Stale alerts become eligible after their Failed alerts resolve")
        finally:
            process.terminate()
            process.wait(timeout=10)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--amtool", required=True)
    parser.add_argument("--alertmanager", required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="cnpl-notification-test-") as directory:
        scratch = Path(directory)
        config = candidate(scratch)
        config_file = scratch / "alertmanager.yml"
        config_file.write_text(yaml.safe_dump(config, allow_unicode=True))
        print(run(args.amtool, "check-config", str(config_file)).strip())
        validate_routes(args.amtool, config_file)
        render_templates(args.amtool, scratch)
        isolated_inhibition(args.alertmanager, config, scratch)


if __name__ == "__main__":
    main()
