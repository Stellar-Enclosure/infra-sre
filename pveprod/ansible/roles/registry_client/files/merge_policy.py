#!/usr/bin/env python3
"""Restrict containers/image registry pulls while retaining configured signature requirements."""

from __future__ import annotations

from copy import deepcopy
import json
import sys


def registry_requirements(policy, docker, registry):
    if registry in docker:
        return deepcopy(docker[registry])

    # Copy a matching wildcard requirement to this one allowed registry instead
    # of retaining a wildcard that would authorize other upstream registries.
    suffix = registry
    while "." in suffix:
        suffix = suffix.split(".", 1)[1]
        if "*." + suffix in docker:
            return deepcopy(docker["*." + suffix])

    inherited = docker.get("", policy["default"])
    if any(requirement.get("type") in {"signedBy", "sigstoreSigned"} for requirement in inherited):
        return deepcopy(inherited)
    return [{"type": "insecureAcceptAnything"}]


def merge_policy(policy, allowed):
    if not isinstance(policy, dict) or not isinstance(policy.get("default"), list) or not policy["default"]:
        raise ValueError("Existing containers/image policy must contain a non-empty default requirement array")
    if not allowed or any(not registry or "/" in registry or "*" in registry for registry in allowed):
        raise ValueError("Allowed registries must be explicit host names")

    updated = deepcopy(policy)
    transports = updated.setdefault("transports", {})
    docker = transports.get("docker", {})
    managed = {"": [{"type": "reject"}]}
    for registry in sorted(set(allowed)):
        managed[registry] = registry_requirements(policy, docker, registry)

    # Keep repository/image-specific rules, including rejection and signatures,
    # only inside registries whose network requests are served by Harbor.
    for scope, requirements in docker.items():
        if any(scope.startswith(registry + "/") for registry in allowed):
            managed[scope] = deepcopy(requirements)
    transports["docker"] = managed
    return updated


def main():
    request = json.load(sys.stdin)
    print(json.dumps(merge_policy(request["policy"], request["allowed"]), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
