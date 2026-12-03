#!/usr/bin/env python3
"""Rotate the shared Baseline leaf in place while checking both HTTPS listeners."""

import argparse
import base64
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import getpass
import http.client
import json
import os
from pathlib import Path
import secrets
import signal
import socket
import ssl
import stat
import subprocess
import tempfile
import threading
import time
from urllib.parse import urlencode
from urllib.request import urlopen


HOME = Path.home()
PRIVATE = HOME / ".cnpl-secrets/stage13-security"
CA = HOME / ".cnpl-pki/root/ca.crt"
CA_KEY = CA.with_suffix(".key")
CLUSTER_UID = "d0273516-a649-4372-8292-01e7b69f9b79"
KUBE = ("kubectl", "--kubeconfig", str(HOME / ".kube/pveprod-07-04.conf"), "--request-timeout=12s")
WATCHDOG = "cnpl-stage12-watchdog.service"
WATCHDOG_SOURCE = Path("/usr/local/libexec/cnpl-stage12-watchdog/tls_probes.py")
TARGET = ("-n", "cnpl-0801")
SECRET = "stage11-baseline-tls"
VIP = "172.22.92.201"
HOSTS = tuple(f"baseline-{env}.k8s.internal.egon.top" for env in ("test", "prod"))
PROMETHEUS = "https://prometheus.k8s.internal.egon.top"
EXPECTED_SANS = {f"DNS:{host}" for host in HOSTS} | {f"IP Address:{VIP}"}


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def output(*args, data=None, title=None):
    result = subprocess.run(args, input=data, capture_output=True, timeout=30)
    if result.returncode:
        raise RuntimeError(f"{title or args[0]} failed (exit {result.returncode})")
    return result.stdout


