#!/usr/bin/env python3
"""Review the Stage 13 recovery plans or explicitly check live read-only status."""

import argparse
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lib.cmd import run_cmd
from lib.legacy import (CLUSTER_UID_QUERY, OperationsError, cli, exec_legacy, kube_json, kube_preview,
                        preview, python_argv, require_admin, require_cluster, require_legacy_paths)
from lib.paths import PveprodPaths


INSTALL = Path("/usr/local/libexec/cnpl-stage13-dr-backup/backup.py")
VELERO = "security-dr/velero/verify.py"
BACKUP_NAME = re.compile(r"cnpl-stage13-daily-[a-z0-9]+(?:-[a-z0-9]+)*\Z")
UNIT = "cnpl-stage13-dr-backup"
TIMER_CMD = ("systemctl", "show", f"{UNIT}.timer", "-p", "ActiveState", "-p", "UnitFileState",
             "-p", "LastTriggerUSec", "-p", "NextElapseUSecRealtime")
SERVICE_CMD = ("systemctl", "show", f"{UNIT}.service", "-p", "ActiveState", "-p", "Result", "-p", "ExecMainStatus")
SCHEDULE_QUERY = ("-n", "velero", "get", "schedules.velero.io", "cnpl-stage13-daily")
BACKUPS_QUERY = ("-n", "velero", "get", "backups.velero.io", "-l", "velero.io/schedule-name=cnpl-stage13-daily")
STORAGE_QUERY = ("-n", "velero", "get", "backupstoragelocations.velero.io", "stage13")
RETENTION_QUERY = ("-n", "velero", "get", "configmap", "stage13-velero-retention-state")
NODES_QUERY = ("get", "nodes")
PDB_QUERY = ("-n", "baseline-prod", "get", "pdb", "baseline-java", "baseline-spa")
STATUS_QUERIES = (SCHEDULE_QUERY, BACKUPS_QUERY, STORAGE_QUERY, RETENTION_QUERY)
NODE_QUERIES = (NODES_QUERY, PDB_QUERY)


def systemd_fields(command):
    result = run_cmd(command, timeout=12).stdout
    if isinstance(result, bytes):
        result = result.decode()
    fields = dict(line.split("=", 1) for line in result.splitlines() if "=" in line)
    return {name: fields[name] for name in command[4::2] if name in fields}


def live_summary(paths):
    schedule, backups, storage, retention = (kube_json(paths, *query) for query in STATUS_QUERIES)
    template = schedule.get("spec", {}).get("template", {})
    verified = retention.get("data", {})
    return {
        "admin_backup": {"timer": systemd_fields(TIMER_CMD), "last_service": systemd_fields(SERVICE_CMD)},
        "velero": {
            "schedule": schedule["metadata"]["name"],
            "paused": schedule.get("spec", {}).get("paused", False),
            "included_namespaces": template.get("includedNamespaces", []),
            "phase": schedule.get("status", {}).get("phase"),
            "storage_phase": storage.get("status", {}).get("phase"),
            "backups": [{"name": item["metadata"]["name"], "phase": item.get("status", {}).get("phase"),
                         "completed": item.get("status", {}).get("completionTimestamp")}
                        for item in backups["items"]],
            "recorded_readback": {field: verified[field] for field in ("backup", "timestamp", "checked", "objects", "sha256")
                                  if field in verified},
        },
        "scope": "Recorded service and retention status. Select backup-verify or velero-read-back for independent readback.",
    }


def node_preflight(paths):
    nodes, budgets = (kube_json(paths, *query)["items"] for query in NODE_QUERIES)
    states = {
        node["metadata"]["name"]: (
            any(condition.get("type") == "Ready" and condition.get("status") == "True"
                for condition in node.get("status", {}).get("conditions", []))
            and not node.get("spec", {}).get("unschedulable", False)
        ) for node in nodes
    }
    protections = {}
    for pdb in budgets:
        metadata, status = pdb["metadata"], pdb.get("status", {})
        protections[metadata["name"]] = (
            pdb.get("spec", {}).get("minAvailable") == 1
            and metadata.get("generation") is not None
            and status.get("observedGeneration") == metadata["generation"]
            and status.get("currentHealthy", 0) >= 2
            and status.get("disruptionsAllowed", 0) >= 1
        )
    ready = (len(states) == 10 and "worker01" in states and all(states.values())
             and set(protections) == {"baseline-java", "baseline-spa"} and all(protections.values()))
    print(json.dumps({"node": "worker01", "ready_and_schedulable": states, "pdb_allows_single_eviction": protections,
                      "metadata_checks_passed": ready,
                      "scope": "Nodes and PDB metadata only. The original maintenance preflight also checks placement, workloads, SSH, scrapes, and Stage 10 ownership."}, indent=2))
    return 0 if ready else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     epilog="All live checks run on admin as ops. The default prints an offline plan.")
    parser.add_argument("action", nargs="?", default="status", choices=("status", "backup-verify", "velero-read-back", "node-preflight"),
                        help="status summarizes timer/Velero state; node-preflight checks worker01 nodes/PDB metadata")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="show the planned reads (default), without opening credentials or running commands")
    mode.add_argument("--check", action="store_true", help="run the selected read-only check against the registered environment")
    parser.add_argument("--backup", metavar="NAME", help="existing Stage 13 backup name for velero-read-back")
    args = parser.parse_args(argv)
    if args.action == "velero-read-back":
        if not args.backup or len(args.backup) > 253 or not BACKUP_NAME.fullmatch(args.backup):
            parser.error("velero-read-back needs --backup with an existing cnpl-stage13-daily-* backup name")
    elif args.backup is not None:
        parser.error("--backup is only available with velero-read-back")

    paths = PveprodPaths.from_env()
    if args.action == "backup-verify":
        command = python_argv(INSTALL, "verify", interpreter="/usr/bin/python3")
    elif args.action == "velero-read-back":
        command = python_argv(paths.modules / VELERO, "--read-back", args.backup)

    if not args.check:
        print("Offline plan. --check on admin as ops runs only the selected reads.")
        if args.action == "backup-verify":
            print("Installed DR verifier reads the current encrypted S3 generation and restores etcd in temporary local storage.")
            preview(command)
        elif args.action == "velero-read-back":
            print("Velero verifier independently reads an existing backup from S3. This action does not create a backup.")
            preview(command)
        else:
            queries = STATUS_QUERIES if args.action == "status" else NODE_QUERIES
            preview(kube_preview(paths, *CLUSTER_UID_QUERY), *(kube_preview(paths, *query, "-o", "json") for query in queries))
            if args.action == "status":
                preview(TIMER_CMD, SERVICE_CMD)
                print("Other read-only modes: backup-verify, velero-read-back --backup NAME, node-preflight.")
            else:
                print("Metadata checks for worker01 only. Use the Stage 13 maintenance runbook for full preflight.")
        return 0

    require_admin()
    if args.action == "backup-verify":
        require_legacy_paths(paths, "secrets_dir")
        if not INSTALL.is_file():
            raise OperationsError("The installed Stage 13 backup verifier is missing on admin.")
        exec_legacy(command)
        return 0
    if args.action == "velero-read-back":
        require_legacy_paths(paths, "kubeconfig", "secrets_dir")
        exec_legacy(command)
        return 0

    require_cluster(paths)
    if args.action == "status":
        print(json.dumps(live_summary(paths), indent=2))
        return 0
    return node_preflight(paths)


if __name__ == "__main__":
    raise SystemExit(cli(main))
