"""Build and operate the 07-05 Ceph CSI release set on the registered admin VM."""

import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
from subprocess import CalledProcessError
import sys
import tempfile

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "kubernetes" / "control-plane" / "helm"))
from common import (  # noqa: E402
    DEFAULT_ROBOTS, HELM, OCI, assert_admin, check_package, helm_environment,
    helm_login, image_digest, private_dir, private_file, pull_chart, run,
    sha256, state_lock, write_json,
)

STATE = Path.home() / ".local/state/cnpl/pveprod-07-05"
KUBECONFIG = Path.home() / ".kube/pveprod-07-04.conf"
CEPH_SECRETS = Path.home() / ".cnpl-secrets/ceph"
NS = "ceph-csi-operator-system"
PART_OF = "app.kubernetes.io/part-of"
OWNER = "cnpl-0705"
DRIVERS = ("rbd.csi.ceph.com", "cephfs.csi.ceph.com")
NODES = {f"{role}{number:02d}" for role, count in (("cp", 3), ("infra", 2), ("storage", 3), ("worker", 2))
         for number in range(1, count + 1)}
LOCK = json.loads((HERE / "release-set.json").read_text())
POOL = "k8s-rbd"
FILESYSTEM = "cnpl-cephfs"
GROUP = "csi"
CSI_IMAGE_KEYS = ("plugin", "provisioner", "attacher", "resizer", "snapshotter", "registrar")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def kube(*args, **kwargs):
    return run("kubectl", "--kubeconfig", KUBECONFIG, *args, **kwargs)


def get(*args):
    return json.loads(kube("get", *args, "-o", "json").stdout)


def ceph(*args):
    return run("ceph", "--conf", private_file(CEPH_SECRETS / "ceph.client-minimal.conf"),
               "--keyring", private_file(CEPH_SECRETS / "ceph.client.admin.keyring"), *args).stdout


def ceph_json(*args):
    return json.loads(ceph(*args, "--format", "json"))


def target():
    assert_admin()
    private_file(KUBECONFIG)
    addresses = run("ip", "-o", "-4", "addr", "show", "scope", "global").stdout.split()
    require(b"172.22.92.15/24" in addresses, "admin VM has an unexpected IPv4 address")
    context = json.loads(kube("config", "view", "--minify", "-o", "json").stdout)
    require(context["clusters"][0]["cluster"]["server"] == "https://api.k8s.internal.egon.top:6443",
            "Unexpected API server")
    require(get("namespace", "kube-system")["metadata"]["uid"] == LOCK["kube_system_uid"],
            "kube-system UID differs from the registered 07-04 cluster")


def baseline():
    target()
    require(kube("get", "--raw=/readyz").stdout.strip() == b"ok", "Kubernetes API is not ready")
    nodes = get("nodes")["items"]
    require({node["metadata"]["name"] for node in nodes} == NODES, "Unexpected Kubernetes node inventory")
    for node in nodes:
        info, name = node["status"]["nodeInfo"], node["metadata"]["name"]
        require(info["operatingSystem"] == "linux" and info["architecture"] == "amd64"
                and info["kubeletVersion"] == LOCK["kubernetes"], f"Unexpected node platform or kubelet: {name}")
        require(any(condition["type"] == "Ready" and condition["status"] == "True"
                    for condition in node["status"]["conditions"]), f"Node not Ready: {name}")
    status = ceph_json("status")
    require(status["fsid"] == LOCK["ceph_fsid"] and status["health"]["status"] == "HEALTH_OK",
            "Unexpected Ceph FSID or HEALTH status")
    require(len(status["quorum"]) == 3 and status["osdmap"]["num_up_osds"] == 3
            and status["osdmap"]["num_in_osds"] == 3
            and all(entry["state_name"] == "active+clean" for entry in status["pgmap"]["pgs_by_state"]),
            "Ceph quorum, OSDs or PG health differ from the 07-03 baseline")
    addresses = {entry["addr"] for mon in ceph_json("mon", "dump")["mons"]
                 for entry in mon["public_addrs"]["addrvec"] if entry["type"] == "v2"}
    require(addresses == set(LOCK["monitors"]), "Ceph MON v2 addresses changed")
    require("rbd" in ceph_json("osd", "pool", "application", "get", POOL), "RBD pool application not set")
    require(ceph("fs", "subvolumegroup", "getpath", FILESYSTEM, GROUP).strip() == b"/volumes/csi",
            "CephFS CSI subvolume group is missing or moved")
    require(any(entry["state"] == "active" for entry in ceph_json("fs", "status", FILESYSTEM)["mdsmap"]),
            "CephFS has no active MDS")
    print("ProdPVE92: ten Kubernetes nodes Ready, three MONs and OSDs healthy, RBD pool and CephFS group verified.")


