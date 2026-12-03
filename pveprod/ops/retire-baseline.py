#!/usr/bin/env python3
"""Preview the registered Demo scope or delegate its approved retirement on admin."""

import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lib.legacy import cli, exec_legacy, preview, python_argv, require_admin, require_legacy_paths
from lib.paths import PveprodPaths


SOURCE = "security-dr/retire-baseline"
SCOPE = (
    "baseline-test and baseline-prod only, after inventory and Stage 10 boundary checks.",
    "Original procedure verifies Argo application/project ownership, HTTPRoute and Gateway listeners,",
    "the shared TLS Secret, GitLab and DNS ownership, and Stage 12 Prometheus/Watchdog/self-heal references.",
    "Any dependent Velero backup scope must be handed over and independently verified before actual retirement.",
)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--dry-run", action="store_true", help="print an offline plan (default); no external commands")
    modes.add_argument("--check", action="store_true",
                       help="run the original live preview on admin; reads cluster, Harbor, GitLab and DNS")
    modes.add_argument("--apply", "--execute", dest="apply", action="store_true",
                       help="delegate actual retirement on admin, with --confirm retire-baseline")
    parser.add_argument("--confirm", choices=("retire-baseline",), help="required for actual retirement")
    args = parser.parse_args(argv)
    if args.apply != bool(args.confirm):
        parser.error("--apply and --confirm retire-baseline must be used together")

    paths = PveprodPaths.from_env()
    command = python_argv(paths.modules / SOURCE, "--apply" if args.apply else "--dry-run")
    if not (args.check or args.apply):
        print("Offline retirement plan. The original --dry-run is a separate live preview; invoke it via --check on admin.")
        print("\n".join(SCOPE))
        preview(command)
        return 0

    require_admin()
    require_legacy_paths(paths, "kubeconfig", "secrets_dir", "pki_dir")
    exec_legacy(command)
    return 0


if __name__ == "__main__":
    raise SystemExit(cli(main))
