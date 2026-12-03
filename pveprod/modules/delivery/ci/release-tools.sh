# Sourced by CI tools jobs after checking the protected release context.
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
export HELM_REGISTRY_CONFIG="$work/registry.json"
ca="$CI_PROJECT_DIR/pveprod/ansible/files/pki/cnpl-lab-root-ca.crt"
test -r "$ca"
export SSL_CERT_FILE="$ca" GIT_SSL_CAINFO="$ca"
cat > "$work/askpass" <<'SCRIPT'
#!/bin/sh
case "$1" in
  *Username*) printf '%s\n' "${BASELINE_REPOSITORY_USER:-oauth2}" ;;
  *Password*) printf '%s\n' "${BASELINE_REPOSITORY_PASSWORD:-$BASELINE_GITOPS_TOKEN}" ;;
  *) exit 1 ;;
esac
SCRIPT
chmod 700 "$work/askpass"
export GIT_ASKPASS="$work/askpass" GIT_TERMINAL_PROMPT=0

registry_read_token() {
  local repository=$1
  # Feed robot credentials to curl on stdin to keep them out of its argument list.
  printf 'user = "%s:%s"\n' "$HARBOR_USER" "$HARBOR_PASSWORD" |
    curl --config - --proto '=https' --cacert "$ca" --fail --silent --show-error --get \
      --data-urlencode 'service=harbor-registry' \
      --data-urlencode "scope=repository:$repository:pull" \
      "https://$registry/service/token" |
    jq -er '.token | select(type == "string" and length > 0)'
}

manifest_digest() {
  local repository=$1 reference=$2 token headers code actual
  token=$(registry_read_token "$repository") || return 1
  headers=$(mktemp "$work/headers.XXXXXX") || return 1
  code=$(
    printf 'header = "Authorization: Bearer %s"\n' "$token" |
      curl --config - --proto '=https' --cacert "$ca" --silent --show-error --head --dump-header "$headers" \
        --header 'Accept: application/vnd.oci.image.manifest.v1+json, application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.v2+json, application/vnd.docker.distribution.manifest.list.v2+json' \
        --output /dev/null --write-out '%{http_code}' \
        "https://$registry/v2/$repository/manifests/$reference"
  ) || return 1
  case "$code" in
    200) ;;
    404) return 4 ;;
    *) printf 'Harbor manifest check returned HTTP %s\n' "$code" >&2; return 1 ;;
  esac
  actual=$(awk 'tolower($1) == "docker-content-digest:" {gsub("\r", "", $2); print $2}' "$headers")
  printf '%s\n' "$actual" | grep -Eq '^sha256:[a-f0-9]{64}$' || return 1
  printf '%s\n' "$actual"
}

helm_login() {
  printf '%s\n' "$HARBOR_PASSWORD" |
    helm registry login "$registry" --username "$HARBOR_USER" --password-stdin
}
