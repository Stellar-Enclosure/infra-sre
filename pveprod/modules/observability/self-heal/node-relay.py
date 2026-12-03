#!/usr/bin/env python3
"""Relay an authenticated cleanup request to one allowlisted node SSH key."""

import hmac
import json
import logging
import os
import ssl
import subprocess
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path


NODES = {"infra01": "172.22.92.104", "infra02": "172.22.92.105",
         "worker01": "172.22.92.109", "worker02": "172.22.92.110"}


def cleanup(credentials, address):
    args = ["/usr/bin/ssh", "-F", "/dev/null", "-T", "-i", str(credentials / "node-key"),
            "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes", "-o", "ConnectTimeout=4",
            "-o", "StrictHostKeyChecking=yes", "-o", f"UserKnownHostsFile={credentials / 'known_hosts'}",
            f"ops@{address}", "cnpl-stage12-cleanup"]
    return subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, timeout=12, check=False).returncode == 0


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        body = b""
        if self.path != "/cleanup":
            status = 404
        elif not hmac.compare_digest(self.headers.get("Authorization", "").encode(), self.server.auth):
            status = 403
        else:
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 256:
                    raise ValueError
                node = json.loads(self.rfile.read(length))["node"]
                address = NODES[node]
            except (ValueError, TypeError, KeyError):
                status = 400
            else:
                try:
                    ok = cleanup(self.server.credentials, address)
                except (subprocess.TimeoutExpired, OSError):
                    ok = False
                status = 200 if ok else 503
                logging.info("cleanup target=%s HTTP %s", node, status)
                body = json.dumps({"ok": ok}).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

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
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    credentials = Path(os.environ["CREDENTIALS_DIRECTORY"])
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(credentials / "tls.crt", credentials / "tls.key")
    token = (credentials / "token").read_bytes().strip()
    if len(token) < 32:
        raise SystemExit("Cleanup relay authorization token is too short")
    with Server(("172.22.92.15", 9446), Handler) as server:
        server.tls, server.credentials, server.auth = context, credentials, b"Bearer " + token
        server.serve_forever()


if __name__ == "__main__":
    main()
