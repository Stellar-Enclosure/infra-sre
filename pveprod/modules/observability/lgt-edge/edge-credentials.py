#!/usr/bin/env python3
"""Generate source-bound collector authentication; publish only hashed entries."""
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import tempfile

HOSTS = ("prodpve92", "dns", "harbor", "gitlab", "nexus", "admin")
DIRECTORY = Path.home() / ".cnpl-secrets/stage12-lgt"
PRIVATE = DIRECTORY / "ingest-auth.json"


def run(*args, data=None):
    result = subprocess.run(args, input=data, text=True, capture_output=True, timeout=30, check=False)
    if result.returncode:
        raise SystemExit(f"Stage 12 credential operation failed: {args[0]}")
    return result.stdout


def load_credentials():
    status = DIRECTORY.lstat()
    if not stat.S_ISDIR(status.st_mode) or status.st_uid != os.getuid() or stat.S_IMODE(status.st_mode) != 0o700:
        raise SystemExit("Stage 12 credential directory must be owned by ops, mode 0700")
    if PRIVATE.is_symlink():
        raise SystemExit("Ingest credential path must be a regular file")
    if not PRIVATE.exists():
        current = run("kubectl", "-n", "observability", "get", "secret", "stage12-ingest-auth",
                      "--ignore-not-found", "-o", "name")
        if current:
            raise SystemExit("Existing Ingest Secret requires its corresponding admin credential file")
        created = {host: {"username": host, "password": secrets.token_hex(32)} for host in HOSTS}
        with PRIVATE.open("x") as output:
            json.dump(created, output)
    status = PRIVATE.lstat()
    if not stat.S_ISREG(status.st_mode) or status.st_uid != os.getuid() or stat.S_IMODE(status.st_mode) != 0o600:
        raise SystemExit("Ingest credentials must be an ops-owned mode-0600 file")
    values = json.loads(PRIVATE.read_text())
    if set(values) != set(HOSTS) or any(
        entry.get("username") != host or not re.fullmatch(r"[0-9a-f]{64}", entry.get("password", ""))
        for host, entry in values.items()
    ):
        raise SystemExit("Ingest credential format mismatch")
    return values


def main():
    os.umask(0o077)
    values = load_credentials()
    with tempfile.TemporaryDirectory() as temp:
        flags = []
        for host, entry in values.items():
            digest = run("openssl", "passwd", "-6", "-stdin", data=entry["password"] + "\n").strip()
            path = Path(temp) / host
            path.write_text(f"{host}:{digest}\n")
            flags.append(f"--from-file={host}={path}")
        payload = run("kubectl", "-n", "observability", "create", "secret", "generic", "stage12-ingest-auth",
                      *flags, "--dry-run=client", "-o", "json")
        run("kubectl", "apply", "--server-side", "--field-manager=cnpl-stage12-lgt", "-f", "-", data=payload)
    print("Six restricted Ingest authenticator entries installed")


if __name__ == "__main__":
    main()
