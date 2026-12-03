#!/usr/bin/env python3
"""Validate provisioned dashboard structure, variable selections and real Prometheus data."""

import argparse
import concurrent.futures
import json
import math
import re
import runpy
import threading
import time
from pathlib import Path
from urllib.parse import quote, urlencode

HERE = Path(__file__).resolve().parent
GRAFANA = "https://grafana.k8s.internal.egon.top"
PROMETHEUS = GRAFANA + "/api/datasources/proxy/uid/stage12-prometheus"
DATASOURCE = {"type": "prometheus", "uid": "stage12-prometheus"}
LOKI = GRAFANA + "/api/datasources/proxy/uid/stage12-loki"
LOKI_DATASOURCE = {"type": "loki", "uid": "stage12-loki"}
EXPECTED = {path.stem for path in (HERE / "dashboards").glob("stage12-*.json")}
VARIABLE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::regex)?\}|\$([A-Za-z_][A-Za-z0-9_]*)")

# These are the only views whose empty result has a defined healthy/idle meaning.
# Each case checks fresh source data and a separate condition before accepting it.
EMPTY = {
    ("stage12-overview", 15, "A"): (
        'count(ALERTS{alertstate="firing",severity=~"critical|warning|info",env=~"${env:regex}"}) or vector(0)',
        'up{job="prometheus"}',
    ),
    ("stage12-cluster", 13, "A"): (
        'count((cnpl_kube_pod_status_reason{namespace=~"${namespace:regex}"} * on(namespace,pod,uid) group_left(node) cnpl_kube_pod_info{node=~"${node:regex}"}) > 0) or vector(0)',
        'cnpl_kube_pod_status_phase{namespace=~"${namespace:regex}"}',
    ),
    ("stage12-data", 11, "A"): (
        'max(max by(namespace,cnpg_cluster,pod)({__name__=~"cnpg_(last_error|collector_last_collection_error)",job="cnpg",namespace=~"${namespace:regex}",cnpg_cluster=~"${cnpg_cluster:regex}"}))',
        'cnpg_last_error{job="cnpg",namespace=~"${namespace:regex}",cnpg_cluster=~"${cnpg_cluster:regex}"}',
    ),
    ("stage12-data", 14, "A"): (
        'count(redis_memory_max_bytes{job="redis",namespace=~"${namespace:regex}",redis_node=~"${redis_node:regex}"} > 0) or vector(0)',
        'redis_memory_max_bytes{job="redis",namespace=~"${namespace:regex}",redis_node=~"${redis_node:regex}"}',
    ),
}
IDLE = {
    ("stage12-overview", 31, "A"): 'sum(cnpl_demo_requests_2m)',
    ("stage12-demo-red", 3, "A"): 'sum(cnpl_demo_requests_2m{namespace=~"${namespace:regex}"})',
    ("stage12-overview", 32, "A"): 'sum(cnpl_demo_requests_5m)',
    ("stage12-demo-red", 5, "A"): 'sum(cnpl_demo_requests_5m{namespace=~"${namespace:regex}"})',
    ("stage12-demo-red", 9, "A"): 'sum(increase(http_server_requests_seconds_count{namespace=~"${namespace:regex}",job="baseline-java",uri=~"${uri:regex}",uri!~"/actuator.*"}[$__rate_interval]))',
    ("stage12-demo-red", 10, "A"): 'sum(increase(http_server_requests_seconds_count{namespace=~"${namespace:regex}",job="baseline-java",uri=~"${uri:regex}",uri!~"/actuator.*"}[$__rate_interval]))',
    ("stage12-demo-red", 13, "A"): 'sum(increase(traces_spanmetrics_latency_count{service=~"${service:regex}"}[$__rate_interval]))',
    ("stage12-delivery", 9, "A"): 'sum(increase(gitlab_runner_job_duration_seconds_count{runner_name=~"${runner_name:regex}"}[$__rate_interval]))',
    ("stage12-stellar-test", 4, "A"): 'sum(increase(http_server_requests_seconds_count{job="stellar-enclosure-test",namespace=~"stellar-(platform|system|permission|apps)-test",uri!~"/actuator.*"}[5m]))',
    ("stage12-stellar-test", 5, "A"): 'sum(increase(http_server_requests_seconds_count{job="stellar-enclosure-test",namespace=~"stellar-(platform|system|permission|apps)-test",uri!~"/actuator.*"}[5m]))',
}


