#!/usr/bin/env python3
"""核验 storage 节点的 Ceph OSD 候选盘处于未分区、无文件系统/LVM 签名且未写入 fstab 的原始空盘状态。"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path


def run_cmd(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, text=True, capture_output=True, check=False)


def find_root_disks() -> set[str]:
    proc = run_cmd(["findmnt", "-n", "-o", "SOURCE", "/"])
    if proc.returncode != 0 or not proc.stdout.strip():
        raise RuntimeError(f"无法定位根文件系统设备: {proc.stderr.strip()}")
    root_src = proc.stdout.strip()
    # lsblk -s 向上追溯底层磁盘（兼容分区与 LVM/DM 设备）
    blk = run_cmd(["lsblk", "-s", "-n", "-r", "-o", "NAME,TYPE", root_src])
    if blk.returncode != 0:
        raise RuntimeError(f"无法解析根设备底层磁盘 ({root_src}): {blk.stderr.strip()}")
    disks = set()
    for line in blk.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "disk":
            disks.add(parts[0])
    if not disks:
        raise RuntimeError(f"未找到根文件系统所在磁盘 ({root_src}): {blk.stdout.strip()}")
    return disks


def collect_disk_symlinks(dev_name: str, subdir: str) -> list[str]:
    base = Path("/dev/disk") / subdir
    if not base.exists():
        return []
    target = Path("/dev") / dev_name
    matches: list[str] = []
    for entry in sorted(base.iterdir()):
        try:
            if entry.resolve() == target:
                matches.append(str(entry))
        except OSError:
            continue
    return matches


def check_fstab_clean(dev_name: str, candidate_paths: list[str]) -> None:
    fstab = Path("/etc/fstab")
    if not fstab.exists():
        return
    refs = {f"/dev/{dev_name}", *candidate_paths}
    for lineno, raw in enumerate(fstab.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        first_col = line.split()[0]
        if first_col in refs:
            raise RuntimeError(f"/etc/fstab 第 {lineno} 行引用了候选 OSD 盘: {raw}")
        if first_col.startswith("/dev/"):
            try:
                if Path(first_col).resolve() == Path("/dev") / dev_name:
                    raise RuntimeError(f"/etc/fstab 第 {lineno} 行通过符号链接引用了候选 OSD 盘: {raw}")
            except OSError:
                pass


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--expected-gib", type=int, default=80)
    args = parser.parse_args()

    expected_bytes = args.expected_gib * (1024**3)
    root_disks = find_root_disks()

    proc = run_cmd(["lsblk", "-J", "-b", "-o", "NAME,TYPE,SIZE,MODEL,SERIAL,WWN,ROTA,TRAN"])
    if proc.returncode != 0:
        print(f"ERROR: lsblk 执行失败: {proc.stderr.strip()}", file=sys.stderr)
        return 1

    data = json.loads(proc.stdout)
    candidates: list[dict] = []
    for dev in data.get("blockdevices", []):
        if dev.get("type") != "disk":
            continue
        name = dev.get("name", "")
        if not name or name in root_disks or name.startswith(("zram", "loop", "sr")):
            continue
        candidates.append(dev)

    if len(candidates) != 1:
        print(
            f"ERROR: 预期恰好 1 块非系统空盘（{args.expected_gib} GiB），实际发现 {len(candidates)} 块: "
            f"{[c.get('name') for c in candidates]}（root_disks={sorted(root_disks)}）",
            file=sys.stderr,
        )
        return 1

    disk = candidates[0]
    dev_name = disk["name"]
    dev_path = f"/dev/{dev_name}"
    actual_bytes = int(disk.get("size") or 0)
    if actual_bytes != expected_bytes:
        print(
            f"ERROR: {dev_path} 容量为 {actual_bytes} bytes（{actual_bytes / (1024**3):.2f} GiB），"
            f"预期 {expected_bytes} bytes（{args.expected_gib} GiB）",
            file=sys.stderr,
        )
        return 1

    if disk.get("children"):
        print(f"ERROR: {dev_path} 存在分区或子设备: {disk['children']}", file=sys.stderr)
        return 1

    fs_proc = run_cmd(["lsblk", "-n", "-r", "-o", "FSTYPE,MOUNTPOINT", dev_path])
    if fs_proc.returncode != 0:
        print(f"ERROR: lsblk 读取 {dev_path} 失败: {fs_proc.stderr.strip()}", file=sys.stderr)
        return 1
    if fs_proc.stdout.strip():
        print(f"ERROR: {dev_path} 已有文件系统或挂载点: {fs_proc.stdout.strip()!r}", file=sys.stderr)
        return 1

    # blkid -p 返回 2 表示未检测到任何分区表、文件系统或 LVM/RAID 签名
    blkid_proc = run_cmd(["blkid", "-p", dev_path])
    if blkid_proc.returncode != 2 or blkid_proc.stdout.strip():
        print(
            f"ERROR: {dev_path} 非空白设备（blkid -p rc={blkid_proc.returncode}, out={blkid_proc.stdout.strip()!r}）",
            file=sys.stderr,
        )
        return 1

    by_id = collect_disk_symlinks(dev_name, "by-id")
    by_path = collect_disk_symlinks(dev_name, "by-path")
    if not by_id:
        print(f"ERROR: 未在 /dev/disk/by-id/ 找到 {dev_path} 的稳定设备标识", file=sys.stderr)
        return 1

    try:
        check_fstab_clean(dev_name, by_id + by_path)
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    result = {
        "device": dev_path,
        "size_bytes": actual_bytes,
        "size_gib": args.expected_gib,
        "model": (disk.get("model") or "").strip(),
        "serial": (disk.get("serial") or "").strip(),
        "wwn": (disk.get("wwn") or "").strip(),
        "rota": bool(disk.get("rota")),
        "tran": (disk.get("tran") or "").strip(),
        "by_id": by_id,
        "by_path": by_path,
    }
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
