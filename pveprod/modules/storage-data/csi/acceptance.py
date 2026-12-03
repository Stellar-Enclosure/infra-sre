"""Create and remove an isolated set of Ceph CSI acceptance volumes."""

import copy
import hashlib
import json
import time
from pathlib import Path
from uuid import uuid4

from storage import classes, get, kube, require, write_json

RUN_LABEL = "cnpl.io/storage-probe"
STORAGE_TOLERATION = {"key": "node-role.kubernetes.io/storage", "operator": "Exists", "effect": "NoSchedule"}
ACCESS = {"cephfs": "ReadWriteMany", "rbd": "ReadWriteOnce"}
RWX_SELINUX_LEVEL = "s0:c704,c705"


class Probe:
    def __init__(self, reports, image):
        self.name = f"cnpl-0705-{uuid4().hex[:10]}"
        self.report = reports / self.name
        self.report.mkdir(mode=0o700)
        self.image = image
        self.uid = None
        self.created_classes = []
        self.pods = []
        self.checks = {}

    def create(self, manifest):
        meta = manifest.setdefault("metadata", {})
        meta.setdefault("labels", {})[RUN_LABEL] = self.name
        return json.loads(kube("create", "-f", "-", "-o", "json", data=json.dumps(manifest).encode()).stdout)

    def cmd(self, *args):
        return kube("-n", self.name, *args).stdout.decode().strip()

    def make_classes(self):
        for template in classes():
            item = copy.deepcopy(template)
            kind = item["kind"]
            suffix = item["metadata"]["name"].removeprefix("ceph-")
            name = f"{self.name}-{suffix}"
            item["metadata"]["name"] = name
            item["reclaimPolicy" if kind == "StorageClass" else "deletionPolicy"] = "Delete"
            self.create(item)
            self.created_classes.append((kind, name))

    def claim(self, name, driver, source=None):
        spec = {
            "storageClassName": f"{self.name}-{driver}", "accessModes": [ACCESS[driver]],
            "resources": {"requests": {"storage": "2Gi" if source else "1Gi"}},
        }
        if source:
            spec["dataSource"] = {"apiGroup": "snapshot.storage.k8s.io", "kind": "VolumeSnapshot", "name": source}
        self.create({"apiVersion": "v1", "kind": "PersistentVolumeClaim",
                     "metadata": {"name": name, "namespace": self.name}, "spec": spec})

    def pod(self, name, node, claim):
        security = {"runAsNonRoot": True, "runAsUser": 1000, "runAsGroup": 1000, "fsGroup": 1000,
                    "seccompProfile": {"type": "RuntimeDefault"}}
        if claim in {"cephfs", "restored-cephfs"}:
            # The same application is allowed to read files it creates on either node.
            security["seLinuxOptions"] = {"level": RWX_SELINUX_LEVEL}
        self.create({"apiVersion": "v1", "kind": "Pod", "metadata": {"name": name, "namespace": self.name}, "spec": {
            "nodeSelector": {"kubernetes.io/hostname": node}, "tolerations": [STORAGE_TOLERATION],
            "automountServiceAccountToken": False, "terminationGracePeriodSeconds": 1,
            "securityContext": security,
            "containers": [{"name": "storage", "image": self.image, "command": ["sleep", "3600"],
                            "securityContext": {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True,
                                                "capabilities": {"drop": ["ALL"]}},
                            "resources": {"requests": {"cpu": "10m", "memory": "16Mi"}, "limits": {"memory": "64Mi"}},
                            "volumeMounts": [{"name": "data", "mountPath": "/data"}]}],
            "volumes": [{"name": "data", "persistentVolumeClaim": {"claimName": claim}}],
        }})
        self.pods.append(name)
        self.cmd("wait", "--for=condition=Ready", f"pod/{name}", "--timeout=300s")
        actual = get("pod", name, "-n", self.name)["spec"]["nodeName"]
        require(actual == node, f"{name} ran on {actual}, expected {node}")

    def stop_pod(self, name):
        self.cmd("delete", "pod", name, "--ignore-not-found", "--wait", "--timeout=90s")
        self.pods.remove(name)

    def write(self, pod, file, payload):
        self.cmd("exec", pod, "--", "sh", "-ec", 'printf "%s" "$1" > "/data/$2"; sync', "write", payload, file)
        expected = hashlib.sha256(payload.encode()).hexdigest()
        self.check_file(pod, file, expected)
        return expected

    def check_file(self, pod, file, expected):
        actual = self.cmd("exec", pod, "--", "sha256sum", f"/data/{file}").split()[0]
        require(actual == expected, f"{pod} data checksum does not match for {file}")

    def size_kib(self, pod):
        return int(self.cmd("exec", pod, "--", "df", "-kP", "/data").splitlines()[-1].split()[1])

    def expand(self, name, pod):
        before = self.size_kib(pod)
        patch = {"spec": {"resources": {"requests": {"storage": "2Gi"}}}}
        self.cmd("patch", "pvc", name, "--type=merge", "-p", json.dumps(patch))
        self.cmd("wait", "--for=jsonpath={.status.capacity.storage}=2Gi", f"pvc/{name}", "--timeout=300s")
        deadline = time.monotonic() + 60
        after = self.size_kib(pod)
        while after <= before and time.monotonic() < deadline:
            time.sleep(2)
            after = self.size_kib(pod)
        require(after > before, f"Online expansion was not visible in {pod}: {before} -> {after} KiB")
        return {"beforeKiB": before, "afterKiB": after}

    def snapshot(self, driver):
        name = f"snapshot-{driver}"
        self.create({"apiVersion": "snapshot.storage.k8s.io/v1", "kind": "VolumeSnapshot",
                     "metadata": {"name": name, "namespace": self.name}, "spec": {
                         "volumeSnapshotClassName": f"{self.name}-{driver}",
                         "source": {"persistentVolumeClaimName": driver},
                     }})
        self.cmd("wait", "--for=jsonpath={.status.readyToUse}=true", f"volumesnapshot/{name}", "--timeout=300s")
        return name

    def claim_record(self, name):
        claim = get("pvc", name, "-n", self.name)
        volume = get("pv", claim["spec"]["volumeName"])
        require(volume["spec"]["claimRef"]["uid"] == claim["metadata"]["uid"], "PV claim UID does not match")
        return {"claimUID": claim["metadata"]["uid"], "pv": volume["metadata"]["name"],
                "volumeHandle": volume["spec"]["csi"]["volumeHandle"]}

    def save(self):
        write_json(self.report / "checks.json", self.checks)
        if self.uid:
            result = kube("-n", self.name, "get", "pods,pvc,volumesnapshots,events", "-o", "json", check=False)
            (self.report / "objects.json").write_bytes(result.stdout)

    def clean(self):
        if not self.uid:
            return
        namespace = get("namespace", self.name)
        require(namespace["metadata"]["uid"] == self.uid and namespace["metadata"]["labels"].get(RUN_LABEL) == self.name,
                "Refusing to clean a probe namespace with different ownership")
        for name in self.pods.copy():
            self.stop_pod(name)
        volumes = [item["metadata"]["name"] for item in get("pv")["items"]
                   if item["spec"].get("claimRef", {}).get("namespace") == self.name
                   and item["spec"]["storageClassName"].startswith(self.name + "-")]
        contents = [item["metadata"]["name"] for item in get("volumesnapshotcontents")["items"]
                    if item["spec"]["volumeSnapshotRef"]["namespace"] == self.name
                    and item["spec"].get("volumeSnapshotClassName", "").startswith(self.name + "-")]
        self.cmd("delete", "pvc", "restored-rbd", "restored-cephfs", "--ignore-not-found", "--wait", "--timeout=180s")
        self.cmd("delete", "volumesnapshot", "-l", f"{RUN_LABEL}={self.name}", "--wait", "--timeout=180s")
        self.cmd("delete", "pvc", "-l", f"{RUN_LABEL}={self.name}", "--wait", "--timeout=180s")
        for kind, names in (("pv", volumes), ("volumesnapshotcontent", contents)):
            for name in names:
                if kube("get", kind, name, "--ignore-not-found", "-o", "name").stdout:
                    kube("wait", "--for=delete", f"{kind}/{name}", "--timeout=180s")
        kube("delete", "namespace", self.name, "--wait", "--timeout=180s")
        for kind, name in self.created_classes:
            current = get(kind, name)
            require(current["metadata"]["labels"].get(RUN_LABEL) == self.name, f"Unsafe deletion of {kind}/{name}")
            kube("delete", kind, name)
        self.checks["cleanup"] = {"pvsRemoved": volumes, "snapshotContentsRemoved": contents}
        write_json(self.report / "checks.json", self.checks)


