#!/usr/bin/env python3
"""pveprod Ansible 控制端辅助脚本：集合兼容性解析、模块加载校验与运行环境只读自检。"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import os
import shutil
import ssl
import subprocess
import sys
import tarfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


def sanitize_url(url: str) -> str:
    parsed = urllib.parse.urlsplit(url)
    netloc = parsed.hostname or ""
    if parsed.port:
        netloc = f"{netloc}:{parsed.port}"
    return urllib.parse.urlunsplit((parsed.scheme, netloc, parsed.path, "", ""))


def galaxy_source_url(url: str) -> str:
    base = os.environ.get("CNPL_GALAXY_SERVER", "").rstrip("/")
    if "/repository/" not in base:
        return url
    source = urllib.parse.urlsplit(base)
    target = urllib.parse.urlsplit(urllib.parse.urljoin(base + "/", url))
    if (target.scheme, target.netloc) == (source.scheme, source.netloc) and target.path.startswith("/repository/"):
        return urllib.parse.urlunsplit(target)
    path = target.path.lstrip("/")
    if not path.startswith(("api/", "download/")):
        raise RuntimeError("Galaxy returned an artifact outside the managed Nexus repository")
    return base + "/" + path + ("?" + target.query if target.query else "")


def galaxy_request(url: str, headers: dict[str, str], timeout: int):
    url = galaxy_source_url(url)
    base = os.environ.get("CNPL_GALAXY_SERVER", "")
    token = os.environ.get("CNPL_GALAXY_TOKEN", "")
    managed = "/repository/" in base
    if managed and token:
        headers = {**headers, "Authorization": "Bearer " + token}

    class RepositoryRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, response_headers, newurl):
            if managed and (urllib.parse.urlsplit(newurl).scheme, urllib.parse.urlsplit(newurl).netloc) != (urllib.parse.urlsplit(base).scheme, urllib.parse.urlsplit(base).netloc):
                raise RuntimeError("Nexus Galaxy redirected outside the managed origin")
            return super().redirect_request(req, fp, code, msg, response_headers, newurl)

    opener = urllib.request.build_opener(RepositoryRedirect(), urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    return opener.open(urllib.request.Request(url, headers=headers), timeout=timeout)


def fetch_json(url: str, timeout: int = 30) -> dict:
    with galaxy_request(url, {"Accept": "application/json", "User-Agent": "cnpl-bootstrap/1.0"}, timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def download_verified(url: str, dest: Path, expected_sha256: str, timeout: int = 60) -> None:
    if dest.exists() and sha256_file(dest) == expected_sha256:
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + ".part")
    with galaxy_request(url, {"User-Agent": "cnpl-bootstrap/1.0"}, timeout) as resp, part.open("wb") as out:
        shutil.copyfileobj(resp, out)
    actual = sha256_file(part)
    if actual != expected_sha256:
        part.unlink(missing_ok=True)
        raise RuntimeError(f"SHA-256 校验失败 ({dest.name}): got={actual}, expected={expected_sha256}")
    part.replace(dest)


def read_collection_requires_ansible(collections_dir: Path) -> str | None:
    col_root = collections_dir / "ansible_collections" / "ansible" / "posix"
    runtime_yml = col_root / "meta" / "runtime.yml"
    if runtime_yml.exists():
        import yaml

        data = yaml.safe_load(runtime_yml.read_text(encoding="utf-8")) or {}
        if isinstance(data, dict) and data.get("requires_ansible"):
            return str(data["requires_ansible"])
    manifest = col_root / "MANIFEST.json"
    if manifest.exists():
        data = json.loads(manifest.read_text(encoding="utf-8"))
        info = data.get("collection_info") or {}
        if info.get("requires_ansible"):
            return str(info["requires_ansible"])
    return None


def read_collection_version(collections_dir: Path) -> str:
    manifest = collections_dir / "ansible_collections" / "ansible" / "posix" / "MANIFEST.json"
    if not manifest.exists():
        raise RuntimeError(f"未找到集合 MANIFEST.json: {manifest}")
    data = json.loads(manifest.read_text(encoding="utf-8"))
    ver = (data.get("collection_info") or {}).get("version")
    if not ver:
        raise RuntimeError(f"MANIFEST.json 缺少版本信息: {manifest}")
    return str(ver)


def check_ansible_compat(core_version: str, requires_ansible: str | None) -> tuple[bool, str]:
    if not requires_ansible:
        return True, "未声明 requires_ansible"
    from packaging.specifiers import SpecifierSet
    from packaging.version import Version

    core_v = Version(core_version)
    # 比较主次补丁基线，避免开发/post后缀影响正常兼容判断
    base_v = Version(core_v.base_version)
    spec = SpecifierSet(requires_ansible)
    ok = base_v in spec or core_v in spec
    return ok, f"requires_ansible='{requires_ansible}' vs ansible-core={core_version}"


def check_module_loading(venv_dir: Path, collections_dir: Path) -> None:
    env = os.environ.copy()
    env["ANSIBLE_COLLECTIONS_PATH"] = str(collections_dir)
    env["ANSIBLE_COLLECTIONS_SCAN_SYS_PATH"] = "False"

    py_bin = venv_dir / "bin" / "python"
    doc_bin = venv_dir / "bin" / "ansible-doc"

    doc_proc = subprocess.run(
        [str(doc_bin), "-t", "module", "ansible.posix.selinux", "ansible.posix.firewalld"],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    if doc_proc.returncode != 0:
        raise RuntimeError(f"ansible-doc 加载模块失败: {doc_proc.stderr.strip() or doc_proc.stdout.strip()}")

    probe_code = """
