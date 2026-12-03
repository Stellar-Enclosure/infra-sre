#!/usr/bin/env bash
set -euo pipefail
umask 077
: "${KUBECONFIG:?Set the PVE production kubeconfig}"
: "${STAGE11_RUNNER_CHART:?Set the Harbor OCI chart digest reference}"
: "${STAGE11_RUNNER_MANAGER:?Set the Harbor Manager image digest reference}"
: "${STAGE11_RUNNER_HELPER:?Set the Harbor Helper image digest reference}"
: "${STAGE11_CI_TOOLS:?Set the Harbor CI toolbox digest reference}"
[[ $(kubectl get namespace kube-system -o jsonpath='{.metadata.uid}') == d0273516-a649-4372-8292-01e7b69f9b79 ]]
[[ $STAGE11_RUNNER_CHART =~ ^oci://harbor\.k8s\.internal\.egon\.top/stage11-platform/charts/gitlab-runner@sha256:[0-9a-f]{64}$ ]]

release=${1:?Specify the release name}
shift
source_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
state="$HOME/.local/state/cnpl/stage11-runner"
helm_config=$(mktemp "$state/registry.XXXXXXXX")
values_file=$(mktemp "$state/values.XXXXXXXX")
trap 'unlink "$helm_config"; unlink "$values_file"' EXIT

robot_file="$HOME/.cnpl-secrets/stage11-harbor-robots.json"
jq -r '."platform-runner".secret' "$robot_file" |
  helm registry login harbor.k8s.internal.egon.top \
    --registry-config "$helm_config" \
    --username "$(jq -r '."platform-runner".name' "$robot_file")" --password-stdin

python3 "$source_dir/render-values.py" "$release" \
  --manager "$STAGE11_RUNNER_MANAGER" --helper "$STAGE11_RUNNER_HELPER" \
  --default-image "$STAGE11_CI_TOOLS" "$@" >"$values_file"

helm upgrade --install "$release" "$STAGE11_RUNNER_CHART" \
  --registry-config "$helm_config" --namespace ci-runner \
  --values "$source_dir/manager-values.yaml" --values "$values_file" \
  --wait --timeout 8m
kubectl rollout status -n ci-runner "deployment/$release" --timeout=90s
kubectl get pod -n ci-runner -l "app=$release" -o wide
