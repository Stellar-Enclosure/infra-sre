#!/usr/bin/env python3
"""Verify Stage 13 artifacts or repopulate missing immutable Harbor tags on admin."""

import argparse
import base64
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile

from harbor_project import HOME, PROJECT, REGISTRY, ROBOTS, SECRETS, check_admin, read_secret

ROOT = Path(__file__).resolve().parent
STATE = HOME / ".local/state/cnpl/pveprod-13-artifacts"
DOWNLOADS = STATE / "downloads"
HELM = HOME / ".local/bin/helm"
REPOSITORY = f"{REGISTRY}/{PROJECT}"


def lock_rows(name):
    for line in (ROOT / name).read_text().splitlines():
        if line and not line.startswith("#"):
            yield line.split("\t")


def run(*args):
    return subprocess.run(args, check=True, capture_output=True, timeout=600).stdout


def auth_file(folder, role, record):
    path = Path(folder) / f"{role}.json"
    credential = base64.b64encode(f"{record['name']}:{record['secret']}".encode()).decode()
    path.write_text(json.dumps({"auths": {REGISTRY: {"auth": credential}}}))
    return path


def get_manifest(reference, auth, *, allow_missing=False):
    result = subprocess.run(
        ["skopeo", "inspect", "--authfile", auth, "--raw", reference],
        capture_output=True,
        timeout=90,
    )
    if result.returncode:
        missing = (b"manifest unknown", b"name unknown", b"not found")
        if allow_missing and any(fragment in result.stderr.lower() for fragment in missing):
            return None
        raise RuntimeError(f"Unable to read manifest for {reference}")
    return f"sha256:{hashlib.sha256(result.stdout).hexdigest()}"


def verify_digest(subject, actual, expected):
    if actual != expected:
        raise RuntimeError(f"Digest mismatch for {subject}: expected {expected}, got {actual}")


def file_digest(path):
    with path.open("rb") as payload:
        return hashlib.file_digest(payload, "sha256").hexdigest()


def prepare_chart_layout(directory, archive, digest, archive_sha):
    manifest = ROOT / "chart-oci/manifest.json"
    config = ROOT / "chart-oci/config.json"
    verify_digest(manifest, "sha256:" + file_digest(manifest), digest)
    chart = json.loads(manifest.read_bytes())
    config_sha = file_digest(config)
    verify_digest(config, "sha256:" + config_sha, chart["config"]["digest"])
    verify_digest(archive, file_digest(archive), archive_sha)
    verify_digest(archive, "sha256:" + archive_sha, chart["layers"][0]["digest"])
    layout = Path(directory) / "layout"
    blobs = layout / "blobs/sha256"
    blobs.mkdir(parents=True)
    shutil.copyfile(manifest, blobs / digest.removeprefix("sha256:"))
    shutil.copyfile(config, blobs / config_sha)
    shutil.copyfile(archive, blobs / archive_sha)
    (layout / "oci-layout").write_text('{"imageLayoutVersion":"1.0.0"}')
    (layout / "index.json").write_text(json.dumps({
        "schemaVersion": 2,
        "manifests": [{
            "mediaType": "application/vnd.oci.image.manifest.v1+json",
            "digest": digest,
            "size": manifest.stat().st_size,
        }],
    }))
    return f"oci:{layout}"


def verify_chart(row, reader, writer):
    name, version, url, archive_sha, digest = row
    reference = f"{REPOSITORY}/charts/{name}"
    tag = f"docker://{reference}:{version}"
    actual = get_manifest(tag, reader, allow_missing=bool(writer))
    with tempfile.TemporaryDirectory(dir=STATE) as directory:
        if actual is None:
            archive = DOWNLOADS / f"{name}-{version}.tgz"
            if not archive.exists():
                archive = Path(directory) / f"{name}-{version}.tgz"
                run("curl", "--fail", "--location", "--silent", "--show-error",
                    "--proto", "=https", "--proto-redir", "=https", "--max-time", "90",
                    "--output", archive, url)
            source = prepare_chart_layout(directory, archive, digest, archive_sha)
            run("skopeo", "copy", "--quiet", "--preserve-digests",
                "--dest-authfile", writer, source, tag)
            actual = get_manifest(tag, reader)
        verify_digest(tag, actual, digest)
        pullback = Path(directory) / "pullback"
        pullback.mkdir()
        run(HELM, "pull", "--registry-config", reader, "--destination", pullback,
            f"oci://{reference}@{digest}")
        archives = list(pullback.glob("*.tgz"))
        if len(archives) != 1:
            raise RuntimeError(f"Expected one chart archive for {name}")
        verify_digest(name, file_digest(archives[0]), archive_sha)
    print(f"Chart {reference}:{version}@{digest}", flush=True)


