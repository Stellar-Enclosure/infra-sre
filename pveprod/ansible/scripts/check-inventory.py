#!/usr/bin/env python3
"""核对 pveprod Ansible inventory、provision-k8s-vms.sh 与 pveprod/inventory/vms.yaml 的一致性。"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
import yaml


def collect_hosts(node: dict, found: dict[str, dict]) -> None:
    for host, attrs in (node.get("hosts") or {}).items():
        attrs = attrs or {}
        if host in found:
            for k, v in attrs.items():
                if k in found[host] and found[host][k] != v:
                    raise ValueError(f"Conflicting attribute '{k}' for host '{host}': {found[host][k]} != {v}")
                found[host][k] = v
        else:
            found[host] = dict(attrs)
    for child in (node.get("children") or {}).values():
        if isinstance(child, dict):
            collect_hosts(child, found)


def validate_provision_script(script_path: Path, planned: dict[str, dict]) -> list[str]:
    errors: list[str] = []
    if not script_path.exists():
        return errors
    text = script_path.read_text(encoding="utf-8")
    m = re.search(r"VM_SPECS=\((.*?)\)", text, re.S)
    if not m:
        return [f"missing VM_SPECS array in {script_path}"]
    rows = re.findall(r'"([^"]+)"', m.group(1))
    seen: dict[str, tuple[int, int, int, int, int, str]] = {}
    for row in rows:
        parts = row.split()
        if len(parts) != 8:
            errors.append(f"{script_path.name}: invalid VM_SPECS row {row!r}")
            continue
        _, vmid_s, name, vcpu_s, ram_s, disk_s, osd_s, ip = parts
        seen[name] = (int(vmid_s), int(vcpu_s), int(ram_s), int(disk_s), int(osd_s), ip)

    expected_k8s = {h: v for h, v in planned.items() if int(v["vmid"]) >= 1001}
    if set(seen.keys()) != set(expected_k8s.keys()):
        errors.append(f"{script_path.name}: host set {sorted(seen)} != vms.yaml k8s set {sorted(expected_k8s)}")
        return errors

    for name, (vmid, vcpu, ram, disk, osd, ip) in sorted(seen.items()):
        vm = expected_k8s[name]
        exp_osd = int(vm.get("osd_disk_gib", 0))
        actual = (vmid, vcpu, ram, disk, osd, ip)
        expected = (int(vm["vmid"]), int(vm["vcpu"]), int(vm["memory_gib"]), int(vm["disk_gib"]), exp_osd, vm["ip"])
        if actual != expected:
            errors.append(f"{script_path.name} {name}: {actual} != vms.yaml {expected}")
    return errors


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--vms", required=True, type=Path)
    parser.add_argument("--inventory", required=True, type=Path)
    args = parser.parse_args()

    vms_doc = yaml.safe_load(args.vms.read_text(encoding="utf-8"))
    inv_doc = yaml.safe_load(args.inventory.read_text(encoding="utf-8"))

    vm_list = vms_doc.get("vms", [])
    planned = {item["hostname"]: item for item in vm_list}
    inv_hosts: dict[str, dict] = {}
    collect_hosts(inv_doc.get("all", {}), inv_hosts)

    errors: list[str] = []
    if len(planned) != len(vm_list):
        errors.append("duplicate hostname detected in vms.yaml")
    if len({int(item["vmid"]) for item in vm_list}) != len(vm_list):
        errors.append("duplicate vmid detected in vms.yaml")
    if len({item["ip"] for item in vm_list}) != len(vm_list):
        errors.append("duplicate ip detected in vms.yaml")

    if "localhost" in inv_hosts:
        errors.append("inventory must not define a duplicate 'localhost' host; use 'admin' with local connection")

    if set(planned.keys()) != set(inv_hosts.keys()):
        missing = sorted(set(planned) - set(inv_hosts))
        extra = sorted(set(inv_hosts) - set(planned))
        if missing:
            errors.append(f"missing hosts in inventory: {missing}")
        if extra:
            errors.append(f"extra hosts not in vms.yaml: {extra}")

    for hostname, vm in sorted(planned.items()):
        inv = inv_hosts.get(hostname)
        if not inv:
            continue
        if inv.get("ansible_host") != vm["ip"]:
            errors.append(f"{hostname}: ansible_host={inv.get('ansible_host')} != vms.yaml ip={vm['ip']}")
        if inv.get("pve_vmid") != vm["vmid"]:
            errors.append(f"{hostname}: pve_vmid={inv.get('pve_vmid')} != vms.yaml vmid={vm['vmid']}")

    script_path = args.inventory.resolve().parents[2] / "scripts" / "provision-k8s-vms.sh"
    errors.extend(validate_provision_script(script_path, planned))

    if errors:
        for err in errors:
            print(f"ERROR: {err}", file=sys.stderr)
        return 1

    print(f"inventory-check OK: {len(inv_hosts)} hosts match {args.vms}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
