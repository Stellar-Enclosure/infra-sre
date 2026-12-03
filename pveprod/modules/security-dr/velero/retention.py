#!/usr/bin/env python3
"""Keep the most recent integrity-checked generation of one Velero schedule."""
import gzip
import hashlib
import http.server
import io
import json
import os
import re
import ssl
import tarfile
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import unquote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request, build_opener


NAMESPACE = "velero"
SCHEDULE = "cnpl-stage13-daily"
STORAGE = "stage13"
SCHEDULE_LABEL = "velero.io/schedule-name"
STATE = "stage13-velero-retention-state"
SERVICE_ACCOUNT = Path("/var/run/secrets/kubernetes.io/serviceaccount")
VELERO_API = f"/apis/velero.io/v1/namespaces/{NAMESPACE}"
STATE_API = f"/api/v1/namespaces/{NAMESPACE}/configmaps/{STATE}"
MAX_COMPRESSED = 64 * 1024 ** 2
MAX_UNCOMPRESSED = 256 * 1024 ** 2
MAX_OBJECT = 8 * 1024 ** 2
COMPLETED = "Completed"
TERMINAL = {COMPLETED, "Failed", "PartiallyFailed", "FailedValidation", "Deleting"}
ALLOWED_ARCHIVE_NAMESPACES = frozenset({"argocd", "observability"})
LEGACY_ARCHIVE_NAMESPACES = ALLOWED_ARCHIVE_NAMESPACES | {"baseline-test", "baseline-prod"}
INCLUDED_RESOURCES = {
    "configmaps", "services", "deployments.apps", "statefulsets.apps", "daemonsets.apps",
    "rollouts.argoproj.io", "applications.argoproj.io", "appprojects.argoproj.io",
    "horizontalpodautoscalers.autoscaling", "poddisruptionbudgets.policy",
    "networkpolicies.networking.k8s.io", "httproutes.gateway.networking.k8s.io",
}
EXCLUDED_RESOURCES = {"secrets", "persistentvolumeclaims", "persistentvolumes", "pods", "jobs.batch"}
VELERO_SNAPSHOT_EXCLUSIONS = {"volumesnapshots.snapshot.storage.k8s.io", "volumesnapshotcontents.snapshot.storage.k8s.io"}
FORBIDDEN_KINDS = {"Secret", "PersistentVolumeClaim", "PersistentVolume", "Pod", "Job"}
REQUIRED = {
    ("argocd", "ConfigMap", "argocd-cm"),
    ("argocd", "Deployment", "argocd-server"),
    ("observability", "ConfigMap", "prometheus"),
    ("observability", "Deployment", "prometheus"),
    ("observability", "Deployment", "grafana"),
}
metrics = {
    "cnpl_stage13_velero_last_verified_timestamp_seconds": 0,
    "cnpl_stage13_velero_retention_success": 0,
    "cnpl_stage13_velero_retention_last_check_timestamp_seconds": 0,
}


class Rejected(ValueError):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def opener(ca):
    return build_opener(ProxyHandler({}), HTTPSHandler(context=ssl.create_default_context(cafile=str(ca))),
                        NoRedirect())


def kube(path, method="GET", data=None):
    token = (SERVICE_ACCOUNT / "token").read_text().strip()
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    payload = json.dumps(data).encode() if data is not None else None
    if payload is not None:
        headers["Content-Type"] = "application/merge-patch+json" if method == "PATCH" else "application/json"
    url = f"https://{os.environ['KUBERNETES_SERVICE_HOST']}:{os.environ['KUBERNETES_SERVICE_PORT']}" + path
    request = Request(url, data=payload, headers=headers, method=method)
    with opener(SERVICE_ACCOUNT / "ca.crt").open(request, timeout=15) as response:
        return json.load(response)


