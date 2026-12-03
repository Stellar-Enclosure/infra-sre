#!/usr/bin/env python3
"""Derive a local CI seccomp profile from the effective containerd runtime default."""

import json
import sys

profile = json.load(sys.stdin)
assert profile["defaultAction"] == "SCMP_ACT_ERRNO"
assert "SCMP_ARCH_X86_64" in profile["architectures"]
assert any("clone" in rule["names"] for rule in profile["syscalls"])

# RootlessKit and runc perform namespace setup and mounts in their own user namespace.
# Do not add these allowances to the cluster runtime default profile.
profile["syscalls"].append({
    "names": ["clone", "mount", "pivot_root", "setns", "umount2", "unshare"],
    "action": "SCMP_ACT_ALLOW",
})
print(json.dumps(profile, indent=2))
