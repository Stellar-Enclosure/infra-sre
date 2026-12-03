#!/usr/bin/env python3
import base64
import http.client
import json
import socket
import ssl
import subprocess
import sys
import time

host = "ingest.k8s.internal.egon.top"
vip = "172.22.92.201"
data = json.load(sys.stdin)
if data["host"] == "prodpve92":
    addresses = subprocess.check_output(["dig", "@172.22.92.11", "+time=2", "+tries=1", "+short", host, "A"],
                                        timeout=5, text=True).split()
else:
    addresses = [details[4][0] for details in socket.getaddrinfo(host, 443, socket.AF_INET, socket.SOCK_STREAM)]
if set(addresses) != {vip}:
    raise SystemExit("Unexpected Stage 12 ingest VIP")
context = ssl.create_default_context(cadata=data["ca"])
context.minimum_version = ssl.TLSVersion.TLSv1_2
connection = http.client.HTTPSConnection(host, timeout=8, context=context)
connection._create_connection = lambda address, *a, **kw: socket.create_connection((vip, address[1]), *a, **kw)
authorization = base64.b64encode(f"{data['username']}:{data['password']}".encode()).decode()
try:
    body = json.dumps({"streams": [{"stream": {"job": "stage12-ingest-gate", "host": data["host"]},
                                    "values": [[str(time.time_ns()), "stage12 ingest TLS and identity probe"]]}]}).encode()
    connection.request("POST", "/loki/api/v1/push", body, {
        "Content-Type": "application/json", "Authorization": f"Basic {authorization}"
    })
    response = connection.getresponse()
    if response.status != 204:
        raise SystemExit(f"Strict ingest probe received HTTP {response.status}")
    print("Verified authority, hostname, private CA and host-specific authorization (HTTP 204)")
finally:
    connection.close()
