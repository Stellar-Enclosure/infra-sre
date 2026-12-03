#!/usr/bin/env bash
set -euo pipefail
umask 077
: "${KUBECONFIG:?Set the PVE production kubeconfig}"
[[ $(kubectl get namespace kube-system -o jsonpath='{.metadata.uid}') == d0273516-a649-4372-8292-01e7b69f9b79 ]]
profile_source=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)/rootless-seccomp-profile.py
workdir=$(mktemp -d "$HOME/.local/state/cnpl/stage11-runner/seccomp.XXXXXXXX")
worker_ssh=(ssh -o BatchMode=yes -o IdentitiesOnly=yes -o ConnectTimeout=8 -i "$HOME/.ssh/cnpl_pve9_deploy")

for worker in worker01 worker02; do
  ip=$(kubectl get node "$worker" -o jsonpath='{.status.addresses[?(@.type=="InternalIP")].address}')
  [[ "$worker/$ip" == worker01/172.22.92.109 || "$worker/$ip" == worker02/172.22.92.110 ]]
  "${worker_ssh[@]}" "ops@$ip" bash -s -- "$worker" <<'WORKER' |
set -euo pipefail
[[ $(hostname -s) == "$1" ]]
[[ $(getenforce) == Enforcing ]]
[[ $(sudo firewall-cmd --state) == running ]]
for container in $(sudo crictl ps -q); do
  if profile=$(sudo crictl inspect "$container" | jq -ec '.info.runtimeSpec.linux.seccomp | select(.defaultAction == "SCMP_ACT_ERRNO")'); then
    printf '%s\n' "$profile"
    exit
  fi
done
exit 1
WORKER
  python3 "$profile_source" > "$workdir/$worker.json"
  "${worker_ssh[@]}" "ops@$ip" 'sudo install -d -m 0755 /var/lib/kubelet/seccomp/cnpl; sudo install -m 0644 /dev/stdin /var/lib/kubelet/seccomp/cnpl/stage11-rootless.json; sudo restorecon /var/lib/kubelet/seccomp/cnpl/stage11-rootless.json; sudo sha256sum /var/lib/kubelet/seccomp/cnpl/stage11-rootless.json' < "$workdir/$worker.json"
done
