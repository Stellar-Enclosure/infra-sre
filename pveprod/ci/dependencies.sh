#!/usr/bin/env bash
# Source this file in a CI job after injecting the read-only Nexus credentials.
# . pveprod/ci/dependencies.sh
# Maven uses MAVEN_ARGS. Gradle uses the isolated init.d directory.
# .NET jobs restore with: dotnet restore --configfile "$CNPL_NUGET_CONFIG"
if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  echo 'Source this script so its dependency-source environment applies to the current job.' >&2
  exit 2
fi
: "${CNPL_NEXUS_PASSWORD:?Inject the masked read-only Nexus password before sourcing this file}"
cnpl_dependencies_script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
if [[ -z "${CNPL_DEPENDENCIES_DIRECTORY:-}" ]]; then
  CNPL_DEPENDENCIES_DIRECTORY="$(mktemp -d "${TMPDIR:-/tmp}/cnpl-ci-dependencies.XXXXXXXX")" || return 1
fi
cnpl_dependencies_directory="$CNPL_DEPENDENCIES_DIRECTORY"
if ! python3 "$cnpl_dependencies_script_dir/../ansible/roles/repo_client/files/configure_build_clients.py" \
    --directory "$cnpl_dependencies_directory" \
    --nexus-url "${CNPL_NEXUS_URL:-https://nexus.svc.internal.egon.top}" \
    --username "${CNPL_NEXUS_USERNAME:-cnpl-reader}" >/dev/null; then
  return 1
fi
. "$cnpl_dependencies_directory/env.sh"
unset cnpl_dependencies_script_dir cnpl_dependencies_directory
