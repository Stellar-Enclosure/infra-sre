#!/usr/bin/env python3
"""Run the fixed Stage 12 Alertmanager remediation actions."""

import datetime as dt
import hmac
import hashlib
import http.client
import json
import logging
import math
import os
import ssl
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import quote, urlencode


DEMO_NAMESPACES = {"baseline-test", "baseline-prod"}
DATA_NAMESPACES = {"data-test", "data-prod"}
NODES = {"infra01", "infra02", "worker01", "worker02"}
STATE = "/api/v1/namespaces/observability/configmaps/stage12-self-heal-state"
KUBE_CREDENTIALS = Path("/var/run/secrets/kubernetes.io/serviceaccount")
CREDENTIALS = Path("/run/stage12")
MAX_REQUEST = 65536
COOLDOWN = int(os.environ.get("COOLDOWN_SECONDS", "600"))
MAX_FAILURES = 3


def event(action, target, result, **extra):
    logging.info(json.dumps({"action": action, "target": target, "result": result, **extra}, sort_keys=True))


class RequestError(Exception):
    def __init__(self, status):
        self.status = status
        super().__init__(str(status))


def request(connection, method, path, *, body=None, auth=None):
    headers = {"Content-Type": "application/json"}
    if auth is not None:
        headers["Authorization"] = f"Bearer {auth}"
    try:
        connection.request(method, path, json.dumps(body) if body is not None else None, headers)
        response = connection.getresponse()
        if not 200 <= response.status < 300:
            raise RequestError(response.status)
        data = response.read(16 * 1024 * 1024)
        return json.loads(data) if data else None
    finally:
        connection.close()


def kube(method, path, body=None):
    connection = http.client.HTTPSConnection(
        "kubernetes.default.svc.cluster.local", 443, timeout=5,
        context=ssl.create_default_context(cafile=KUBE_CREDENTIALS / "ca.crt"),
    )
    return request(connection, method, path, body=body, auth=(KUBE_CREDENTIALS / "token").read_text().strip())


def choose_action(alert):
    labels = alert["labels"]
    name = labels.get("alertname")
    namespace = labels.get("namespace")
    if name == "EvictedPodAccumulation" and namespace in DEMO_NAMESPACES:
        return "evicted-pods", namespace
    if name == "NodeDiskAlmostFull" and labels.get("mountpoint") == "/":
        raw = labels.get("node") or labels.get("instance", "")
        if isinstance(raw, str):
            node = raw.split(":", 1)[0].split(".", 1)[0]
            if node in NODES:
                return "node-cleanup", node
    if name == "RabbitMQDLQBacklog" and namespace in DATA_NAMESPACES:
        return "dlq-report", namespace
    return None


def update_state(key, mutate):
    for _ in range(3):
        state = kube("GET", STATE)
        data = state.get("data") or {}
        entry = json.loads(data.get(key, "{}"))
        result = mutate(entry)
        if not result[0]:
            return result[1]
        data[key] = json.dumps(entry, separators=(",", ":"))
        try:
            kube("PUT", STATE, {"apiVersion": "v1", "kind": "ConfigMap", "data": data,
                                "metadata": {"name": "stage12-self-heal-state", "namespace": "observability",
                                             "resourceVersion": state["metadata"]["resourceVersion"]}})
        except RequestError as error:
            if error.status != 409:
                raise
        else:
            return result[1]
    raise RuntimeError("state update contention")


def reserve(entry):
    now = int(time.time())
    if entry.get("failures", 0) >= MAX_FAILURES:
        return False, "circuit-open"
    if entry.get("next", 0) > now:
        return False, "cooldown"
    entry["failures"] = entry.get("failures", 0) + 1
    entry["next"] = now + COOLDOWN
    return True, "attempted"


def incident_key(alert):
    labels = alert["labels"]
    identity = {key: labels.get(key, "") for key in
                ("alertname", "namespace", "node", "mountpoint", "queue", "vhost", "pod")}
    return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:24]


