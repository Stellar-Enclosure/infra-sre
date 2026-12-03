#!/usr/bin/env python3
"""Render digest-only Helm overrides for the GitLab Runner releases."""

import argparse
import json
import re
import tomllib

parser = argparse.ArgumentParser()
parser.add_argument("release", choices=["stage11-release", "stage11-unprotected-smoke"])
parser.add_argument("--manager", required=True)
parser.add_argument("--helper", required=True)
parser.add_argument("--default-image", required=True)
parser.add_argument("--allowed-image", action="append", default=[])
parser.add_argument("--seccomp")
args = parser.parse_args()

registry = "harbor.k8s.internal.egon.top"
pattern = re.compile(rf"{re.escape(registry)}/stage11-platform/[a-z0-9._/-]+(?::[a-zA-Z0-9._-]+)?@sha256:[a-f0-9]{{64}}")
for value in (args.manager, args.helper, args.default_image, *args.allowed_image):
    if not pattern.fullmatch(value):
        parser.error(f"expected image digest in {registry}/stage11-platform: {value}")

protected = args.release == "stage11-release"
if not protected and args.seccomp:
    parser.error("smoke check runner must use the runtime default seccomp profile")

manager_repo, manager_digest = args.manager.removeprefix(registry + "/").split("@", 1)
manager_repo, separator, manager_tag = manager_repo.partition(":")
if not separator:
    manager_tag = "alpine-v19.5.4"

images = sorted({args.default_image, *args.allowed_image})
config = f"""[[runners]]
  request_concurrency = 2
  environment = ["HOME=/tmp/cnpl-ci-home", "SSL_CERT_FILE=/etc/cnpl/ca.crt", "NODE_EXTRA_CA_CERTS=/etc/cnpl/ca.crt", "REQUESTS_CA_BUNDLE=/etc/cnpl/ca.crt"]
  [runners.kubernetes]
    namespace = "{"ci-build" if protected else "ci-check"}"
    image = {json.dumps(args.default_image)}
    helper_image = {json.dumps(args.helper)}
    allowed_images = {json.dumps(images)}
    allowed_services = ["disabled.invalid/no-services"]
    image_pull_secrets = ["stage11-harbor-pull"]
    pull_policy = ["if-not-present"]
    allowed_pull_policies = ["if-not-present"]
    service_account = "ci-job"
    automount_service_account_token = false
    privileged = false
    cpu_request = "{"1000m" if protected else "100m"}"
    cpu_limit = "{"4000m" if protected else "500m"}"
    memory_request = "{"2Gi" if protected else "128Mi"}"
    memory_limit = "{"6Gi" if protected else "512Mi"}"
    ephemeral_storage_request = "256Mi"
    ephemeral_storage_limit = "8Gi"
    helper_cpu_request = "50m"
    helper_cpu_limit = "500m"
    helper_memory_request = "64Mi"
    helper_memory_limit = "256Mi"
    poll_timeout = 480
    cleanup_resources_timeout = "5m"
    pod_termination_grace_period_seconds = 10
    cleanup_grace_period_seconds = 3
    [runners.kubernetes.node_selector]
      "node-role.kubernetes.io/worker" = ""
    [runners.kubernetes.pod_security_context]
      run_as_user = 1000
      run_as_group = 1000
      run_as_non_root = true
      fs_group = 1000
      [runners.kubernetes.pod_security_context.seccomp_profile]
        type = "RuntimeDefault"
    [runners.kubernetes.build_container_security_context]
      allow_privilege_escalation = {"true" if args.seccomp else "false"}
      [runners.kubernetes.build_container_security_context.capabilities]
        drop = ["ALL"]
"""
if args.seccomp:
    config += f"""        add = ["SETUID", "SETGID"]
      [runners.kubernetes.build_container_security_context.seccomp_profile]
        type = "Localhost"
        localhost_profile = {json.dumps(args.seccomp)}
"""
config += """    [runners.kubernetes.helper_container_security_context]
      allow_privilege_escalation = false
      [runners.kubernetes.helper_container_security_context.capabilities]
        drop = ["ALL"]
    [runners.kubernetes.init_permissions_container_security_context]
      allow_privilege_escalation = false
      [runners.kubernetes.init_permissions_container_security_context.capabilities]
        drop = ["ALL"]
    [[runners.kubernetes.volumes.empty_dir]]
      name = "job-home"
      mount_path = "/tmp/cnpl-ci-home"
    [[runners.kubernetes.volumes.config_map]]
      name = "stage11-internal-ca"
      mount_path = "/etc/cnpl"
      read_only = true
"""
tomllib.loads(config)
print(json.dumps({
    "fullnameOverride": args.release,
    "podLabels": {"delivery.egon.top/ci-lane": args.release},
    "serviceAccount": {"name": args.release},
    "runners": {"secret": f"{args.release}-auth", "config": config},
    "image": {"registry": registry, "repository": manager_repo, "tag": f"{manager_tag}@{manager_digest}"},
}, indent=2))
