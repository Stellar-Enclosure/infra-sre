#!/usr/bin/env python3
"""从 admin 使用受限 CephX 身份验证 RBD 与 CephFS 读写及越权拒绝。"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path


def run(cmd: list[str], check: bool = True) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(cmd, text=True, capture_output=True, check=False)
    if check and proc.returncode != 0:
        raise RuntimeError(
            f"command failed ({proc.returncode}): {' '.join(cmd)}\nstdout={proc.stdout}\nstderr={proc.stderr}"
        )
    return proc


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--secrets-dir", required=True, type=Path)
    parser.add_argument("--rbd-pool", default="k8s-rbd")
    parser.add_argument("--fs-name", default="cnpl-cephfs")
    parser.add_argument("--verify-subvolumegroup", default="verify")
    parser.add_argument("--mons", default="172.22.92.106,172.22.92.107,172.22.92.108")
    args = parser.parse_args()

    rbd_kr = args.secrets_dir / "ceph.client.cnpl-verify-rbd.keyring"
    fs_kr = args.secrets_dir / "ceph.client.cnpl-verify-fs.keyring"
    fs_sec = args.secrets_dir / "ceph.client.cnpl-verify-fs.secret"
    for p in (rbd_kr, fs_kr, fs_sec):
        if not p.is_file():
            raise RuntimeError(f"missing credential file: {p}")

    # 1. RBD 越权拒绝验证（禁止访问 auth、创建池、跨池读写或访问 CephFS）
    neg_auth = run(["ceph", "--id", "cnpl-verify-rbd", "-k", str(rbd_kr), "auth", "ls"], check=False)
    if neg_auth.returncode == 0:
        raise RuntimeError(f"security violation: client.cnpl-verify-rbd was allowed to run auth ls: {neg_auth.stdout}")

    neg_pool = run(["ceph", "--id", "cnpl-verify-rbd", "-k", str(rbd_kr), "osd", "pool", "create", "cnpl-denied"], check=False)
    if neg_pool.returncode == 0:
        raise RuntimeError("security violation: client.cnpl-verify-rbd was allowed to create a pool")

    neg_other_pool = run(["rbd", "--id", "cnpl-verify-rbd", "-k", str(rbd_kr), "ls", "cephfs.cnpl-cephfs.data"], check=False)
    if neg_other_pool.returncode == 0:
        raise RuntimeError(f"security violation: client.cnpl-verify-rbd accessed non-rbd pool: {neg_other_pool.stdout}")

    # 2. RBD 受限读写与卸载重挂校验
    img_spec = f"{args.rbd_pool}/verify-0703"
    payload = os.urandom(256 * 1024)
    expected_sha256 = hashlib.sha256(payload).hexdigest()
    mapped_dev = ""

    with tempfile.TemporaryDirectory(prefix="cnpl-ceph-verify-") as tmpdir:
        rbd_mnt = Path(tmpdir) / "rbd"
        fs_mnt = Path(tmpdir) / "cephfs"
        neg_mnt = Path(tmpdir) / "neg"
        rbd_mnt.mkdir()
        fs_mnt.mkdir()
        neg_mnt.mkdir()

        try:
            run(["rbd", "--id", "cnpl-verify-rbd", "-k", str(rbd_kr), "rm", img_spec], check=False)
            run(["rbd", "--id", "cnpl-verify-rbd", "-k", str(rbd_kr), "create", img_spec, "--size", "512M"])
            mapped_dev = run(["rbd", "--id", "cnpl-verify-rbd", "-k", str(rbd_kr), "map", img_spec]).stdout.strip()
            run(["mkfs.xfs", "-q", mapped_dev])
            run(["mount", mapped_dev, str(rbd_mnt)])
            (rbd_mnt / "probe.bin").write_bytes(payload)
            run(["sync"])
            run(["umount", str(rbd_mnt)])
            run(["rbd", "--id", "cnpl-verify-rbd", "-k", str(rbd_kr), "unmap", mapped_dev])
            mapped_dev = ""

            mapped_dev = run(["rbd", "--id", "cnpl-verify-rbd", "-k", str(rbd_kr), "map", img_spec]).stdout.strip()
            run(["mount", mapped_dev, str(rbd_mnt)])
            actual_rbd_sha = hashlib.sha256((rbd_mnt / "probe.bin").read_bytes()).hexdigest()
            if actual_rbd_sha != expected_sha256:
                raise RuntimeError(f"RBD data mismatch: {actual_rbd_sha} != {expected_sha256}")
            run(["umount", str(rbd_mnt)])
            run(["rbd", "--id", "cnpl-verify-rbd", "-k", str(rbd_kr), "unmap", mapped_dev])
            mapped_dev = ""
            run(["rbd", "--id", "cnpl-verify-rbd", "-k", str(rbd_kr), "rm", img_spec])
        finally:
            run(["umount", str(rbd_mnt)], check=False)
            if mapped_dev:
                run(["rbd", "--id", "cnpl-verify-rbd", "-k", str(rbd_kr), "unmap", mapped_dev], check=False)
            run(["rbd", "--id", "cnpl-verify-rbd", "-k", str(rbd_kr), "rm", img_spec], check=False)

        # 3. CephFS 越权拒绝验证（拒绝挂载根路径 / 与 /volumes/csi，拒绝操作 RBD）
        neg_rbd = run(["rbd", "--id", "cnpl-verify-fs", "-k", str(fs_kr), "ls", args.rbd_pool], check=False)
        if neg_rbd.returncode == 0:
            raise RuntimeError(f"security violation: client.cnpl-verify-fs was allowed to list RBD: {neg_rbd.stdout}")

        neg_root = run(
            [
                "mount", "-t", "ceph", f"{args.mons}:/", str(neg_mnt),
                "-o", f"name=cnpl-verify-fs,secretfile={fs_sec},mds_namespace={args.fs_name}",
            ],
            check=False,
        )
        if neg_root.returncode == 0:
            run(["umount", str(neg_mnt)], check=False)
            raise RuntimeError("security violation: client.cnpl-verify-fs was allowed to mount CephFS root /")

        neg_csi = run(
            [
                "mount", "-t", "ceph", f"{args.mons}:/volumes/csi", str(neg_mnt),
                "-o", f"name=cnpl-verify-fs,secretfile={fs_sec},mds_namespace={args.fs_name}",
            ],
            check=False,
        )
        if neg_csi.returncode == 0:
            run(["umount", str(neg_mnt)], check=False)
            raise RuntimeError("security violation: client.cnpl-verify-fs was allowed to mount /volumes/csi")

        # 4. CephFS 受限子卷组读写与卸载重挂校验
        target_path = f"/volumes/{args.verify_subvolumegroup}"
        try:
            run([
                "mount", "-t", "ceph", f"{args.mons}:{target_path}", str(fs_mnt),
                "-o", f"name=cnpl-verify-fs,secretfile={fs_sec},mds_namespace={args.fs_name}",
            ])
            (fs_mnt / "cephfs-probe.bin").write_bytes(payload)
            run(["sync"])
            run(["umount", str(fs_mnt)])

            run([
                "mount", "-t", "ceph", f"{args.mons}:{target_path}", str(fs_mnt),
                "-o", f"name=cnpl-verify-fs,secretfile={fs_sec},mds_namespace={args.fs_name}",
            ])
            actual_fs_sha = hashlib.sha256((fs_mnt / "cephfs-probe.bin").read_bytes()).hexdigest()
            if actual_fs_sha != expected_sha256:
                raise RuntimeError(f"CephFS data mismatch: {actual_fs_sha} != {expected_sha256}")
            (fs_mnt / "cephfs-probe.bin").unlink()
            run(["umount", str(fs_mnt)])
        finally:
            run(["umount", str(fs_mnt)], check=False)

    print(json.dumps({
        "rbd_rw_sha256": expected_sha256,
        "rbd_denied_auth_ls_rc": neg_auth.returncode,
        "rbd_denied_pool_create_rc": neg_pool.returncode,
        "rbd_denied_other_pool_rc": neg_other_pool.returncode,
        "cephfs_rw_sha256": expected_sha256,
        "cephfs_denied_root_rc": neg_root.returncode,
        "cephfs_denied_csi_rc": neg_csi.returncode,
        "cephfs_denied_rbd_ls_rc": neg_rbd.returncode,
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