def log(event, **record):
    print(json.dumps({"time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                      "event": event, **record}, sort_keys=True), flush=True)


def kube(*args, data=None):
    return output(*KUBE, *args, data=data, title=f"kubectl {args[len(TARGET)] if args[:len(TARGET)] == TARGET else args[0]}")


def get(*args):
    return json.loads(kube("get", *args, "-o", "json"))


def secret():
    obj = get(*TARGET, "secret", SECRET)
    check(obj["type"] == "kubernetes.io/tls" and set(obj["data"]) == {"tls.crt", "tls.key"}
          and not obj.get("immutable") and not obj["metadata"].get("ownerReferences"),
          "Unexpected Baseline TLS Secret form")
    return obj


def patch_tls(current, data, preview=False):
    ops = [{"op": "test", "path": f"/metadata/{field}", "value": current["metadata"][field]}
           for field in ("uid", "resourceVersion")]
    ops.extend({"op": "replace", "path": f"/data/{key}", "value": value} for key, value in data.items())
    preview_args = ("--dry-run=server",) if preview else ()
    kube(*TARGET, "patch", "secret", SECRET, "--type=json", "--patch-file=/dev/stdin", "-o", "name",
         *preview_args, data=json.dumps(ops).encode())


def checked_private_file(path, mode):
    metadata = path.lstat()
    check(stat.S_ISREG(metadata.st_mode) and metadata.st_uid == os.getuid() and
          stat.S_IMODE(metadata.st_mode) == mode, "Unsafe private key ownership or permissions")


def preflight():
    check(socket.gethostname().split(".")[0] == "admin" and getpass.getuser() == "ops", "Run on admin as ops")
    check(get("ns", "kube-system")["metadata"]["uid"] == CLUSTER_UID, "Unexpected cluster")
    checked_private_file(CA_KEY, 0o400)
    gateway = get(*TARGET, "gateway", "internal")
    check(gateway["spec"]["gatewayClassName"] == "cnpl-internal" and
          {address["value"] for address in gateway["status"]["addresses"]} == {VIP}, "Unexpected Gateway")
    gateways = get("gateway", "-A")["items"]
    references = set()
    for item in gateways:
        for listener in item["spec"]["listeners"]:
            for ref in listener.get("tls", {}).get("certificateRefs", []):
                if ref["name"] == SECRET and ref.get("namespace", item["metadata"]["namespace"]) == "cnpl-0801":
                    references.add((item["metadata"]["namespace"], item["metadata"]["name"],
                                    listener.get("hostname"), listener["name"], listener["port"], listener["protocol"]))
    expected = {("cnpl-0801", "internal", host, f"{host.split('.')[0]}-https", 443, "HTTPS") for host in HOSTS}
    check(references == expected, "The TLS Secret is not exclusively referenced by both Baseline HTTPS listeners")
    for host in HOSTS:
        resolved = {result[4][0] for result in socket.getaddrinfo(host, 443, family=socket.AF_INET)}
        check(resolved == {VIP}, f"Unexpected DNS destination for {host}")


def serial_id(serial):
    return f"{int(serial, 16):X}"


def certificate_metadata(cert):
    serial, expires = output("openssl", "x509", "-in", str(cert), "-noout", "-serial", "-enddate").decode().splitlines()
    extension = output("openssl", "x509", "-in", str(cert), "-noout", "-ext", "subjectAltName").decode().splitlines()
    names = {san.strip() for san in ",".join(extension[1:]).split(",")}
    check(names == EXPECTED_SANS, "Certificate SAN set differs from the registered Baseline listener names/VIP")
    for host in HOSTS:
        output("openssl", "verify", "-CAfile", str(CA), "-purpose", "sslserver", "-verify_hostname", host, str(cert))
    output("openssl", "verify", "-CAfile", str(CA), "-purpose", "sslserver", "-verify_ip", VIP, str(cert))
    return serial_id(serial.split("=", 1)[1]), ssl.cert_time_to_seconds(expires.split("=", 1)[1])


def issue(directory):
    conf, key, cert, csr = (directory / name for name in ("leaf.cnf", "leaf.key", "leaf.crt", "leaf.csr"))
    conf.write_text(
        "[req]\ndistinguished_name=subject\nprompt=no\n[subject]\nC=CN\nO=CNPL Homelab\n"
        f"CN={HOSTS[0]}\n[leaf]\nbasicConstraints=critical,CA:FALSE\n"
        "keyUsage=critical,digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\n"
        "authorityKeyIdentifier=keyid,issuer\nsubjectKeyIdentifier=hash\n"
        f"subjectAltName=DNS:{HOSTS[0]},IP:{VIP},DNS:{HOSTS[1]}\n"
    )
    output("openssl", "req", "-new", "-newkey", "rsa:2048", "-nodes", "-config", str(conf),
           "-keyout", str(key), "-out", str(csr), title="leaf key and CSR generation")
    output("openssl", "x509", "-req", "-sha256", "-in", str(csr), "-CA", str(CA), "-CAkey", str(CA_KEY),
           "-set_serial", "0x" + secrets.token_hex(16), "-days", "825", "-extfile", str(conf),
           "-extensions", "leaf", "-out", str(cert), title="leaf signing")
    checked_private_file(key, 0o600)
    check(output("openssl", "x509", "-in", str(cert), "-pubkey", "-noout") ==
          output("openssl", "pkey", "-in", str(key), "-pubout"), "New certificate and key do not match")
    data = {"tls.crt": base64.b64encode(cert.read_bytes() + CA.read_bytes()).decode(),
            "tls.key": base64.b64encode(key.read_bytes()).decode()}
    return data, certificate_metadata(cert)


def app_probe(host, context):
    conn = http.client.HTTPSConnection(host, 443, context=context, timeout=4)
    try:
        conn.connect()
        peer = conn.sock.getpeercert()
        conn.request("GET", "/api/version", headers={"Connection": "close"})
        reply = conn.getresponse()
        status = reply.status
        if status == 200:
            check(bool(json.loads(reply.read()).get("version")), f"Unexpected /api/version response from {host}")
        return str(status), serial_id(peer["serialNumber"]), ssl.cert_time_to_seconds(peer["notAfter"])
    except (OSError, ValueError, KeyError, RuntimeError, http.client.HTTPException) as error:
        return type(error).__name__, "", 0
    finally:
        conn.close()


def monitor_host(host, context, stop, observations):
    while not stop.is_set():
        start = time.monotonic()
        observations[host].append((start, *app_probe(host, context)))
        stop.wait(0.2)


@contextmanager
def probes(context):
    stop = threading.Event()
    observations = {host: [] for host in HOSTS}
    with ThreadPoolExecutor(max_workers=len(HOSTS)) as pool:
        workers = [pool.submit(monitor_host, host, context, stop, observations) for host in HOSTS]
        try:
            yield observations
        finally:
            stop.set()
            for worker in workers:
                worker.result()
            for host, samples in observations.items():
                log("https-continuity", host=host, responses=dict(Counter(item[1] for item in samples)),
                    serials=dict(Counter(item[2] for item in samples if item[2])), count=len(samples),
                    duration_seconds=round(samples[-1][0] - samples[0][0], 2) if samples else 0)


def wait_for(description, condition, timeout, interval=1):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(interval)
    raise RuntimeError(f"Timed out waiting for {description}")


def query(context, expression):
    url = f"{PROMETHEUS}/api/v1/query?" + urlencode({"query": expression})
    with urlopen(url, timeout=8, context=context) as response:
        result = json.load(response)
    check(result["status"] == "success", "Prometheus query failed")
    return result["data"]["result"]


def observed_metrics(context, metadata):
    serial, expires = metadata
    try:
        results = query(context, '{__name__=~"cnpl_tls_(certificate_info|certificate_not_after_seconds|probe_success)",'
                        'target=~"baseline-(test|prod)[.]k8s[.]internal[.]egon[.]top"}')
    except (OSError, ValueError):
        return False
    measured = set()
    for result in results:
        metric, value = result["metric"], int(float(result["value"][1]))
        name = metric["__name__"]
        values = {"cnpl_tls_probe_success": 1, "cnpl_tls_certificate_not_after_seconds": expires,
                  "cnpl_tls_certificate_info": 1}
        if value == values[name] and (name != "cnpl_tls_certificate_info" or serial_id(metric["serial"]) == serial):
            measured.add((name, metric["target"]))
    return len(measured) == 3 * len(HOSTS)


def install_collector(context, collector, metadata, directory):
    previous = directory / "tls_probes.previous.py"
    previous.write_bytes(output("sudo", "-n", "cat", str(WATCHDOG_SOURCE), title="read Watchdog collector"))
    source = collector.read_text()
    check("cnpl_tls_certificate_info" in source, "Expected Stage 13 certificate serial collector")
    compile(source, str(collector), "exec")

    def deploy(path):
        output("sudo", "-n", "install", "-m", "0644", "-o", "root", "-g", "root",
               str(path), str(WATCHDOG_SOURCE), title="install Watchdog collector")
        output("sudo", "-n", "restorecon", str(WATCHDOG_SOURCE), title="restore Watchdog SELinux label")
        output("sudo", "-n", "systemctl", "restart", WATCHDOG, title="restart Watchdog")
        output("systemctl", "is-active", "--quiet", WATCHDOG, title="Watchdog startup check")

    changed = source.encode() != previous.read_bytes()
    try:
        if changed:
            deploy(collector)
        wait_for("Stage 12 telemetry for the original Baseline certificate",
                 lambda: observed_metrics(context, metadata), 130, 5)
    except BaseException:
        if changed:
            deploy(previous)
        raise
    log("watchdog-serial-baseline", serial=metadata[0], not_after=metadata[1])


def verify_http(observations, versions, *, tail=12):
    for host, history in observations.items():
        check(all(item[1] == "200" and (item[2], item[3]) in versions for item in history),
              f"A continuous HTTPS sample failed at {host}")
    return all(len(history) >= tail and all((item[2], item[3]) == versions[-1] for item in history[-tail:])
               for history in observations.values())


def rotate(collector):
    preflight()
    context = ssl.create_default_context(cafile=str(CA))
    PRIVATE.mkdir(mode=0o700, exist_ok=True)
    directory_stat = PRIVATE.lstat()
    check(stat.S_ISDIR(directory_stat.st_mode) and directory_stat.st_uid == os.getuid() and
          stat.S_IMODE(directory_stat.st_mode) == 0o700, "Unsafe private rotation directory")
    with (PRIVATE / "rotation.lock").open("a") as lock, tempfile.TemporaryDirectory(dir=PRIVATE) as scratch:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        directory = Path(scratch)
        previous = secret()
        old_leaf = directory / "previous.crt"
        old_leaf.write_bytes(base64.b64decode(previous["data"]["tls.crt"], validate=True))
        old = certificate_metadata(old_leaf)
        check(all(app_probe(host, context) == ("200", *old) for host in HOSTS),
              "The live Gateway has not loaded the original TLS Secret for both listeners")
        data, new = issue(directory)
        check(new[0] != old[0] and new[1] > old[1], "The candidate must have a new serial and extend certificate expiry")
        patch_tls(previous, data, preview=True)
        install_collector(context, collector, old, directory)
        with probes(context) as observations:
            wait_for("20 strict baseline requests per listener", lambda: verify_http(observations, (old,), tail=20), 20)
            try:
                patch_tls(previous, data)
                log("secret-rotated", old_serial=old[0], new_serial=new[0], old_not_after=old[1], new_not_after=new[1])
                wait_for("both Gateway listeners to serve the issued certificate",
                         lambda: verify_http(observations, (old, new)), 60)
                log("gateway-reloaded", serial=new[0], hosts=HOSTS)
                wait_for("Stage 12 Prometheus serial and expiry convergence",
                         lambda: verify_http(observations, (old, new)) and observed_metrics(context, new), 430, 4)
                current = secret()
                check(current["data"] == data and current["metadata"]["uid"] == previous["metadata"]["uid"],
                      "Baseline TLS Secret changed after rotation")
                check(verify_http(observations, (old, new)), "Gateway served the old certificate during the final window")
            except BaseException:
                live = secret()
                if (live["data"] == data and live["metadata"]["uid"] == previous["metadata"]["uid"]):
                    patch_tls(live, previous["data"])
                    wait_for("strict HTTPS on the original Baseline leaf",
                             lambda: all(app_probe(host, context) == ("200", *old) for host in HOSTS), 60)
                    log("certificate-rollback", serial=old[0])
                else:
                    check(live["data"] == previous["data"], "Another owner changed the Secret during rotation")
                raise
            log("prometheus-accepted", serial=new[0], not_after=new[1], hosts=HOSTS)


def interrupted(_signum, _frame):
    raise KeyboardInterrupt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", required=True)
    parser.add_argument("--collector", type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    for signum in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(signum, interrupted)
    rotate(args.collector)


if __name__ == "__main__":
    main()
