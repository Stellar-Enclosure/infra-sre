#!/usr/bin/env python3
"""Validate all six rendered host profiles using the pinned Linux binary."""
import hashlib
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import jinja2
import yaml

root = Path(sys.argv[1]).resolve()
role = root / "ansible/roles/alloy_host"
package = (Path.home() / ".local/state/cnpl/pveprod-12-artifacts/packages/signed-rpm/alloy-1.22.0-1.amd64.rpm")
values = yaml.safe_load((role / "defaults/main.yml").read_text())
with package.open("rb") as stream:
    if hashlib.file_digest(stream, "sha256").hexdigest() != values["alloy_host_rpm"]["sha256"]:
        raise SystemExit("Alloy RPM does not match its digest lock")

env = jinja2.Environment(undefined=jinja2.StrictUndefined)
env.filters.update(to_json=json.dumps, regex_escape=re.escape)
template = env.from_string((role / "templates/config.alloy.j2").read_text())
with tempfile.TemporaryDirectory(dir=root) as temp:
    data = subprocess.check_output(["rpm2cpio", str(package)], timeout=30)
    subprocess.run(["cpio", "-id", "--quiet", "./usr/bin/alloy"], input=data, cwd=temp,
                   check=True, timeout=30)
    directory = Path(temp)
    for host in values["alloy_host_journal_map"]:
        filename = directory / f"{host}.alloy"
        filename.write_text(template.render(
            **values, inventory_hostname=host, alloy_host_ingest_credential={"username": "offline"},
        ))
        subprocess.run([str(directory / "usr/bin/alloy"), "validate", "--stability.level=experimental", str(filename)],
                       check=True, timeout=15)
        print(f"{host}: Alloy configuration valid")