def dashboards(request, login):
    page = 1
    while True:
        hits = request(GRAFANA + "/api/search?" + urlencode({"type": "dash-db", "limit": 100, "page": page}), login)
        for hit in hits:
            if hit["uid"] in EXPECTED:
                result = request(GRAFANA + "/api/dashboards/uid/" + quote(hit["uid"], safe=""), login)
                yield result["dashboard"]
        if len(hits) < 100:
            return
        page += 1


def panels(items):
    for panel in items:
        yield panel
        yield from panels(panel.get("panels", []))


def expressions(items):
    for panel in panels(items):
        for target in panel.get("targets", []):
            if target.get("expr"):
                datasource = target.get("datasource") or panel.get("datasource")
                if datasource != DATASOURCE and not (panel["type"] == "logs" and datasource == LOKI_DATASOURCE):
                    raise ValueError(f"Unexpected datasource on panel {panel['id']}")
                yield panel, target


def match_source(actual, source):
    """Compare authored fields recursively, including Rows, options and thresholds."""
    def matches(live, expected, path="dashboard"):
        if isinstance(expected, dict):
            if not isinstance(live, dict):
                raise ValueError(f"Source mismatch at {path}")
            for key, value in expected.items():
                if key in {"version", "iteration", "pluginVersion", "current"}:
                    continue
                if ".templating.list[" in path and key == "options":
                    continue
                if key not in live:
                    raise ValueError(f"Source field missing at {path}.{key}")
                matches(live[key], value, f"{path}.{key}")
        elif isinstance(expected, list):
            if not isinstance(live, list) or len(live) != len(expected):
                raise ValueError(f"Source list mismatch at {path}")
            for index, value in enumerate(expected):
                matches(live[index], value, f"{path}[{index}]")
        elif live != expected:
            raise ValueError(f"Source mismatch at {path}: {live!r} != {expected!r}")
    # Database identity and provisioning version are assigned by Grafana.
    matches(actual, {key: value for key, value in source.items() if key not in {"id", "version"}})


def expand(expr, variables, interval="30s", step=30, minutes=60):
    seconds = int(interval.removesuffix("s"))
    replacements = {
        "__rate_interval": f"{max(step + seconds, 4 * seconds)}s",
        "__interval": f"{step}s", "__range_s": str(minutes * 60), "__range": f"{minutes}m",
        **variables,
    }
    def replace(match):
        name = match.group(1) or match.group(2)
        if name not in replacements:
            raise ValueError(f"Unresolved variable {name}")
        return replacements[name]
    resolved = VARIABLE.sub(replace, expr)
    if "$" in resolved:
        raise ValueError("Unresolved Grafana macro")
    return resolved


class Queries:
    def __init__(self, request, login, start, end, step):
        self.request, self.login = request, login
        self.start, self.end, self.step = start, end, step
        self.cache = {}
        self.lock = threading.Lock()

    def api(self, endpoint, **params):
        key = endpoint, tuple(sorted(params.items()))
        with self.lock:
            future = self.cache.get(key)
            if future is None:
                future = concurrent.futures.Future()
                self.cache[key] = future
                owner = True
            else:
                owner = False
        if owner:
            try:
                response = self.request(PROMETHEUS + endpoint + "?" + urlencode(params), self.login)
                if response.get("status") != "success" or response.get("warnings"):
                    raise ValueError(f"Prometheus response: {response.get('error', response.get('warnings'))}")
                future.set_result(response["data"])
            except Exception as error:
                future.set_exception(error)
        return future.result()

    def instant(self, expr):
        return self.api("/api/v1/query", query=expr, time=self.end)["result"]

    def range(self, expr, start=None):
        return self.api("/api/v1/query_range", query=expr, start=start or self.start, end=self.end, step=self.step)["result"]

    def scalar(self, expr):
        result = self.instant(expr)
        values = [float(item["value"][1]) for item in result]
        if not values or not all(math.isfinite(value) for value in values):
            raise ValueError("Missing condition witness")
        return max(values)

    def fresh(self, expr, max_age=180):
        result = self.instant(f"time() - timestamp({expr})")
        ages = [float(item["value"][1]) for item in result]
        if not ages or not all(math.isfinite(value) and 0 <= value <= max_age for value in ages):
            raise ValueError(f"Missing or stale source for {expr}")
        return len(ages)


