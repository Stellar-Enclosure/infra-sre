#!/usr/bin/env python3
import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
from pathlib import Path


def pveum(*args, output=True):
    result = subprocess.run(["pveum", *args, *(["--output-format", "json"] if output else [])], text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    if result.returncode:
        raise SystemExit(f"PVE account operation {args[0]}/{args[1]} failed (rc={result.returncode})")
    return json.loads(result.stdout) if output and result.stdout.strip() else None


def main():
    user, name = sys.argv[1:]
    if (socket.gethostname().split(".")[0], os.geteuid(), user, name) != (
        "ProdPVE92", 0, "cnpl-stage12-monitor@pve", "alloy"
    ):
        raise SystemExit("Wrong exporter deployment target")
    os.umask(0o077)
    directory = Path("/etc/cnpl-stage12-pve-exporter")
    directory.mkdir(mode=0o700, exist_ok=True)
    metadata = directory.lstat()
    if not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid or stat.S_IMODE(metadata.st_mode) != 0o700:
        raise SystemExit("Unexpected exporter credentials directory")
    config = directory / "pve.yml"
    ca = directory / "pve-ca.pem"
    source_ca = Path("/etc/pve/pve-root-ca.pem")
    token = f"{user}!{name}"
    role = "PVEAuditor"
    existing_user = next((record for record in pveum("user", "list") if record["userid"] == user), None)
    existing_token = None
    if existing_user is not None:
        existing_token = next((record for record in pveum("user", "token", "list", user) if record["tokenid"] == name), None)
    if config.exists() or config.is_symlink():
        file = config.lstat()
        if not stat.S_ISREG(file.st_mode) or file.st_uid or stat.S_IMODE(file.st_mode) != 0o600 or not existing_token:
            raise SystemExit("Unexpected credential file or missing PVE token")
    elif existing_token is not None:
        raise SystemExit("Existing PVE token requires recovery of the controlled configuration")
    created = existing_token is None
    if existing_user is None:
        pveum("user", "add", user, "--comment", "CNPL stage12 read-only metrics", output=False)
    elif existing_user.get("comment") != "CNPL stage12 read-only metrics":
        raise SystemExit("Existing PVE user has an unexpected owner")
    if created:
        result = pveum("user", "token", "add", user, name, "--privsep", "1", "--comment", "CNPL stage12 read-only metrics")
        # JSON is accepted by the exporter's YAML reader.
        document = {"default": {"user": user, "token_name": name, "token_value": result["value"],
                                "verify_ssl": "/etc/pve-root-ca.pem"}}
        with tempfile.NamedTemporaryFile("w", dir=directory, delete=False) as temp:
            path = Path(temp.name)
            try:
                json.dump(document, temp)
                temp.flush()
                os.fsync(temp.fileno())
                path.replace(config)
            finally:
                path.unlink(missing_ok=True)
    elif not existing_token.get("privsep"):
        raise SystemExit("Existing exporter token is not privilege separated")
    acl = pveum("acl", "list")
    for identity, typ, option in ((user, "user", "--users"), (token, "token", "--tokens")):
        observed = [entry for entry in acl if entry["ugid"] == identity]
        if not observed:
            pveum("acl", "modify", "/", option, identity, "--roles", role, "--propagate", "1", output=False)
        elif len(observed) != 1 or (observed[0]["path"], observed[0]["roleid"], observed[0]["type"],
                                     observed[0]["propagate"]) != ("/", role, typ, 1):
            raise SystemExit("Exporter PVE ACL differs from its one registered role")
    if not ca.is_file() or ca.read_bytes() != source_ca.read_bytes():
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as temp:
            path = Path(temp.name)
            try:
                with source_ca.open("rb") as stream:
                    shutil.copyfileobj(stream, temp)
                temp.flush()
                path.chmod(0o644)
                path.replace(ca)
            finally:
                path.unlink(missing_ok=True)
    if created:
        print("created Stage 12 PVEAuditor identity")
    print("PVE exporter credential verified (0600, privilege separation, PVEAuditor)")


if __name__ == "__main__":
    main()
