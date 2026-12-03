#!/usr/bin/env python3
"""使用 crictl 在 host-network 模式下执行真实容器自测并核验无 SELinux AVC 拒绝。"""

from __future__ import annotations

import argparse
import json
import subprocess
import tempfile
import time
from datetime import datetime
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
    parser.add_argument("--sandbox-image", required=True)
    parser.add_argument("--test-image", required=True)
    args = parser.parse_args()

    # 记录开始时间用于精确检索本次测试窗口内的 SELinux AVC
    start_ts = datetime.now().strftime("%H:%M:%S")

    info_proc = run(["crictl", "info"])
    info_data = json.loads(info_proc.stdout)
    conditions = {
        c.get("type"): c.get("status")
        for c in (info_data.get("status") or {}).get("conditions", [])
    }
    if conditions.get("RuntimeReady") is not True:
        raise RuntimeError(f"CRI RuntimeReady is not true: {conditions}")

    run(["crictl", "pull", args.sandbox_image])
    run(["crictl", "pull", args.test_image])

    pod_id = ""
    cid = ""
    with tempfile.TemporaryDirectory(prefix="cnpl-cri-test-") as tmpdir:
        tmp = Path(tmpdir)
        pod_cfg = {
            "metadata": {
                "name": "cnpl-cri-selftest-pod",
                "namespace": "default",
                "uid": "cnpl-cri-selftest-uid-0702",
                "attempt": 1,
            },
            "linux": {
                "cgroup_parent": "/system.slice",
                "security_context": {
                    "namespace_options": {"network": 2}
                }
            },
            "log_directory": str(tmp),
        }
        ctr_cfg = {
            "metadata": {"name": "selftest"},
            "image": {"image": args.test_image},
            "command": [
                "/bin/sh",
                "-c",
                "id && uname -r && test -f /etc/os-release || true; echo CNPL_CRI_HOSTNET_OK",
            ],
            "log_path": "selftest.log",
            "linux": {
                "security_context": {
                    "run_as_user": {"value": 0}
                }
            },
        }
        pod_json = tmp / "pod.json"
        ctr_json = tmp / "ctr.json"
        pod_json.write_text(json.dumps(pod_cfg), encoding="utf-8")
        ctr_json.write_text(json.dumps(ctr_cfg), encoding="utf-8")

        try:
            # 清理可能残留的同名测试沙箱
            stale = run(["crictl", "pods", "-q", "--name", "cnpl-cri-selftest-pod"], check=False).stdout.split()
            for old_pod in stale:
                run(["crictl", "stopp", old_pod], check=False)
                run(["crictl", "rmp", old_pod], check=False)

            pod_id = run(["crictl", "runp", str(pod_json)]).stdout.strip()
            cid = run(["crictl", "create", pod_id, str(ctr_json), str(pod_json)]).stdout.strip()
            run(["crictl", "start", cid])

            state = ""
            exit_code = None
            deadline = time.time() + 30
            while time.time() < deadline:
                insp = json.loads(run(["crictl", "inspect", cid]).stdout)
                status = insp.get("status") or {}
                state = status.get("state", "")
                if state == "CONTAINER_EXITED":
                    exit_code = status.get("exitCode")
                    break
                time.sleep(0.5)

            if state != "CONTAINER_EXITED" or exit_code != 0:
                raise RuntimeError(f"container did not exit cleanly: state={state!r}, exitCode={exit_code!r}")

            logs = run(["crictl", "logs", cid]).stdout.strip()
            if "CNPL_CRI_HOSTNET_OK" not in logs:
                raise RuntimeError(f"unexpected container logs: {logs!r}")
        finally:
            if cid:
                run(["crictl", "rm", "-f", cid], check=False)
            if pod_id:
                run(["crictl", "stopp", pod_id], check=False)
                run(["crictl", "rmp", pod_id], check=False)

    avc_proc = run(["ausearch", "-m", "avc,user_avc", "-ts", start_ts], check=False)
    # ausearch 返回 1 表示 "<no matches>"（无 AVC 拒绝）
    if avc_proc.returncode == 0:
        raise RuntimeError(f"SELinux AVC detected during CRI test:\n{avc_proc.stdout}\n{avc_proc.stderr}")
    if avc_proc.returncode not in (1,) and "<no matches>" not in avc_proc.stderr:
        raise RuntimeError(f"ausearch failed (rc={avc_proc.returncode}): {avc_proc.stderr}")

    print(json.dumps({
        "runtime_ready": conditions.get("RuntimeReady"),
        "network_ready": conditions.get("NetworkReady"),
        "exit_code": exit_code,
        "logs": logs.splitlines(),
        "avc_denials": 0,
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
