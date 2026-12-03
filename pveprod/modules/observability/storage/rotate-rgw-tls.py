#!/usr/bin/env python3
"""Rotate only the approved RGW leaf with protected rollback material."""

import copy
import datetime as dt
import json
import os
import secrets
import socket
import ssl
import subprocess
import sys
import threading
import time
from pathlib import Path

import yaml


HOME = Path.home()
HOST = "s3.svc.internal.egon.top"
CA = HOME / ".cnpl-pki/root/ca.crt"
ISSUED = HOME / ".cnpl-pki/issued" / HOST
KUBE = ["kubectl", "--kubeconfig", str(HOME / ".kube/pveprod-07-04.conf")]
CONTEXT = ssl.create_default_context(cafile=str(CA))


def run(*args, data=None):
    result = subprocess.run(args, input=data, capture_output=True, timeout=35)
    if result.returncode:
        raise RuntimeError("Controlled operation failed: " + args[0])
    return result.stdout


def ceph(*args, data=None):
    return run("sudo", "-n", "ceph", *args, data=data)


def health():
    status = json.loads(ceph("status", "-f", "json"))
    assert status["fsid"] == "15168de2-e8b0-11f1-ad19-bc2411da042e"
    assert status["health"]["status"] == "HEALTH_OK"
    assert status["monmap"]["num_mons"] == status["osdmap"]["num_up_osds"] == 3
    assert status["osdmap"]["num_in_osds"] == 3
    assert status["pgmap"]["pgs_by_state"] == [{"state_name": "active+clean", "count": 88}]


def leaf():
    with socket.create_connection((HOST, 443), timeout=2) as peer:
        with CONTEXT.wrap_socket(peer, server_hostname=HOST) as channel:
            channel.sendall(b"GET / HTTP/1.0\r\nHost: " + HOST.encode() + b"\r\n\r\n")
            assert channel.recv(128).startswith(b"HTTP/1.1 200")
            return ssl.DER_cert_to_PEM_cert(channel.getpeercert(binary_form=True)).encode()


def public_key(cert):
    return run("openssl", "x509", "-pubkey", "-noout", data=cert)


def serial(cert):
    return run("openssl", "x509", "-serial", "-noout", data=cert).decode().strip().split("=", 1)[1]


def private_write(path, content):
    with path.open("xb") as output:
        output.write(content)
    path.chmod(0o600)


def wait_leaf(expected, seconds):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        try:
            if leaf() == expected:
                return
        except (OSError, AssertionError):
            pass
        time.sleep(0.5)
    raise RuntimeError("Expected RGW certificate did not become ready")


def main():
    os.umask(0o077)
    assert os.uname().nodename.split(".")[0] == "admin"
    assert sys.argv[1:] == ["--approved-rgw-leaf-rotation"]
    assert run(*KUBE, "get", "ns", "kube-system", "-o", "jsonpath={.metadata.uid}").decode() == "d0273516-a649-4372-8292-01e7b69f9b79"
    health()
    backups = json.loads(run(*KUBE, "get", "backups.postgresql.cnpg.io", "-A", "-o", "json"))
    assert all(item["status"].get("phase") not in {"running", "started", "pending"} for item in backups["items"])
    spec, = yaml.safe_load_all(ceph("orch", "ls", "--service_name", "rgw.business-files", "--export"))
    assert spec["service_type"] == "rgw" and spec["placement"]["hosts"] == ["storage02"]
    daemons = json.loads(ceph("orch", "ps", "--daemon_type", "rgw", "--format", "json"))
    daemon, = daemons
    assert daemon["hostname"] == "storage02" and daemon["status_desc"] == "running"
    old = leaf()
    assert public_key(old) == run("openssl", "pkey", "-pubout", "-in", str(ISSUED / "server.key"))
    private = HOME / ".cnpl-secrets" / ("rgw-tls-rotation-" + dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
    private.mkdir(mode=0o700)
    original = private / "previous"
    original.mkdir(mode=0o700)
    for path in ISSUED.iterdir():
        if path.is_file() and not path.is_symlink():
            private_write(original / path.name, path.read_bytes())
    private_write(private / "previous-service.yaml", yaml.safe_dump(spec).encode())
    config = original / "openssl.cnf"
    run("openssl", "genrsa", "-out", str(private / "server.key"), "2048")
    run("openssl", "req", "-new", "-key", str(private / "server.key"), "-config", str(config), "-out", str(private / "server.csr"))
    run("openssl", "x509", "-req", "-in", str(private / "server.csr"), "-CA", str(CA), "-CAkey", str(CA.with_suffix(".key")),
        "-set_serial", "0x" + secrets.token_hex(20), "-out", str(private / "server.crt"), "-days", "825", "-sha256",
        "-extensions", "v3_req", "-extfile", str(config))
    run("openssl", "verify", "-CAfile", str(CA), "-purpose", "sslserver", "-verify_hostname", HOST, str(private / "server.crt"))
    new = (private / "server.crt").read_bytes()
    assert public_key(new) != public_key(old)
    private_write(private / "fullchain.crt", new + CA.read_bytes())
    candidate = copy.deepcopy(spec)
    candidate["spec"]["rgw_frontend_ssl_certificate"] = (private / "server.key").read_text() + (private / "fullchain.crt").read_text()
    private_write(private / "replacement-service.yaml", yaml.safe_dump(candidate).encode())
    samples = []
    stop = threading.Event()

    def monitor():
        while not stop.is_set():
            now = time.monotonic()
            try:
                good = leaf() in {old, new}
            except (OSError, AssertionError):
                good = False
            samples.append((now, good))
            stop.wait(0.25)

    worker = threading.Thread(target=monitor)
    worker.start()
    time.sleep(1)
    try:
        ceph("orch", "apply", "-i", "-", data=yaml.safe_dump(candidate).encode())
        ceph("orch", "daemon", "reconfig", daemon["daemon_name"])
        ceph("orch", "daemon", "restart", daemon["daemon_name"], "--force")
        wait_leaf(new, 150)
        health()
        for name in ("server.key", "server.crt", "server.csr", "fullchain.crt"):
            temporary = ISSUED / (".rotate-" + secrets.token_hex(8))
            private_write(temporary, (private / name).read_bytes())
            temporary.replace(ISSUED / name)
    except BaseException:
        ceph("orch", "apply", "-i", "-", data=yaml.safe_dump(spec).encode())
        ceph("orch", "daemon", "reconfig", daemon["daemon_name"])
        ceph("orch", "daemon", "restart", daemon["daemon_name"], "--force")
        wait_leaf(old, 150)
        raise RuntimeError("RGW leaf rotation reverted to protected original material") from None
    finally:
        stop.set()
        worker.join()
    failed = [stamp for stamp, good in samples if not good]
    recovered = next((stamp for stamp, good in samples if good and failed and stamp > failed[-1]), None)
    evidence = {"newSerial": serial(new), "publicKeyChanged": True, "strictTls": True,
                "failedProbes": len(failed), "totalProbes": len(samples),
                "unavailableSeconds": round(recovered - failed[0], 3) if failed and recovered else 0,
                "protectedRecoveryDirectory": str(private), "existingCrlWorkflow": False}
    (private / "verification.json").write_text(json.dumps(evidence, indent=2) + "\n")
    print(json.dumps(evidence), flush=True)


if __name__ == "__main__":
    try:
        main()
    except BaseException as error:
        print("RGW leaf rotation stopped: " + type(error).__name__, file=sys.stderr)
        sys.exit(1)