def download(backup, target):
    request_name = f"stage13-check-{uuid.uuid4().hex}"
    location = f"{VELERO_API}/downloadrequests"
    request = {
        "apiVersion": "velero.io/v1", "kind": "DownloadRequest",
        "metadata": {"name": request_name, "namespace": NAMESPACE},
        "spec": {"target": {"kind": "BackupContents", "name": backup}},
    }
    kube(location, "POST", request)
    try:
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            status = kube(f"{location}/{request_name}").get("status", {})
            if status.get("phase") == "Processed" and status.get("downloadURL"):
                url = status["downloadURL"]
                endpoint = urlsplit(target["endpoint"])
                parsed = urlsplit(url)
                expected_path = f"/{target['bucket']}/{target['prefix']}/backups/{backup}/{backup}.tar.gz"
                if (parsed.scheme, parsed.netloc, unquote(parsed.path)) != ("https", endpoint.netloc, expected_path):
                    raise Rejected("unexpected signed object origin")
                try:
                    ca = "/var/run/cnpl/s3-ca/ca.crt"
                    with opener(ca).open(url, timeout=20) as response:
                        content = response.read(MAX_COMPRESSED + 1)
                except (OSError, HTTPError):
                    # Never include the pre-signed URL in a log or error.
                    raise Rejected("object download failed") from None
                if not content or len(content) > MAX_COMPRESSED:
                    raise Rejected("object is empty or exceeds the compressed limit")
                return content
            time.sleep(1)
        raise Rejected("download request remained pending")
    finally:
        try:
            kube(f"{location}/{request_name}", "DELETE", {})
        except HTTPError as error:
            if error.code != 404:
                raise


def verify_archive(compressed):
    objects = set()
    consumed = 0
    with gzip.GzipFile(fileobj=io.BytesIO(compressed)) as content:
        with tarfile.open(fileobj=content, mode="r|") as archive:
            for member in archive:
                if not member.isfile() or not member.name.startswith("resources/") or not member.name.endswith(".json"):
                    continue
                if not 0 < member.size <= MAX_OBJECT:
                    raise Rejected("archive contains an oversized or empty resource")
                consumed += member.size
                if consumed > MAX_UNCOMPRESSED:
                    raise Rejected("archive exceeds the decompressed limit")
                item = json.load(archive.extractfile(member))
                meta = item["metadata"]
                if item["kind"] in FORBIDDEN_KINDS:
                    raise Rejected("archive contains forbidden objects")
                if meta.get("namespace") not in ALLOWED_ARCHIVE_NAMESPACES:
                    # Velero emits Namespace metadata for explicit backup namespaces.
                    if item["kind"] == "Namespace" and meta["name"] in ALLOWED_ARCHIVE_NAMESPACES:
                        continue
                    raise Rejected("archive contains objects beyond the allowed namespaces")
                objects.add((meta["namespace"], item["kind"], meta["name"]))
        # Read through gzip EOF so CRC and truncated streams are detected before deletion.
        while chunk := content.read(64 * 1024):
            consumed += len(chunk)
            if consumed > MAX_UNCOMPRESSED:
                raise Rejected("archive exceeds the decompressed limit")
    if not REQUIRED.issubset(objects):
        raise Rejected("required application or declaration resources are missing")
    return len(objects), hashlib.sha256(compressed).hexdigest()


def generation(backup):
    metadata = backup["metadata"]
    return metadata["creationTimestamp"], metadata["name"]


def registered_scope(backup):
    meta = backup["metadata"]
    # Kubernetes labels admit arbitrary manually-created objects; also require the registered
    # storage location, managed name shape and exact metadata-only backup flags.
    spec = backup["spec"]
    namespaces = frozenset(spec.get("includedNamespaces", []))
    excluded = set(spec.get("excludedResources", []))
    if (meta.get("labels", {}).get(SCHEDULE_LABEL) == SCHEDULE and
            re.fullmatch(SCHEDULE + r"-(?:[0-9]{14}|verify-[0-9]{14}-[a-z0-9]{6})", meta["name"]) and
            spec.get("storageLocation") == STORAGE and spec.get("includeClusterResources") is False and
            spec.get("snapshotVolumes") is False and spec.get("defaultVolumesToFsBackup") is False and
            spec.get("snapshotMoveData") is False and set(spec.get("includedResources", [])) == INCLUDED_RESOURCES and
            EXCLUDED_RESOURCES <= excluded <= EXCLUDED_RESOURCES | VELERO_SNAPSHOT_EXCLUSIONS and
            not any(spec.get(field) for field in ("excludedNamespaces", "labelSelector", "orLabelSelectors", "hooks")) and
            namespaces in {ALLOWED_ARCHIVE_NAMESPACES, LEGACY_ARCHIVE_NAMESPACES}):
        return namespaces
    return None


def delete(backup):
    name = backup["metadata"]["name"]
    key = "stage13-retire-" + hashlib.sha256(backup["metadata"]["uid"].encode()).hexdigest()[:30]
    location = f"{VELERO_API}/deletebackuprequests"
    request = {
        "apiVersion": "velero.io/v1", "kind": "DeleteBackupRequest",
        "metadata": {"name": key, "namespace": NAMESPACE},
        "spec": {"backupName": name},
    }
    try:
        kube(location, "POST", request)
    except HTTPError as error:
        if error.code != 409:
            raise
        request = kube(f"{location}/{key}")
        if request.get("spec", {}).get("backupName") != name:
            raise Rejected("existing deletion request does not match retired generation")
        if request.get("status", {}).get("errors"):
            kube(f"{location}/{key}", "DELETE", {})
            raise Rejected("previous object deletion failed and will be retried")
    return name


