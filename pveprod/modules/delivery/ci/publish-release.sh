#!/usr/bin/env bash
set -euo pipefail
umask 077
cd "$CI_PROJECT_DIR"
source ci/release-context.sh
source ci/release-tools.sh

chart_uri="oci://$registry/$chart_path"
reused=$(jq -er 'if .reusedFromTest == true then "true" else "false" end' release-input.json)
if [[ $reused == true ]]; then
  test "$environment" = prod
  test "$(jq -er .commit release-input.json)" = "$CI_COMMIT_SHA"
  test "$(jq -er .version release-input.json)" = "$release_version"
  image_digest=$(jq -er --arg prefix "$BASELINE_IMAGE_REPOSITORY@" '.image | select(startswith($prefix)) | split("@")[1]' release-input.json)
  chart_digest=$(jq -er --arg prefix "$chart_uri@" '.chart | select(startswith($prefix)) | split("@")[1]' release-input.json)
  chart_version=$(jq -er .chartVersion release-input.json)
  artifact_pipeline=$(jq -er .pipeline release-input.json)
  test_gitops_commit=$(jq -er .testGitOpsCommit release-input.json)
else
  image_digest=$(jq -er '."containerimage.digest"' release-input.json)
  chart_version="0.1.$CI_PIPELINE_IID"
  artifact_pipeline=$CI_PIPELINE_URL
  test_gitops_commit=
fi
[[ $image_digest =~ ^sha256:[a-f0-9]{64}$ ]]
[[ $chart_version =~ ^0\.1\.[1-9][0-9]*$ ]]
[[ $artifact_pipeline == "$CI_PROJECT_URL/-/pipelines/"* ]]
test "$(manifest_digest "$image_path" "$image_digest")" = "$image_digest"

git clone --quiet --branch main --single-branch --depth 1 "$gitops" "$work/gitops"
repo="$work/gitops"
component="$BASELINE_COMPONENT"
value_path="values/$environment/$component.json"
release_path="releases/$environment/$component.json"
app_path="apps/$environment/$component.json"
rollout=false
if [[ $environment == prod ]]; then
  rollout=true
fi

render_values() {
  jq -e --arg repository "$BASELINE_IMAGE_REPOSITORY" --arg digest "$image_digest" \
    --argjson rollout "$rollout" \
    '.image = {repository: $repository, digest: $digest} | .rollout.enabled = $rollout' \
    "$repo/$value_path" > "$work/values.json"
}

