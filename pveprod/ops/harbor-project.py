#!/usr/bin/env python3
"""Preview or reconcile registered private Harbor projects on the admin VM."""

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lib import harbor, secrets


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="The default plan works locally without credentials or network. "
        "Live execution requires ops on admin, Harbor's internal endpoint, and an approved change window.",
    )
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--stage", type=int, choices=(11, 12, 13), help="use the registered projects, policies and robots")
    target.add_argument("--project", metavar="NAME", help="ensure one private local project without robot or policy changes")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="print the offline plan (default)")
    mode.add_argument("--execute", action="store_true", help="apply the selected plan on admin as ops")
    parser.add_argument("--confirm", action="store_true", help="explicitly authorize the selected --execute action")
    args = parser.parse_args(argv)
    if args.execute != args.confirm:
        parser.error("use --execute and --confirm together to make changes")
    try:
        plan = harbor.stage_plan(args.stage) if args.stage is not None else harbor.private_project_plan(args.project)
        if args.execute:
            harbor.execute(plan)
        print(json.dumps(plan.receipt(dry_run=not args.execute), indent=2))
    except (harbor.HarborError, secrets.SecretError) as error:
        print(f"Harbor: {error}", file=sys.stderr)
        return 1
    except (OSError, RuntimeError, ValueError, KeyError, TypeError):
        # Do not print unexpected subordinate exceptions or API bodies.
        print("Harbor: execution failed. Check local inputs and the current project and robot state before retrying.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