def download(url, digest, destination):
    if destination.exists():
        require(sha256(destination) == digest, f"Invalid cached package {destination}")
        return
    with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as handle:
        temporary = Path(handle.name)
    try:
        run("curl", "--proto", "=https", "--fail", "--silent", "--show-error", "--location",
            "--retry", "2", "--max-time", "90", "--output", temporary, url)
        require(sha256(temporary) == digest, f"SHA-256 mismatch for {url}")
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)


def chart_package(directory, name, metadata):
    return directory / f'{name}-{metadata["version"]}.tgz'


def materials(directory):
    for name, metadata in LOCK["charts"].items():
        version = metadata["version"]
        package = chart_package(directory, name, metadata)
        download(f"https://github.com/ceph/ceph-csi-operator/releases/download/v{version}/{package.name}",
                 metadata["sha256"], package)
        check_package(HELM_PATH, package, name, metadata)
    tag = LOCK["snapshotter"]["version"]
    documents = []
    for name, digest in LOCK["snapshotter"]["files"].items():
        path = directory / Path(name).name
        download(f"https://raw.githubusercontent.com/kubernetes-csi/external-snapshotter/{tag}/{name}", digest, path)
        documents.extend(item for item in yaml.safe_load_all(path.read_text()) if item)
    for item in documents:
        item["metadata"].setdefault("labels", {})[PART_OF] = OWNER
        if item["kind"] == "Deployment":
            template = item["spec"]["template"]["spec"]
            require([entry["name"] for entry in template["containers"]] == ["snapshot-controller"],
                    "Unexpected snapshot-controller containers")
            template["containers"][0]["image"] = LOCK["images"]["snapshot-controller"]
            template["nodeSelector"] = {"node-role.kubernetes.io/infra": ""}
    return documents


def helm_values(directory):
    repository, tag = LOCK["images"]["operator"].split(":", 1)
    values = {
        "ceph-csi-operator": {"controllerManager": {
            "manager": {"image": {"repository": repository, "tag": tag}, "env": {"watchNamespace": NS}},
            "nodeSelector": {"node-role.kubernetes.io/infra": ""},
        }},
        "ceph-csi-drivers": yaml.safe_load((HERE / "drivers-values.yaml").read_text()),
    }
    values["ceph-csi-drivers"]["cephConnections"] = [{"name": "prodpve92-ceph", "monitors": LOCK["monitors"]}]
    for name, content in values.items():
        write_json(directory / f"{name}-values.json", content)


def classes():
    return list(yaml.safe_load_all((HERE / "classes.yaml").read_text()))


def image_set():
    return {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {
        "name": "cnpl-0705-images", "namespace": NS, "labels": {PART_OF: OWNER},
    }, "data": {key: LOCK["images"][key] for key in CSI_IMAGE_KEYS}}