def reconcile(target):
    stored = kube(STATE_API)
    previous = stored.get("data", {})
    metrics["cnpl_stage13_velero_last_verified_timestamp_seconds"] = float(previous.get("timestamp", 0))
    location = kube(f"{VELERO_API}/backupstoragelocations/{STORAGE}")
    if location.get("status", {}).get("phase") != "Available":
        raise Rejected("backup storage location is unavailable")
    params = urlencode({"labelSelector": f"{SCHEDULE_LABEL}={SCHEDULE}"})
    backups = kube(f"{VELERO_API}/backups?{params}")["items"]
    registered = [(backup, registered_scope(backup)) for backup in backups]
    if any(scope is None for _, scope in registered):
        raise Rejected("a labeled backup falls outside the registered retention scope")
    terminal = [(backup, scope) for backup, scope in registered
                if backup.get("status", {}).get("phase") in TERMINAL]
    current_scope = [backup for backup, scope in terminal if scope == ALLOWED_ARCHIVE_NAMESPACES]
    if not current_scope:
        return False
    # Old four-namespace backups are eligible for rotation only after verifying a new-scope generation.
    candidate = max(current_scope, key=generation)
    candidate_status = candidate["status"]
    timestamp = candidate_status.get("completionTimestamp")
    if candidate_status["phase"] != COMPLETED or candidate_status.get("errors", 0) != 0 or not timestamp:
        raise Rejected("latest terminal generation did not complete successfully")
    name = candidate["metadata"]["name"]
    if previous.get("generation", "") > "|".join(generation(candidate)):
        raise Rejected("latest available generation is older than the verified generation")
    retired = [backup for backup, _ in terminal if generation(backup) < generation(candidate)]
    if (previous.get("backup") != name or previous.get("backupUid") != candidate["metadata"]["uid"] or retired or
            time.time() - float(previous.get("checked", 0)) >= 3600):
        content = download(name, target)
        count, digest = verify_archive(content)
        progress = candidate_status.get("progress", {})
        if progress.get("itemsBackedUp") != count or progress.get("totalItems") != count:
            raise Rejected("archive resource count disagrees with the completed Backup status")
        now = int(time.time())
        confirmed = int(datetime.fromisoformat(timestamp).timestamp())
        record = {
            "backup": name, "backupUid": candidate["metadata"]["uid"],
            "generation": "|".join(generation(candidate)), "timestamp": str(confirmed),
            "checked": str(now), "sha256": digest, "objects": str(count),
        }
        current = kube(f"{VELERO_API}/backups/{name}")
        if (current["metadata"]["uid"] != candidate["metadata"]["uid"] or current["status"] != candidate_status or
                registered_scope(current) != ALLOWED_ARCHIVE_NAMESPACES):
            raise Rejected("candidate changed during remote verification")
        kube(STATE_API, "PATCH", {"metadata": {"resourceVersion": stored["metadata"]["resourceVersion"]}, "data": record})
        metrics["cnpl_stage13_velero_last_verified_timestamp_seconds"] = confirmed
        print(f"Verified {name}: {count} distinct resources, sha256 {digest}", flush=True)
        for old in retired:
            print(f"Requested checked-generation retirement of {delete(old)}", flush=True)
    return True


class MetricsHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path not in {"/metrics", "/healthz"}:
            self.send_error(404)
            return
        body = "".join(f"# TYPE {key} gauge\n{key} {value}\n" for key, value in metrics.items()).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main():
    target = json.loads(os.environ["STAGE13_VELERO_TARGET"])
    server = http.server.ThreadingHTTPServer(("0.0.0.0", 8080), MetricsHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    while True:
        try:
            success = reconcile(target)
        except Rejected as error:
            print(f"Retention held: {error}", flush=True)
            success = False
        except (OSError, ValueError, KeyError, tarfile.TarError) as error:
            print(f"Retention held: {type(error).__name__}", flush=True)
            success = False
        metrics["cnpl_stage13_velero_retention_success"] = int(success)
        metrics["cnpl_stage13_velero_retention_last_check_timestamp_seconds"] = int(time.time())
        time.sleep(20)


if __name__ == "__main__":
    main()
