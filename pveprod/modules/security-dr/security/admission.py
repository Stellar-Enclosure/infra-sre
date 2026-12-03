#!/usr/bin/env python3
"""Render, preflight, install or verify the Stage 13 business admission policy."""

import argparse
from copy import deepcopy
import getpass
import json
from pathlib import Path
import re
import secrets
import socket
import subprocess
import time


CLUSTER_UID = "d0273516-a649-4372-8292-01e7b69f9b79"
KUBE = ("kubectl", "--kubeconfig", str(Path.home() / ".kube/pveprod-07-04.conf"), "--request-timeout=15s")
BASELINES = ("baseline-prod", "baseline-test")
OPT_IN = "security.egon.top/business-workload"
OWNER = {"app.kubernetes.io/part-of": "pveprod-stage13"}
REGISTRY = "harbor.k8s.internal.egon.top"
IMAGE_RE = rf"^{re.escape(REGISTRY)}/[a-z0-9][a-z0-9._/-]*(:[A-Za-z0-9_][A-Za-z0-9_.-]{{0,127}})?@sha256:[a-f0-9]{{64}}$"
DEFAULT_REQUEST_RE = r"(^LimitRanger plugin set: |; )([a-zA-Z0-9._/-]+, )*(cpu|memory)(, [a-zA-Z0-9._/-]+)* request for (init )?container "
MESSAGES = {
    "image": "Stage 13 requires an internal Harbor image with a sha256 digest and forbids the latest tag",
    "privileged": "Stage 13 forbids privileged containers",
    "host": "Stage 13 forbids hostNetwork, hostPID and hostIPC",
    "hostpath": "Stage 13 forbids hostPath volumes",
    "requests": "Stage 13 requires CPU and memory requests for every regular and init container",
    "ephemeral": "Stage 13 forbids ephemeral containers because they cannot declare CPU and memory requests",
}
API_VERSION = "admissionregistration.k8s.io/v1"
KINDS = "deployment,statefulset,daemonset,job,cronjob,rollout,pod"


def run(*arguments, document=None):
    return subprocess.run((*KUBE, *arguments), input=json.dumps(document) if document is not None else None,
                          text=True, capture_output=True, timeout=25)


def checked(*arguments, document=None):
    result = run(*arguments, document=document)
    if result.returncode:
        raise RuntimeError(f"kubectl {' '.join(arguments)} failed: {result.stderr.strip()}")
    return result.stdout


def get(*arguments):
    return json.loads(checked("get", *arguments, "-o", "json"))


def cluster():
    if socket.gethostname().split(".")[0] != "admin" or getpass.getuser() != "ops":
        raise SystemExit("Run on admin as ops")
    if get("ns", "kube-system")["metadata"]["uid"] != CLUSTER_UID:
        raise SystemExit("Unexpected production Kubernetes cluster")


def match(group, *resources):
    return {"apiGroups": [group], "apiVersions": ["v1"] if group != "argoproj.io" else ["v1alpha1"],
            "resources": resources, "operations": ["CREATE", "UPDATE"], "scope": "Namespaced"}


def manifest(kind, name, spec):
    return {"apiVersion": API_VERSION, "kind": kind, "metadata": {"name": name, "labels": OWNER}, "spec": spec}


def policy(name, path, rules, pod=False):
    checks = {
        "image": "variables.containers.all(c, c.image.matches(" + json.dumps(IMAGE_RE) +
                 ") && !c.image.contains(':latest@'))",
        "privileged": "variables.containers.all(c, !has(c.securityContext) || !has(c.securityContext.privileged) || !c.securityContext.privileged)",
        "host": " && ".join(f"(!has(variables.podSpec.{f}) || !variables.podSpec.{f})"
                            for f in ("hostNetwork", "hostPID", "hostIPC")),
        "hostpath": "!has(variables.podSpec.volumes) || variables.podSpec.volumes.all(v, !has(v.hostPath))",
        "requests": "variables.containers.all(c, has(c.resources) && has(c.resources.requests)"
                    " && 'cpu' in c.resources.requests && 'memory' in c.resources.requests"
                    " && quantity(c.resources.requests['cpu']).isGreaterThan(quantity('0'))"
                    " && quantity(c.resources.requests['memory']).isGreaterThan(quantity('0')))",
    }
    if pod:
        checks["requests"] += (
            " && (request.operation != 'CREATE' || !has(object.metadata.annotations)"
            " || !('kubernetes.io/limit-ranger' in object.metadata.annotations)"
            " || !object.metadata.annotations['kubernetes.io/limit-ranger'].matches(" + json.dumps(DEFAULT_REQUEST_RE) + "))"
        )
        checks["ephemeral"] = "!has(variables.podSpec.ephemeralContainers) || size(variables.podSpec.ephemeralContainers) == 0"
    return manifest("ValidatingAdmissionPolicy", f"stage13-{name}", {
        "failurePolicy": "Fail",
        "matchConstraints": {"resourceRules": rules},
        "variables": [
            {"name": "podSpec", "expression": path},
            {"name": "containers", "expression": "variables.podSpec.containers + "
             "(has(variables.podSpec.initContainers) ? variables.podSpec.initContainers : [])"},
        ],
        "validations": [{"expression": value, "message": MESSAGES[key], "reason": "Forbidden"}
                        for key, value in checks.items()],
    })