def exercise(state: Path, image):
    probe = Probe(state, image)
    print(f"Acceptance evidence: {probe.report}", flush=True)
    try:
        namespace = probe.create({"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": probe.name}})
        probe.uid = namespace["metadata"]["uid"]
        probe.make_classes()
        for driver in ACCESS:
            probe.claim(driver, driver)
            probe.pod(driver, "storage01", driver)
            original = probe.write(driver, "original", f"{probe.name}/{driver}/original\n")
            result = {"source": probe.claim_record(driver), "checksum": original, "initialNode": "storage01"}
            result["onlineExpansion"] = probe.expand(driver, driver)
            probe.check_file(driver, "original", original)
            if driver == "rbd":
                probe.stop_pod(driver)
                probe.pod(driver, "storage02", driver)
                probe.check_file(driver, "original", original)
                result["remountedNode"] = "storage02"
            else:
                probe.pod("shared", "storage02", driver)
                probe.check_file("shared", "original", original)
                second = probe.write("shared", "peer", f"{probe.name}/{driver}/peer\n")
                probe.check_file(driver, "peer", second)
                contexts = [probe.cmd("exec", pod, "--", "cat", "/proc/self/attr/current").rstrip("\0")
                            for pod in (driver, "shared")]
                require(all(value.endswith(RWX_SELINUX_LEVEL) for value in contexts), "RWX pod SELinux labels do not match")
                result["readWriteMany"] = {"nodes": ["storage01", "storage02"], "peerChecksum": second,
                                           "selinuxContexts": contexts}
                probe.stop_pod("shared")
            probe.stop_pod(driver)
            snapshot = probe.snapshot(driver)
            ready = get("volumesnapshot", snapshot, "-n", probe.name)["status"]
            result["snapshotContent"] = ready["boundVolumeSnapshotContentName"]
            restored = f"restored-{driver}"
            probe.claim(restored, driver, snapshot)
            probe.pod(restored, "storage02", restored)
            probe.check_file(restored, "original", original)
            if driver == "cephfs":
                probe.check_file(restored, "peer", second)
            result["restored"] = probe.claim_record(restored)
            require(result["restored"]["volumeHandle"] != result["source"]["volumeHandle"], "Restore reused the source volume")
            probe.checks[driver] = result
            print(f"{driver}: online expansion, data SHA-256 and snapshot restore passed.", flush=True)
    except BaseException:
        probe.save()
        try:
            probe.clean()
        except Exception as error:
            print(f"Probe cleanup pending in {probe.name}: {error}", flush=True)
        raise
    probe.save()
    probe.clean()
    print(f"Probe volumes, snapshots and temporary classes cleaned: {probe.report}")
