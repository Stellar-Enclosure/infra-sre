#!/usr/bin/env python3
"""Validate private Headlamp access and Hubble root credentials from admin."""

import base64
import json
import subprocess
import sys
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

HOST = "console.k8s.internal.egon.top"
PRIVATE = "172.22.92.1"
PUBLIC = "125.94.244.47"


class HubbleDocument(HTMLParser):
    def __init__(self):
        super().__init__()
        self.base = None
        self.scripts = []
        self.styles = []

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        if tag == "base":
            self.base = fields.get("href")
        elif tag == "script" and fields.get("src"):
            self.scripts.append(fields["src"])
        elif tag == "link" and fields.get("rel") == "stylesheet" and fields.get("href"):
            self.styles.append(fields["href"])


def request(address, path, expected, password=None, *, payload=None, content_type=None):
    curl_config = ""
    if password is not None:
        basic = base64.b64encode(f"root:{password}".encode()).decode("ascii")
        curl_config = f'header = "Authorization: Basic {basic}"\n'
    if payload is not None:
        body = json.dumps(json.dumps(payload), ensure_ascii=True)
        curl_config += f'header = "Content-Type: application/json"\ndata = {body}\n'
    result = subprocess.run(
        ["curl", "--config", "-", "--noproxy", "*", "--silent", "--show-error", "--max-time", "15",
         "--resolve", f"{HOST}:443:{address}", "--write-out", "\n%{http_code}\n%{content_type}",
         f"https://{HOST}{path}"],
        input=curl_config, capture_output=True, text=True, check=True,
    )
    body, status, mime = result.stdout.rsplit("\n", 2)
    allowed_status = (expected,) if isinstance(expected, int) else expected
    if int(status) not in allowed_status:
        raise ValueError(f"{address} {path} returned HTTP {status}, expected {expected}.")
    if content_type and content_type not in mime.lower():
        raise ValueError(f"{address} {path} returned {mime}, expected {content_type}.")
    return body


def verify_hubble(address, password):
    request(address, "/hubble/", 401)
    document = HubbleDocument()
    document.feed(request(address, "/hubble/", 200, password, content_type="text/html"))
    if document.base != "/hubble/" or not document.scripts or not document.styles:
        raise ValueError(f"{address} Hubble is missing its /hubble/ base URL or frontend assets.")
    for assets, mime in ((document.scripts, "javascript"), (document.styles, "text/css")):
        for asset in assets:
            url = urlsplit(urljoin(f"https://{HOST}{document.base}", asset))
            if url.netloc != HOST or not url.path.startswith(document.base):
                raise ValueError("Hubble linked to a frontend asset outside its authenticated path.")
            request(address, url.path, 200, password, content_type=mime)


def verify_headlamp(address):
    request(address, "/dashboard/c/main/token", 302)
    request(address, "/dashboard/", 200, content_type="text/html")
    request(address, "/dashboard/c/main/nodes", 200, content_type="text/html")
    request(address, "/dashboard/clusters/main/apis/authorization.k8s.io/v1/selfsubjectrulesreviews",
            201, payload={"spec": {"namespace": "default"}})
    nodes = json.loads(request(address, "/dashboard/clusters/main/api/v1/nodes", 200))
    if nodes.get("kind") != "NodeList" or len(nodes["items"]) != 10:
        raise ValueError("Headlamp did not return the ten nodes through its read-only proxy identity.")
    request(address, "/dashboard/clusters/main/api/v1/namespaces/kube-system/secrets", 403)
    request(address, "/dashboard/clusters/main/apis/metrics.k8s.io/v1beta1/nodes", (200, 404))


def main():
    password = sys.stdin.read().removesuffix("\n")
    if not password or "\n" in password or "\r" in password:
        raise ValueError("Supply the console root password on stdin.")

    for path in ("/dashboard/", "/dashboard/c/main/nodes", "/dashboard/clusters/main/api/v1/nodes", "/hubble/"):
        request(PUBLIC, path, 403)
        request(PUBLIC, path, 403, password)

    verify_headlamp(PRIVATE)
    verify_hubble(PRIVATE, password)
    print("Headlamp 浏览器权限检查、十节点读取、Secret 拒绝及 Hubble 登录和前端资源检查均通过。")


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as exc:
        sys.exit(f"HTTPS probe failed with curl exit code {exc.returncode}.")
    except (ValueError, KeyError) as exc:
        sys.exit(str(exc))
