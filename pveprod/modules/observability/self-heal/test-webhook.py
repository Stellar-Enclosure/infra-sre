#!/usr/bin/env python3
"""Exercise durable deduplication, incident lifecycle and remediation boundaries."""

import copy
import importlib.util
import json
from pathlib import Path
import unittest
from unittest.mock import patch


HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("self_heal_webhook", HERE / "webhook.py")
webhook = importlib.util.module_from_spec(spec)
spec.loader.exec_module(webhook)


class DurableState:
    def __init__(self):
        self.value = {"metadata": {"resourceVersion": "1"}, "data": {}}
        self.conflicts = 0

    def request(self, method, path, body=None):
        assert path == webhook.STATE
        if method == "GET":
            return copy.deepcopy(self.value)
        assert method == "PUT"
        if self.conflicts:
            self.conflicts -= 1
            raise webhook.RequestError(409)
        assert body["metadata"]["resourceVersion"] == self.value["metadata"]["resourceVersion"]
        self.value = copy.deepcopy(body)
        self.value["metadata"]["resourceVersion"] = str(int(self.value["metadata"]["resourceVersion"]) + 1)
        return self.value


class DeduplicationTest(unittest.TestCase):
    def setUp(self):
        self.state = DurableState()
        self.now = 100000
        self.snapshot = {"detail": "1 个 DLQ，共 3 条消息", "changed": True,
                         "content": [{"vhost": "app-prod", "queue": "platform.events.dlq", "count": 3}]}
        self.alert = {"status": "firing", "startsAt": "2026-11-27T03:00:00Z", "labels": {
            "alertname": "RabbitMQDLQBacklog", "namespace": "data-prod", "env": "prod",
            "queue": "platform.events.dlq", "vhost": "app-prod"}}
        self.kube = patch.object(webhook, "kube", self.state.request).start()
        self.clock = patch.object(webhook.time, "time", lambda: self.now).start()
        self.notify = patch.object(webhook, "receipt").start()
        self.operation = patch.dict(webhook.OPERATIONS, {"dlq-report": lambda namespace: copy.deepcopy(self.snapshot)}).start()
        self.addCleanup(patch.stopall)

    def deliver(self, elapsed=0, alert=None):
        self.now += elapsed
        webhook.handle(alert or copy.deepcopy(self.alert))

    def test_duplicate_survives_multiple_periods_and_state_reload(self):
        self.deliver()
        for _ in range(4):
            self.state.value = json.loads(json.dumps(self.state.value))
            self.deliver(960)
        self.assertEqual(self.notify.call_count, 1)
        entry = json.loads(self.state.value["data"]["dlq-report.data-prod"])
        self.assertEqual(entry["failures"], 0)
        self.assertIn("last_signature", entry)

    def test_content_change_emits_once_and_failed_delivery_retries(self):
        self.notify.side_effect = OSError("isolated receiver unavailable")
        self.deliver()
        self.notify.side_effect = None
        self.deliver(960)
        self.deliver(960)
        self.assertEqual(self.notify.call_count, 2)
        self.snapshot["content"][0]["count"] = 4
        self.deliver(960)
        self.deliver(960)
        self.assertEqual(self.notify.call_count, 3)

    def test_resolution_rearms_same_content_but_stale_resolution_does_not(self):
        self.deliver()
        stale = copy.deepcopy(self.alert)
        stale.update(status="resolved", startsAt="2026-11-26T03:00:00Z")
        self.deliver(960, stale)
        self.deliver()
        self.assertEqual(self.notify.call_count, 1)
        resolved = copy.deepcopy(self.alert)
        resolved["status"] = "resolved"
        self.deliver(0, resolved)
        self.alert["startsAt"] = "2026-11-27T04:00:00Z"
        self.deliver()
        self.assertEqual(self.notify.call_count, 2)

    def test_failure_first_notice_recovery_and_circuit(self):
        def failure(namespace):
            raise RuntimeError("no fresh series")
        webhook.OPERATIONS["dlq-report"] = failure
        for _ in range(4):
            self.deliver(960)
        self.assertEqual(self.notify.call_count, 1)
        self.assertEqual(self.notify.call_args.args[2], "failed")
        state = json.loads(self.state.value["data"]["dlq-report.data-prod"])
        self.assertEqual(state["failures"], 3)
        resolved = copy.deepcopy(self.alert)
        resolved["status"] = "resolved"
        self.deliver(0, resolved)
        webhook.OPERATIONS["dlq-report"] = lambda namespace: self.snapshot
        self.alert["startsAt"] = "2026-11-27T04:00:00Z"
        self.deliver()
        self.assertEqual(self.notify.call_count, 2)
        self.assertEqual(self.notify.call_args.args[2], "success")

    def test_compare_and_swap_retries_conflicts(self):
        self.state.conflicts = 2
        self.deliver()
        self.assertEqual(self.notify.call_count, 1)

    def test_cooldown_still_limits_operations(self):
        self.deliver()
        self.snapshot["content"][0]["count"] = 4
        self.deliver(599)
        self.assertEqual(self.notify.call_count, 1)
        self.deliver(1)
        self.assertEqual(self.notify.call_count, 2)

    def test_node_allowlist_requires_root_mount(self):
        for labels in ({"alertname": "NodeDiskAlmostFull", "node": "infra01", "mountpoint": "/boot"},
                       {"alertname": "NodeDiskAlmostFull", "node": "storage01", "mountpoint": "/"},
                       {"alertname": "NodeDiskPressure", "node": "infra01"},
                       {"alertname": "EvictedPodAccumulation", "namespace": "observability"},
                       {"alertname": "DeletePVC", "namespace": "data-prod"}):
            self.assertIsNone(webhook.choose_action({"labels": labels}))
        self.assertEqual(webhook.choose_action({"labels": {"alertname": "NodeDiskAlmostFull",
                                                        "node": "worker01", "mountpoint": "/"}}),
                         ("node-cleanup", "worker01"))

    def test_missing_triggering_queue_is_a_failed_readonly_diagnostic(self):
        self.alert["labels"]["queue"] = "isolated-nonexistent-dlq"
        self.deliver()
        self.deliver(960)
        self.assertEqual(self.notify.call_count, 1)
        self.assertEqual(self.notify.call_args.args[2], "failed")

    def test_zero_deleted_pods_has_no_receipt(self):
        alert = {"status": "firing", "labels": {"alertname": "EvictedPodAccumulation", "namespace": "baseline-test"}}
        with patch.dict(webhook.OPERATIONS, {"evicted-pods": lambda _: {
                "detail": "删除 Evicted Pod 0 个", "content": {"deleted": []}, "changed": False}}):
            self.deliver(alert=alert)
        self.notify.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
