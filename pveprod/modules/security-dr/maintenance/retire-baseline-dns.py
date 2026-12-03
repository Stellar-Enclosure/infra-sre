"""Validate or remove the two Stage 11 BIND zones on the registered DNS VM."""
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile


HOSTS = {"baseline-test.k8s.internal.egon.top", "baseline-prod.k8s.internal.egon.top"}
INCLUDE = Path("/etc/named.cnpl-07-04-panels.conf")
CONFIG = Path("/etc/named.conf")


def replace(content):
    with tempfile.NamedTemporaryFile(dir=INCLUDE.parent, delete=False) as file:
        staged = Path(file.name)
        file.write(content.encode())
        file.flush()
        os.fsync(file.fileno())
    try:
        stat = INCLUDE.stat()
        os.chown(staged, stat.st_uid, stat.st_gid)
        staged.chmod(stat.st_mode & 0o777)
        staged.replace(INCLUDE)
        subprocess.run(("restorecon", str(INCLUDE)), check=True)
    finally:
        staged.unlink(missing_ok=True)


def main():
    mode, = sys.argv[1:]
    if mode not in {"preview", "apply"} or socket.gethostname().split(".")[0] != "dns" or os.getuid() != 0:
        raise SystemExit("Expected root on dns with preview or apply")
    original = INCLUDE.read_text()
    full_config = CONFIG.read_text()
    if full_config.count(str(INCLUDE)) != 1:
        raise SystemExit("Unexpected BIND include ownership")
    expected_fields = (
        r'type primary;\s*file "/var/named/cnpl-09-console\.zone";\s*'
        r'allow-transfer \{ none; \};\s*allow-update \{ none; \};'
    )
    candidate = original
    for host in sorted(HOSTS):
        entry = rf'^zone "{re.escape(host)}" IN \{{\s*{expected_fields}\s*\}};\n?'
        candidate, count = re.subn(entry, "", candidate, flags=re.M)
        if count > 1 or host in candidate:
            raise SystemExit(f"Unexpected records for {host}")
        print(f"DNS {host}: {'retire dedicated zone' if count else 'already absent'}")
    with tempfile.TemporaryDirectory(prefix="cnpl-retire-dns-") as directory:
        include = Path(directory, "panels.conf")
        include.write_text(candidate)
        conf = Path(directory, "named.conf")
        conf.write_text(full_config.replace(str(INCLUDE), str(include)))
        subprocess.run(("named-checkconf", "-z", str(conf)), check=True, stdout=subprocess.DEVNULL)
    if mode == "apply" and candidate != original:
        if INCLUDE.read_text() != original:
            raise SystemExit("BIND include changed after validation")
        try:
            replace(candidate)
            subprocess.run(("rndc", "reconfig"), check=True)
        except (OSError, subprocess.SubprocessError):
            replace(original)
            subprocess.run(("rndc", "reconfig"), check=True)
            raise


if __name__ == "__main__":
    main()
