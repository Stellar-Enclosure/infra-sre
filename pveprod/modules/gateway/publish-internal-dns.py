"""Add the stage 08 A records to the internal zone on the registered DNS VM."""

import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import tempfile

ZONE = "internal.egon.top"
FILE = Path(f"/var/named/{ZONE}.zone")
RECORDS = {"gateway-08.k8s": "172.22.92.201", "s3.svc": "172.22.92.107"}


def main():
    if os.geteuid() or socket.gethostname().split(".")[0] != "dns":
        raise SystemExit("Run as root on the registered DNS VM")
    previous = FILE.read_text()
    additions = []
    for name, address in RECORDS.items():
        existing = re.findall(rf"(?mi)^{re.escape(name)}\s+.*?\b(A|AAAA|CNAME)\s+(\S+)", previous)
        if existing and existing != [("A", address)]:
            raise SystemExit(f"Existing DNS record conflicts: {name}")
        if not existing:
            additions.append(f"{name:<24} IN A    {address}\n")
    if not additions:
        print("Stage 08 DNS already configured")
        return
    updated, count = re.subn(r"(?m)^(\s*)(\d+)(\s*; serial\s*)$",
                             lambda match: f"{match[1]}{max(int(match[2]) + 1, 2026112501)}{match[3]}", previous)
    if count != 1:
        raise SystemExit("Could not identify a single zone serial")
    backup_dir = Path("/var/lib/cnpl-08-dns")
    backup_dir.mkdir(mode=0o700, exist_ok=True)
    backup = backup_dir / f"{ZONE}.before"
    if not backup.exists():
        shutil.copy2(FILE, backup)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", dir=FILE.parent, prefix=".cnpl-08-", delete=False) as output:
            temporary = Path(output.name)
            output.write(updated.rstrip() + "\n\n" + "".join(additions))
        info = FILE.stat()
        os.chown(temporary, info.st_uid, info.st_gid)
        os.chmod(temporary, info.st_mode & 0o777)
        subprocess.run(["named-checkzone", ZONE, str(temporary)], check=True)
        os.replace(temporary, FILE)
        subprocess.run(["restorecon", str(FILE)], check=True)
        subprocess.run(["rndc", "reload", ZONE], check=True)
    finally:
        if temporary:
            temporary.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
