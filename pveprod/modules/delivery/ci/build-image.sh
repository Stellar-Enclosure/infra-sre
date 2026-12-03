#!/bin/sh
set -eu
umask 077

cd "$CI_PROJECT_DIR"
. ci/release-context.sh
if [ -s reuse-release.json ]; then
  test "$environment" = prod
  cp reuse-release.json release-input.json
  exit 0
fi

test "$(id -u)" -eq 1000
test ! -e /var/run/secrets/kubernetes.io/serviceaccount/token
work=$(mktemp -d)
export DOCKER_CONFIG="$work/docker"
export XDG_RUNTIME_DIR="$work/run" XDG_CONFIG_HOME="$work/config" XDG_DATA_HOME="$work/data"
mkdir -p "$DOCKER_CONFIG" "$XDG_RUNTIME_DIR" "$XDG_CONFIG_HOME/buildkit" "$XDG_DATA_HOME"
cleanup() {
  status=$?
  trap - EXIT
  # The job Pod owns RootlessKit filesystem state. Its nested UID paths are
  # reclaimed with the Pod. Here we remove only this script's auth file.
  rm -f "$DOCKER_CONFIG/config.json" || echo "Runner will reclaim the private auth file with the Pod" >&2
  exit "$status"
}
trap cleanup EXIT
auth=$(printf '%s:%s' "$HARBOR_USER" "$HARBOR_PASSWORD" | base64 | tr -d '\n')
printf '{"auths":{"%s":{"auth":"%s"}}}\n' "$registry" "$auth" > "$DOCKER_CONFIG/config.json"
unset auth

ca="$CI_PROJECT_DIR/pveprod/ansible/files/pki/cnpl-lab-root-ca.crt"
test -r "$ca"
export SSL_CERT_FILE="$ca"
cat > "$XDG_CONFIG_HOME/buildkit/buildkitd.toml" <<EOF
[registry."$registry"]
  ca = ["$ca"]
EOF
export BUILDKITD_FLAGS="--oci-worker-no-process-sandbox --oci-worker-snapshotter=native --config $XDG_CONFIG_HOME/buildkit/buildkitd.toml"
export EXPERIMENTAL_BUILDKIT_SOURCE_POLICY="$CI_PROJECT_DIR/pveprod/ci/buildkit-source-policy.json"
buildctl-daemonless.sh build \
  --frontend dockerfile.v0 --local context=. --local dockerfile=. \
  --opt "build-arg:SOURCE_COMMIT=$CI_COMMIT_SHA" \
  --opt "build-arg:SOURCE_VERSION=$release_version" \
  --source-policy-file "$EXPERIMENTAL_BUILDKIT_SOURCE_POLICY" \
  --output "type=image,name=$BASELINE_IMAGE_REPOSITORY:$CI_COMMIT_SHA-$CI_PIPELINE_IID,push=true" \
  --metadata-file release-input.json
test -s release-input.json
printf '%s\n' 'BuildKit wrote digest metadata.'