def documents():
    policies = [
        policy("business-pods", "object.spec", [match("", "pods", "pods/ephemeralcontainers", "pods/resize")], pod=True),
        policy("business-templates", "object.spec.template.spec", [
            match("apps", "deployments", "statefulsets", "daemonsets", "replicasets"),
            match("batch", "jobs"), match("argoproj.io", "rollouts"),
        ]),
        policy("business-cronjobs", "object.spec.jobTemplate.spec.template.spec", [match("batch", "cronjobs")]),
    ]
    bindings = []
    for rule in policies:
        name = rule["metadata"]["name"]
        selectors = {
            "baseline": [{"key": "kubernetes.io/metadata.name", "operator": "In", "values": BASELINES}],
            "opt-in": [{"key": OPT_IN, "operator": "In", "values": ["true"]},
                       {"key": "kubernetes.io/metadata.name", "operator": "NotIn", "values": BASELINES}],
        }
        for scope, labels in selectors.items():
            bindings.append(manifest("ValidatingAdmissionPolicyBinding", f"{name}-{scope}", {
                "policyName": name, "validationActions": ["Deny", "Audit"],
                "matchResources": {"namespaceSelector": {"matchExpressions": labels}},
            }))
    return policies, bindings


def manifest_list(documents):
    return {"apiVersion": "v1", "kind": "List", "items": documents}


def admission_pod(namespace, spec, name):
    return {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": name, "namespace": namespace},
            "spec": spec}


def live_templates():
    templates = []
    for namespace in BASELINES:
        labels = get("ns", namespace)["metadata"]["labels"]
        if labels.get("pod-security.kubernetes.io/enforce") != "restricted":
            raise RuntimeError(f"{namespace} has unexpected PSA enforcement")
        for workload in get("-n", namespace, KINDS)["items"]:
            kind = workload["kind"]
            name = workload["metadata"]["name"]
            spec = workload["spec"]
            if kind == "CronJob":
                spec = spec["jobTemplate"]["spec"]
            if kind != "Pod":
                spec = spec["template"]["spec"]
                templates.append((namespace, kind, name, spec))
            if any(spec.get(field) for field in ("hostNetwork", "hostPID", "hostIPC", "ephemeralContainers")):
                raise RuntimeError(f"{namespace}/{kind}/{name} uses a forbidden host or debug field")
            if any("hostPath" in volume for volume in spec.get("volumes", [])):
                raise RuntimeError(f"{namespace}/{kind}/{name} uses hostPath")
            for c in spec["containers"] + spec.get("initContainers", []):
                requests = c.get("resources", {}).get("requests", {})
                if (not re.fullmatch(IMAGE_RE, c["image"]) or ":latest@" in c["image"] or
                        c.get("securityContext", {}).get("privileged") or not all(requests.get(r) for r in ("cpu", "memory"))):
                    raise RuntimeError(f"{namespace}/{kind}/{name} violates the Stage 13 policy")
    if not templates:
        raise RuntimeError("Expected existing workload templates")
    return templates


def dryrun(document, expected=None):
    result = run("apply", "--server-side", "--dry-run=server", "--field-manager=cnpl-stage13-acceptance",
                 "-o", "name", "-f", "-", document=document)
    if expected:
        if not result.returncode or expected not in result.stderr:
            raise RuntimeError(f"Expected {expected!r} for {document['metadata']['name']}: {result.stderr.strip()}")
    elif result.returncode:
        raise RuntimeError(f"Expected dry-run acceptance: {result.stderr.strip()}")


def clean_template(spec):
    spec = deepcopy(spec)
    spec.pop("nodeName", None)
    return spec


def deployment(namespace, name, spec):
    return {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"namespace": namespace, "name": name},
            "spec": {"replicas": 0, "selector": {"matchLabels": {"app": name}},
                     "template": {"metadata": {"labels": {"app": name}}, "spec": spec}}}


