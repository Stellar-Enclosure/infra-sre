import hashlib
import json
from contextlib import redirect_stdout
from io import StringIO
import re
import runpy
import sys
import unittest
from unittest.mock import patch

import yaml

from test_module_imports import MODULES, script_imports


def digest(value):
    """Ignore map insertion order while retaining list order and embedded source text."""
    content = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(content.encode()).hexdigest()


def alloy_payload(directory):
    with script_imports(directory):
        render = runpy.run_path(str(directory / "render.py"))
        targets = render["TARGETS"] + render["PLATFORM_TARGETS"]
        return {
            "cluster": [*render["rbac"](targets), *render["cnp_policies"](targets, True, True),
                        *render["cluster_objects"](targets, True, pg=True, velero=True, stellar_test=True)],
            "nodes": list(render["node_objects"]()),
            "policies": list(render["node_security"]()),
            "redis": list(render["redis_objects"]()),
        }


VELO_CONFIG = {
    "endpoint": "https://backup.example.invalid",
    "endpoint_ips": ["192.0.2.12"],
    "bucket": "fixture-backup",
    "prefix": "fixture-prefix",
    "region": "fixture-region",
}


def velero_payload(directory):
    with script_imports(directory):
        deploy = runpy.run_path(str(directory / "deploy.py"))
        *_, locks = deploy["artifact_locks"]()
        return deploy["manifests"](VELO_CONFIG, locks)


def rules_payload(directory):
    rules = runpy.run_path(str(directory / "assemble-rules.py"))["assemble_rules"]
    return {"normal": rules(), "retirement": rules(retire_baseline=True)}


def egress_payload(directory):
    upstream = {
        "proxies": [{"name": "fixture", "type": "http", "server": "proxy.example.invalid", "port": 8080}],
        "proxy-groups": [{"name": "test-select", "type": "select", "proxies": ["fixture"]}],
        "rules": ["MATCH,test-select"],
    }
    merge = runpy.run_path(str(directory / "render-mihomo-config.py"))["merge_config"]
    overlay = yaml.safe_load((directory / "mihomo-overlay.yaml").read_text())
    return {"normal": merge(upstream, overlay),
            "artifact_egress": merge(upstream, overlay, enforce_artifact_egress=True)}


def self_heal_payload(directory):
    # Run only the pure Python template renderer embedded in stage, with a fixture
    # revision. The shell entry point performs Kubernetes writes and is not run.
    stage = (directory / "stage").read_text()
    renderer = re.search(r"<<'PY'\n(.*?)\nPY\n", stage, re.S)[1]
    code = (directory / "webhook.py").read_text()
    fingerprint = hashlib.sha256(code.encode()).hexdigest()
    opened = open

    def fixture_input(name, *args, **kwargs):
        if name != "executor.yaml":
            raise AssertionError(f"Unexpected template access: {name}")
        return opened(directory / name, *args, **kwargs)

    output = StringIO()
    with patch.object(sys, "argv", ["-", fingerprint]), patch("builtins.open", side_effect=fixture_input), redirect_stdout(output):
        exec(compile(renderer, str(directory / "stage"), "exec"), {})
    return {"manifest": list(yaml.safe_load_all(output.getvalue())), "webhook.py": code}


# Canonical JSON SHA-256 from the read-only pre-migration checkout. Fixtures above
# use synthetic inputs and existing locked templates, so these assertions do not
# depend on a temporary copy of the original checkout being present.
BASELINE = {
    "alloy": "a93a58298136e1e75632f68fa49c9186d2cc0b5e939a62a30d7da461e3907199",
    "velero": "1b228e0bd8ab610d97fab544f41727ffcc3dd7ac452cda2c54b8edad171c8a9e",
    "rules": "9181f93e1d7a7d58722e920411a3423744595968a7ca4f5353d697e7b20ff559",
    "egress": "0ba24cc8f9ff4fa39bcb4b8d4efcc9c2f169024a2eb047f67c789216e3447f38",
    "self_heal": "4dbfd65fba6366cbe488080e6688d53059146a927f0220119e16d7a33c631069",
}


class ModuleRenderingTest(unittest.TestCase):
    def test_alloy_cluster_node_and_redis_objects_match_baseline(self):
        directory = MODULES / "observability/cluster-alloy"
        payload = alloy_payload(directory)
        self.assertEqual(digest(payload), BASELINE["alloy"])
        redis_code, = [obj for obj in payload["redis"] if obj["kind"] == "ConfigMap"]
        self.assertEqual(redis_code["data"]["observer.py"], (directory / "redis-observer.py").read_text())

    def test_velero_config_and_retention_mount_match_baseline(self):
        directory = MODULES / "security-dr/velero"
        payload = velero_payload(directory)
        self.assertEqual(digest(payload), BASELINE["velero"])
        code, = [obj for obj in payload[2] if obj["kind"] == "ConfigMap"
                 and obj["metadata"]["name"] == "stage13-velero-retention-code"]
        self.assertEqual(code["data"]["retention.py"], (directory / "retention.py").read_text())

    def test_rules_with_and_without_retirement_match_baseline(self):
        payload = rules_payload(MODULES / "observability/prometheus")
        self.assertEqual(digest(payload), BASELINE["rules"])
        for config in payload.values():
            self.assertIn("cnpl.stage13.recovery", {group["name"] for group in config["groups"]})

    def test_mihomo_overlay_matches_baseline_with_egress_policy(self):
        payload = egress_payload(MODULES / "host-network/egress")
        self.assertEqual(digest(payload), BASELINE["egress"])
        self.assertGreater(len(payload["artifact_egress"]["rules"]), len(payload["normal"]["rules"]))

    def test_self_heal_revision_render_and_mounted_source_match_baseline(self):
        directory = MODULES / "observability/self-heal"
        self.assertEqual(digest(self_heal_payload(directory)), BASELINE["self_heal"])
        self.assertIn("create configmap stage12-self-heal-code --from-file=webhook.py", (directory / "stage").read_text())

    def test_installers_have_local_sources_and_retain_registered_destinations(self):
        groups = (
            ("delivery/gitops/install-webhook", ("stage11-webhook.service", "webhook-relay.py", "webhook.py"),
             "/opt/cnpl-stage11-webhook/webhook-relay.py"),
            ("observability/notification/install-watchdog", ("cnpl-stage12-watchdog.service", "watchdog.py", "tls_probes.py", "tls-targets.json"),
             "/usr/local/libexec/cnpl-stage12-watchdog/"),
            ("observability/storage/install-osd-capacity", ("osd-capacity-metrics.py",),
             "/usr/local/libexec/cnpl-stage12-osd-capacity.py"),
            ("security-dr/dr-backup/install-admin", ("backup.py", "collect.py", "publish-metrics.py", "prepare-admin"),
             "/usr/local/libexec/cnpl-stage13-dr-backup"),
            ("host-network/egress/apply-artifact-egress.sh", ("render-mihomo-config.py", "mihomo-overlay.yaml"),
             "/etc/mihomo/config.yaml"),
        )
        for installer, sources, target in groups:
            with self.subTest(installer=installer):
                path = MODULES / installer
                source = path.read_text()
                self.assertIn(target, source)
                for item in sources:
                    self.assertIn(item, source)
                    self.assertTrue(path.with_name(item).is_file(), item)