def render(directory, snapshot):
    helm_values(directory)
    all_docs = snapshot + classes() + [image_set()]
    for name, metadata in LOCK["charts"].items():
        package = chart_package(directory, name, metadata)
        package_values = directory / f"{name}-values.json"
        run(HELM_PATH, "lint", package, "--kube-version", LOCK["kubernetes"], "-f", package_values)
        args = (HELM_PATH, "template", name, package, "--namespace", NS, "--include-crds",
                "--kube-version", LOCK["kubernetes"], "-f", package_values)
        manifest = run(*args).stdout
        run(*args, "--is-upgrade")
        (directory / f"{name}-rendered.yaml").write_bytes(manifest)
        all_docs.extend(item for item in yaml.safe_load_all(manifest) if item)
    (directory / "rendered.yaml").write_text(yaml.safe_dump_all(all_docs, sort_keys=False))
    active_drivers = {item["metadata"]["name"]: item["spec"] for item in all_docs if item["kind"] == "Driver"}
    require(set(active_drivers) == set(DRIVERS), "Rendered operator does not have exactly two Ceph drivers")
    for spec in active_drivers.values():
        require(spec["snapshotPolicy"] == "volumeSnapshot" and spec["imageSet"]["name"] == "cnpl-0705-images"
                and spec["controllerPlugin"]["hostNetwork"], "Driver configuration differs from the approved route")
    require(not any(item["kind"] == "Service" and item["spec"].get("type") in {"NodePort", "LoadBalancer"}
                    for item in all_docs), "Storage release exposes an external Service")
    print(f"Helm lint and install/upgrade rendering passed: {directory / 'rendered.yaml'}")


def image_preflight():
    refs = list(LOCK["images"].values())
    by_digest = [re.sub(r":[^/:]+(?=@sha256:)", "", ref) for ref in refs]
    with ThreadPoolExecutor(max_workers=4) as workers:
        for ref, digest in zip(refs, workers.map(image_digest, by_digest)):
            require(ref.endswith("@" + digest), f"Harbor manifest digest mismatch: {ref}")
    print("Harbor image manifests verified by digest.")


def charts_from_harbor(directory, publish=False):
    with tempfile.TemporaryDirectory(prefix="helm-csi-", dir=directory) as work:
        work = Path(work)
        reader = helm_login(HELM_PATH, work / "reader.json", DEFAULT_ROBOTS, "charts-reader")
        publisher = helm_login(HELM_PATH, work / "publisher.json", DEFAULT_ROBOTS, "charts-publisher") if publish else None
        for name, metadata in LOCK["charts"].items():
            result = pull_chart(HELM_PATH, name, metadata, work, reader, allow_missing=publish)
            if result is None:
                run(HELM_PATH, "push", chart_package(directory, name, metadata), OCI, env=publisher)
                result = pull_chart(HELM_PATH, name, metadata, work, reader)
            package, digest = result
            chart_package(directory, name, metadata).write_bytes(package.read_bytes())
            print(f"{name} OCI {digest} verified against the upstream Chart archive")


def labelled_apply(documents, dry_run=False):
    flags = ("--dry-run=server",) if dry_run else ()
    for item in documents:
        apply_args = ("apply", "--server-side", "--field-manager", OWNER, *flags, "-f", "-")
        kube(*apply_args, data=yaml.safe_dump(item).encode())


def guard_apply(documents):
    for item in documents:
        meta = item["metadata"]
        namespaced = ("-n", meta["namespace"]) if "namespace" in meta else ()
        found = kube("get", item["kind"], meta["name"], *namespaced, "--ignore-not-found",
                     "-o", f"go-template={{{{index .metadata.labels \"{PART_OF}\"}}}}").stdout
        require(not found or found.decode().strip() == OWNER, f"Existing {item['kind']}/{meta['name']} has a different owner")


def ceph_caps():
    rbd = {"mon": "profile rbd", "mgr": f"profile rbd pool={POOL}", "osd": f"profile rbd pool={POOL}"}
    # NodeStageVolume reads the CSI volume journal and records the mount identity through MGR.
    node_commands = ("info", "getpath", "metadata set", "snapshot info", "snapshot getpath", "snapshot metadata set")
    fs_node = {
        "mon": f"allow r fsname={FILESYSTEM}", "mds": f"allow rw fsname={FILESYSTEM} path=/volumes/{GROUP}",
        "osd": f"allow r tag cephfs metadata={FILESYSTEM}, allow rw tag cephfs data={FILESYSTEM}",
        "mgr": ", ".join(f'allow command "fs subvolume {command}" with vol_name={FILESYSTEM} group_name={GROUP}'
                         for command in node_commands),
    }
    fs_controller = {**fs_node, "mgr": "allow rw",
                     "mds": f"allow r fsname={FILESYSTEM} path=/volumes, allow rws fsname={FILESYSTEM} path=/volumes/{GROUP}",
                     "osd": f"allow rwx tag cephfs metadata={FILESYSTEM}, allow rw tag cephfs data={FILESYSTEM}"}
    return {"ceph-rbd-controller": rbd, "ceph-rbd-node": rbd,
            "ceph-cephfs-controller": fs_controller, "ceph-cephfs-node": fs_node}


