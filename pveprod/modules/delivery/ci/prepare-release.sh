#!/usr/bin/env bash
set -euo pipefail
umask 077
cd "$CI_PROJECT_DIR"
source ci/release-context.sh
source ci/release-tools.sh
test "$environment" = prod

: > reuse-release.json
git clone --quiet --branch main --single-branch --depth 1 "$gitops" "$work/gitops"
candidate="$work/gitops/releases/test/$BASELINE_COMPONENT.json"
if [[ ! -f "$candidate" ]] || ! jq -e --arg commit "$CI_COMMIT_SHA" '.commit == $commit' "$candidate" >/dev/null; then
  echo "No release for this commit in test. Build a new production candidate."
  exit 0
fi

jq -e --arg component "$BASELINE_COMPONENT" --arg source "$CI_PROJECT_URL" \
  --arg version "$release_version" --arg image "$BASELINE_IMAGE_REPOSITORY@" \
  --arg chart "oci://$registry/$chart_path@" \
  '
    .component == $component and .environment == "test" and .source == $source and .version == $version
    and (.image | startswith($image)) and (.chart | startswith($chart))
    and (.chartVersion | test("^0\\.1\\.[1-9][0-9]*$"))
    and (.pipeline | startswith($source + "/-/pipelines/"))
  ' "$candidate" >/dev/null
image=$(jq -er '.image | split("@")[1] | select(test("^sha256:[a-f0-9]{64}$"))' "$candidate")
chart=$(jq -er '.chart | split("@")[1] | select(test("^sha256:[a-f0-9]{64}$"))' "$candidate")
test "$(manifest_digest "$image_path" "$image")" = "$image"
test "$(manifest_digest "$chart_path" "$chart")" = "$chart"
jq --arg gitopsCommit "$(git -C "$work/gitops" rev-parse HEAD)" \
  '. + {reusedFromTest: true, testGitOpsCommit: $gitopsCommit}' "$candidate" > reuse-release.json
printf 'Reuse the exact test artifacts for source commit %s\n' "$CI_COMMIT_SHA"