import sys
from ansible.plugins.loader import init_plugin_loader, module_loader

init_plugin_loader()
for mod in ("ansible.posix.selinux", "ansible.posix.firewalld"):
    ctx = module_loader.find_plugin_with_context(mod)
    if not ctx or not ctx.resolved or not ctx.plugin_resolved_path:
        raise SystemExit(f"module_loader failed to resolve {mod}")
    print(f"loaded {mod} -> {ctx.plugin_resolved_path}")
"""
    mod_proc = subprocess.run(
        [str(py_bin), "-c", probe_code],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    if mod_proc.returncode != 0:
        raise RuntimeError(f"Python 模块加载失败: {mod_proc.stderr.strip() or mod_proc.stdout.strip()}")


def cmd_resolve_collection(args: argparse.Namespace) -> int:
    from packaging.version import Version

    base_url = args.galaxy_url.rstrip("/")
    os.environ["CNPL_GALAXY_SERVER"] = base_url
    index_url = (
        f"{base_url}/api/v3/plugin/ansible/content/published/collections/"
        "index/ansible/posix/versions/?limit=100"
    )
    versions: list[dict] = []
    next_url: str | None = index_url
    while next_url:
        payload = fetch_json(next_url)
        versions.extend(payload.get("data") or [])
        nxt = (payload.get("links") or {}).get("next")
        next_url = urllib.parse.urljoin(base_url, nxt) if nxt else None

    candidates: list[tuple[Version, dict]] = []
    for item in versions:
        raw_ver = item.get("version")
        if not raw_ver:
            continue
        parsed = Version(raw_ver)
        if parsed.is_prerelease or parsed.is_devrelease:
            continue
        candidates.append((parsed, item))

    candidates.sort(key=lambda pair: pair[0], reverse=True)
    if not candidates:
        print("ERROR: Galaxy 未返回可用的 ansible.posix 稳定版本", file=sys.stderr)
        return 1

    venv_dir = Path(args.venv)
    cache_dir = Path(args.cache_dir)
    staging_cols = Path(args.staging_collections)
    galaxy_bin = venv_dir / "bin" / "ansible-galaxy"

    reasons: list[str] = []
    for parsed_ver, item in candidates:
        ver_str = str(parsed_ver)
        req_meta = item.get("requires_ansible")
        ok, detail = check_ansible_compat(args.ansible_core_version, req_meta)
        if not ok:
            reason = f"跳过 ansible.posix {ver_str}（元数据不兼容：{detail}）"
            print(reason, file=sys.stderr)
            reasons.append(reason)
            continue

        href = item.get("href")
        if not href:
            reasons.append(f"跳过 ansible.posix {ver_str}（缺少 href）")
            continue
        detail_url = urllib.parse.urljoin(base_url, href)
        detail_doc = fetch_json(detail_url)
        download_url = detail_doc.get("download_url")
        sha256 = (detail_doc.get("artifact") or {}).get("sha256")
        if not download_url or not sha256:
            reasons.append(f"跳过 ansible.posix {ver_str}（缺少 download_url 或 sha256）")
            continue

        tarball = cache_dir / f"ansible-posix-{ver_str}.tar.gz"
        try:
            download_verified(download_url, tarball, sha256)
        except (urllib.error.URLError, RuntimeError, OSError) as exc:
            reason = f"跳过 ansible.posix {ver_str}（下载/校验失败：{exc}）"
            print(reason, file=sys.stderr)
            reasons.append(reason)
            continue

        # 先检查 tarball 内实际 runtime/manifest 元数据，再安装到候选目录测试模块加载
        if staging_cols.exists():
            shutil.rmtree(staging_cols)
        staging_cols.mkdir(parents=True, exist_ok=True)
        inst = subprocess.run(
            [str(galaxy_bin), "collection", "install", str(tarball), "-p", str(staging_cols), "--offline", "--force"],
            text=True,
            capture_output=True,
            check=False,
        )
        if inst.returncode != 0:
            reason = f"跳过 ansible.posix {ver_str}（离线安装失败：{inst.stderr.strip() or inst.stdout.strip()}）"
            print(reason, file=sys.stderr)
            reasons.append(reason)
            continue

        actual_req = read_collection_requires_ansible(staging_cols) or req_meta
        ok_actual, detail_actual = check_ansible_compat(args.ansible_core_version, actual_req)
        if not ok_actual:
            reason = f"跳过 ansible.posix {ver_str}（包内元数据不兼容：{detail_actual}）"
            print(reason, file=sys.stderr)
            reasons.append(reason)
            continue

        try:
            check_module_loading(venv_dir, staging_cols)
        except RuntimeError as exc:
            reason = f"跳过 ansible.posix {ver_str}（模块加载失败：{exc}）"
            print(reason, file=sys.stderr)
            reasons.append(reason)
            continue

        result = {
            "version": ver_str,
            "requires_ansible": actual_req,
            "tarball": str(tarball),
            "sha256": sha256,
            "source": sanitize_url(galaxy_source_url(download_url)),
            "skipped_reasons": reasons,
        }
        print(json.dumps(result, ensure_ascii=False))
        return 0

    print("ERROR: 没有找到与当前 ansible-core 兼容的 ansible.posix 稳定版本:", file=sys.stderr)
    for r in reasons:
        print(f"  - {r}", file=sys.stderr)
    return 1


def cmd_verify_env(args: argparse.Namespace) -> int:
    venv_dir = Path(args.venv)
    collections_dir = Path(args.collections)
    ansible_dir = Path(args.ansible_dir)
    py_bin = venv_dir / "bin" / "python"
    pb_bin = venv_dir / "bin" / "ansible-playbook"

    if not py_bin.exists():
        print(f"ERROR: 缺少 venv Python: {py_bin}", file=sys.stderr)
        return 1

    if sys.version_info < (3, 12):
        print(f"ERROR: Python >= 3.12 required, got {sys.version}", file=sys.stderr)
        return 1

    pip_check = subprocess.run([str(py_bin), "-m", "pip", "check"], text=True, capture_output=True, check=False)
    if pip_check.returncode != 0:
        print(f"ERROR: pip check 失败:\n{pip_check.stdout}\n{pip_check.stderr}", file=sys.stderr)
        return 1

    core_ver = importlib.metadata.version("ansible-core")
    posix_ver = read_collection_version(collections_dir)
    req_ansible = read_collection_requires_ansible(collections_dir)
    compat_ok, compat_detail = check_ansible_compat(core_ver, req_ansible)
    if not compat_ok:
        print(f"ERROR: 集合兼容性不满足: {compat_detail}", file=sys.stderr)
        return 1

    check_module_loading(venv_dir, collections_dir)

    playbooks = ["playbooks/admin.yml", "playbooks/base.yml", "playbooks/verify.yml", "playbooks/updates.yml"]
    env = os.environ.copy()
    env["ANSIBLE_COLLECTIONS_PATH"] = str(collections_dir)
    env["ANSIBLE_COLLECTIONS_SCAN_SYS_PATH"] = "False"
    for pb in playbooks:
        pb_path = ansible_dir / pb
        if not pb_path.exists():
            print(f"ERROR: 缺少 playbook: {pb_path}", file=sys.stderr)
            return 1
        proc = subprocess.run(
            [str(pb_bin), "--syntax-check", pb],
            cwd=str(ansible_dir),
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )
        if proc.returncode != 0:
            print(f"ERROR: syntax-check 失败 ({pb}):\n{proc.stdout}\n{proc.stderr}", file=sys.stderr)
            return 1

    vms_yaml = ansible_dir.parent / "inventory" / "vms.yaml"
    inv_file = ansible_dir / "inventories" / "pveprod" / "hosts.yml"
    check_inv = ansible_dir / "scripts" / "check-inventory.py"
    if vms_yaml.exists() and check_inv.exists():
        inv_proc = subprocess.run(
            [str(py_bin), str(check_inv), "--vms", str(vms_yaml), "--inventory", str(inv_file)],
            text=True,
            capture_output=True,
            check=False,
        )
        if inv_proc.returncode != 0:
            print(f"ERROR: inventory 校验失败:\n{inv_proc.stdout}\n{inv_proc.stderr}", file=sys.stderr)
            return 1

    print(f"python={sys.version.split()[0]}")
    print(f"ansible-core={core_ver}")
    print(f"ansible.posix={posix_ver} ({compat_detail})")
    print(f"collections_path={collections_dir}")
    print("modules_loaded=ansible.posix.selinux,ansible.posix.firewalld")
    print(f"syntax_checked={','.join(playbooks)}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_col = sub.add_parser("resolve-collection")
    p_col.add_argument("--ansible-core-version", required=True)
    p_col.add_argument("--galaxy-url", default="https://galaxy.ansible.com")
    p_col.add_argument("--cache-dir", required=True)
    p_col.add_argument("--staging-collections", required=True)
    p_col.add_argument("--venv", required=True)

    p_ver = sub.add_parser("verify-env")
    p_ver.add_argument("--venv", required=True)
    p_ver.add_argument("--collections", required=True)
    p_ver.add_argument("--ansible-dir", required=True)

    args = parser.parse_args()
    if args.cmd == "resolve-collection":
        return cmd_resolve_collection(args)
    if args.cmd == "verify-env":
        return cmd_verify_env(args)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
