#!/usr/bin/env python3
"""Expose bounded read-only Redis topology, capacity and activity metrics."""

import concurrent.futures
import socket
import ssl
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

CA = "/run/redis-ca/ca.crt"
AUTH = Path("/run/redis-auth")
NODES = tuple(
    (env, f"redis-{env}-{role}-{index}.redis-{env}-{role}-headless.data-{env}.svc.cluster.local")
    for env in ("test", "prod")
    for role in ("leader", "follower")
    for index in range(3)
)
MAX_RESP = 64 * 1024
METRICS = {
    "evicted_keys": ("redis_evicted_keys_total", "counter"),
    "keyspace_hits": ("redis_keyspace_hits_total", "counter"),
    "keyspace_misses": ("redis_keyspace_misses_total", "counter"),
    "used_memory": ("redis_memory_used_bytes", "gauge"),
    "used_memory_rss": ("redis_memory_used_rss_bytes", "gauge"),
    "maxmemory": ("redis_memory_max_bytes", "gauge"),
    "connected_clients": ("redis_connected_clients", "gauge"),
    "cluster_slots_assigned": ("redis_cluster_slots_assigned", "gauge"),
    "cluster_slots_ok": ("redis_cluster_slots_ok", "gauge"),
    "cluster_known_nodes": ("redis_cluster_known_nodes", "gauge"),
    "connected_slaves": ("redis_connected_slaves", "gauge"),
}


def request(connection, response, *arguments):
    wire = f"*{len(arguments)}\r\n".encode()
    for data in arguments:
        wire += f"${len(data)}\r\n".encode() + data + b"\r\n"
    connection.sendall(wire)
    meta = response.readline(MAX_RESP)
    if not meta.endswith(b"\r\n"):
        raise ValueError("redis reply is incomplete")
    if meta == b"+OK\r\n":
        return
    if not meta.startswith(b"$"):
        # In particular, never expose a Redis error that could contain request metadata.
        raise ValueError("redis did not return the expected reply type")
    length = int(meta[1:-2])
    if not 0 < length <= MAX_RESP:
        raise ValueError("redis reply exceeds configured read limit")
    payload = response.read(length + 2)
    if len(payload) != length + 2 or not payload.endswith(b"\r\n"):
        raise ValueError("redis bulk reply is incomplete")
    return payload[:-2].decode()


def observe(target, trust, auth):
    env, hostname = target
    labels = f'redis_cluster="redis-{env}",namespace="data-{env}",redis_node="{hostname.split(".")[0]}"'
    try:
        with socket.create_connection((hostname, 6379), timeout=2) as client:
            with trust.wrap_socket(client, server_hostname=hostname) as connection, connection.makefile("rb") as response:
                request(connection, response, b"AUTH", *auth[env])
                lines = (
                    request(connection, response, b"INFO", b"stats"),
                    request(connection, response, b"INFO", b"memory"),
                    request(connection, response, b"INFO", b"clients"),
                    request(connection, response, b"INFO", b"replication"),
                    request(connection, response, b"CLUSTER", b"INFO"),
                )
        fields = {}
        for body in lines:
            for line in body.splitlines():
                key, separator, value = line.partition(":")
                if separator:
                    fields[key] = value
        results = [("redis_up", 1)]
        if fields.get("cluster_state") in {"ok", "fail"}:
            results.append(("redis_cluster_state", int(fields["cluster_state"] == "ok")))
        results.extend((name, int(fields[key])) for key, (name, _) in METRICS.items()
                       if key in fields and fields[key].isdigit())
    except (OSError, UnicodeError, ValueError):
        results = [("redis_up", 0)]
    return [f'{name}{{{labels}}} {value}' for name, value in results]


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/-/ready":
            body = b"ready\n"
        elif self.path == "/metrics":
            declarations = ["# TYPE redis_up gauge", "# TYPE redis_cluster_state gauge"]
            declarations += [f"# TYPE {name} {kind}" for name, kind in METRICS.values()]
            with concurrent.futures.ThreadPoolExecutor(max_workers=6) as workers:
                for samples in workers.map(lambda target: observe(target, self.server.trust, self.server.auth), NODES):
                    declarations.extend(samples)
            body = ("\n".join(declarations) + "\n").encode()
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        return


class Listener(HTTPServer):
    def get_request(self):
        connection, peer = super().get_request()
        connection.settimeout(3)
        return connection, peer


def main():
    trust = ssl.create_default_context(cafile=CA)
    trust.minimum_version = ssl.TLSVersion.TLSv1_2
    auth = {env: tuple((AUTH / f"{env}_{key}").read_bytes() for key in ("username", "password"))
            for env in ("test", "prod")}
    if any(not value or len(value) > 4096 for pair in auth.values() for value in pair):
        raise SystemExit("Redis credential is missing or oversized")
    with Listener(("0.0.0.0", 9121), Handler) as listener:
        listener.trust = trust
        listener.auth = auth
        listener.serve_forever()


if __name__ == "__main__":
    main()
