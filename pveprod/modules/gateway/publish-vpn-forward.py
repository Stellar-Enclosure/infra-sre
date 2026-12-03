"""Persist the two stage 08 HTTPS destinations in the existing PVE forward chain."""

import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile

FILE = Path("/etc/nftables.d/pve-private.nft")
MARKER = 'comment "cnpl-08-internal-https"'
RULE = ('        iifname "ppp*" oifname "vmbr1" ip saddr 10.77.21.0/24 '
        'ip daddr { 172.22.92.107, 172.22.92.201 } tcp dport 443 '
        'ct state { new, established } counter accept ' + MARKER + '\n')


def main():
    if os.geteuid() or socket.gethostname().split(".")[0].lower() != "prodpve92":
        raise SystemExit("Run as root on ProdPVE92")
    old = FILE.read_text()
    if MARKER in old and RULE not in old:
        raise SystemExit("Existing stage rule differs from the registered destinations")
    if RULE not in old:
        before, chain, tail = old.partition("    chain forward {\n")
        marker = '        iifname "ppp*" drop\n'
        if not chain or tail.count(marker) != 1:
            raise SystemExit("Could not identify the PVE forward fall-through rule")
        candidate = before + chain + tail.replace(marker, RULE + marker)
        backup = Path("/var/lib/cnpl-08-pve")
        backup.mkdir(mode=0o700, exist_ok=True)
        if not (backup / "pve-private.before.nft").exists():
            shutil.copy2(FILE, backup / "pve-private.before.nft")
        with tempfile.NamedTemporaryFile(mode="w", dir=FILE.parent, delete=False) as output:
            temp = Path(output.name)
            output.write(candidate)
        try:
            subprocess.run(["nft", "-c", "-f", str(temp)], check=True)
            os.chmod(temp, FILE.stat().st_mode & 0o777)
            os.replace(temp, FILE)
            try:
                subprocess.run(["systemctl", "reload", "cnpl-pve-network"], check=True)
            except subprocess.CalledProcessError:
                shutil.copy2(backup / "pve-private.before.nft", FILE)
                subprocess.run(["systemctl", "reload", "cnpl-pve-network"], check=True)
                raise
        finally:
            temp.unlink(missing_ok=True)
    rules = subprocess.check_output(["nft", "list", "chain", "inet", "cnpl_pve_filter", "forward"], text=True)
    if MARKER not in rules:
        raise SystemExit("Stage 08 forward rule missing from the active kernel chain")
    print("PVE VPN HTTPS forwards verified for the Gateway VIP and RGW only")


if __name__ == "__main__":
    main()
