#!/usr/bin/env python3
"""Exercise namespace, host mount and bounded Redis collection regressions."""

import importlib.util
import copy
import hashlib
import io
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import render
import stellar_policy


HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("redis_observer", HERE / "redis-observer.py")
observer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(observer)
apply_spec = importlib.util.spec_from_file_location("apply_cluster", HERE / "apply-cluster.py")
apply_cluster = importlib.util.module_from_spec(apply_spec)
apply_spec.loader.exec_module(apply_cluster)


class CollectionTests(unittest.TestCase):
    def legacy_resource(self, identity, content):
        kind, name = identity
        resource = {"apiVersion": "apps/v1" if kind == "Deployment" else "v1", "kind": kind,
                    "metadata": {"name": name, "namespace": "observability", "labels": {
                        "app.kubernetes.io/part-of": "pveprod-stage12"}}, **content}
        current = copy.deepcopy(resource)
        fields = {}
        branch = fields
        for part in apply_cluster.RECOVERY[identity]:
            branch["f:" + part] = {}
            branch = branch["f:" + part]
        current["metadata"].update({"uid": "fixture-uid", "resourceVersion": "123", "managedFields": [
            {"manager": "kubectl-patch", "operation": "Update", "fieldsV1": fields},
        ]})
        return resource, current

    def test_legacy_recovery_accepts_only_exact_owned_field(self):
        desired, current = self.legacy_resource(apply_cluster.CONFIG, {"data": {"config.alloy": "old"}})
        desired["data"]["config.alloy"] = "candidate"
        apply_cluster.recoverable(desired, current)
        current["metadata"]["managedFields"][0]["fieldsV1"]["f:data"]["f:other"] = {}
        with self.assertRaisesRegex(RuntimeError, "ownership differs"):
            apply_cluster.recoverable(desired, current)

    def test_legacy_recovery_rejects_spec_drift(self):
        desired, current = self.legacy_resource(apply_cluster.DEPLOYMENT, {"spec": {
            "replicas": 1, "template": {"metadata": {"annotations": {apply_cluster.REVISION: "old"}}},
        }})
        desired["spec"]["replicas"] = 2
        with self.assertRaisesRegex(RuntimeError, "drift outside"):
            apply_cluster.recoverable(desired, current)

    def test_volume_mount_default_false_is_equivalent_to_missing(self):
        desired = {"volumeMounts": [{"name": "fixture", "readOnly": False}]}
        current = {"volumeMounts": [{"name": "fixture"}]}
        self.assertTrue(apply_cluster.same_projection(desired, current, ("not-a-field",)))
        desired["volumeMounts"][0]["readOnly"] = True
        self.assertFalse(apply_cluster.same_projection(desired, current, ("not-a-field",)))

    def test_legacy_plan_keeps_resource_version_guard(self):
        desired, current = self.legacy_resource(apply_cluster.CONFIG, {"data": {"config.alloy": "old"}})
        desired["data"]["config.alloy"] = "candidate"
        digest = hashlib.sha256(b"oldcontrol").hexdigest()
        _, deployment = self.legacy_resource(apply_cluster.DEPLOYMENT, {"spec": {
            "replicas": 1, "template": {"metadata": {"annotations": {apply_cluster.REVISION: digest}}},
        }})
        baseline = {apply_cluster.CONFIG: current, apply_cluster.DEPLOYMENT: deployment,
                    ("ConfigMap", "stage12-alloy-control-config"): {"data": {"config.alloy": "control"}}}
        failure = subprocess.CompletedProcess([], 1, "", 'conflict with "kubectl-patch": .data.config.alloy')
        success = subprocess.CompletedProcess([], 0, "ok", "")
        with patch.object(apply_cluster, "apply", side_effect=[failure, success]), patch.object(
                apply_cluster, "read", side_effect=lambda *identity: baseline[identity]):
            result = apply_cluster.plan([desired])
        resource, forced = result[0]
        self.assertTrue(forced)
        self.assertEqual(resource["metadata"]["resourceVersion"], "123")
        self.assertEqual(resource["metadata"]["uid"], "fixture-uid")
        self.assertNotIn("resourceVersion", desired["metadata"])

    def test_legacy_plan_rejects_unknown_conflict(self):
        failure = subprocess.CompletedProcess([], 1, "", 'conflict with "other-owner": .data.config.alloy')
        with patch.object(apply_cluster, "apply", return_value=failure):
            with self.assertRaisesRegex(RuntimeError, "preflight failed"):
                apply_cluster.plan([{"kind": "ConfigMap", "metadata": {"name": "stage12-alloy-cluster-config"}}])

    def test_ksm_preserves_object_namespace(self):
        config = render.workload_config(render.TARGETS, False)
        ksm = config.split('prometheus.scrape "kube_state_metrics" {', 1)[1].split("\n}", 1)[0]
        self.assertIn('"__address__" = "kube-state-metrics.observability.svc.cluster.local:8080"', ksm)
        self.assertNotIn('"namespace"', ksm)
        self.assertIn('"namespace" = "observability", "job" = "prometheus"', config)

    def test_rabbitmq_detail_is_bounded_to_registered_vhost(self):
        targets = [target for target in render.TARGETS if target.path == "/metrics/detailed"]
        self.assertEqual(len(targets), 2)
        for target in targets:
            environment = target.namespace.removeprefix("data-")
            self.assertEqual(target.params["vhost"], [f"app-{environment}"])
            self.assertEqual(set(target.params["family"]), {
                "queue_coarse_metrics", "ra_metrics", "queue_delivery_metrics", "queue_consumer_count",
            })
        config = render.workload_config(render.TARGETS, False)
        self.assertEqual(config.count('metrics_path    = "/metrics/detailed"'), 2)
        self.assertEqual(config.count("sample_limit    = 3000"), 2)

    def test_stellar_extension_preserves_existing_collector_resources(self):
        targets = render.TARGETS + render.PLATFORM_TARGETS
        baseline = list(render.cluster_objects(targets, True, pg=True, velero=True))
        enabled = list(render.cluster_objects(targets, True, pg=True, velero=True, stellar_test=True))
        only = lambda resources, kind, name: next(
            resource for resource in resources
            if (resource["kind"], resource["metadata"]["name"]) == (kind, name)
        )
        workload = only(baseline, *apply_cluster.CONFIG)
        extended = only(enabled, *apply_cluster.CONFIG)
        self.assertEqual(extended["data"]["config.alloy"],
                         workload["data"]["config.alloy"] + "\n" + render.stellar_workload_config())
        for resource in baseline:
            if resource is not workload:
                self.assertIn(resource, enabled)
        delta = list(render.stellar_objects(workload["data"]["config.alloy"]))
        self.assertEqual(len(delta), 14)
        self.assertEqual([resource for resource in enabled if resource not in baseline], delta)

    def test_stellar_discovery_uses_exact_java_label_and_port(self):
        config = render.stellar_workload_config()
        self.assertIn(f'names = {render.quote(list(stellar_policy.STELLAR_NAMESPACES))}', config)
        self.assertIn('label = "stellar.io/management-port=9090"', config)
        self.assertIn('source_labels = ["__meta_kubernetes_pod_phase"]\n    regex = "Running"\n    action = "keep"', config)
        self.assertIn('source_labels = ["__meta_kubernetes_pod_container_port_number"]\n    regex = "9090"\n    action = "keep"', config)
        for name in ("namespace", "pod", "node", "app"):
            self.assertIn(f'target_label = "{name}"', config)
        self.assertIn('job_name        = "stellar-enclosure-test"', config)
        self.assertIn('metrics_path    = "/actuator/prometheus"', config)
        self.assertIn("discovery.relabel.rabbitmq_test_detailed.output", config)
        self.assertIn('replacement = "stellar-test-detailed"', config)
        self.assertIn('replacement = "rabbitmq-stellar-test"', config)
        self.assertIn('job_name        = "rabbitmq-stellar-test"', config)
        self.assertIn('"vhost" = ["stellar-test"]', config)
        self.assertIn('server_name = "rabbitmq-test.data-test.svc.cluster.local"', config)
        self.assertNotIn("data-prod", config)

    def test_stellar_delta_grants_only_scoped_pod_discovery_and_telemetry(self):
        delta = list(render.stellar_objects(""))
        java = set(stellar_policy.STELLAR_NAMESPACES)
        alloy = "observability"
        for kind in ("Role", "RoleBinding"):
            resources = [resource for resource in delta if resource["kind"] == kind]
            self.assertEqual({resource["metadata"]["namespace"] for resource in resources}, java)
            for resource in resources:
                if kind == "Role":
                    self.assertEqual(resource["rules"], [{
                        "apiGroups": [""], "resources": ["pods"], "verbs": ["list", "watch"],
                    }])
                else:
                    self.assertEqual(resource["subjects"], [{
                        "kind": "ServiceAccount", "name": "alloy-cluster", "namespace": alloy,
                    }])
                    self.assertEqual(resource["roleRef"]["kind"], "Role")

        def check_edge(role, direction, namespaces, own_labels, peer_labels, ports):
            peer_key = "fromEndpoints" if direction == "ingress" else "toEndpoints"
            self.assertEqual(role["endpointSelector"], {"matchLabels": own_labels})
            self.assertEqual(role["enableDefaultDeny"], {"ingress": False, "egress": False})
            self.assertEqual(len(role[direction]), 1)
            rule = role[direction][0]
            self.assertEqual(rule["toPorts"], [{"ports": [
                {"port": port, "protocol": "TCP"} for port in ports
            ]}])
            peers = [dict(peer["matchLabels"]) for peer in rule[peer_key]]
            self.assertEqual({peer.pop("k8s:io.kubernetes.pod.namespace") for peer in peers}, namespaces)
            self.assertTrue(all(peer == {f"k8s:{k}": v for k, v in peer_labels.items()} for peer in peers))

        policies = {resource["metadata"]["namespace"]: resource["spec"] for resource in delta
                    if resource["kind"] == "CiliumNetworkPolicy"}
        self.assertEqual(set(policies), java | {alloy})
        java_label, alloy_label = stellar_policy.JAVA, stellar_policy.ALLOY
        for namespace in java:
            check_edge(policies[namespace], "ingress", {alloy}, java_label, alloy_label, ["9090"])
            check_edge(policies[namespace], "egress", {alloy}, java_label, alloy_label, ["4317", "4318"])
        check_edge(policies[alloy], "ingress", java, alloy_label, java_label, ["4317", "4318"])
        check_edge(policies[alloy], "egress", java, alloy_label, java_label, ["9090"])

    def test_redis_capacity_and_activity(self):
        connection = MagicMock()
        trust = MagicMock()
        trust.wrap_socket.return_value.__enter__.return_value = connection
        replies = [None, "evicted_keys:0\nkeyspace_hits:7\nkeyspace_misses:2\n",
                   "used_memory:128\nused_memory_rss:256\nmaxmemory:1024\n",
                   "connected_clients:3\n", "connected_slaves:1\n",
                   "cluster_state:ok\ncluster_slots_ok:16384\n"]
        with patch.object(observer.socket, "create_connection"), patch.object(observer, "request", side_effect=replies) as request:
            result = observer.observe(("test", "redis-test-leader-0.example"), trust,
                                      {"test": (b"fixture-user", b"fixture-password")})
        samples = "\n".join(result)
        for metric, value in (("redis_memory_used_bytes", 128), ("redis_memory_used_rss_bytes", 256),
                              ("redis_memory_max_bytes", 1024), ("redis_connected_clients", 3),
                              ("redis_keyspace_hits_total", 7), ("redis_keyspace_misses_total", 2)):
            self.assertIn(f'{metric}{{redis_cluster="redis-test",namespace="data-test",redis_node="redis-test-leader-0"}} {value}', samples)
        self.assertNotIn("fixture-password", samples)
        commands = [call.args[2:] for call in request.call_args_list]
        self.assertEqual(commands[1:], [(b"INFO", b"stats"), (b"INFO", b"memory"),
                                       (b"INFO", b"clients"), (b"INFO", b"replication"), (b"CLUSTER", b"INFO")])

    def test_redis_denial_reports_only_unavailable(self):
        trust = MagicMock()
        with patch.object(observer.socket, "create_connection"), patch.object(observer, "request", side_effect=ValueError("denied")):
            result = observer.observe(("prod", "redis-prod-leader-0.example"), trust,
                                      {"prod": (b"fixture-user", b"fixture-password")})
        self.assertEqual(result, ['redis_up{redis_cluster="redis-prod",namespace="data-prod",redis_node="redis-prod-leader-0"} 0'])

    def test_redis_protocol_rejects_unbounded_or_error_response(self):
        for response in (b"-NOPERM denied\r\n", b"$65537\r\n", b"$12\r\nshort\r\n"):
            with self.subTest(response=response):
                with self.assertRaises(ValueError):
                    observer.request(MagicMock(), io.BytesIO(response), b"INFO", b"memory")

    def test_host_readonly_uses_host_mount_namespace(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            shims = {
                "stat": "printf '100 4096 40 50 1000 900 xfs\\n'\n",
                "findmnt": 'test "$*" = "--task 1 --mountpoint / -nr -o SOURCE,VFS-OPTIONS" || exit 41\nprintf "/dev/mapper/root %s\\n" "$FIXTURE_OPTIONS"\n',
                "restorecon": "exit 0\n",
                "awk": "exit 0\n",
            }
            for name, contents in shims.items():
                path = bin_dir / name
                path.write_text("#!/bin/sh\n" + contents)
                path.chmod(0o755)
            output = root / "host.prom"
            script = root / "node-os-metrics"
            script.write_text((HERE / "node-os-metrics").read_text().replace(
                "output=/var/lib/cnpl-stage12-alloy/metrics/host.prom", f"output={output}"))
            env = {**os.environ, "PATH": f'{bin_dir}:{os.environ["PATH"]}'}
            for options, expected in (("rw,relatime", 0), ("ro,relatime", 1)):
                with self.subTest(options=options):
                    subprocess.run(["bash", str(script)], env={**env, "FIXTURE_OPTIONS": options}, check=True)
                    sample = output.read_text()
                    self.assertIn(f'node_filesystem_readonly{{device="/dev/mapper/root",fstype="xfs",mountpoint="/"}} {expected}', sample)
                    self.assertIn('node_filesystem_size_bytes{device="/dev/mapper/root",fstype="xfs",mountpoint="/"} 409600', sample)
            previous = output.read_bytes()
            result = subprocess.run(["bash", str(script)], env={**env, "FIXTURE_OPTIONS": "relatime"}, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(output.read_bytes(), previous)


if __name__ == "__main__":
    unittest.main()