pull_archive() {
  local destination=$1 digest=$2
  mkdir "$destination"
  helm pull "$chart_uri@$digest" --destination "$destination"
  local archives=("$destination"/*.tgz)
  test "${#archives[@]}" -eq 1 && test -f "${archives[0]}"
  archive="${archives[0]}"
}

helm_login
if [[ $reused == true ]]; then
  [[ $chart_digest =~ ^sha256:[a-f0-9]{64}$ ]]
  [[ $test_gitops_commit =~ ^[a-f0-9]{40}$ ]]
  test "$(manifest_digest "$chart_path" "$chart_digest")" = "$chart_digest"
  pull_archive "$work/reused-chart" "$chart_digest"
else
  helm package "$BASELINE_CHART" --version "$chart_version" --app-version "$release_version" \
    --destination "$work"
  archive="$work/$chart_name-$chart_version.tgz"
  test -f "$archive"
fi

render_values
helm lint "$archive" --namespace "baseline-$environment" --values "$work/values.json"
helm template "$chart_name" "$archive" --namespace "baseline-$environment" --values "$work/values.json" >/dev/null

if [[ $reused == false ]]; then
  if chart_digest=$(manifest_digest "$chart_path" "$chart_version"); then
    # A retried publish may find an immutable Chart already uploaded by this job.
    # Compare the package contents before using its existing digest.
    packaged="$archive"
    pull_archive "$work/existing-chart" "$chart_digest"
    mkdir "$work/expected" "$work/existing"
    tar -xzf "$packaged" -C "$work/expected"
    tar -xzf "$archive" -C "$work/existing"
    diff -qr "$work/expected" "$work/existing"
  else
    status=$?
    test "$status" -eq 4
    helm push "$archive" "oci://$registry/baseline-$component/charts"
    chart_digest=$(manifest_digest "$chart_path" "$chart_version")
  fi
fi
[[ $chart_digest =~ ^sha256:[a-f0-9]{64}$ ]]
test "$(manifest_digest "$chart_path" "$chart_digest")" = "$chart_digest"

jq -n --arg component "$component" --arg environment "$environment" --arg source "$CI_PROJECT_URL" \
  --arg commit "$CI_COMMIT_SHA" --arg pipeline "$CI_PIPELINE_URL" --arg artifactPipeline "$artifact_pipeline" \
  --arg image "$BASELINE_IMAGE_REPOSITORY@$image_digest" --arg version "$release_version" \
  --arg chartVersion "$chart_version" --arg chart "$chart_uri@$chart_digest" --arg testCommit "$test_gitops_commit" \
  --argjson reused "$reused" \
  '{component: $component, environment: $environment, source: $source, commit: $commit,
    pipeline: $pipeline, artifactPipeline: $artifactPipeline, image: $image, version: $version,
    chartVersion: $chartVersion, chart: $chart, reusedFromTest: $reused}
    + if $reused then {testGitOpsCommit: $testCommit} else {} end' > "$work/release.json"

jq -n --arg name "$chart_name" --arg namespace "baseline-$environment" --arg environment "$environment" \
  --arg artifact "$chart_uri" --arg digest "$chart_digest" --arg repo "$gitops" --arg values "\$values/$value_path" \
  --argjson rollout "$rollout" \
  '{
      apiVersion: "argoproj.io/v1alpha1", kind: "Application",
      metadata: {name: ($name + "-" + $environment), namespace: "argocd"},
      spec: {
        project: "baseline",
        sources: [
          {repoURL: $artifact, targetRevision: $digest, path: ".",
           helm: {releaseName: $name, valueFiles: [$values]}},
          {repoURL: $repo, targetRevision: "main", ref: "values"}
        ],
        destination: {server: "https://kubernetes.default.svc", namespace: $namespace},
        syncPolicy: {
          automated: {prune: false, selfHeal: false},
          syncOptions: ["FailOnSharedResource=true", "RespectIgnoreDifferences=true"]
        }
      }
    }
    | if $rollout then .spec.ignoreDifferences = [
        ("stable", "canary") as $role
        | {group: "", kind: "Service", namespace: $namespace, name: ($name + "-" + $role),
           jsonPointers: ["/spec/selector/rollouts-pod-template-hash"]}
      ] else . end' > "$work/application.json"

record_release() {
  local gitops_commit=$1
  jq --arg commit "$gitops_commit" '. + {gitOpsCommit: $commit}' "$work/release.json" > release.json
  printf 'GitOps %s updated at %s\n' "$environment" "$gitops_commit"
}

# Each attempt uses the current GitOps head. A concurrent app release may move
# main, but cannot be lost because the push is always a normal fast-forward.
for attempt in 1 2 3 4 5; do
  source_head=$(
    BASELINE_REPOSITORY_USER=gitlab-ci-token BASELINE_REPOSITORY_PASSWORD="$CI_JOB_TOKEN" \
      git ls-remote --exit-code "$CI_PROJECT_URL.git" "refs/heads/$CI_COMMIT_BRANCH"
  )
  if [[ ${source_head%%$'\t'*} != "$CI_COMMIT_SHA" ]]; then
    jq '. + {superseded: true}' "$work/release.json" > release.json
    echo "The source branch advanced. This build will not change GitOps."
    exit 0
  fi

  base=$(git -C "$repo" rev-parse origin/main)
  git -C "$repo" reset --quiet --hard "$base"
  render_values
  helm template "$chart_name" "$archive" --namespace "baseline-$environment" --values "$work/values.json" >/dev/null
  cp "$work/values.json" "$repo/$value_path"
  cp "$work/release.json" "$repo/$release_path"
  cp "$work/application.json" "$repo/$app_path"
  git -C "$repo" add -- "$value_path" "$release_path" "$app_path"
  if git -C "$repo" diff --cached --quiet; then
    record_release "$base"
    exit 0
  fi
  git -C "$repo" -c user.name="Baseline CI" -c user.email="baseline-ci@internal.egon.top" \
    commit --quiet -m "Release $chart_name $release_version to $environment"
  commit=$(git -C "$repo" rev-parse HEAD)
  if git -C "$repo" push --quiet origin "HEAD:refs/heads/main"; then
    record_release "$commit"
    exit 0
  fi
  git -C "$repo" fetch --quiet origin main
  if [[ $(git -C "$repo" rev-parse origin/main) == "$base" ]]; then
    echo "GitOps push failed without a concurrent update" >&2
    exit 1
  fi
  printf 'GitOps main advanced. Retrying component update (%d/5).\n' "$attempt"
done
echo "Concurrent GitOps updates exceeded the retry limit" >&2
exit 1
