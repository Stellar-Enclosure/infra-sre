#!/usr/bin/env python3
"""Read-only node-local metrics bridge for the Stage 12 Alloy client."""

import http.client
import os
import socket
import ssl
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

TIMEOUT = 6
MAX_BODY = 16 * 1024 * 1024
APISERVER_INPUT_LIMIT = 32 * 1024 * 1024
CLIENT = "stage12-alloy-cluster-metrics"
CONTROLS = {2381, 6443, 10257, 10259}
CONTROL_TLS = {6443, 10257, 10259}
APISERVER_FAMILIES = {
    b"apiserver_request_total", b"apiserver_request_duration_seconds_count",
    b"apiserver_request_duration_seconds_sum", b"apiserver_current_inflight_requests",
    b"apiserver_storage_objects", b"apiserver_flowcontrol_rejected_requests_total",
    b"apiserver_admission_webhook_rejection_count", b"apiserver_request_duration_seconds",
}


ENVOY_FAMILIES = {
    b"envoy_server_live", b"envoy_server_state", b"envoy_server_uptime",
    b"envoy_cilium_access_denied", b"envoy_cilium_npds_control_plane_connected_state",
    b"envoy_listener_downstream_cx_active", b"envoy_listener_downstream_cx_total",
    b"envoy_http_downstream_rq_total", b"envoy_http_downstream_rq_xx",
    b"envoy_cluster_upstream_rq_total", b"envoy_cluster_upstream_rq_xx",
    b"envoy_cluster_upstream_rq_timeout",
}


def ssl_client(path):
    context = ssl.create_default_context(cafile=path)
    # These kubeadm ports use volatile issuer chains. Accept only the exact
    # pinned and name-validated leaf obtained on the authenticated node.
    context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context


class LocalAPIConnection(http.client.HTTPSConnection):
    def connect(self):
        peer = socket.create_connection(("127.0.0.1", self.port), self.timeout)
        try:
            self.sock = self._context.wrap_socket(peer, server_hostname=self.host)
        except OSError:
            peer.close()
            raise


def filter_metrics(body, families):
    result = []
    for line in body.splitlines(keepends=True):
        if line.startswith((b"# HELP ", b"# TYPE ")):
            parts = line.split(None, 3)
            include = len(parts) >= 3 and parts[2] in families
        elif line.startswith(b"#"):
            include = False
        else:
            include = line.split(b"{", 1)[0].split(b" ", 1)[0] in families
        if include:
            result.append(line)
    return b"".join(result)


def ceph_manager_metrics(body):
    # Standby managers serve an HTML discovery page with HTTP 200. Keep that
    # healthy endpoint observable while passing through only the active metrics.
    active = any(line.startswith(b"ceph_") for line in body.splitlines())
    role = (b"# HELP cnpl_ceph_mgr_active Whether this local manager serves Ceph cluster metrics.\n"
            b"# TYPE cnpl_ceph_mgr_active gauge\n"
            b"cnpl_ceph_mgr_active " + (b"1\n" if active else b"0\n"))
    return (body.rstrip() + b"\n" if active else b"") + role


class Relay(ThreadingHTTPServer):
    def get_request(self):
        connection, peer = super().get_request()
        connection.settimeout(TIMEOUT)
        try:
            return self.ssl_context.wrap_socket(connection, server_side=True), peer
        except OSError:
            connection.close()
            raise


class Metrics(BaseHTTPRequestHandler):
    def do_GET(self):
        client_subject = self.connection.getpeercert().get("subject", ())
        common_names = [value for group in client_subject for key, value in group if key == "commonName"]
        if common_names != [CLIENT]:
            self.send_error(403)
            return
        target = self.server.targets.get(self.path)
        if target is None:
            self.send_error(404)
            return
        port, context = target
        headers = {"Accept": "text/plain; version=0.0.4"}
        if context:
            auth = self.headers.get("Authorization", "")
            if not auth.startswith("Bearer ") or len(auth) > 8192:
                self.send_error(401)
                return
            headers["Authorization"] = auth
            if port == 6443:
                upstream = LocalAPIConnection("kubernetes.default.svc", port, timeout=TIMEOUT, context=context)
            elif port == 9120:
                upstream = LocalAPIConnection("stage12-metallb-speaker.svc.internal.egon.top", port,
                                              timeout=TIMEOUT, context=context)
            else:
                upstream = http.client.HTTPSConnection("127.0.0.1", port, timeout=TIMEOUT, context=context)
        else:
            upstream = http.client.HTTPConnection("127.0.0.1", port, timeout=TIMEOUT)
        try:
            upstream.request("GET", "/metrics", headers=headers)
            response = upstream.getresponse()
            status, content_type = response.status, response.headers.get("Content-Type", "text/plain")
            if status != 200:
                self.send_error(status)
                return
            input_limit = APISERVER_INPUT_LIMIT if port == 6443 else MAX_BODY
            body = response.read(input_limit + 1)
            if len(body) > input_limit:
                self.send_error(502)
                return
            if port == 6443:
                body = filter_metrics(body, APISERVER_FAMILIES)
            elif port == 9964:
                body = filter_metrics(body, ENVOY_FAMILIES)
            elif port == 9283:
                body = ceph_manager_metrics(body)
                content_type = "text/plain; version=0.0.4"
            if len(body) > MAX_BODY:
                self.send_error(502)
                return
        except (OSError, http.client.HTTPException):
            self.send_error(502)
            return
        finally:
            upstream.close()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        # No forwarded bearer tokens or client-supplied request paths enter logs.
        return


def main():
    node, bind = sys.argv[1:]
    credentials = Path(os.environ["CREDENTIALS_DIRECTORY"])
    ports = {9962, 9963, 9964, 9965}
    if node.startswith("cp"):
        ports |= CONTROLS
    if node in {"infra01", "infra02"}:
        ports.add(9120)
    if node.startswith("storage"):
        ports.add(9926)
        if node in {"storage01", "storage02"}:
            ports.add(9283)
    server_tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_tls.minimum_version = ssl.TLSVersion.TLSv1_2
    server_tls.verify_mode = ssl.CERT_REQUIRED
    server_tls.load_cert_chain(credentials / "tls.crt", credentials / "tls.key")
    server_tls.load_verify_locations(cafile=credentials / "ca.crt")
    with Relay((bind, 19442), Metrics) as server:
        server.ssl_context = server_tls
        server.targets = {}
        for port in ports:
            context = None
            if port == 6443:
                context = ssl.create_default_context(cafile=credentials / "kube-ca.crt")
            elif port == 9120:
                context = ssl.create_default_context(cafile=credentials / "ca.crt")
            elif port in CONTROL_TLS:
                context = ssl_client(credentials / f"peer-{port}.crt")
            server.targets[f"/metrics/{port}"] = port, context
        server.serve_forever()


if __name__ == "__main__":
    main()
