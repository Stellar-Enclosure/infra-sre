#!/usr/bin/env python3
"""Receive Alertmanager heartbeats and alert independently from the admin VM."""

import hmac
import http.client
import json
import logging
import os
import ssl
import tempfile
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from telegram import CHAT, TOKEN, validate
from tls_probes import metric_lines, monitor_tls


TIMEOUT = 5
INTERVAL = 30
HEARTBEAT_DEADLINE = 180
MAX_BODY = 65536
TELEGRAM_RETRY = 60


@dataclass(frozen=True)
class Target:
    name: str
    url: str
    ca_file: str | None = None

    def status(self):
        url = urlsplit(self.url)
        ca = ssl.create_default_context(cafile=self.ca_file)
        connection = http.client.HTTPSConnection(url.hostname, url.port, timeout=TIMEOUT, context=ca)
        try:
            connection.request("GET", url.path)
            return connection.getresponse().status
        finally:
            connection.close()


def write_state(path, data):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as temporary:
        staged = Path(temporary.name)
        try:
            json.dump(data, temporary)
            temporary.flush()
            os.fsync(temporary.fileno())
            staged.replace(path)
        finally:
            staged.unlink(missing_ok=True)


class Heartbeats:
    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        if path.exists():
            self.last = float(json.loads(path.read_text()))
        else:
            self.record()

    def record(self):
        with self.lock:
            now = time.time()
            write_state(self.path, now)
            self.last = now

    def age(self):
        with self.lock:
            return max(0, time.time() - self.last)


class WatchdogReceiver(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(TIMEOUT)
        super().setup()

    def do_POST(self):
        if self.path != "/watchdog":
            status = 404
        elif not hmac.compare_digest(self.headers.get("Authorization", "").encode(), self.server.authorization):
            status = 403
        else:
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= MAX_BODY:
                    raise ValueError
                event = json.loads(self.rfile.read(length))
                valid = event["status"] == "firing" and any(
                    alert["status"] == "firing" and alert["labels"]["alertname"] == "Watchdog"
                    for alert in event["alerts"]
                )
                if not valid:
                    raise ValueError
                self.server.heartbeats.record()
            except (ValueError, TypeError, KeyError, AttributeError, UnicodeError):
                status = 400
            except OSError:
                logging.error("Could not persist Watchdog heartbeat")
                status = 503
            else:
                status = 204
        self.send_response(status)
        if status != 204:
            self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        return


class Receiver(HTTPServer):
    def get_request(self):
        socket, address = super().get_request()
        socket.settimeout(TIMEOUT)
        try:
            return self.tls.wrap_socket(socket, server_side=True), address
        except OSError:
            socket.close()
            raise


class MetricsReceiver(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(TIMEOUT)
        super().setup()

    def do_GET(self):
        if self.path != "/metrics":
            self.send_error(404)
            return
        age = self.server.heartbeats.age()
        lines = ["# TYPE cnpl_watchdog_heartbeat_age_seconds gauge",
                 f"cnpl_watchdog_heartbeat_age_seconds {age:.3f}",
                 "# TYPE cnpl_watchdog_probe_success gauge"]
        lines.extend(f"cnpl_watchdog_probe_success{{target={json.dumps(name)}}} {int(result[0])}"
                     for name, result in self.server.results.items())
        lines.append("# TYPE cnpl_watchdog_probe_http_status gauge")
        lines.extend(f"cnpl_watchdog_probe_http_status{{target={json.dumps(name)}}} {status}"
                     for name, status in self.server.http_status.items())
        lines.extend(metric_lines(self.server.tls_results))
        body = ("\n".join(lines) + "\n").encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        return


def send_telegram(values, message):
    connection = http.client.HTTPSConnection("api.telegram.org", timeout=TIMEOUT)
    try:
        payload = json.dumps({"chat_id": values[CHAT], "text": message})
        connection.request("POST", f"/bot{values[TOKEN]}/sendMessage", payload,
                           {"Content-Type": "application/json"})
        response = connection.getresponse()
        if response.status == 200 and json.load(response).get("ok") is True:
            return True
        logging.error("Telegram sendMessage rejected with HTTP %s", response.status)
    except (OSError, ValueError, http.client.HTTPException) as error:
        logging.error("Telegram sendMessage failed (%s)", type(error).__name__)
    finally:
        connection.close()
    return False


def observe(targets, heartbeats, http_status):
    age = int(heartbeats.age())
    results = {"Watchdog": (age <= HEARTBEAT_DEADLINE, f"距上次心跳 {age} 秒")}
    for target in targets:
        try:
            status = target.status()
            results[target.name] = (status == 200, f"HTTP {status}")
            http_status[target.name] = status
        except (OSError, ValueError, http.client.HTTPException) as error:
            results[target.name] = (False, type(error).__name__)
    return results


def monitor(targets, heartbeats, state_path, values, metrics):
    notified = json.loads(state_path.read_text()) if state_path.exists() else {}
    retry_after = {}
    while True:
        started = time.monotonic()
        http_status = {}
        metrics.results = observe(targets, heartbeats, http_status)
        metrics.http_status = http_status
        for source, (healthy, detail) in metrics.results.items():
            if notified.get(source, True) == healthy or time.monotonic() < retry_after.get(source, 0):
                continue
            status = "恢复" if healthy else "告警"
            if send_telegram(values, f"[PVE 观测 {status}] admin · {source}\n{detail}"):
                notified[source] = healthy
                write_state(state_path, notified)
                logging.info("Telegram notification accepted for %s (%s)", source, status)
            else:
                retry_after[source] = time.monotonic() + TELEGRAM_RETRY
        time.sleep(max(1, INTERVAL - (time.monotonic() - started)))


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    credentials = Path(os.environ["CREDENTIALS_DIRECTORY"])
    state = Path(os.environ["STATE_DIRECTORY"])
    values = validate(dict(line.split("=", 1) for line in
                           (credentials / "telegram-alert.env").read_text().splitlines()))
    token = (credentials / "watchdog.token").read_bytes().strip()
    if len(token) < 32:
        raise SystemExit("Watchdog authorization token is too short")
    heartbeats = Heartbeats(state / "heartbeat.json")
    targets = (
        Target("PVE", "https://ProdPVE92:8006/", str(credentials / "pve-ca.pem")),
        Target("Kubernetes API", "https://172.22.92.100:6443/livez", str(credentials / "kube-ca.pem")),
        Target("RGW", "https://s3.svc.internal.egon.top/"),
        Target("GitLab", "https://gitlab.svc.internal.egon.top/users/sign_in"),
        Target("Harbor", "https://harbor.k8s.internal.egon.top/api/v2.0/health"),
        Target("Grafana", "https://grafana.k8s.internal.egon.top/api/health"),
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(credentials / "tls.crt", credentials / "tls.key")
    with Receiver(("172.22.92.15", 9444), WatchdogReceiver) as server, \
         HTTPServer(("127.0.0.1", 9445), MetricsReceiver) as metrics:
        server.tls = context
        server.authorization = b"Bearer " + token
        metrics.heartbeats = server.heartbeats = heartbeats
        metrics.results = {}
        metrics.http_status = {}
        metrics.tls_results = {}
        threading.Thread(target=monitor_tls, args=(metrics, credentials / "kube-ca.pem"), daemon=True).start()
        threading.Thread(target=server.serve_forever, daemon=True).start()
        threading.Thread(target=metrics.serve_forever, daemon=True).start()
        monitor(targets, heartbeats, state / "notifications.json", values, metrics)


if __name__ == "__main__":
    main()
