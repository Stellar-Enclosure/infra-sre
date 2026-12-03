#!/usr/bin/env python3
"""Assemble the rule and Alertmanager configuration for the pinned chart."""

import argparse
import json
import runpy
from pathlib import Path

import yaml
from notification_config import self_heal_route


HERE = Path(__file__).resolve().parent


def read(name):
    return yaml.safe_load((HERE / name).read_text())


def authentication(name, path):
    return {
        "name": name,
        "secret": {"secretName": f"stage12-{name}-auth", "defaultMode": 0o440},
    }, {"name": name, "mountPath": path, "readOnly": True}


def webhook(name, url, tls=False, send_resolved=False):
    request = {"authorization": {"credentials_file": f"/etc/{name}/token"}}
    if tls:
        request["tls_config"] = {"ca_file": "/etc/cnpl-ca/ca.crt"}
    return {
        "name": name,
        "webhook_configs": [{"url": url, "send_resolved": send_resolved, "http_config": request}],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--watchdog", action="store_true")
    parser.add_argument("--self-heal", action="store_true")
    args = parser.parse_args()
    rules = runpy.run_path(str(HERE / "assemble-rules.py"))["assemble_rules"]()

    source = read("values.yaml")["alertmanager"]
    alertmanager = {key: source[key] for key in ("extraVolumes", "extraVolumeMounts")}
    config = read("alertmanager.yaml")
    if args.watchdog or args.self_heal:
        alertmanager["extraVolumes"].append({"name": "cnpl-ca", "configMap": {"name": "stage12-internal-ca"}})
        alertmanager["extraVolumeMounts"].append({"name": "cnpl-ca", "mountPath": "/etc/cnpl-ca", "readOnly": True})
    if args.watchdog:
        volume, mount = authentication("watchdog", "/etc/watchdog")
        alertmanager["extraVolumes"].append(volume)
        alertmanager["extraVolumeMounts"].append(mount)
        config["route"]["routes"][0]["receiver"] = "watchdog"
        config["receivers"].append(webhook("watchdog", "https://admin.mgmt.internal.egon.top:9444/watchdog", tls=True))

    if args.self_heal:
        volume, mount = authentication("self-heal", "/etc/self-heal")
        alertmanager["extraVolumes"].append(volume)
        alertmanager["extraVolumeMounts"].append(mount)
        config["route"]["routes"].insert(2, self_heal_route())
        receiver = webhook(
            "self-heal", "https://stage12-self-heal.observability.svc.cluster.local:8443/alert",
            tls=True, send_resolved=True,
        )
        receiver["webhook_configs"][0]["max_alerts"] = 0
        config["receivers"].append(receiver)

    config["enabled"] = True
    alertmanager["config"] = config
    alertmanager["templates"] = {"stage12.tmpl": (HERE / "stage12.tmpl").read_text()}
    print(json.dumps({"serverFiles": {"alerting_rules.yml": rules}, "alertmanager": alertmanager}))


if __name__ == "__main__":
    main()
