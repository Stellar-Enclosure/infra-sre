#!/bin/sh
set -eu
umask 077
test -n "${STAGE11_PROTECTED_SENTINEL:?}"
test "$(id -u)" -eq 1000
test ! -e /var/run/secrets/kubernetes.io/serviceaccount/token
export XDG_RUNTIME_DIR=/tmp/cnpl-runtime
export XDG_CONFIG_HOME=/tmp/cnpl-config
export XDG_DATA_HOME=/tmp/cnpl-data
export DOCKER_CONFIG=/tmp/cnpl-docker
mkdir -p "$HOME" "$XDG_RUNTIME_DIR" "$XDG_CONFIG_HOME/buildkit" "$XDG_DATA_HOME" "$DOCKER_CONFIG"

registry=harbor.k8s.internal.egon.top
auth=$(printf '%s:%s' "$HARBOR_USERNAME" "$HARBOR_PASSWORD" | base64 | tr -d '\r\n')
printf '{"auths":{"%s":{"auth":"%s"}}}\n' "$registry" "$auth" > "$DOCKER_CONFIG/config.json"
unset auth
cat > "$XDG_CONFIG_HOME/buildkit/buildkitd.toml" <<CONFIG
[registry."$registry"]
  ca = ["/etc/cnpl/ca.crt"]
CONFIG
export BUILDKITD_FLAGS="--oci-worker-no-process-sandbox --oci-worker-snapshotter=native --config $XDG_CONFIG_HOME/buildkit/buildkitd.toml"

mkdir allowed denied
printf '%s\n' stage11-rootless > allowed/proof.txt
printf 'FROM %s\nCOPY --chown=65532:65532 proof.txt /stage11-buildkit-proof\nUSER 65532:65532\n' "$SMOKE_BASE_IMAGE" > allowed/Dockerfile
printf '%s\n' 'FROM docker.io/library/alpine:latest' > denied/Dockerfile
policy="$CI_PROJECT_DIR/pveprod/ci/buildkit-source-policy.json"
output="$registry/stage11-smoke/buildkit:$CI_COMMIT_SHA"
buildctl-daemonless.sh build --frontend dockerfile.v0 --local context=allowed --local dockerfile=allowed \
  --source-policy-file "$policy" --output "type=image,name=$output,push=true" \
  --metadata-file image-metadata.json
if buildctl-daemonless.sh build --frontend dockerfile.v0 --local context=denied --local dockerfile=denied \
  --source-policy-file "$policy" > "$XDG_RUNTIME_DIR/denied.log" 2>&1; then
  echo "unexpected public image source allowance" >&2
  exit 1
fi
if ! grep -Eiq 'denied by policy|DENY.*docker-image|source policy.*denied|source .* denied' "$XDG_RUNTIME_DIR/denied.log"; then
  cat "$XDG_RUNTIME_DIR/denied.log" >&2
  exit 1
fi
printf '%s\n' 'public Docker image source was denied by BuildKit policy'
