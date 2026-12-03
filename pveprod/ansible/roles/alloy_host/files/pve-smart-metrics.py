#!/usr/bin/env python3
import json
import subprocess
import tempfile
from pathlib import Path


state = Path("/var/lib/cnpl-stage12-pve-textfile")
result = subprocess.run(["/usr/sbin/smartctl", "-n", "standby", "-H", "-A", "-j", "/dev/sda"],
                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False, timeout=10)
report = json.loads(result.stdout)
health = report.get("smart_status", {}).get("passed")
temperature = report.get("temperature", {}).get("current")
if type(health) is not bool or type(temperature) is not int or not -30 <= temperature <= 120:
    raise SystemExit("PVE SSD SMART readings unavailable")
with tempfile.NamedTemporaryFile("w", dir=state, delete=False) as temp:
    path = Path(temp.name)
    try:
        temp.write(f'cnpl_pve_ssd_smart_healthy{{device="sda"}} {int(health)}\n'
                   f'cnpl_pve_ssd_temperature_celsius{{device="sda"}} {temperature}\n')
        temp.flush()
        path.chmod(0o640)
        path.replace(state / "pve-smart.prom")
    finally:
        path.unlink(missing_ok=True)