def ceph_credentials(install_secrets):
    for name, caps in ceph_caps().items():
        identity = "cnpl-0705-" + name.removeprefix("ceph-")
        entity = f"client.{identity}"
        if install_secrets:
            cap_args = tuple(value for entry in caps.items() for value in entry)
            # Ceph get-or-create refuses a previously created user with different capabilities.
            info, = ceph_json("auth", "get-or-create", "--key-type=aes256k", entity, *cap_args)
        else:
            info, = ceph_json("auth", "get", entity)
        require(info["entity"] == f"client.{identity}" and info["caps"] == caps
                and len(base64.b64decode(info["key"], validate=True)) == 44,
                f"CephX identity or AES256K format mismatch for {identity}")
        if not install_secrets:
            continue
        secret = {"apiVersion": "v1", "kind": "Secret", "metadata": {
            "name": name, "namespace": NS, "labels": {PART_OF: OWNER},
        }, "type": "Opaque", "data": {
            "userID": base64.b64encode(identity.encode()).decode(), "userKey": base64.b64encode(info["key"].encode()).decode(),
        }}
        result = kube("apply", "--server-side", "--field-manager", OWNER, "-f", "-",
                      data=json.dumps(secret).encode(), check=False)
        require(result.returncode == 0, f"Kubernetes could not apply CSI Secret {name}")


def wait_crds(documents):
    names = [f'crd/{item["metadata"]["name"]}' for item in documents if item["kind"] == "CustomResourceDefinition"]
    if names:
        kube("wait", "--for=condition=Established", *names, "--timeout=120s")


def deploy_chart(name, directory, metadata):
    env = helm_environment()
    releases = json.loads(run(HELM_PATH, "list", "--namespace", NS, "--kubeconfig", KUBECONFIG,
                              "--filter", f"^{name}$", "-o", "json", env=env).stdout)
    if releases:
        require(len(releases) == 1 and releases[0]["chart"] == f'{name}-{metadata["version"]}',
                f"Different Chart is installed under {name}; use the explicit upgrade procedure")
    run(HELM_PATH, "upgrade", "--install", name, chart_package(directory, name, metadata),
        "--namespace", NS, "--kubeconfig", KUBECONFIG, "--values", directory / f"{name}-values.json",
        "--rollback-on-failure", "--timeout=8m", env=env)


def verify_drivers():
    for driver in DRIVERS:
        for resource in (f"deployment/{driver}-ctrlplugin", f"daemonset/{driver}-nodeplugin"):
            kube("-n", NS, "wait", "--for=create", resource, "--timeout=180s")
            kube("-n", NS, "rollout", "status", resource, "--timeout=300s")
        require(get("csidriver", driver)["metadata"]["name"] == driver, f"Missing CSI driver {driver}")
    nodes = get("csinodes")["items"]
    for node in nodes:
        require(set(DRIVERS) <= {entry["name"] for entry in node["spec"]["drivers"]},
                f'CSI drivers are not registered on {node["metadata"]["name"]}')
    require({item["metadata"]["name"] for item in nodes} == NODES,
            "CSI registration did not cover all ten nodes")
    kube("-n", "kube-system", "rollout", "status", "deployment/snapshot-controller", "--timeout=180s")


