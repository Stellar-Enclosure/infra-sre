#!/usr/bin/env python3
"""Check or rotate the registered RGW and Baseline TLS leaf certificates."""

import argparse
import json
from pathlib import Path
import socket
import ssl
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lib.legacy import (CLUSTER_UID_QUERY, OperationsError, cli, exec_legacy, kube_preview,
                        preview, python_argv, require_admin, require_cluster, require_legacy_paths)
from lib.paths import PveprodPaths


RGW = "observability/storage/rotate-rgw-tls.py"
BASELINE = "security-dr/security/rotate-baseline-tls.py"
COLLECTOR = "observability/notification/tls_probes.py"
HOSTS = {
    "rgw": ("s3.svc.internal.egon.top",),
    "baseline": ("baseline-test.k8s.internal.egon.top", "baseline-prod.k8s.internal.egon.top"),
}


def endpoint_check(hosts, ca_file):
    context = ssl.create_default_context(cafile=str(ca_file))
    results = []
    for host in hosts:
        with socket.create_connection((host, 443), timeout=5) as peer:
            with context.wrap_socket(peer, server_hostname=host) as tls:
                certificate = tls.getpeercert()
                results.append({"host": host, "serial": certificate["serialNumber"],
                                "not_after": certificate["notAfter"]})
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     epilog="Live checks and rotation run on admin as ops. Default is an offline plan.")
    targets = parser.add_subparsers(dest="target")
    for target, help_text in (("rgw", "RGW leaf on storage02; Ceph health gates and rollback"),
                              ("baseline", "shared Baseline Gateway leaf and Watchdog collector")):
        subparser = targets.add_parser(target, description=help_text, help=help_text)
        mode = subparser.add_mutually_exclusive_group()
        mode.add_argument("--dry-run", action="store_true", help="print a plan with no network or PKI access (default)")
        mode.add_argument("--check", action="store_true", help="read live cluster identity and strict TLS certificate metadata")
        mode.add_argument("--execute", action="store_true", help="delegate the guarded rotation on admin")
        subparser.add_argument("--confirm", choices=(target,), help=f"required with --execute: --confirm {target}")
        if target == "baseline":
            subparser.add_argument("--collector", type=Path, help=f"reviewed Watchdog source (default: modules/{COLLECTOR})")
    args = parser.parse_args(argv)
    if args.target is None:
        parser.print_help()
        return 0
    if args.execute != bool(args.confirm):
        parser.error(f"--execute and --confirm {args.target} must be used together")

    paths = PveprodPaths.from_env()
    ca_file = paths.pki_dir / "root/ca.crt"
    hosts = HOSTS[args.target]
    if args.target == "rgw":
        command = python_argv(paths.modules / RGW, "--approved-rgw-leaf-rotation")
    else:
        collector = args.collector.expanduser().absolute() if args.collector else paths.modules / COLLECTOR
        command = python_argv(paths.modules / BASELINE, "--apply", "--collector", collector)

    if not (args.check or args.execute):
        print("Offline plan. On admin, --check reads the cluster UID and performs strict TLS handshakes.")
        preview(kube_preview(paths, *CLUSTER_UID_QUERY))
        print(f"TLS targets: {', '.join(hosts)}; CA: {ca_file}")
        print("Mutation requires the explicit rotation confirmation and the original procedure's runtime gates:")
        preview(command)
        return 0

    require_admin()
    if args.check:
        require_cluster(paths)
        print(json.dumps({"target": args.target, "tls": endpoint_check(hosts, ca_file)}, indent=2))
        return 0

    require_legacy_paths(paths, "kubeconfig", "secrets_dir", "pki_dir")
    if args.target == "baseline" and not collector.is_file():
        raise OperationsError("The reviewed Baseline Watchdog collector is missing.")
    exec_legacy(command)
    return 0


if __name__ == "__main__":
    raise SystemExit(cli(main))