def verify(templates):
    suffix = secrets.token_hex(3)
    for namespace, kind, name, spec in templates:
        dryrun(admission_pod(namespace, clean_template(spec), f"stage13-check-{suffix}"))
        current = get("-n", namespace, kind.lower(), name)
        checked("replace", "--dry-run=server", "-o", "name", "-f", "-", document=current)
        print(f"admitted clone and template update for {namespace}/{kind}/{name}", flush=True)

    namespace, _, _, source = next(t for t in templates if t[0] == "baseline-test" and t[1] == "Deployment")
    base = clean_template(source)
    request_cases = {
        "no-cpu": ("cpu", "requests"), "no-memory": ("memory", "requests"),
    }
    variants = {}
    for name, (resource, expected) in request_cases.items():
        spec = deepcopy(base)
        spec["containers"][0]["resources"]["requests"].pop(resource)
        spec["containers"][0]["resources"].get("limits", {}).pop(resource, None)
        variants[name] = (spec, expected)
    digest = base["containers"][0]["image"].rsplit("@", 1)[1]
    for name, bad in {
        "public": f"docker.io/library/nginx@{digest}",
        "missing-digest": f"{REGISTRY}/baseline-spa/spa:1",
        "latest": f"{REGISTRY}/baseline-spa/spa:latest@{digest}",
        "forged-registry": f"{REGISTRY}.invalid/baseline-spa/spa@{digest}",
    }.items():
        spec = deepcopy(base)
        spec["containers"][0]["image"] = bad
        variants[name] = (spec, "image")
    spec = deepcopy(base)
    init = {field: deepcopy(spec["containers"][0][field]) for field in ("resources", "securityContext")}
    spec["initContainers"] = [dict(init, name="init-check", image=f"docker.io/library/nginx@{digest}")]
    variants["init-image"] = (spec, "image")
    for name, (spec, key) in variants.items():
        dryrun(admission_pod(namespace, spec, "stage13-" + name + "-" + suffix), MESSAGES[key])
        print(f"Pod rejected by CEL: {name}", flush=True)
        if key == "requests":
            dryrun(deployment(namespace, "stage13-template-" + name + "-" + suffix, spec), MESSAGES[key])
            print(f"Deployment template rejected by CEL: {name}", flush=True)

    for field, key in {
        "hostNetwork": "host", "hostPID": "host", "hostIPC": "host", "privileged": "privileged", "hostPath": "hostpath",
    }.items():
        spec = deepcopy(base)
        if field == "privileged":
            spec["containers"][0]["securityContext"].update(privileged=True, allowPrivilegeEscalation=True)
        elif field == "hostPath":
            spec.setdefault("volumes", []).append({"name": "never-mounted", "hostPath": {"path": "/tmp"}})
        else:
            spec[field] = True
        name = f"stage13-{field.lower()}-{suffix}"
        dryrun(admission_pod(namespace, spec, name), "violates PodSecurity")
        dryrun(deployment(namespace, name, spec), MESSAGES[key])
        print(f"Pod rejected by PSA and template rejected by CEL: {field}", flush=True)

    cron_spec = clean_template(base)
    cron_spec["restartPolicy"] = "Never"
    cron = {"apiVersion": "batch/v1", "kind": "CronJob",
            "metadata": {"namespace": namespace, "name": f"stage13-cronjob-{suffix}"},
            "spec": {"schedule": "0 3 * * *", "suspend": True,
                     "jobTemplate": {"spec": {"template": {"spec": cron_spec}}}}}
    dryrun(cron)
    cron_spec["containers"][0]["resources"]["requests"].pop("memory")
    dryrun(cron, MESSAGES["requests"])
    print("CronJob template accepted valid and rejected missing memory requests by CEL", flush=True)

    running = next(p for p in get("-n", namespace, "pods")["items"] if p["status"]["phase"] == "Running")
    check_security = {"allowPrivilegeEscalation": False, "runAsNonRoot": True,
                      "capabilities": {"drop": ["ALL"]}, "seccompProfile": {"type": "RuntimeDefault"}}
    result = run("-n", namespace, "patch", "pod", running["metadata"]["name"], "--type=merge",
                 "--subresource=ephemeralcontainers", "--dry-run=server", "--patch-file=/dev/stdin",
                 document={"spec": {"ephemeralContainers": [
                     {"name": f"stage13-{suffix}", "image": base["containers"][0]["image"],
                      "securityContext": check_security}]}})
    if not result.returncode or MESSAGES["ephemeral"] not in result.stderr:
        raise RuntimeError(f"Expected ephemeral container CEL rejection: {result.stderr.strip()}")
    print("Pod ephemeralcontainers subresource rejected by CEL", flush=True)