def variable_choices(query, dashboard):
    resolved, choices = {}, {}
    for variable in dashboard.get("templating", {}).get("list", []):
        name = variable["name"]
        if variable["type"] == "custom":
            values = variable["query"].split(",")
        elif variable["type"] == "query":
            expr = variable["query"]
            expr = expr["query"] if isinstance(expr, dict) else expr
            match = re.fullmatch(r"label_values\((.*),\s*([A-Za-z_][A-Za-z0-9_]*)\)", expr)
            if not match:
                raise ValueError(f"Unsupported variable definition {name}")
            selector, label = match.groups()
            selector = expand(selector, resolved)
            values = query.api("/api/v1/label/" + quote(label, safe="") + "/values", **{
                "match[]": selector, "start": query.start, "end": query.end,
            })
        else:
            raise ValueError(f"Unsupported variable type {name}")
        if not values:
            raise ValueError(f"Variable {name} has no selectable values")
        if not variable.get("includeAll") or variable.get("allValue") != ".*":
            raise ValueError(f"Variable {name} must expose the reviewed All selection")
        resolved[name] = ".*"
        choices[name] = sorted(values)
    return choices


def fixtures(choices):
    all_values = {name: ".*" for name in choices}
    yield "All", all_values
    for name, values in choices.items():
        selected = [values[0]]
        if name in {"env", "namespace"}:
            selected = [value for value in values if value in {"prod", "test", "platform", "baseline-prod", "baseline-test", "data-prod", "data-test"}] or selected
        for value in selected:
            yield f"{name}={value}", {**all_values, name: json.dumps(re.escape(value))[1:-1]}


def finite_samples(result):
    return [float(stamp) for item in result for stamp, value in item.get("values", [item.get("value")])
            if math.isfinite(float(value))]


def check_logs(query, name, expr):
    def samples(logql):
        response = query.request(LOKI + "/loki/api/v1/query_range?" + urlencode({
            "query": logql, "start": query.start * 1000000000, "end": query.end * 1000000000,
            "limit": 20, "direction": "backward",
        }), query.login)
        if response.get("status") != "success" or response["data"]["resultType"] != "streams":
            raise ValueError("Loki did not return a valid stream result")
        return sum(len(stream["values"]) for stream in response["data"]["result"])

    count = samples(expr)
    if count:
        return {"query": name, "state": "ok", "logEntries": count}
    witness = samples(expr.split("|", 1)[0].strip())
    if not witness:
        raise ValueError("No source logs in the dashboard window")
    return {"query": name, "state": "expected-empty", "logEntries": 0, "sourceLogEntries": witness}


def check(query, dashboard, panel, target, fixture, variables, minutes):
    key = dashboard["uid"], panel["id"], target["refId"]
    name = f"{key[0]} / {panel['title']} [{key[1]}:{key[2]}] / {fixture}"
    interval = target.get("interval", "30s")
    render = lambda expr: expand(expr, variables, interval, query.step, minutes)
    try:
        expr = render(target["expr"])
        if (target.get("datasource") or panel.get("datasource")) == LOKI_DATASOURCE:
            return check_logs(query, name, expr)
        # Parse each actual expanded expression with the same Prometheus build.
        query.api("/api/v1/parse_query", query=expr)
        result = query.instant(expr) if target.get("instant") else query.range(expr)
        finite = finite_samples(result)
        state = "ok"
        witness = None
        if key == ("stage12-delivery", 7, "A") and variables.get("namespace") == json.dumps(re.escape("baseline-test"))[1:-1] and not finite:
            query.fresh('rollout_info{exported_namespace="baseline-prod"}')
            state, witness = "expected-empty", "baseline-test uses a Deployment"
        elif key in EMPTY:
            condition, source = (render(item) for item in EMPTY[key])
            query.fresh(source)
            if not finite and query.scalar(condition) == 0:
                state, witness = "expected-empty", condition
            elif not finite:
                raise ValueError("Expected detail rows for a nonzero condition")
        elif key in IDLE:
            count = render(IDLE[key])
            # Current idle is acceptable only with a real, fresh count series.
            if not finite and query.scalar(count) == 0:
                count_selector = count.replace("sum(", "", 1)[:-1]
                if "increase(" not in count_selector:
                    query.fresh(count_selector)
                else:
                    query.fresh(count_selector.removeprefix("increase(").rsplit("[", 1)[0])
                historic = finite_samples(query.range(expr, query.end - 86400))
                state, witness = "idle", {"requestCount": 0, "historicalFiniteSamples": len(historic)}
            elif not finite:
                raise ValueError("Latency missing while positive traffic is present")
        if not finite and state == "ok":
            raise ValueError("No finite dashboard data")
        if finite and not target.get("instant") and query.end - max(finite) > 180:
            # Past latency data may remain in a range while the current window is idle.
            if key not in IDLE or query.scalar(render(IDLE[key])) != 0:
                raise ValueError("Dashboard range has no fresh finite sample")
            state, witness = "idle", {"requestCount": 0, "historicalFiniteSamples": len(finite)}
        return {"query": name, "state": state, "series": len(result), "finiteSamples": len(finite),
                "latestSecondsAgo": round(query.end - max(finite)) if finite else None, "witness": witness}
    except (KeyError, TypeError, ValueError, RuntimeError, OSError) as error:
        return {"query": name, "state": "error", "error": str(error)}