def verify_image(row, reader, writer, credential_dir):
    name, upstream, digest = row
    upstream_repo, tag = upstream.rsplit(":", 1)
    image = f"{REPOSITORY}/{name}"
    destination = f"docker://{image}:{tag}"
    existing = get_manifest(destination, reader, allow_missing=bool(writer))
    if existing is None:
        if upstream_repo.startswith(f"{REGISTRY}/stage12-observability/"):
            previous = json.loads(read_secret(SECRETS / "stage12-harbor-robots.json"))
            source_auth = auth_file(credential_dir, "stage12-reader", previous["read"])
            source = f"docker://{upstream_repo}@{digest}"
        else:
            source_auth = reader
            layout = DOWNLOADS / name
            upstream_mirror = upstream_repo.replace("docker.io/", f"{REGISTRY}/proxy-dockerhub/", 1)
            source = f"oci:{layout}" if layout.is_dir() else f"docker://{upstream_mirror}@{digest}"
        verify_digest(source, get_manifest(source, source_auth), digest)
        run("skopeo", "copy", "--quiet", "--preserve-digests", "--retry-times", "2",
            "--src-authfile", source_auth, "--dest-authfile", writer, source, destination)
        existing = get_manifest(destination, reader)
    verify_digest(destination, existing, digest)
    reference = f"docker://{image}@{digest}"
    verify_digest(reference, get_manifest(reference, reader), digest)
    config = json.loads(run("skopeo", "inspect", "--authfile", reader, "--config", reference))
    if (config.get("os"), config.get("architecture")) != ("linux", "amd64"):
        raise RuntimeError(f"Image {name} must target linux/amd64")
    print(f"Image {image}:{tag}@{digest} linux/amd64", flush=True)


def install_velero_cli(reader):
    name, version, digest, layer_sha, binary_sha = next(lock_rows("admin-tools.tsv"))
    destination = HOME / ".local/bin" / name
    if destination.is_symlink():
        raise RuntimeError(f"Refusing to install CLI through symlink {destination}")
    if not destination.exists():
        with tempfile.TemporaryDirectory(dir=destination.parent) as directory:
            layout = Path(directory) / "image"
            reference = f"docker://{REPOSITORY}/velero@{digest}"
            run("skopeo", "copy", "--quiet", "--preserve-digests",
                "--src-authfile", reader, reference, f"dir:{layout}")
            manifest = layout / "manifest.json"
            verify_digest(reference, "sha256:" + file_digest(manifest), digest)
            if not any(layer["digest"] == f"sha256:{layer_sha}"
                       for layer in json.loads(manifest.read_bytes())["layers"]):
                raise RuntimeError("Velero CLI layer absent from the locked manifest")
            layer = layout / layer_sha
            verify_digest(layer, file_digest(layer), layer_sha)
            binary = Path(directory) / name
            with tarfile.open(layer, "r:gz") as archive, binary.open("xb") as target:
                member = archive.getmember(name)
                if not member.isfile():
                    raise RuntimeError("Velero CLI layer member is not a regular file")
                with archive.extractfile(member) as source:
                    shutil.copyfileobj(source, target)
            verify_digest(name, file_digest(binary), binary_sha)
            binary.chmod(0o755)
            os.link(binary, destination)
    verify_digest(destination, file_digest(destination), binary_sha)
    cli_version = run(destination, "version", "--client-only").decode()
    if not any(line.strip() == f"Version: {version}" for line in cli_version.splitlines()):
        raise RuntimeError(f"Velero CLI did not report {version}")
    print(f"CLI {destination} {version} sha256:{binary_sha}", flush=True)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--restore", action="store_true", help="fill only missing immutable tags")
    cli.add_argument("--images", nargs="+", help="restrict image checks by image name")
    cli.add_argument("--install-cli", action="store_true", help="extract the checked Velero CLI from Harbor")
    args = cli.parse_args()
    check_admin()
    os.umask(0o077)
    STATE.mkdir(mode=0o700, exist_ok=True)
    records = json.loads(read_secret(ROBOTS))
    images = list(lock_rows("images.tsv"))
    if args.images and not set(args.images).issubset(row[0] for row in images):
        cli.error("unknown image name")
    with (STATE / "sync.lock").open("a") as lock, tempfile.TemporaryDirectory(dir=SECRETS) as credentials:
        fcntl.flock(lock, fcntl.LOCK_EX)
        reader = auth_file(credentials, "reader", records["read"])
        writer = auth_file(credentials, "writer", records["import"]) if args.restore else None
        for row in lock_rows("charts.tsv"):
            verify_chart(row, reader, writer)
        for row in images:
            if not args.images or row[0] in args.images:
                verify_image(row, reader, writer, credentials)
        if args.install_cli:
            install_velero_cli(reader)


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        sys.exit(f"Artifact command failed ({error.returncode}): {error.cmd[0]}")
    except subprocess.TimeoutExpired as error:
        sys.exit(f"Artifact command timed out: {error.cmd[0]}")
    except RuntimeError as error:
        sys.exit(str(error))
