#!/usr/bin/env python3
"""Export a fixed read-only Ceph OSD capacity snapshot for admin's Alloy."""

import json
import os
import subprocess
import tempfile
import time
from pathlib import Path


TARGET = Path("/var/lib/cnpl-stage12-admin-textfile")


def write(name, content):
    with tempfile.NamedTemporaryFile(mode="w", dir=TARGET, prefix=".ceph-capacity-", delete=False) as temporary:
        path = Path(temporary.name)
        try:
            temporary.write(content)
            temporary.flush()
            os.fsync(temporary.fileno())
            path.chmod(0o644)
            path.replace(TARGET / name)
        finally:
            path.unlink(missing_ok=True)


def main():
    os.umask(0o077)
    if os.uname().nodename.split(".")[0] != "admin" or os.geteuid() != 0:
        raise SystemExit("Run from the registered admin systemd timer")
    try:
        result = subprocess.run(["/usr/bin/ceph", "osd", "df", "--format", "json"],
                                capture_output=True, check=True, timeout=10)
        nodes = [node for node in json.loads(result.stdout)["nodes"] if node["type"] == "osd"]
        if {node["id"] for node in nodes} != {0, 1, 2}:
            raise ValueError("Unexpected OSD identity set")
        lines = []
        fields = {"size": "kb", "used": "kb_used", "available": "kb_avail"}
        for metric, source in fields.items():
            lines.extend((f"# HELP cnpl_ceph_osd_{metric}_bytes OSD {metric} capacity from ceph osd df.",
                          f"# TYPE cnpl_ceph_osd_{metric}_bytes gauge"))
            for node in sorted(nodes, key=lambda item: item["id"]):
                amount = int(node[source]) * 1024
                if amount < 0:
                    raise ValueError("Negative OSD capacity")
                lines.append(f'cnpl_ceph_osd_{metric}_bytes{{ceph_daemon="osd.{node["id"]}"}} {amount}')
        lines.extend(("# HELP cnpl_ceph_osd_capacity_last_success_timestamp_seconds Last valid OSD snapshot.",
                      "# TYPE cnpl_ceph_osd_capacity_last_success_timestamp_seconds gauge",
                      f"cnpl_ceph_osd_capacity_last_success_timestamp_seconds {int(time.time())}"))
        write("ceph-osd-capacity.prom", "\n".join(lines) + "\n")
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        write("ceph-osd-capacity-status.prom", "# TYPE cnpl_ceph_osd_capacity_collection_success gauge\n"
              "cnpl_ceph_osd_capacity_collection_success 0\n")
        raise SystemExit("The fixed read-only OSD capacity collection failed") from None
    write("ceph-osd-capacity-status.prom", "# TYPE cnpl_ceph_osd_capacity_collection_success gauge\n"
          "cnpl_ceph_osd_capacity_collection_success 1\n")


if __name__ == "__main__":
    main()