def verify_opt_in(templates):
    namespace = "cnpl-stage13-admission-verify-" + secrets.token_hex(4)
    labels = dict(OWNER, **{f"pod-security.kubernetes.io/{mode}": "restricted" for mode in ("enforce", "audit", "warn")})
    checked("create", "-f", "-", document={"apiVersion": "v1", "kind": "Namespace",
                                          "metadata": {"name": namespace, "labels": labels}})
    allowed_image = templates[0][3]["containers"][0]["image"]
    unapproved_image = "docker.io/library/nginx@" + allowed_image.rsplit("@", 1)[1]
    spec = {
        "securityContext": {"runAsNonRoot": True, "runAsUser": 65532, "seccompProfile": {"type": "RuntimeDefault"}},
        "automountServiceAccountToken": False,
        "nodeSelector": {"kubernetes.io/hostname": "infra01"},
        "containers": [{
            "name": "check", "image": unapproved_image,
            "resources": {"requests": {"cpu": "10m", "memory": "16Mi"}},
            "securityContext": {"allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}},
        }],
    }
    try:
        checked("-n", namespace, "wait", "--for=create", "serviceaccount/default", "--timeout=15s")
        dryrun(admission_pod(namespace, spec, "stage13-unlabeled"))
        checked("label", "namespace", namespace, f"{OPT_IN}=true")
        for attempt in range(5):
            try:
                dryrun(admission_pod(namespace, spec, "stage13-labeled"), MESSAGES["image"])
                break
            except RuntimeError:
                if attempt == 4:
                    raise
                time.sleep(1)
        spec["containers"][0]["image"] = allowed_image
        dryrun(admission_pod(namespace, spec, "stage13-labeled-valid"))
        print("Opt-in selector verified: unlabelled accepted, labelled rejected invalid and accepted valid.", flush=True)
    finally:
        check_labels = get("ns", namespace)["metadata"]["labels"]
        if check_labels.get("app.kubernetes.io/part-of") != OWNER["app.kubernetes.io/part-of"]:
            raise RuntimeError("Unexpected test namespace owner during cleanup")
        checked("delete", "namespace", namespace, "--wait", "--timeout=15s")
        print(f"Temporary opt-in namespace {namespace} removed.", flush=True)


def apply(policies, bindings):
    all_docs = policies + bindings
    installed = []
    for resource in all_docs:
        kind = resource["kind"]
        name = resource["metadata"]["name"]
        result = checked("get", kind, name, "--ignore-not-found", "-o", "json")
        if result:
            live = json.loads(result)
            if live["metadata"].get("labels", {}).get("app.kubernetes.io/part-of") != OWNER["app.kubernetes.io/part-of"]:
                raise RuntimeError(f"Unexpected owner for {kind}/{name}")
            installed.append(name)
    checked("apply", "--dry-run=server", "--server-side", "--field-manager=cnpl-stage13-security", "-f", "-",
            document=manifest_list(all_docs))
    new_bindings = [d["metadata"]["name"] for d in bindings if d["metadata"]["name"] not in installed]
    try:
        checked("apply", "--server-side", "--field-manager=cnpl-stage13-security", "-f", "-",
                document=manifest_list(policies))
        for _ in range(15):
            statuses = [get(d["kind"], d["metadata"]["name"]).get("status", {}).get("typeChecking") for d in policies]
            if all(s is not None for s in statuses):
                warnings = [w for s in statuses for w in s.get("expressionWarnings", [])]
                if warnings:
                    raise RuntimeError(f"CEL type checking failed: {warnings}")
                break
            time.sleep(2)
        else:
            raise RuntimeError("CEL policy type checking did not finish")
        checked("apply", "--server-side", "--field-manager=cnpl-stage13-security", "-f", "-",
                document=manifest_list(bindings))
        time.sleep(4)
        verify(live_templates())
    except BaseException:
        if new_bindings:
            checked("delete", "validatingadmissionpolicybinding", *new_bindings, "--ignore-not-found")
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("render", "preflight", "apply", "verify", "verify-opt-in"))
    args = parser.parse_args()
    policies, bindings = documents()
    if args.action == "render":
        print(json.dumps(manifest_list(policies + bindings), indent=2))
        return
    cluster()
    templates = live_templates()
    print(f"Read-only audit passed for {len(templates)} live workload templates and all existing Baseline Pods.")
    if args.action == "apply":
        apply(policies, bindings)
    elif args.action == "verify":
        verify(templates)
    elif args.action == "verify-opt-in":
        verify_opt_in(templates)


if __name__ == "__main__":
    main()
