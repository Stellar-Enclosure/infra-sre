#!/usr/bin/env python3
"""User-invoked 07-04 API/etcd drill with a PVE guest-local timed restore."""

import argparse
import json
import subprocess
import sys
import time
import uuid

sys.dont_write_bytecode = True
from cluster import ADDRESSES, NODES, SSH, etcd_health, fetch, identity, kube, require, run

LEASE = "pveprod-07-04-kube-vip"
VIP = "172.22.92.100"
START = r"""
set -euo pipefail
umask 077
unit="pveprod-0704-api-restore-${1:?}"
directory="/etc/kubernetes/$unit"
manifests=/etc/kubernetes/manifests
for name in kube-vip kube-apiserver etcd; do test -f "$manifests/$name.yaml"; done
mkdir --mode=0700 "$directory"
cat > "$directory/restore" <<'SH'
#!/bin/bash
set -euo pipefail
directory=$(dirname -- "$0")
manifests=/etc/kubernetes/manifests
test -d "$directory" || exit 0
for name in etcd kube-apiserver kube-vip; do
    source="$directory/$name.yaml"
    [[ -e "$source" ]] || continue
    [[ ! -e "$manifests/$name.yaml" ]] || { echo "manifest conflict: $name" >&2; exit 1; }
    mv -- "$source" "$manifests/$name.yaml"
done
rm -- "$directory/restore"
rmdir -- "$directory"
SH
chmod 0700 "$directory/restore"
systemd-run --unit="$unit" --on-active=240s --timer-property=AccuracySec=1s "$directory/restore"
systemctl is-active --quiet "$unit.timer"
mv -- "$manifests/kube-vip.yaml" "$manifests/kube-apiserver.yaml" "$manifests/etcd.yaml" "$directory/"
"""
RESTORE = r"""
set -euo pipefail
unit="pveprod-0704-api-restore-${1:?}"
directory="/etc/kubernetes/$unit"
if systemctl is-active --quiet "$unit.timer"; then systemctl stop "$unit.timer"; fi
if systemctl cat "$unit.service" >/dev/null 2>&1; then
    systemctl start "$unit.service"
elif test -x "$directory/restore"; then
    "$directory/restore"
fi
for name in kube-vip kube-apiserver etcd; do test -f "/etc/kubernetes/manifests/$name.yaml"; done
"""


def remote(node, command, data=None):
    return run(*SSH, f"ops@{ADDRESSES[node]}", command, data=data)


def owner():
    holder = fetch("-n", "kube-system", "lease", LEASE)["spec"]["holderIdentity"]
    name = holder.split(".", 1)[0]
    require(name in NODES[:3], f"VIP 租约持有者不在登记控制平面: {holder}")
    return name


def sole_vip(expected):
    holders = [node for node in NODES[:3] if VIP in remote(
        node, "ip -4 -o address show to 172.22.92.100/32",
    )]
    require(holders == [expected], f"API VIP 实际绑定 {holders}，预期只有 {expected}")


def until(label, seconds, test):
    deadline = time.monotonic() + seconds
    while True:
        try:
            return test()
        except (RuntimeError, subprocess.TimeoutExpired) as exc:
            if time.monotonic() >= deadline:
                raise RuntimeError(f"{label}: {exc}") from exc
            time.sleep(2)


def failover():
    identity()
    for node in NODES[:3]:
        print(f"{node}: {etcd_health(node)}", flush=True)
    original = owner()
    sole_vip(original)
    nonce = uuid.uuid4().hex[:12]
    probe = "cnpl-0704-api-probe-" + nonce
    config_uid = None
    # ARM before moving manifests. If SSH drops after arming, the guest timer restores them.
    print(f"API VIP 当前位于 {original}。将暂时下线其 kube-vip、apiserver、etcd。", flush=True)
    try:
        remote(original, f"sudo -n /bin/bash -s -- {nonce}", START)

        def changed_owner():
            new = owner()
            require(new != original, "VIP lease 尚未切换")
            require(kube("get", "--raw=/readyz") == "ok", "新 VIP API 未 Ready")
            require(not remote(original, "sudo -n crictl ps --name '^etcd$' -q"),
                    f"{original} 的 etcd 仍在运行")
            return new

        successor = until("API VIP 切换", 100, changed_owner)
        # Lease owner and authenticated requests prove failover even if the old address
        # stays installed after kube-vip is stopped. Ensure we did not leave two owners.
        sole_vip(successor)
        for node in NODES[:3]:
            if node != original:
                print(f"{node}: {etcd_health(node)}", flush=True)
        created = json.loads(kube("-n", "kube-system", "create", "configmap", probe,
                                  f"--from-literal=previous-owner={original}", "-o", "json"))
        config_uid = created["metadata"]["uid"]
        require(fetch("-n", "kube-system", "configmap", probe)["metadata"]["uid"] == config_uid,
                "etcd 多数派时 API 写入未读回")
        require(not remote(original, "sudo -n crictl ps --name '^etcd$' -q"),
                "etcd 恢复早于多数派验收，需重新执行演练")
        print(f"API VIP {original} → {successor}，单一 VIP，2/3 etcd 可写", flush=True)
    finally:
        remote(original, f"sudo -n /bin/bash -s -- {nonce}", RESTORE)
        print(f"{original}: 已恢复三个静态 Pod 声明", flush=True)
        print(f"{original}: {until('etcd 恢复', 100, lambda: etcd_health(original))}", flush=True)
        if config_uid:
            require(fetch("-n", "kube-system", "configmap", probe)["metadata"]["uid"] == config_uid,
                    f"探测 ConfigMap UID 已改变: {probe}")
            kube("-n", "kube-system", "delete", "configmap", probe)
    sole_vip(owner())
    for node in NODES[:3]:
        print(f"{node}: {etcd_health(node)}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", required=True)
    parser.parse_args()
    try:
        failover()
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
        sys.exit(str(exc))
