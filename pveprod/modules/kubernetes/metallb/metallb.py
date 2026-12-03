"""Deploy and verify MetalLB L2 on the registered ProdPVE92 Kubernetes cluster."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
from subprocess import CalledProcessError
import sys
import tempfile
from urllib.parse import urlencode

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "control-plane" / "helm"))
from common import (  # noqa: E402
    DEFAULT_ROBOTS, HARBOR, HELM, OCI, PACKAGE_DIGEST, assert_admin, helm_environment,
    helm_login, not_found, package_metadata, private_dir, private_file, run, sha256, state_lock, write_json,
)

LOCK_FILE = HERE / "release-set.json"
LOCK = json.loads(LOCK_FILE.read_text())
STATE = Path.home() / ".local/state/cnpl/pveprod-07-06"
KUBECONFIG = Path.home() / ".kube/pveprod-07-04.conf"
NODE_KEY = Path.home() / ".ssh/cnpl_pve9_deploy"
API = "https://api.k8s.internal.egon.top:6443"
NS = "metallb-system"
RELEASE = "metallb"
POOL = "prodpve92-business"
OWNER = "cnpl-0706"
PART_OF = "app.kubernetes.io/part-of"
HOLD = "cnpl.io/metallb-probe-hold"
MANAGEMENT = "172.22.92.15"
INTERFACE = "ens18"
INFRA = {"infra01": "172.22.92.104", "infra02": "172.22.92.105"}
VIP_RANGE = {f"172.22.92.{host}" for host in range(201, 211)}
NODES = {f"{role}{number:02d}" for role, count in (("cp", 3), ("infra", 2), ("storage", 3), ("worker", 2))
         for number in range(1, count + 1)}
NETWORK = tuple(yaml.safe_load_all((HERE / "layer2.yaml").read_text()))


def require(condition, message):
    if not condition:
        raise ValueError(message)


def kube(*args, **kwargs):
    return run("kubectl", "--kubeconfig", KUBECONFIG, *args, **kwargs)


def get(*args):
    return json.loads(kube("get", *args, "-o", "json").stdout)


def node_command(node, *args, check=True):
    return run("timeout", "20", "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=4",
               "-o", "IdentitiesOnly=yes", "-i", private_file(NODE_KEY),
               f"ops@{INFRA[node]}", shlex.join(str(arg) for arg in args), check=check)


def target():
    assert_admin()
    private_file(KUBECONFIG)
    context = json.loads(kube("config", "view", "--minify", "-o", "json").stdout)
    require(context["clusters"][0]["cluster"]["server"] == API, "Unexpected Kubernetes API address")
    require(get("namespace", "kube-system")["metadata"]["uid"] == LOCK["kube_system_uid"],
            "kube-system UID does not match the 07-04 cluster")
    addresses = json.loads(run("ip", "-j", "-4", "addr", "show", "dev", INTERFACE).stdout)
    require(any(entry["local"] == MANAGEMENT and entry["prefixlen"] == 24
                for entry in addresses[0]["addr_info"]), "Unexpected admin L2 interface")


def live_services():
    return [item for item in get("services", "-A")["items"] if item["spec"]["type"] == "LoadBalancer"]


def baseline():
    target()
    require(kube("get", "--raw=/readyz").stdout.strip() == b"ok", "Kubernetes API is not ready")
    nodes = {item["metadata"]["name"]: item for item in get("nodes")["items"]}
    require(set(nodes) == NODES, "Kubernetes node inventory changed")
    for name, item in nodes.items():
        status = item["status"]
        require(status["nodeInfo"]["kubeletVersion"] == LOCK["kubernetes"]
                and status["nodeInfo"]["architecture"] == "amd64"
                and any(cond["type"] == "Ready" and cond["status"] == "True" for cond in status["conditions"]),
                f"Unexpected version, architecture or Ready state on {name}")
        internal_ips = {addr["address"] for addr in status["addresses"] if addr["type"] == "InternalIP"}
        require(not (VIP_RANGE & internal_ips), f"VIP pool overlaps node {name}")
        if name in INFRA:
            labels = item["metadata"]["labels"]
            require(INFRA[name] in internal_ips and labels.get("kubernetes.io/hostname") == name
                    and "node-role.kubernetes.io/infra" in labels
                    and "node.kubernetes.io/exclude-from-external-load-balancers" not in labels
                    and HOLD not in labels, f"Unexpected speaker eligibility on {name}")
    cilium = get("configmap", "cilium-config", "-n", "kube-system")["data"]
    require(cilium.get("kube-proxy-replacement") == "true" and INTERFACE in cilium.get("devices", "").split()
            and cilium.get("enable-l2-announcements", "false") == "false", "Unexpected Cilium Service or L2 mode")
    for resource in ("ciliumloadbalancerippools", "ciliuml2announcementpolicies"):
        require(not get(resource)["items"], f"Cilium already has resources in {resource}")
    require({item["metadata"]["name"] for item in get("csidrivers")["items"]}
            >= {"rbd.csi.ceph.com", "cephfs.csi.ceph.com"}, "07-05 Ceph CSI drivers are missing")
    for item in get("services", "-A")["items"]:
        require(not (VIP_RANGE & set(item["spec"].get("externalIPs") or [])), "A Service externalIP overlaps the pool")
    print("ProdPVE92: ten nodes Ready, both CSI drivers registered, Cilium has no IP pool or L2 policy.")


def arp_clear(vip):
    result = run("sudo", "-n", "arping", "-D", "-I", INTERFACE, "-c", "2", "-w", "3", vip, check=False)
    return result.returncode == 0


def vacant_pool():
    require(not live_services(), "A LoadBalancer Service already exists; inspect pool ownership before first deployment")
    addresses = sorted(VIP_RANGE)
    with ThreadPoolExecutor(max_workers=5) as workers:
        occupied = [vip for vip, free in zip(addresses, workers.map(arp_clear, addresses)) if not free]
    require(not occupied, f"ARP collision check did not pass for {', '.join(occupied)}")
    print("ARP duplicate check passed on all ten business VIPs from admin ens18.")


def namespace():
    labels = {PART_OF: OWNER}
    labels.update({f"pod-security.kubernetes.io/{mode}": "privileged" for mode in ("enforce", "audit", "warn")})
    return {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": NS, "labels": labels}}


def image_ref(component):
    project = LOCK["image_proxy"]["project"]
    return f'{HARBOR}/{project}/metallb/{component}@{LOCK["images"][component]}'


def prepare_proxy(*, create):
    scripts = HERE.parents[2] / "ansible" / "roles" / "harbor_server" / "files"
    sys.path.append(str(scripts))
    from configure_harbor import HarborClient

    project, upstream = (LOCK["image_proxy"][key] for key in ("project", "upstream"))
    credential = private_file(Path.home() / ".cnpl-secrets/harbor-admin.password")
    client = HarborClient("admin", credential.read_text().strip())

    def find(collection, query):
        status, items = client.get_json(f"{collection}?{urlencode(query)}")
        require(status == 200 and isinstance(items, list), f"Harbor {collection} query returned HTTP {status}")
        return next((item for item in items if item.get("name") == project), None)

    query = {"q": f"name={project}"}
    registry = find("registries", query)
    cache = find("projects", {"name": project})
    if not registry:
        require(not cache, f"Harbor project {project} exists without its registered upstream")
        if not create:
            return False
        status, _ = client.request("POST", "registries", {
            "name": project, "type": "docker-registry", "url": upstream, "insecure": False,
        })
        require(status in (201, 409), f"Harbor registry creation returned HTTP {status}")
        registry = find("registries", query)
    require(registry and registry["type"] == "docker-registry" and registry["url"].rstrip("/") == upstream
            and not registry.get("insecure") and not (registry.get("credential") or {}).get("access_key"),
            f"Harbor registry {project} differs from the locked anonymous HTTPS upstream")

    if not cache:
        if not create:
            return False
        status, _ = client.request("POST", "projects", {
            "project_name": project, "metadata": {"public": "true"}, "registry_id": registry["id"],
        })
        require(status in (200, 201, 409), f"Harbor proxy project creation returned HTTP {status}")
        cache = find("projects", {"name": project})
    require(cache and cache.get("registry_id") == registry["id"]
            and str((cache.get("metadata") or {}).get("public")).lower() == "true",
            f"Harbor project {project} does not match the registered upstream and pull policy")
    print(f"Harbor proxy project {project} matches the registered HTTPS upstream.", flush=True)
    return True


def bundle(directory):
    return directory / f'metallb-{LOCK["chart"]["version"]}.tgz'


def check_bundle(helm, path):
    chart = LOCK["chart"]
    require(sha256(path) == chart["sha256"], f"MetalLB Chart SHA-256 mismatch: {path}")
    metadata = package_metadata(helm, path)
    require((metadata["name"], str(metadata["version"]), metadata["appVersion"])
            == (RELEASE, chart["version"], chart["app_version"]), "Unexpected MetalLB Chart metadata")
    require({(item["name"], item["condition"]) for item in metadata.get("dependencies", [])}
            == {("crds", "crds.enabled"), ("frr-k8s", "frrk8s.enabled")}, "Unexpected Chart dependencies")


def upstream_bundle(helm, directory):
    path = bundle(directory)
    if not path.exists():
        with tempfile.TemporaryDirectory(dir=directory) as scratch:
            downloaded = Path(scratch) / path.name
            run("curl", "--proto", "=https", "--fail", "--silent", "--show-error", "--location",
                "--max-time", "120", "--retry", "2", "--output", downloaded, LOCK["chart"]["url"])
            check_bundle(helm, downloaded)
            downloaded.replace(path)
    check_bundle(helm, path)


def render(helm, directory):
    values = yaml.safe_load((HERE / "metallb-values.yaml").read_text())
    for component in LOCK["images"]:
        repo, digest = image_ref(component).split("@", 1)
        values[component]["image"] = {"repository": repo, "tag": f'{LOCK["chart"]["app_version"]}@{digest}'}
    output = directory / "values.json"
    write_json(output, values)
    version = ("--kube-version", LOCK["kubernetes"], "--values", output)
    run(helm, "lint", bundle(directory), *version)
    command = (helm, "template", RELEASE, bundle(directory), "--namespace", NS, "--include-crds", *version)
    manifest = run(*command).stdout
    run(*command, "--is-upgrade")
    objects = [obj for obj in yaml.safe_load_all(manifest) if obj]
    workloads = {(item["kind"], item["metadata"]["name"]): item["spec"]["template"]["spec"]
                 for item in objects if item["kind"] in {"Deployment", "DaemonSet", "Job"}}
    require({("Deployment", "metallb-controller"), ("DaemonSet", "metallb-speaker")} <= workloads.keys(),
            "Controller or speaker missing from the Chart render")
    for workload in workloads.values():
        for image in workload.get("containers", []) + workload.get("initContainers", []):
            bare = re.sub(r":[^/:]+(?=@sha256:)", "", image["image"])
            require(bare in {image_ref(key) for key in LOCK["images"]}, f'Unexpected rendered image: {image["image"]}')
    speaker = workloads[("DaemonSet", "metallb-speaker")]
    require(speaker["hostNetwork"] and len(speaker["containers"]) == 1
            and speaker["containers"][0]["name"] == "speaker", "Rendered speaker contains unexpected sidecars")
    require(not any(obj["kind"] == "Service" and obj["spec"].get("type") in {"NodePort", "LoadBalancer"}
                    for obj in objects), "MetalLB control plane renders an externally exposed Service")
    (directory / "rendered.yaml").write_bytes(manifest)
    print(f"MetalLB Helm lint and install/upgrade render passed: {directory}")
    return objects


def chart_from_harbor(helm, directory, publish):
    with tempfile.TemporaryDirectory(dir=directory) as scratch:
        path = Path(scratch)
        reader = helm_login(helm, path / "reader.json", DEFAULT_ROBOTS, "charts-reader")
        args = (helm, "pull", f"{OCI}/{RELEASE}", "--version", LOCK["chart"]["version"], "--destination", path)
        result = run(*args, env=reader, check=False)
        detail = (result.stdout + result.stderr).decode(errors="replace")
        if result.returncode and publish and not_found(detail):
            publisher = helm_login(helm, path / "publisher.json", DEFAULT_ROBOTS, "charts-publisher")
            run(helm, "push", bundle(directory), OCI, env=publisher)
            result = run(*args, env=reader)
            detail = (result.stdout + result.stderr).decode(errors="replace")
        require(result.returncode == 0, f"Harbor Chart pull failed: {detail.strip()}")
        digests = PACKAGE_DIGEST.findall(detail)
        require(len(digests) == 1, "Harbor did not report the Chart OCI digest")
        check_bundle(helm, bundle(path))
        bundle(path).replace(bundle(directory))
        print(f"Harbor MetalLB OCI {digests[0]} and upstream Chart SHA-256 matched.")


def check_proxy_images():
    inspect = ("timeout", "40", "skopeo", "inspect", "--no-creds", "--raw")
    for component, digest in LOCK["images"].items():
        ref = image_ref(component)
        result = run(*inspect, f"docker://{ref}", check=False)
        if result.returncode and not_found(result.stderr.decode(errors="replace")):
            repository = ref.split("@", 1)[0]
            run(*inspect, f'docker://{repository}:{LOCK["chart"]["app_version"]}')
            result = run(*inspect, f"docker://{ref}")
        require(result.returncode == 0, f"Cannot read locked Harbor image {ref}: {result.stderr.decode().strip()}")
        require("sha256:" + hashlib.sha256(result.stdout).hexdigest() == digest, f"Digest mismatch from Harbor: {ref}")
        print(f"MetalLB image manifest verified: {ref}", flush=True)


def warm_proxy_images(directory):
    with tempfile.TemporaryDirectory(dir=directory) as scratch:
        def read_image(component, digest):
            target = Path(scratch) / component
            target.mkdir()
            print(f"Reading all MetalLB {component} layers through the Harbor proxy.", flush=True)
            run("timeout", "30m", "skopeo", "copy", "--retry-times", "1", "--preserve-digests", "--src-no-creds",
                f"docker://{image_ref(component)}", f"dir:{target}")
            require("sha256:" + sha256(target / "manifest.json") == digest, f"Harbor download digest mismatch: {component}")
            print(f"MetalLB {component} layers read back from Harbor.", flush=True)

        with ThreadPoolExecutor(max_workers=len(LOCK["images"])) as workers:
            reads = [workers.submit(read_image, component, digest) for component, digest in LOCK["images"].items()]
            for read in reads:
                read.result()


def apply(item, dry_run=False):
    flag = ("--dry-run=server",) if dry_run else ()
    kube("apply", "--server-side", "--field-manager", OWNER, *flag, "-f", "-", data=yaml.safe_dump(item).encode())


def memberlist_rules():
    for node, ip in INFRA.items():
        peer, = set(INFRA.values()) - {ip}
        for proto in ("tcp", "udp"):
            yield node, f'rule family="ipv4" source address="{peer}/32" port port="7946" protocol="{proto}" accept'


def open_memberlist():
    added = []
    try:
        for node, rule in memberlist_rules():
            for mode in ((), ("--permanent",)):
                command = ("sudo", "-n", "firewall-cmd", *mode, "--zone=public")
                status = node_command(node, *command, f"--query-rich-rule={rule}", check=False)
                require(status.returncode in (0, 1), f"Could not inspect memberlist firewall on {node}")
                if status.returncode == 1:
                    node_command(node, *command, f"--add-rich-rule={rule}")
                    added.append((node, command, rule))
        for node in INFRA:
            node_command(node, "sudo", "-n", "firewall-cmd", "--check-config")
    except BaseException:
        undo_memberlist(added)
        raise
    return added


def undo_memberlist(added):
    for node, command, rule in reversed(added):
        result = node_command(node, *command, f"--remove-rich-rule={rule}", check=False)
        if result.returncode:
            print(f"Memberlist rollback needs verification on {node}: {rule}", file=sys.stderr)


def verify():
    kube("-n", NS, "rollout", "status", "deployment/metallb-controller", "--timeout=180s")
    kube("-n", NS, "rollout", "status", "daemonset/metallb-speaker", "--timeout=180s")
    speaker = get("daemonset", "metallb-speaker", "-n", NS)
    require(speaker["status"]["numberReady"] == speaker["status"]["desiredNumberScheduled"] == 2,
            "Expected two Ready MetalLB speakers")
    pods = [item for item in get("pods", "-n", NS)["items"] if any(owner["uid"] == speaker["metadata"]["uid"]
            for owner in item["metadata"].get("ownerReferences", [])) and not item["metadata"].get("deletionTimestamp")]
    require({item["spec"]["nodeName"] for item in pods} == set(INFRA), "Speakers are not confined to both infra nodes")
    for item in NETWORK:
        names = get(item["kind"], "-A")["items"]
        require(len(names) == 1 and names[0]["metadata"]["namespace"] == NS
                and names[0]["metadata"]["name"] == POOL
                and names[0]["metadata"]["labels"].get(PART_OF) == OWNER
                and all(names[0]["spec"].get(key) == value for key, value in item["spec"].items()),
                f"Unexpected MetalLB {item['kind']} ownership or configuration")
    require(not get("bgpadvertisements", "-A")["items"] and not get("bgppeers", "-A")["items"], "Unexpected MetalLB BGP resources")
    for node, rule in memberlist_rules():
        for mode in ((), ("--permanent",)):
            node_command(node, "sudo", "-n", "firewall-cmd", *mode, "--zone=public", f"--query-rich-rule={rule}")
    for node, address in INFRA.items():
        peer, = set(INFRA.values()) - {address}
        node_command(node, "timeout", "3", "bash", "-c", ': > "/dev/tcp/$1/7946"', "memberlist", peer)
    print("MetalLB controller, both L2 speakers, scoped memberlist and business VIP pool verified.")


def install(helm, directory, objects):
    found = kube("get", "namespace", NS, "--ignore-not-found", "-o", "json").stdout
    if found:
        require(json.loads(found)["metadata"].get("labels", {}).get(PART_OF) == OWNER,
                f"Existing namespace {NS} is not owned by {OWNER}")
    crds = [item for item in objects if item["kind"] == "CustomResourceDefinition"]
    existing_crds = {item["metadata"]["name"] for item in get("crds")["items"] if item["spec"]["group"] == "metallb.io"}
    if not existing_crds:
        vacant_pool()
    else:
        require(found and all(get("crd", name)["metadata"].get("annotations", {}).get("meta.helm.sh/release-name") == RELEASE
                              for name in existing_crds), "Existing MetalLB CRDs belong to another installation")
        for item in NETWORK:
            for previous in get(item["kind"], "-A")["items"]:
                owner = previous["metadata"]
                require(owner["name"] == POOL and owner["namespace"] == NS and owner.get("labels", {}).get(PART_OF) == OWNER,
                        f"Unexpected existing MetalLB {item['kind']}")
    apply(namespace())
    releases = json.loads(run(helm, "list", "--namespace", NS, "--kubeconfig", KUBECONFIG, "-o", "json",
                              env=helm_environment()).stdout)
    require(not releases or (len(releases) == 1 and releases[0]["name"] == RELEASE
                             and releases[0]["chart"] == bundle(directory).name.removesuffix(".tgz")),
            "Existing Helm release needs explicit upgrade review")
    added = open_memberlist()
    try:
        run(helm, "upgrade", "--install", RELEASE, bundle(directory), "--namespace", NS, "--kubeconfig", KUBECONFIG,
            "--values", directory / "values.json", "--rollback-on-failure", "--timeout=8m", env=helm_environment())
    except BaseException:
        undo_memberlist(added)
        raise
    kube("wait", "--for=condition=Established", *["crd/" + item["metadata"]["name"] for item in crds], "--timeout=120s")
    kube("wait", "--for=jsonpath={.webhooks[0].clientConfig.caBundle}",
         "validatingwebhookconfiguration/metallb-webhook-configuration", "--timeout=120s")
    for item in NETWORK:
        apply(item, dry_run=True)
        apply(item)
    verify()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("render", "plan", "publish", "install", "verify", "accept"))
    parser.add_argument("--helm", type=Path, default=HELM)
    parser.add_argument("--state", type=Path, default=STATE)
    args = parser.parse_args()
    helm = args.helm.expanduser()
    os.umask(0o077)
    if args.action in {"plan", "install", "verify", "accept"}:
        baseline()
    if args.action == "verify":
        verify()
        return
    state = private_dir(args.state)
    with state_lock(state):
        if args.action == "accept":
            verify()
            from acceptance import exercise
            exercise(state)
            return
        directory = private_dir(state / sha256(LOCK_FILE))
        if args.action in {"publish", "install"}:
            assert_admin()
        if args.action == "install":
            chart_from_harbor(helm, directory, publish=False)
            check_proxy_images()
        else:
            upstream_bundle(helm, directory)
        objects = render(helm, directory)
        if args.action == "plan":
            if not kube("get", "crd", "ipaddresspools.metallb.io", "--ignore-not-found").stdout:
                vacant_pool()
            for item in [namespace(), *[obj for obj in objects if obj["kind"] == "CustomResourceDefinition"]]:
                apply(item, dry_run=True)
            if prepare_proxy(create=False):
                check_proxy_images()
            else:
                print("The stage Harbor proxy will be created and verified by publish.")
            print("Live API dry-run passed.")
        elif args.action == "publish":
            prepare_proxy(create=True)
            check_proxy_images()
            warm_proxy_images(directory)
            chart_from_harbor(helm, directory, publish=True)
        elif args.action == "install":
            install(helm, directory, objects)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, yaml.YAMLError) as error:
        sys.exit(str(error))
    except CalledProcessError as error:
        sys.exit(f"Command {error.cmd[0]} exited {error.returncode}: {error.stderr.decode(errors='replace').strip()}")
