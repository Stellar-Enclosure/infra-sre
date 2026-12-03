# Shared by protected release jobs running on GitLab Runner.
registry=harbor.k8s.internal.egon.top
gitlab=https://gitlab.svc.internal.egon.top
gitops="$gitlab/root/baseline-gitops.git"
case "$CI_PIPELINE_SOURCE:$CI_COMMIT_REF_PROTECTED:$CI_COMMIT_BRANCH" in
  push:true:dev) environment=test ;;
  push:true:master) environment=prod ;;
  *) echo "Only pushes to protected dev and master can publish Demo releases" >&2; exit 1 ;;
esac
case "$BASELINE_COMPONENT" in java|spa) ;; *) exit 1 ;; esac
chart_name="baseline-$BASELINE_COMPONENT"
chart_path="baseline-$BASELINE_COMPONENT/charts/$chart_name"
image_path="baseline-$BASELINE_COMPONENT/$BASELINE_COMPONENT"
test "$CI_PROJECT_URL" = "$gitlab/root/$chart_name"
test "$BASELINE_CHART" = "chart/$chart_name"
test "$BASELINE_IMAGE_REPOSITORY" = "$registry/$image_path"
printf '%s\n' "$CI_COMMIT_SHA" | grep -Eq '^[a-f0-9]{40}$'
printf '%s\n' "$CI_PIPELINE_IID" | grep -Eq '^[1-9][0-9]*$'
release_version=$(cat RELEASE_VERSION)
printf '%s\n' "$release_version" | grep -Eq '^v[1-9][0-9]*$'
test "$(wc -l < RELEASE_VERSION)" -eq 1
