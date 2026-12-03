#!/usr/bin/env python3
"""校验 cloud-init status --format json：仅豁免 Stage 04 已登记的 user 字段弃用告警。"""

from __future__ import annotations

import json
import subprocess
import sys

EXEMPT_DEPRECATED_MSG = (
    "'user' of type string is deprecated in 22.2 and scheduled to be removed in 27.2. "
    "Use 'users' list instead."
)


def fail(msg: str) -> int:
    print(f"CLOUD-INIT CHECK FAILED: {msg}", file=sys.stderr)
    return 1


def main() -> int:
    try:
        proc = subprocess.run(
            ["cloud-init", "status", "--format", "json"],
            text=True,
            capture_output=True,
            check=False,
        )
    except OSError as exc:
        return fail(f"无法执行 cloud-init: {exc}")

    if proc.returncode not in (0, 2):
        return fail(
            f"异常退出码 rc={proc.returncode}, stdout={proc.stdout.strip()!r}, stderr={proc.stderr.strip()!r}"
        )

    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        return fail(f"无法解析 JSON 输出 ({exc}): {proc.stdout.strip()!r}")

    if not isinstance(data, dict):
        return fail(f"输出不是 JSON 对象: {type(data).__name__}")

    status = data.get("status")
    ext_status = data.get("extended_status")
    errors = data.get("errors")
    rec_errors = data.get("recoverable_errors")

    if status != "done":
        return fail(f"Cloud-Init 未完成或被禁用: status={status!r}, extended_status={ext_status!r}")

    if not isinstance(errors, list) or len(errors) > 0:
        return fail(f"Cloud-Init 存在错误: errors={errors!r}")

    if not isinstance(rec_errors, dict):
        return fail(f"recoverable_errors 格式异常: {rec_errors!r}")

    if proc.returncode == 0:
        if ext_status != "done" or len(rec_errors) > 0:
            return fail(
                f"rc=0 但状态异常: extended_status={ext_status!r}, recoverable_errors={rec_errors!r}"
            )
        print("cloud-init OK: status=done, errors=[], recoverable_errors={}")
        return 0

    # rc == 2: 仅允许 Stage 04 已记录的单个 user 字段弃用告警，且不能伴随其他可恢复错误
    if ext_status != "degraded done" or not rec_errors:
        return fail(
            f"rc=2 状态异常: extended_status={ext_status!r}, recoverable_errors={rec_errors!r}"
        )

    extra_keys = set(rec_errors.keys()) - {"DEPRECATED"}
    if extra_keys:
        return fail(f"存在未豁免的可恢复错误类别 {sorted(extra_keys)}: {rec_errors!r}")

    dep_list = rec_errors.get("DEPRECATED")
    if not isinstance(dep_list, list) or not dep_list:
        return fail(f"DEPRECATED 字段为空或格式异常: {rec_errors!r}")

    unexempted = [msg for msg in dep_list if msg != EXEMPT_DEPRECATED_MSG]
    if unexempted:
        return fail(f"存在未豁免的 DEPRECATED 告警: {unexempted!r}")

    print(
        "cloud-init OK (narrow exemption): status=done, extended_status=degraded done, "
        f"deprecated_count={len(dep_list)}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
