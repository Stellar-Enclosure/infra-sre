#!/usr/bin/python3
"""Authorize only the Stage 13 configuration stream from admin."""
import fcntl
import os
from pathlib import Path
import re
import socket
import sys
import tempfile

if os.geteuid() != 0 or socket.gethostname().split(".")[0] != "ProdPVE92":
    raise SystemExit("Use the registered PVE host")
exporter = Path("/usr/local/libexec/cnpl-stage13-pve-export")
if not exporter.is_file() or exporter.stat().st_uid != 0 or exporter.stat().st_mode & 0o022:
    raise SystemExit("Missing trusted read-only exporter")
public = sys.stdin.read(4096).strip()
if not re.fullmatch(r"ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI[A-Za-z0-9+/]{43} cnpl-stage13-pve-config-only", public):
    raise SystemExit("Unexpected public key")
authorized = Path("/root/.ssh/authorized_keys").resolve(strict=True)
if authorized != Path("/etc/pve/priv/authorized_keys"):
    raise SystemExit("Unexpected authorized_keys path")
entry = 'restrict,from="172.22.92.15",command="/usr/local/libexec/cnpl-stage13-pve-export" ' + public
with Path("/run/lock/cnpl-stage13-pve-export.lock").open("a") as lock:
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    existing = authorized.read_text()
    if entry in existing.splitlines():
        raise SystemExit(0)
    if public.split()[1] in existing or "cnpl-stage13-pve-config-only" in existing:
        raise SystemExit("Stage 13 authorization requires review")
    with tempfile.NamedTemporaryFile("w", dir=authorized.parent, prefix=".cnpl-stage13-keys.",
                                     delete=False) as candidate:
        candidate.write(existing)
        if existing and not existing.endswith("\n"):
            candidate.write("\n")
        candidate.write(entry + "\n")
        filename = Path(candidate.name)
    try:
        if authorized.read_text() != existing:
            raise SystemExit("Authorization changed during edit")
        filename.replace(authorized)
    finally:
        filename.unlink(missing_ok=True)
    if authorized.read_text().splitlines() != [*existing.splitlines(), entry]:
        raise SystemExit("SSH authorization readback differs")
