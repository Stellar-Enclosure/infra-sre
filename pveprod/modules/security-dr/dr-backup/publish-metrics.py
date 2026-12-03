#!/usr/bin/python3
"""Publish validated backup metrics to the Stage 12 Alloy host textfile collector."""
import json
import math
import os
from pathlib import Path
import pwd
import stat
import tempfile
import time

SOURCE = Path("/home/ops/.local/state/cnpl/pveprod-13-dr-backup/metrics.json")
TARGET = Path("/var/lib/cnpl-stage12-admin-textfile/stage13-dr-backup.prom")
DEFAULT = {
    "last_success_timestamp_seconds": 0,
    "last_run_failed": 1,
    "duration_seconds": 0,
    "size_bytes": 0,
    "last_attempt_timestamp_seconds": 0,
}
os.umask(0o077)
metrics = DEFAULT.copy()
try:
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    uid = pwd.getpwnam("ops").pw_uid
    for path in (SOURCE.parent, SOURCE.parent.parent, SOURCE.parent.parent.parent):
        info = path.lstat()
        if info.st_uid != uid or not stat.S_ISDIR(info.st_mode):
            raise ValueError("Untrusted state directory")
    with os.fdopen(os.open(SOURCE, flags), "rb") as stream:
        info = os.fstat(stream.fileno())
        if info.st_uid != uid or not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= 2048:
            raise ValueError("Untrusted metric file")
        data = json.loads(stream.read(2049))
    if set(data) != set(DEFAULT) or any(type(value) not in {int, float} or
            not math.isfinite(value) or value < 0 or value > 10**12 for value in data.values()):
        raise ValueError("Invalid backup metrics")
    metrics.update(data)
except (OSError, TypeError, ValueError):
    pass

if os.environ.get("SERVICE_RESULT") != "success":
    metrics["last_run_failed"] = 1
    metrics["last_attempt_timestamp_seconds"] = int(time.time())

with tempfile.NamedTemporaryFile("w", dir=TARGET.parent, encoding="ascii", delete=False) as stream:
    for suffix, value in metrics.items():
        name = "cnpl_stage13_dr_backup_" + suffix
        stream.write(f"# TYPE {name} gauge\n{name} {value}\n")
    paths = Path(stream.name)
paths.chmod(0o644)
paths.replace(TARGET)
