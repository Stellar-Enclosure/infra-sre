#!/usr/bin/env python3
"""Check and provision stage-12 Telegram credentials via SSH stdin."""

import argparse
import base64
import http.client
import json
import os
import re
import shlex
import stat
import subprocess
import sys
import tempfile
from pathlib import Path


HOST = "ops@172.22.92.15"
CLUSTER_UID = "d0273516-a649-4372-8292-01e7b69f9b79"
NAMESPACE = "observability"
SECRET_NAME = "stage12-telegram"
OWNER_LABEL = "app.kubernetes.io/managed-by"
OWNER = "cnpl-stage12"
TOKEN = "TELEGRAM_BOT_TOKEN"
CHAT = "TELEGRAM_CHAT_ID"


def validate(values):
    if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", values.get(TOKEN, "")):
        raise SystemExit("Telegram bot token is missing or malformed")
    if not re.fullmatch(r"-?[0-9]+", values.get(CHAT, "")):
        raise SystemExit("Telegram chat ID is missing or malformed")
    return {key: values[key] for key in (TOKEN, CHAT)}


def read_input(path):
    mode = path.lstat().st_mode
    if not stat.S_ISREG(mode) or stat.S_IMODE(mode) != 0o600:
        raise SystemExit("Expected a regular, mode-0600 Telegram source file")
    values = {}
    for line in path.read_text().splitlines():
        key, separator, value = line.partition(":")
        key = key.strip()
        if separator and key in (TOKEN, CHAT):
            if key in values:
                raise SystemExit("Duplicate Telegram key in source file")
            values[key] = value.strip().strip("\"'")
    return validate(values)


def check_telegram(values):
    for method, body in (("getMe", {}), ("getChat", {"chat_id": values[CHAT]})):
        connection = http.client.HTTPSConnection("api.telegram.org", timeout=12)
        try:
            connection.request(
                "POST", f"/bot{values[TOKEN]}/{method}", json.dumps(body),
                {"Content-Type": "application/json"},
            )
            response = connection.getresponse()
            ok = response.status == 200 and json.load(response).get("ok") is True
        except (OSError, http.client.HTTPException, ValueError) as error:
            raise SystemExit(f"Telegram {method} failed on admin ({type(error).__name__})") from None
        finally:
            connection.close()
        if not ok:
            raise SystemExit(f"Telegram {method} failed on admin (HTTP {response.status})")
        print(f"Telegram {method} succeeded on admin (HTTP 200)")


def install_file(values):
    directory = Path.home() / ".cnpl-secrets"
    directory.mkdir(mode=0o700, exist_ok=True)
    metadata = directory.lstat()
    if not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != os.getuid() or stat.S_IMODE(metadata.st_mode) != 0o700:
        raise SystemExit("Expected a private admin credentials directory")
    destination = directory / "telegram-alert.env"
    content = "".join(f"{key}={values[key]}\n" for key in (TOKEN, CHAT))
    if destination.exists() or destination.is_symlink():
        metadata = destination.lstat()
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.getuid() or stat.S_IMODE(metadata.st_mode) != 0o600:
            raise SystemExit("Expected a private admin Telegram credentials file")
        if destination.read_text() == content:
            print("Admin Telegram credentials already match (0600)")
            return
    with tempfile.NamedTemporaryFile(mode="w", dir=directory, delete=False) as temporary:
        staging_path = Path(temporary.name)
        try:
            temporary.write(content)
            temporary.flush()
            os.fsync(temporary.fileno())
            staging_path.replace(destination)
        finally:
            staging_path.unlink(missing_ok=True)
    print("Admin Telegram credentials installed (0600)")


def kubectl(*arguments, document=None):
    result = subprocess.run(
        ["kubectl", "--kubeconfig", str(Path.home() / ".kube/pveprod-07-04.conf"), *arguments],
        input=json.dumps(document) if document is not None else None,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False,
    )
    if result.returncode:
        raise SystemExit(f"Telegram Secret Kubernetes operation failed ({arguments[0]})")
    return result.stdout


def install_secret(values):
    uid = kubectl("get", "namespace", "kube-system", "-o", "jsonpath={.metadata.uid}")
    if uid != CLUSTER_UID:
        raise SystemExit("Stage 12 cluster identity mismatch")
    namespace = json.loads(kubectl("get", "namespace", NAMESPACE, "-o", "json"))
    labels = namespace["metadata"].get("labels", {})
    if labels.get("app.kubernetes.io/part-of") != "pveprod-stage12":
        raise SystemExit("Observability namespace does not belong to stage 12")
    existing = kubectl("get", "secret", SECRET_NAME, "-n", NAMESPACE, "--ignore-not-found", "-o", "json")
    if existing and json.loads(existing)["metadata"].get("labels", {}).get(OWNER_LABEL) != OWNER:
        raise SystemExit("Existing Telegram Secret does not belong to stage 12")
    encoded = {key: base64.b64encode(values[source].encode()).decode()
               for key, source in (("bot_token", TOKEN), ("chat_id", CHAT))}
    kubectl("apply", "--server-side", "--field-manager=cnpl-stage12-telegram", "-f", "-", document={
        "apiVersion": "v1", "kind": "Secret", "type": "Opaque",
        "metadata": {"namespace": NAMESPACE, "name": SECRET_NAME, "labels": {OWNER_LABEL: OWNER}},
        "data": encoded,
    })
    stored = kubectl("get", "secret", SECRET_NAME, "-n", NAMESPACE, "-o", "json")
    if json.loads(stored)["data"] != encoded:
        raise SystemExit("Telegram Secret verification failed")
    print("Stage 12 Telegram Secret verified")


def default_source(script):
    # The installed watchdog copy keeps its original relative default. The
    # module checkout has one extra directory between this script and pveprod.
    source_root = script.parents[2]
    if source_root.name == "modules":
        source_root = source_root.parent
    return source_root / ".env"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("check", "admin-file", "secret"))
    parser.add_argument("--source", type=Path)
    parser.add_argument("--admin", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.admin:
        values = validate(json.load(sys.stdin))
        if args.action == "check":
            check_telegram(values)
        elif args.action == "admin-file":
            install_file(values)
        else:
            install_secret(values)
        return

    script = Path(__file__).resolve()
    values = read_input(args.source or default_source(script))
    command = shlex.join(["python3", "-c", script.read_text(), args.action, "--admin"])
    result = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "-i",
         str(Path.home() / ".ssh/id_ed25519_prodpve92"), HOST, command],
        input=json.dumps(values), text=True, check=False,
    )
    raise SystemExit(result.returncode)


if __name__ == "__main__":
    main()
