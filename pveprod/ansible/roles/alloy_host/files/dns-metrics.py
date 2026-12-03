#!/usr/bin/python3
"""Publish bounded BIND statistics and Chrony tracking through Alloy textfiles."""
import json
import os
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

DEST = Path("/var/lib/cnpl-stage12-dns-textfile/dns.prom")

def line(name, value, **labels):
    suffix = "{" + ",".join(f"{key}={json.dumps(value)}" for key, value in labels.items()) + "}" if labels else ""
    return f"{name}{suffix} {value}"

def main():
    output = ["# TYPE cnpl_bind_requests_total counter", "# TYPE cnpl_bind_responses_total counter",
              "# TYPE cnpl_bind_cache_lookups_total counter", "# TYPE cnpl_bind_up gauge",
              "# TYPE cnpl_chrony_tracking_up gauge", "# TYPE cnpl_chrony_offset_seconds gauge",
              "# TYPE cnpl_chrony_last_offset_seconds gauge", "# TYPE cnpl_chrony_stratum gauge",
              "# TYPE cnpl_chrony_synchronized gauge", "# TYPE cnpl_dns_collection_timestamp_seconds gauge"]
    try:
        with urllib.request.urlopen("http://127.0.0.1:8053/json/v1/server", timeout=5) as response:
            stats = json.load(response)
        output.append(line("cnpl_bind_up", 1))
        for protocol, value in stats.get("opcodes", {}).items():
            output.append(line("cnpl_bind_requests_total", int(value), opcode=protocol))
        for result in ("NOERROR", "SERVFAIL", "NXDOMAIN", "REFUSED", "FORMERR"):
            output.append(line("cnpl_bind_responses_total", int(stats.get("rcodes", {}).get(result, 0)), rcode=result))
        for view, data in stats.get("views", {}).items():
            cache = data.get("resolver", {}).get("cachestats", {})
            for result, field in (("hit", "CacheHits"), ("miss", "CacheMisses")):
                output.append(line("cnpl_bind_cache_lookups_total", int(cache.get(field, 0)), view=view, result=result))
    except (OSError, ValueError, KeyError):
        output.append(line("cnpl_bind_up", 0))
    try:
        value = subprocess.check_output(["/usr/bin/chronyc", "-c", "tracking"], text=True, timeout=5).strip().split(",")
        output.extend([line("cnpl_chrony_tracking_up", 1), line("cnpl_chrony_offset_seconds", float(value[4])),
                       line("cnpl_chrony_last_offset_seconds", float(value[5])),
                       line("cnpl_chrony_stratum", int(value[2])),
                       line("cnpl_chrony_synchronized", int(value[13] == "Normal"))])
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        output.append(line("cnpl_chrony_tracking_up", 0))
    output.append(line("cnpl_dns_collection_timestamp_seconds", time.time()))
    with tempfile.NamedTemporaryFile(mode="w", dir=DEST.parent, delete=False) as staged:
        temporary = Path(staged.name)
        staged.write("\n".join(output) + "\n")
        os.fchmod(staged.fileno(), 0o644)
    temporary.replace(DEST)

if __name__ == "__main__":
    main()
