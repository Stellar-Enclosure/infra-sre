#!/usr/bin/env python3
"""Manage the six PostgreSQL loopback forwards from the macOS VPN client."""

import argparse
import os
from pathlib import Path
import runpy
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lib.legacy import OperationsError, cli, exec_legacy, preview, python_argv
from lib.paths import PveprodPaths


SOURCE = "storage-data/pg-tunnel"
ACTIONS = {"up": "up", "down": "down", "status": "status", "start": "up", "stop": "down", "check": "status"}
REMOTE_KUBECONFIG = Path("/home/ops/.kube/pveprod-07-04.conf")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=ACTIONS, nargs="?", default="status",
                        help="status/check is local and read-only; up/start and down/stop change the local supervisor")
    parser.add_argument("--identity", type=Path, default=Path.home() / ".ssh/id_ed25519_prodpve92",
                        help="existing SSH identity path used for up (the identity file is never printed)")
    parser.add_argument("--dry-run", action="store_true", help="show the plan without opening state, VPN, or SSH")
    args = parser.parse_args(argv)
    paths = PveprodPaths.from_env()
    source = paths.modules / SOURCE
    action = ACTIONS[args.action]

    if action == "status":
        if args.dry_run:
            print("READ-ONLY local plan: read and validate the existing PostgreSQL supervisor state; no VPN or SSH.")
            print(f"Status implementation: {source}")
            return 0
        # The original CLI creates state directories and a lock even for status.
        # Reuse just the status functions. The supervisor atomically replaces state.json.
        legacy = runpy.run_path(str(source))
        legacy["show_status"]()
        return 0

    command = python_argv(source, action, "--identity", args.identity.expanduser())
    if args.dry_run:
        print("Local supervisor plan. Up uses the registered macOS VPN, fixed admin kubeconfig, and verified SSH host keys.")
        preview(command)
        return 0

    if action == "up":
        if sys.platform != "darwin":
            raise OperationsError("Start the PostgreSQL tunnel on the macOS VPN client.")
        if "CNPL_KUBECONFIG" in os.environ and paths.kubeconfig != REMOTE_KUBECONFIG:
            raise OperationsError("The remote tunnel uses a pinned admin kubeconfig. Unset CNPL_KUBECONFIG before starting.")
    exec_legacy(command)
    return 0


if __name__ == "__main__":
    raise SystemExit(cli(main))
