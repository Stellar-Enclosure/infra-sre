#!/usr/bin/env python3
"""Guard dashboard validation against hidden no-data and stale-source regressions."""

import copy
import importlib.util
import json
from pathlib import Path
import unittest

HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("dashboards", HERE / "check-dashboards.py")
CHECK = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CHECK)


class Query:
    end = 2000
    step = 30

    def __init__(self, result=None, witness=0, stale=False):
        self.result = result or []
        self.witness = witness
        self.stale = stale

    def api(self, *args, **kwargs):
        return {}

    def instant(self, expr):
        return self.result

    def range(self, expr, start=None):
        return self.result

    def scalar(self, expr):
        return self.witness

    def fresh(self, expr):
        if self.stale:
            raise ValueError("source is stale")
        return 1


class ValidationTests(unittest.TestCase):
    def run_check(self, uid, panel_id, query, instant=False):
        panel = {"id": panel_id, "title": "fixture"}
        target = {"refId": "A", "expr": "metric", "instant": instant}
        variables = {"env": ".*", "namespace": ".*", "cnpg_cluster": ".*", "redis_node": ".*", "node": ".*"}
        return CHECK.check(query, {"uid": uid}, panel, target, "All", variables, 60)

    def test_rate_interval_uses_four_scrapes(self):
        self.assertEqual(CHECK.expand('rate(metric[$__rate_interval])', {}, "60s", 30), 'rate(metric[240s])')

    def test_unknown_variable_fails(self):
        with self.assertRaises(ValueError):
            CHECK.expand('metric{node=~"${missing:regex}"}', {})

    def test_regex_is_valid_prometheus_string(self):
        fixtures = list(CHECK.fixtures({"queue": ["platform.events.dlq"]}))
        expr = CHECK.expand('metric{queue=~"${queue:regex}"}', fixtures[1][1])
        value = expr.split("=~", 1)[1][:-1]
        self.assertEqual(json.loads(value), r"platform\.events\.dlq")

    def test_source_options_and_thresholds_are_checked(self):
        source = {"panels": [{"id": 1, "type": "gauge", "options": {"showThresholdMarkers": True}, "fieldConfig": {"defaults": {"thresholds": {"steps": [{"value": .85}]}}}}]}
        actual = copy.deepcopy(source)
        actual["panels"][0]["options"]["showThresholdMarkers"] = False
        with self.assertRaises(ValueError):
            CHECK.match_source(actual, source)
        actual = copy.deepcopy(source)
        actual["panels"][0]["fieldConfig"]["defaults"]["thresholds"]["steps"][0]["value"] = .95
        with self.assertRaises(ValueError):
            CHECK.match_source(actual, source)

    def test_grafana_variable_view_state_is_ignored(self):
        source = {"templating": {"list": [{"name": "node", "options": [], "current": {"value": "$__all"}}]}}
        actual = {"templating": {"list": [{"name": "node", "options": [{"text": "worker01"}], "current": {"value": "worker01"}}]}}
        CHECK.match_source(actual, source)

    def test_empty_healthy_alert_table_is_accepted(self):
        self.assertEqual(self.run_check("stage12-overview", 15, Query(), True)["state"], "expected-empty")

    def test_empty_alert_table_with_alert_witness_fails(self):
        self.assertEqual(self.run_check("stage12-overview", 15, Query(witness=1), True)["state"], "error")

    def test_empty_table_with_stale_source_fails(self):
        self.assertEqual(self.run_check("stage12-overview", 15, Query(stale=True), True)["state"], "error")

    def test_unlisted_no_data_is_a_failure(self):
        self.assertEqual(self.run_check("stage12-hosts", 99, Query())["state"], "error")

    def test_latency_without_requests_is_idle(self):
        self.assertEqual(self.run_check("stage12-overview", 32, Query())["state"], "idle")

    def test_latency_missing_under_traffic_fails(self):
        self.assertEqual(self.run_check("stage12-overview", 32, Query(witness=100))["state"], "error")

    def test_idle_latency_with_stale_source_fails(self):
        self.assertEqual(self.run_check("stage12-overview", 32, Query(stale=True))["state"], "error")

    def test_validation_policies_reference_real_queries(self):
        inventory = {}
        for path in (HERE / "dashboards").glob("stage12-*.json"):
            dashboard = json.loads(path.read_text())
            for panel, target in CHECK.expressions(dashboard["panels"]):
                inventory[(dashboard["uid"], panel["id"], target["refId"])] = target
        self.assertTrue(set(CHECK.EMPTY) <= inventory.keys())
        self.assertTrue(set(CHECK.IDLE) <= inventory.keys())


if __name__ == "__main__":
    unittest.main()