def mark_incident(entry, alert):
    active = entry.setdefault("active", {})
    identity = incident_key(alert)
    started = alert.get("startsAt", "")
    if alert["status"] == "resolved":
        if identity not in active or active[identity] != started:
            return False, "stale-resolution"
        del active[identity]
        if not active:
            for key in ("last_signature", "failures", "next"):
                entry.pop(key, None)
        return True, "resolved"
    if active.get(identity) == started:
        return False, "known-incident"
    if not active or (len(active) == 1 and identity in active):
        entry.pop("last_signature", None)
    if len(active) >= 32 and identity not in active:
        raise RuntimeError("too many concurrent remediation incidents")
    active[identity] = started
    return True, "new-incident"


def finish(entry, result, signature):
    if result == "success":
        entry["failures"] = 0
    return True, entry.get("last_signature") == signature


def remember_receipt(entry, signature):
    entry["last_signature"] = signature
    return True, None


def clear_evicted(namespace):
    base = f"/api/v1/namespaces/{namespace}/pods"
    query = urlencode({"fieldSelector": "status.phase=Failed", "limit": 30})
    pods = kube("GET", f"{base}?{query}")["items"]
    deleted = []
    for pod in pods:
        status = pod["status"]
        meta = pod["metadata"]
        if status.get("phase") != "Failed" or status.get("reason") != "Evicted" or "deletionTimestamp" in meta:
            continue
        try:
            kube("DELETE", f"{base}/{quote(meta['name'], safe='')}", {
                "apiVersion": "v1", "kind": "DeleteOptions",
                "preconditions": {"uid": meta["uid"], "resourceVersion": meta["resourceVersion"]},
            })
        except RequestError as error:
            if error.status not in {404, 409}:
                raise
        else:
            deleted.append({"name": meta["name"], "uid": meta["uid"]})
        if len(deleted) == 10:
            break
    return {"detail": f"删除 Evicted Pod {len(deleted)} 个", "changed": bool(deleted),
            "content": {"deleted": sorted(deleted, key=lambda item: item["uid"])}}


def report_dlq(namespace):
    selector = f'{{job="rabbitmq",namespace="{namespace}",queue=~"(?i).*(dlq|dead).*"}}'
    metric = f"rabbitmq_detailed_queue_messages{selector}"
    query = f"max by (vhost, queue) ({metric} and (time() - timestamp({metric}) < 120))"
    path = "/api/v1/query?" + urlencode({"query": query})
    connection = http.client.HTTPConnection("prometheus.observability.svc.cluster.local", 9090, timeout=5)
    values = request(connection, "GET", path)["data"]["result"]
    if not values:
        raise RuntimeError("fresh DLQ series unavailable")
    content = []
    for item in values:
        count = float(item["value"][1])
        if not math.isfinite(count) or count < 0:
            raise RuntimeError("invalid DLQ count")
        content.append({"vhost": item["metric"]["vhost"], "queue": item["metric"]["queue"], "count": count})
    content.sort(key=lambda item: (item["vhost"], item["queue"]))
    total = sum(item["count"] for item in content)
    return {"detail": f"只读诊断：{len(content)} 个 DLQ，共 {total:.0f} 条消息（含 ready 和 unacked）",
            "changed": True, "content": content}


def cleanup_node(node):
    token = (CREDENTIALS / "node-cleanup" / "token").read_text().strip()
    ca = CREDENTIALS / "ca" / "ca.crt"
    connection = http.client.HTTPSConnection("admin.mgmt.internal.egon.top", 9446, timeout=15,
                                             context=ssl.create_default_context(cafile=ca))
    result = request(connection, "POST", "/cleanup", body={"node": node}, auth=token)
    if result != {"ok": True}:
        raise RuntimeError("relay did not confirm cleanup")
    return {"detail": "节点日志和本阶段缓存清理命令成功，释放量请核对节点磁盘指标", "changed": True,
            "content": {"node": node}}


def receipt(action, target, result, detail, source, signature):
    now = dt.datetime.now(dt.timezone.utc)
    connection = http.client.HTTPConnection("alertmanager.observability.svc.cluster.local", 9093, timeout=5)
    request(connection, "POST", "/api/v2/alerts", body=[{
        "labels": {"alertname": "Stage12SelfHealReceipt", "severity": "warning" if result == "failed" else "info",
                   "cluster": "pveprod-07-04", "env": source["labels"].get("env") or
                   ("test" if target.endswith("-test") else "prod" if target.endswith("-prod") else "platform"),
                   "component": "self-heal", "action": action, "instance": target, "result": result,
                   "receipt_id": signature[:16]},
        "annotations": {"summary": f"自愈处置 {action} · {target}", "description": detail},
        "startsAt": now.isoformat(), "endsAt": (now + dt.timedelta(minutes=3)).isoformat(),
    }])


