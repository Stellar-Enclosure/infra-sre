#!/usr/bin/env python3
"""Verify Stage 12 Harbor manifests, chart archives and controlled host packages."""

import argparse
import base64
import hashlib
import json
import os
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from harbor_project import PROJECT, REGISTRY, ROBOTS, check_admin, read_secret

ROOT = Path(__file__).resolve().parent
STATE = Path.home() / ".local/state/cnpl/pveprod-12-artifacts"
HELM = Path.home() / ".local/bin/helm"
REPOSITORY = f"{REGISTRY}/{PROJECT}"


def lock_rows(filename):
    for line in (ROOT / filename).read_text().splitlines():
        if line and not line.startswith("#"):
            yield line.split("\t")


def sha256_path(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def run(*args):
    return subprocess.run(args, check=True, capture_output=True, timeout=90).stdout


def verify_manifest(ref, digest, auth):
    output = run("skopeo", "inspect", "--authfile", auth, "--raw", f"docker://{ref}")
    if f"sha256:{hashlib.sha256(output).hexdigest()}" != digest:
        raise RuntimeError(f"Manifest digest mismatch for {ref}")


def verify_chart(row, auth, temp):
    name, version, _url, archive_sha, digest = row
    ref = f"{REPOSITORY}/charts/{name}"
    verify_manifest(f"{ref}:{version}", digest, auth)
    destination = Path(temp) / name
    destination.mkdir()
    run(HELM, "pull", "--registry-config", auth, "--destination", destination, f"oci://{ref}@{digest}")
    archives = list(destination.glob("*.tgz"))
    if len(archives) != 1 or sha256_path(archives[0]) != archive_sha:
        raise RuntimeError(f"Chart archive SHA-256 mismatch for {name}")
    print(f"Chart {name}:{version}@{digest}", flush=True)


def verify_image(row, auth):
    name, source, digest = row
    ref = f"{REPOSITORY}/{name}"
    tag = source.rsplit(":", 1)[1]
    verify_manifest(f"{ref}:{tag}", digest, auth)
    verify_manifest(f"{ref}@{digest}", digest, auth)
    config = json.loads(run("skopeo", "inspect", "--authfile", auth, "--config", f"docker://{ref}@{digest}"))
    if (config.get("os"), config.get("architecture")) != ("linux", "amd64"):
        raise RuntimeError(f"Unexpected image platform for {name}")
    print(f"Image {name}:{tag}@{digest} linux/amd64", flush=True)


def restore_image(row, reader, writer, platform_reader):
    name, source, digest = row
    source_repository, tag = source.rsplit(":", 1)
    ref = f"{REPOSITORY}/{name}:{tag}"
    existing = subprocess.run(
        ["skopeo", "inspect", "--authfile", reader, "--raw", f"docker://{ref}"],
        capture_output=True,
        timeout=90,
    )
    if existing.returncode:
        absent = (b"manifest unknown", b"name unknown", b"not found")
        if not any(code in existing.stderr.lower() for code in absent):
            raise RuntimeError(f"Unable to check existing tag {ref}")
        source_auth = platform_reader if source.startswith("stage11-platform/") else reader
        pinned_source = f"{REGISTRY}/{source_repository}@{digest}"
        verify_manifest(pinned_source, digest, source_auth)
        subprocess.run([
            "skopeo", "copy", "--quiet", "--preserve-digests", "--retry-times", "2",
            "--src-authfile", source_auth, "--dest-authfile", writer,
            f"docker://{pinned_source}", f"docker://{ref}",
        ], check=True, timeout=600)
    verify_image(row, reader)


def verify_package(row):
    relative, _url, digest = row
    package = STATE / "packages" / relative
    if sha256_path(package) != digest:
        raise RuntimeError(f"Host package SHA-256 mismatch for {relative}")
    print(f"Host package {relative} sha256:{digest}", flush=True)


def auth_file(folder, role, record):
    path = Path(folder) / f"{role}.json"
    credential = base64.b64encode(f"{record['name']}:{record['secret']}".encode()).decode()
    path.write_text(json.dumps({"auths": {REGISTRY: {"auth": credential}}}))
    return path


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--restore-images", action="store_true", help="restore missing tags from their locked Harbor sources")
    args = cli.parse_args()
    check_admin()
    os.umask(0o077)
    records = json.loads(read_secret(ROBOTS))
    with tempfile.TemporaryDirectory() as temp:
        auth = auth_file(temp, "reader", records["read"])
        for row in lock_rows("charts.tsv"):
            verify_chart(row, auth, temp)
        with ThreadPoolExecutor(max_workers=4) as pool:
            if args.restore_images:
                writer = auth_file(temp, "writer", records["import"])
                platform_robots = json.loads(read_secret(ROBOTS.with_name("stage11-harbor-robots.json")))
                platform_reader = auth_file(temp, "platform", platform_robots["platform-runner"])
                list(pool.map(lambda row: restore_image(row, auth, writer, platform_reader), lock_rows("images.tsv")))
            else:
                list(pool.map(lambda row: verify_image(row, auth), lock_rows("images.tsv")))
        for row in lock_rows("packages.tsv"):
            verify_package(row)


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        raise SystemExit(f"Artifact verification command failed ({error.returncode}): {error.cmd[0]}") from None
    except RuntimeError as error:
        raise SystemExit(str(error)) from None
