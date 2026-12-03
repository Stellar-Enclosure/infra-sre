#!/usr/bin/env python3
"""Load both owned rule sources for every Prometheus deployment entry point."""

import argparse
import json
from pathlib import Path

import yaml


HERE = Path(__file__).resolve().parent
RECOVERY = HERE.parents[1] / "security-dr" / "monitoring" / "rules.yaml"


def assemble_rules(retire_baseline=False):
    groups = []
    names = set()
    for path in (HERE / "rules.yaml", RECOVERY):
        document = yaml.safe_load(path.read_text())
        for group in document["groups"]:
            if group["name"] in names:
                raise ValueError(f"Duplicate rule group {group['name']}")
            names.add(group["name"])
            if retire_baseline and group["name"] == "cnpl.stage12.delivery":
                continue
            group["rules"] = [rule for rule in group["rules"]
                              if not (retire_baseline and rule.get("alert") == "EvictedPodAccumulation")]
            groups.append(group)
    if "cnpl.stage13.recovery" not in names:
        raise ValueError("Stage 13 recovery rules must be present")
    return {"groups": groups}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--retire-baseline", action="store_true")
    args = parser.parse_args()
    print(json.dumps(assemble_rules(args.retire_baseline), ensure_ascii=False))


if __name__ == "__main__":
    main()