OPERATIONS = {"evicted-pods": clear_evicted, "dlq-report": report_dlq, "node-cleanup": cleanup_node}


def handle(alert):
    if alert.get("status") not in {"firing", "resolved"}:
        raise ValueError("unknown alert status")
    chosen = choose_action(alert)
    if chosen is None:
        event("none", "none", "not-allowlisted")
        return
    action, target = chosen
    key = f"{action}.{target}"
    lifecycle = update_state(key, lambda entry: mark_incident(entry, alert))
    if alert["status"] == "resolved":
        event(action, target, lifecycle)
        return
    gate = update_state(key, reserve)
    if gate != "attempted":
        event(action, target, gate)
        return
    try:
        operation = OPERATIONS[action](target)
        if action == "dlq-report" and alert["labels"].get("queue"):
            expected = alert["labels"]
            if not any(item["queue"] == expected["queue"] and item["vhost"] == expected.get("vhost")
                       for item in operation["content"]):
                raise RuntimeError("triggering DLQ absent from fresh inventory")
    except (OSError, ValueError, RuntimeError, RequestError, http.client.HTTPException) as error:
        result = "failed"
        reason = type(error).__name__
        if isinstance(error, RequestError):
            reason = f"HTTP {error.status}"
        elif isinstance(error, RuntimeError):
            reason = {
                "fresh DLQ series unavailable": "120 秒内没有 DLQ 新鲜指标",
                "invalid DLQ count": "DLQ 数量无效",
                "triggering DLQ absent from fresh inventory": "触发队列未出现在新鲜指标清单",
                "relay did not confirm cleanup": "节点 relay 未确认执行结果",
            }.get(str(error), reason)
        detail = f"处置失败：{reason}，已审计并纳入熔断计数"
        content = {"error": type(error).__name__, "reason": reason}
        changed = True
    else:
        result = "success"
        detail, content, changed = operation["detail"], operation["content"], operation["changed"]
    signature = hashlib.sha256(json.dumps({"result": result, "content": content}, sort_keys=True).encode()).hexdigest()
    duplicate = update_state(key, lambda entry: finish(entry, result, signature))
    event(action, target, result, detail=detail, notification="unchanged" if duplicate or not changed else "changed")
    if duplicate or not changed:
        return
    try:
        receipt(action, target, result, detail, alert, signature)
    except (OSError, ValueError, RequestError, http.client.HTTPException):
        event(action, target, "receipt-failed")
    else:
        update_state(key, lambda entry: remember_receipt(entry, signature))


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path != "/alert":
            status = 404
        elif not hmac.compare_digest(self.headers.get("Authorization", "").encode(), self.server.auth):
            status = 403
        else:
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= MAX_REQUEST:
                    raise ValueError
                body = json.loads(self.rfile.read(length))
                alerts = body["alerts"]
                if not isinstance(alerts, list) or len(alerts) > 8:
                    raise ValueError
                for alert in alerts:
                    handle(alert)
            except (TypeError, KeyError, AttributeError, ValueError):
                status = 400
            except (OSError, RuntimeError, RequestError, http.client.HTTPException) as error:
                event("none", "none", "backend-error", error=type(error).__name__)
                status = 503
            else:
                status = 204
        self.send_response(status)
        if status != 204:
            self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        return


class Server(HTTPServer):
    def get_request(self):
        socket, address = super().get_request()
        socket.settimeout(4)
        try:
            return self.tls.wrap_socket(socket, server_side=True), address
        except OSError:
            socket.close()
            raise


def main():
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    if not 60 <= COOLDOWN <= 3600:
        raise SystemExit("Cooldown outside the approved range")
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    tls.load_cert_chain(CREDENTIALS / "tls" / "tls.crt", CREDENTIALS / "tls" / "tls.key")
    token = (CREDENTIALS / "auth" / "token").read_bytes().strip()
    if len(token) < 32:
        raise SystemExit("Self-heal authorization token is too short")
    with Server(("0.0.0.0", 8443), Handler) as server:
        server.tls, server.auth = tls, b"Bearer " + token
        server.serve_forever()


if __name__ == "__main__":
    main()
