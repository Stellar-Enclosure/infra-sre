#!/usr/bin/env python3
import json
import subprocess
import tempfile
from decimal import Decimal
from pathlib import Path


def main():
    state = Path("/var/lib/cnpl-stage12-pve-textfile")
    report = subprocess.check_output(["lvs", "--reportformat", "json", "--units", "b", "--nosuffix",
                                      "-o", "lv_name,lv_size,data_percent,metadata_percent", "pve/data"], text=True)
    entry, = json.loads(report)["report"][0]["lv"]
    if entry["lv_name"] != "data":
        raise SystemExit("Unexpected PVE thin-pool identity")
    payload = ""
    for name in ("data_percent", "metadata_percent"):
        value = Decimal(entry[name])
        if not value.is_finite() or not 0 <= value <= 100:
            raise SystemExit("Invalid PVE thin-pool percentage")
        payload += f'# TYPE cnpl_pve_thin_pool_{name} gauge\ncnpl_pve_thin_pool_{name}{{pool="local-lvm"}} {value}\n'
    with tempfile.NamedTemporaryFile("w", dir=state, delete=False) as temp:
        path = Path(temp.name)
        try:
            temp.write(payload)
            temp.flush()
            path.chmod(0o640)
            path.replace(state / "pve-thin.prom")
        finally:
            path.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