def source_coverage(query):
    """Critical sources must have expected identities and fresh samples."""
    sources = {
        "Host OS": ('up{job="stage12-host-os"}', 6),
        "KSM": ('up{job="kube-state-metrics"}', 1),
        "NPD": ('up{job="node-problem-detector"}', 10),
        "RabbitMQ endpoints": ('up{job="rabbitmq"}', 12),
        "Kubernetes nodes": ('node_filesystem_size_bytes{job="node",mountpoint="/"}', 10),
        "Node disk readonly": ('node_filesystem_readonly{job="node",mountpoint="/"}', 10),
        "CNPG errors": ('cnpg_last_error{job="cnpg"}', 9),
        "CNPG SQL": ('pg_up{job="cnpg-pgsql"}', 3),
        "RabbitMQ replicas": ('cnpl_kube_statefulset_replicas_ready{statefulset=~"rabbitmq-.*-server",namespace=~"data-(prod|test)"}', 2),
        "Redis memory": ('redis_memory_used_bytes{job="redis"}', 12),
        "TLS": ('cnpl_tls_probe_success', 26),
        "Watchdog": ('cnpl_watchdog_heartbeat_age_seconds', 1),
        "DR backup": ('cnpl_stage13_dr_backup_last_success_timestamp_seconds', 1),
        "Velero": ('cnpl_stage13_velero_last_verified_timestamp_seconds', 1),
    }
    for name, (expr, expected) in sources.items():
        count = query.fresh(expr)
        if count != expected:
            raise ValueError(f"{name}: {count} source identities, expected {expected}")
    if query.scalar('count(up == 0) or vector(0)'):
        raise ValueError("An active scrape target is down")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--minutes", type=int, default=60)
    parser.add_argument("--match-source", action="store_true")
    parser.add_argument("--all-only", action="store_true", help="query All while still resolving every variable")
    args = parser.parse_args()
    if not 5 <= args.minutes <= 1440:
        parser.error("--minutes must be in 5..1440")
    endpoints = runpy.run_path(str(HERE / "verify-backends.py"))
    request, login = endpoints["request"], endpoints["grafana_login"]()
    inventory = list(dashboards(request, login))
    if {dashboard["uid"] for dashboard in inventory} != EXPECTED:
        raise SystemExit("Provisioned dashboard inventory differs from the source inventory")
    end = int(time.time())
    query = Queries(request, login, end - args.minutes * 60, end, 30)
    source_coverage(query)
    jobs = []
    for dashboard in inventory:
        source = json.loads((HERE / "dashboards" / f"{dashboard['uid']}.json").read_text())
        if args.match_source:
            match_source(dashboard, source)
        selections = list(fixtures(variable_choices(query, source)))
        if args.all_only:
            selections = selections[:1]
        for fixture, variables in selections:
            for panel, target in expressions(source["panels"]):
                jobs.append((dashboard, panel, target, fixture, variables))
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
        results = list(executor.map(lambda job: check(query, *job, args.minutes), jobs))
    for result in results:
        print(json.dumps(result, ensure_ascii=False))
    failed = sum(result["state"] == "error" for result in results)
    print(json.dumps({"dashboards": len(inventory), "expandedQueries": len(results), "failed": failed,
                      "expectedEmpty": sum(item["state"] == "expected-empty" for item in results),
                      "idle": sum(item["state"] == "idle" for item in results), "rangeMinutes": args.minutes}))
    if not results or failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
