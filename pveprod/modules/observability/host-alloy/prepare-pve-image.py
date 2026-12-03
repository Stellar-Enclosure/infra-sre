#!/usr/bin/env python3
"""Pull a pinned Stage 12 exporter image into a local OCI archive on admin."""
import json
import os
import socket
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

registry = "harbor.k8s.internal.egon.top"
digest = "sha256:1eb52bc60b998d4660fed6f178ebd1f276c4a098d1778e0cc25ff01c23bea0dc"
path = Path(sys.argv[1]).resolve()
home = Path.home()
secret = home / ".cnpl-secrets/stage12-harbor-robots.json"
if socket.gethostname().split(".")[0] != "admin" or str(path.parent) != str(home / ".local/state/cnpl/pveprod-12-host-alloy"):
    raise SystemExit("Unexpected exporter staging host or path")
metadata = secret.lstat()
if not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.getuid() or stat.S_IMODE(metadata.st_mode) != 0o600:
    raise SystemExit("Expected controlled Harbor credentials")
robot = json.loads(secret.read_text())["read"]


def verified(candidate):
    result = subprocess.run(["skopeo", "inspect", "--format", "{{.Digest}} {{.Architecture}} {{.Os}}",
                             f"oci-archive:{candidate}:locked"], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, check=False, timeout=30)
    return result.returncode == 0 and result.stdout.strip() == f"{digest} amd64 linux"


os.umask(0o077)
if path.exists():
    if not verified(path):
        raise SystemExit("Existing OCI archive differs from the registered digest or platform")
else:
    with tempfile.TemporaryDirectory(dir=path.parent) as name:
        temp = Path(name)
        auth = temp / "auth.json"
        artifact = temp / "exporter.oci.tar"
        login = subprocess.run(["skopeo", "login", "--authfile", str(auth), "--username", robot["name"],
                                "--password-stdin", registry], input=robot["secret"] + "\n", text=True,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False, timeout=20)
        if login.returncode:
            raise SystemExit("Harbor project reader authentication failed")
        subprocess.run(["skopeo", "copy", "--quiet", "--preserve-digests", "--src-authfile", str(auth),
                        f"docker://{registry}/stage12-observability/prometheus-pve-exporter@{digest}",
                        f"oci-archive:{artifact}:locked"], check=True, timeout=330)
        if not verified(artifact):
            raise SystemExit("Downloaded exporter archive differs from lock")
        artifact.replace(path)
print(f"Verified PVE exporter OCI digest {digest} linux/amd64")
