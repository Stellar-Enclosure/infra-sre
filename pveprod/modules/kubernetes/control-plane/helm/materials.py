#!/usr/bin/env python3
"""Render upstream 07-04 charts, or publish verified and digest-locked materials to Harbor."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from functools import partial
from pathlib import Path

import yaml

sys.dont_write_bytecode = True
from common import (
    DEFAULT_LOCK, DEFAULT_ROBOTS, DEFAULT_STATE, HARBOR, HELM, NAMESPACES, OCI, assert_admin, check_package,
    helm_environment, helm_login, image_digest, image_repository, immutable, private_dir, private_file,
    pull_chart, read_json, render, robot_credentials, run, sha256, state_lock,
    validate_lock, write_json,
)


def chart_sources(helm, release_set, releases, values_dir, directory):
    for release, chart in release_set["charts"].items():
        if release not in releases:
            continue
        package = directory / f'{release}-{chart["version"]}.tgz'
        if not package.exists():
            temporary = package.with_suffix(".tmp")
            try:
                run("curl", "--proto", "=https", "--tlsv1.2", "--fail", "--silent", "--show-error",
                    "--location", "--retry", "2", "--max-time", "120", "--output", temporary, chart["url"])
                if sha256(temporary) != chart["sha256"]:
                    raise ValueError(f"{release} upstream Chart archive checksum mismatch")
                temporary.replace(package)
            finally:
                temporary.unlink(missing_ok=True)
        check_package(helm, package, release, chart)
        values = values_dir / f"{release}.yaml"
        run(helm, "lint", package, "--kube-version", release_set["kubernetes_version"], "--values", values)
        for upgrade in (False, True):
            render(helm, release, package, values, chart, upgrade=upgrade)
        print(f"{release} {chart['version']} archive metadata, lint and install/upgrade templates OK")
        yield release, chart, package


def mirror(image, auth_file, env):
    target = image["destination"]
    expected = image["digest"]
    current = image_digest(target, allow_missing=True, env=env)
    if current not in {None, expected}:
        raise ValueError(f"Refusing to overwrite existing Harbor image {target} ({current}, wanted {expected})")
    if current is None:
        source = f'{image_repository(image["source"])}@{expected}'
        print(f"Copying {target}", flush=True)
        run("skopeo", "copy", "--all", "--preserve-digests", "--retry-times", "2", "--src-no-creds", "--dest-authfile", auth_file,
            f"docker://{source}", f"docker://{target}", env=env)
    if image_digest(target, env=env) != expected or image_digest(immutable(image), env=env) != expected:
        raise ValueError(f"Unauthenticated Harbor pull verification failed for {target}")
    print(f"{target} {expected}")


def publish(args, state, release_set, release_set_sha, charts):
    material_path = state / "materials.json"
    records = {}
    if material_path.exists():
        previous = read_json(private_file(material_path))
        if previous.get("release_set_sha256") == release_set_sha:
            records = previous["charts"].copy()

    with tempfile.TemporaryDirectory(dir=state, prefix="harbor-") as stage:
        stage = Path(stage)
        env = helm_environment()
        skopeo_auth = stage / "skopeo.json"
        user, password = robot_credentials(args.robots, "bootstrap-publisher")
        run("skopeo", "login", "--authfile", skopeo_auth, "--username", user, "--password-stdin", HARBOR,
            env=env, data=password)
        core, vip = release_set["kubeadm_images"], release_set["kube_vip_image"]
        images = core + [vip] + [image for _, chart, _ in charts for image in chart["images"]]
        with ThreadPoolExecutor(max_workers=args.image_jobs) as workers:
            for _ in workers.map(partial(mirror, auth_file=skopeo_auth, env=env), images):
                pass

        read_env = helm_login(args.helm, stage / "helm-reader.json", args.robots, "charts-reader")
        publish_env = helm_login(args.helm, stage / "helm-publisher.json", args.robots, "charts-publisher")
        read_dir = stage / "reader"
        read_dir.mkdir(mode=0o700)
        for release, chart, package in charts:
            result = pull_chart(args.helm, release, chart, read_dir, read_env, allow_missing=True)
            if result is None:
                run(args.helm, "push", package, OCI, env=publish_env)
                result = pull_chart(args.helm, release, chart, read_dir, read_env)
            _, oci_digest = result
            records[release] = {"version": chart["version"], "app_version": chart["app_version"],
                                "namespace": chart["namespace"], "oci_digest": oci_digest,
                                "package_sha256": chart["sha256"]}
            print(f"{OCI}/{release}:{chart['version']} {oci_digest}")

    # The bootstrap playbook consumes this same file with -e @PATH.
    published = {
        "pveprod_0704_kubernetes_version": release_set["kubernetes_version"],
        "pveprod_0704_kubeadm_image_repository": release_set["bootstrap_repository"],
        "pveprod_0704_kube_vip_image": immutable(vip),
        "pveprod_0704_kubeadm_images": {image["destination"]: immutable(image) for image in core},
        "release_set_sha256": release_set_sha,
        "charts": records,
    }
    write_json(material_path, published)
    print(f"Published and verified materials: {material_path}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("render", "publish"))
    parser.add_argument("--helm", type=Path, default=HELM)
    parser.add_argument("--state", type=Path, default=DEFAULT_STATE)
    parser.add_argument("--release-set", type=Path, default=DEFAULT_LOCK)
    parser.add_argument("--values-dir", type=Path)
    parser.add_argument("--robots", type=Path, default=DEFAULT_ROBOTS)
    parser.add_argument("--release", action="append", choices=tuple(NAMESPACES),
                        help="Select a Chart for this run; repeat to select more than one (default: all)")
    parser.add_argument("--image-jobs", type=int, choices=range(1, 5), default=1,
                        help="Number of concurrent Harbor image copies")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        if args.action == "publish":
            assert_admin()
        args.helm = args.helm.expanduser()
        values = args.values_dir or args.release_set.parent / "values"
        lock_bytes = args.release_set.read_bytes()
        release_set = json.loads(lock_bytes)
        release_set_sha = hashlib.sha256(lock_bytes).hexdigest()
        validate_lock(release_set)
        releases = set(args.release or NAMESPACES)
        state = private_dir(args.state)
        with state_lock(state):
            sources = private_dir(state / "upstream" / release_set_sha)
            charts = list(chart_sources(args.helm, release_set, releases, values, sources))
            if args.action == "publish":
                publish(args, state, release_set, release_set_sha, charts)
    except (OSError, ValueError, KeyError, yaml.YAMLError, subprocess.CalledProcessError) as failure:
        if isinstance(failure, subprocess.CalledProcessError):
            detail = (failure.stderr or failure.stdout or b"").decode(errors="replace").strip()
            print(f"Material command failed: {failure.cmd[0]} ({failure.returncode})\n{detail}", file=sys.stderr)
        else:
            print(f"Material check failed: {failure}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
