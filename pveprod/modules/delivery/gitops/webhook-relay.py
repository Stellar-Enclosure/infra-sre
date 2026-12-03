#!/usr/bin/env python3
"""Forward the GitLab Demo push hook to Argo CD over two verified TLS hops."""

import hmac
import http.client
import json
import os
import re
import ssl
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

CREDENTIALS = Path(os.environ["CREDENTIALS_DIRECTORY"])
TOKEN = (CREDENTIALS / "token").read_text().strip()
ARGO = "argocd.k8s.internal.egon.top"
PROJECT = "root/baseline-gitops"
MAX_BYTES = 2 * 1024 * 1024


class Relay(BaseHTTPRequestHandler):
    def log_message(self, *_):
        return

    def do_GET(self):
        self.send_error(405)

    def do_POST(self):
        self.connection.settimeout(8)
        if self.client_address[0] != "172.22.92.13":
            self.send_error(403)
            return
        if self.path != "/api/webhook":
            self.send_error(404)
            return
        if not hmac.compare_digest(self.headers.get("X-Gitlab-Token", ""), TOKEN):
            self.send_error(403)
            return
        try:
            content_length = int(self.headers["Content-Length"])
            if not 0 < content_length <= MAX_BYTES:
                self.send_error(413)
                return
            content = self.rfile.read(content_length)
            event = json.loads(content)
            assert self.headers.get("X-Gitlab-Event") == "Push Hook"
            assert event["project"]["path_with_namespace"] == PROJECT
            assert event["ref"] == "refs/heads/main"
            commit = event["after"]
            assert re.fullmatch(r"[a-f0-9]{40}", commit) and commit != "0" * 40
        except (AssertionError, KeyError, TypeError, ValueError):
            self.send_error(400)
            return

        headers = {
            "Content-Type": "application/json", "X-Gitlab-Event": "Push Hook",
            "X-Gitlab-Token": TOKEN,
        }
        upstream = http.client.HTTPSConnection(ARGO, context=ssl.create_default_context(), timeout=12)
        try:
            upstream.request("POST", "/api/webhook", body=content, headers=headers)
            response = upstream.getresponse()
            accepted = 200 <= response.status < 300
            print(f"GitOps push commit={commit} argo_http={response.status}", flush=True)
            self.send_response(200 if accepted else 502)
            self.end_headers()
        except (OSError, http.client.HTTPException) as error:
            print(f"Argo webhook delivery failed commit={commit} error={type(error).__name__}", flush=True)
            self.send_error(502)
        finally:
            upstream.close()


server = ThreadingHTTPServer(("172.22.92.15", 9443), Relay)
context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
context.minimum_version = ssl.TLSVersion.TLSv1_2
context.load_cert_chain(CREDENTIALS / "cert", CREDENTIALS / "key")
server.socket = context.wrap_socket(server.socket, server_side=True)
server.serve_forever()
