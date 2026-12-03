#!/usr/bin/env python3
"""Verify effective RPM sources and download a Harbor OCI manifest and layer."""

import argparse
import base64
import concurrent.futures
import hashlib
import json
import os
import subprocess
import tempfile
import tomllib
import urllib.parse
import urllib.request
from pathlib import Path
from xml.etree import ElementTree

import dnf


HARBOR = "harbor.k8s.internal.egon.top"
NEXUS = "nexus.svc.internal.egon.top"
ORIGIN_REPOS = {"appstream", "baseos", "extras"}
ACCEPT = ", ".join((
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
))


class SameHostRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        old = urllib.parse.urlsplit(request.full_url)
        new = urllib.parse.urlsplit(newurl)
        if (old.scheme, old.netloc) != (new.scheme, new.netloc):
            raise ValueError(f"Download redirected outside {old.hostname}")
        return super().redirect_request(request, fp, code, msg, headers, newurl)


OPEN = urllib.request.build_opener(urllib.request.ProxyHandler({}), SameHostRedirect())


def read(url, headers=None, limit=8_000_000):
    request = urllib.request.Request(url, headers=headers or {})
    with OPEN.open(request, timeout=20) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Probe payload exceeded limit")
    return data


def verify_rpm(allowed, recovery):
    with dnf.Base() as base:
        base.conf.read()
        base.read_all_repos()
        repos = list(base.repos.iter_enabled())
        if {repo.id for repo in repos} != allowed:
            raise ValueError(f"Unexpected enabled DNF repositories: {sorted(repo.id for repo in repos)}")
        if recovery:
            for repo in repos:
                urls = [*repo.baseurl, repo.metalink or repo.mirrorlist]
                if any(url and urllib.parse.urlsplit(url).hostname == NEXUS for url in urls):
                    raise ValueError(f"Recovery RPM repository {repo.id} depends on Nexus")
            return {"mode": "independent-recovery", "repos": sorted(allowed)}

        def check(repo):
            if len(repo.baseurl) != 1 or repo.mirrorlist or repo.metalink or not repo.gpgcheck or not repo.sslverify:
                raise ValueError(f"Invalid source or trust settings for {repo.id}")
            url = urllib.parse.urlsplit(repo.baseurl[0])
            if url.scheme != "https" or url.netloc != NEXUS or not url.path.startswith("/repository/"):
                raise ValueError(f"DNF repository {repo.id} does not use Nexus HTTPS")
            credential = f"{repo.username}:{repo.password}".encode()
            headers = {"Authorization": "Basic " + base64.b64encode(credential).decode()}
            data = read(repo.baseurl[0].rstrip("/") + "/repodata/repomd.xml", headers)
            if ElementTree.fromstring(data).tag != "{http://linux.duke.edu/metadata/repo}repomd":
                raise ValueError(f"Invalid RPM metadata from {repo.id}")
            return repo.id, headers

        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            checked = dict(pool.map(check, repos))
        package_url = subprocess.check_output(
            ["dnf", "-C", "-q", "repoquery", "--repo=cnpl-baseos", "--location", "--latest-limit=1", "basesystem"],
            text=True,
        ).strip()
        expected = f"https://{NEXUS}/repository/rocky-baseos/"
        if not package_url.startswith(expected) or not package_url.endswith(".rpm") or "\n" in package_url:
            raise ValueError("DNF did not resolve the sample RPM from Nexus")
        data = read(package_url, checked["cnpl-baseos"])
        with tempfile.NamedTemporaryFile(suffix=".rpm") as package:
            package.write(data)
            package.flush()
            subprocess.run(["rpmkeys", "--checksig", package.name], stdout=subprocess.DEVNULL, check=True)
        return {"mode": "nexus", "repos": sorted(checked), "signed_rpm": package_url.rsplit("/", 1)[-1]}


def verify_oci():
    path = "bootstrap/pause"
    url = f"https://{HARBOR}"
    query = urllib.parse.urlencode({"service": "harbor-registry", "scope": f"repository:{path}:pull"})
    token = json.loads(read(f"{url}/service/token?{query}"))["token"]
    headers = {"Authorization": f"Bearer {token}", "Accept": ACCEPT}
    manifest_url = f"{url}/v2/{path}/manifests"
    manifest = read(f"{manifest_url}/3.10.1", headers)
    index = json.loads(manifest)
    if "manifests" in index:
        digest = next(
            item["digest"] for item in index["manifests"]
            if item["platform"].get("architecture") == "amd64" and item["platform"].get("os") == "linux"
        )
        manifest = read(f"{manifest_url}/{digest}", headers)
    else:
        digest = "sha256:e5b941ef8f71de54dc3a13398226c269ba217d06650a21bd3afcf9d890cf1f41"
    if f"sha256:{hashlib.sha256(manifest).hexdigest()}" != digest:
        raise ValueError("Harbor platform manifest digest mismatch")
    layer = json.loads(manifest)["layers"][0]["digest"]
    data = read(f"{url}/v2/{path}/blobs/{layer}", headers)
    if f"sha256:{hashlib.sha256(data).hexdigest()}" != layer:
        raise ValueError("Harbor image layer digest mismatch")
    for transport in ("containerd", "containers", "docker"):
        if not Path(f"/etc/{transport}/certs.d/{HARBOR}/ca.crt").is_file():
            raise ValueError(f"Missing Harbor CA for {transport}")
    registry = Path("/etc/containerd/certs.d/registry.k8s.io/hosts.toml")
    with registry.open("rb") as stream:
        hosts = tomllib.load(stream)
    if hosts.get("server") != f"{url}/v2/proxy-k8s" or not hosts.get("override_path"):
        raise ValueError("Containerd Kubernetes Registry mirror is not routed through Harbor")
    with Path("/etc/containers/registries.conf.d/99-cnpl-harbor.conf").open("rb") as stream:
        containers = tomllib.load(stream)
    mappings = {repo["prefix"]: repo["location"] for repo in containers["registry"]}
    if mappings.get("registry.k8s.io") != f"{HARBOR}/proxy-k8s":
        raise ValueError("Podman/Skopeo Kubernetes Registry mirror is not routed through Harbor")
    return {"endpoint": HARBOR, "image": path, "bytes": len(data), "manifest": digest}


def verify_npm():
    config_path = Path("/root/.config/cnpl-dependencies/npmrc")
    lines = config_path.read_text().splitlines()
    endpoint = f"https://{NEXUS}/repository/npm-public/"
    if f"registry={endpoint}" not in lines or "strict-ssl=true" not in lines:
        raise ValueError("npm is not configured to use Nexus HTTPS")
    auth_prefix = f"//{NEXUS}/repository/npm-public/:_auth="
    token = next(line.removeprefix(auth_prefix) for line in lines if line.startswith(auth_prefix))
    data = read(endpoint + "is-number/-/is-number-7.0.0.tgz", {"Authorization": f"Basic {token}"})
    if not data.startswith(b"\x1f\x8b"):
        raise ValueError("Nexus did not return the npm tarball")
    return {"endpoint": NEXUS, "package": "is-number@7.0.0", "bytes": len(data)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rpm-recovery", action="store_true")
    parser.add_argument("--repo", action="append", default=[])
    args = parser.parse_args()
    allowed = ORIGIN_REPOS if args.rpm_recovery else set(args.repo)
    output = {
        "host": os.uname().nodename,
        "rpm": verify_rpm(allowed, args.rpm_recovery),
        "oci": verify_oci(),
        "npm": verify_npm(),
    }
    print(json.dumps(output, sort_keys=True))


if __name__ == "__main__":
    main()