def install(directory, snapshot):
    namespace = {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": NS, "labels": {PART_OF: OWNER}}}
    existing_driver_names = {entry["metadata"]["name"] for entry in get("csidrivers")["items"]}
    require(not any(name.endswith(".csi.ceph.com") for name in existing_driver_names - set(DRIVERS)),
            "A different Ceph CSI deployment is already registered")
    for driver in existing_driver_names & set(DRIVERS):
        entry = get("drivers.csi.ceph.io", driver, "-n", NS)
        require(entry["metadata"].get("annotations", {}).get("meta.helm.sh/release-name") == "ceph-csi-drivers",
                f"Existing CSI driver {driver} is not owned by the 07-05 Helm release")
    early = snapshot + [item for item in classes() if item["kind"] == "StorageClass"]
    crds = [item for item in snapshot if item["kind"] == "CustomResourceDefinition"]
    have_snapshots = kube("get", "crd", "volumesnapshotclasses.snapshot.storage.k8s.io", "--ignore-not-found").stdout
    guard_apply([namespace] + early + ([item for item in classes() if item["kind"] == "VolumeSnapshotClass"]
                                      if have_snapshots else []))
    labelled_apply(early, dry_run=True)
    labelled_apply(snapshot)
    wait_crds(crds)
    guard_apply(classes())
    labelled_apply(classes(), dry_run=True)
    name = "ceph-csi-operator"
    labelled_apply([namespace])
    guard_apply([image_set()] + [{"kind": "Secret", "metadata": {"name": name, "namespace": NS}}
                                 for name in ceph_caps()])
    ceph_credentials(install_secrets=True)
    labelled_apply([image_set()])
    deploy_chart(name, directory, LOCK["charts"][name])
    operator = [item for item in yaml.safe_load_all((directory / f"{name}-rendered.yaml").read_text()) if item]
    wait_crds(operator)
    name = "ceph-csi-drivers"
    deploy_chart(name, directory, LOCK["charts"][name])
    verify_drivers()
    labelled_apply(classes())
    print("Ceph CSI and snapshot-controller installed; both StorageClasses and VolumeSnapshotClasses are available.")


def admission_plan(directory, snapshot):
    operator = yaml.safe_load_all((directory / "ceph-csi-operator-rendered.yaml").read_text())
    crds = [item for item in operator if item and item["kind"] == "CustomResourceDefinition"]
    storage_classes = [item for item in classes() if item["kind"] == "StorageClass"]
    guard_apply(snapshot + storage_classes)
    labelled_apply(snapshot + storage_classes + crds, dry_run=True)
    print("Live API dry-run passed for snapshot resources, CSI CRDs and StorageClasses.")


def main():
    global HELM_PATH
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("render", "preflight", "plan", "publish", "install", "verify", "accept"))
    parser.add_argument("--helm", type=Path, default=HELM)
    parser.add_argument("--state", type=Path, default=STATE)
    args = parser.parse_args()
    HELM_PATH = args.helm.expanduser()
    os.umask(0o077)
    if args.action in {"preflight", "plan", "install", "verify", "accept"}:
        baseline()
    if args.action == "preflight":
        image_preflight()
        return
    if args.action == "verify":
        verify_drivers()
        ceph_credentials(install_secrets=False)
        for item in classes():
            name, kind = item["metadata"]["name"], item["kind"]
            installed = get(kind, name)
            spec_keys = ("provisioner", "reclaimPolicy", "volumeBindingMode", "allowVolumeExpansion") \
                if kind == "StorageClass" else ("driver", "deletionPolicy")
            require(installed["metadata"]["labels"].get(PART_OF) == OWNER
                    and installed["parameters"] == item["parameters"]
                    and all(installed.get(key) == item[key] for key in spec_keys), f"Storage class drift for {kind}/{name}")
        print("Storage classes, snapshot classes and scoped AES256K identities matched.")
        return
    state = private_dir(args.state)
    with state_lock(state):
        if args.action == "accept":
            verify_drivers()
            from acceptance import exercise
            exercise(state, LOCK["images"]["probe"])
            return
        directory = private_dir(state / sha256(HERE / "release-set.json"))
        if args.action == "install":
            image_preflight()
            charts_from_harbor(directory)
        snapshot = materials(directory)
        render(directory, snapshot)
        if args.action == "plan":
            image_preflight()
            admission_plan(directory, snapshot)
        if args.action == "publish":
            assert_admin()
            image_preflight()
            charts_from_harbor(directory, publish=True)
        if args.action == "install":
            install(directory, snapshot)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, yaml.YAMLError) as error:
        sys.exit(str(error))
    except CalledProcessError as error:
        sys.exit(f"{error.cmd[0]} exited {error.returncode}: {error.stderr.decode(errors='replace').strip()}")
