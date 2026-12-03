#!/usr/bin/env python3
"""Establish the Demo branch and credential policy before the first CI push."""

import json

from control import api, read_controlled, set_variables


def ensure_branch(project, name):
    root = f'/projects/{project["id"]}'
    bearer = project["operator"]["token"]
    path = f"{root}/repository/branches/{name}"
    if not api("GET", path, bearer, missing=True):
        api("POST", f"{root}/repository/branches", bearer, {"branch": name, "ref": "main"})
    protected = f"{root}/protected_branches"
    if not api("GET", f"{protected}/{name}", bearer, missing=True):
        api("POST", protected, bearer, {"name": name, "push_access_level": 40,
                                       "merge_access_level": 40, "allow_force_push": False})
    rule = api("GET", f"{protected}/{name}", bearer)
    assert not rule["allow_force_push"]
    assert [value["access_level"] for value in rule["push_access_levels"]] == [40]
    assert [value["access_level"] for value in rule["merge_access_levels"]] == [40]
    assert api("GET", path, bearer)["protected"]
    print(f'Project {project["id"]} protected branch {name}')


def main():
    auth = json.loads(read_controlled("pveprod11-gitlab.json"))
    writers = json.loads(read_controlled("pveprod11-gitops-publish.json"))
    robots = json.loads(read_controlled("stage11-harbor-robots.json"))
    gitops = auth["baseline-gitops"]
    rule = api("GET", "/projects/5/protected_branches/main", gitops["operator"]["token"])
    assert [value["access_level"] for value in rule["push_access_levels"]] == [40]
    assert not rule["allow_force_push"]
    nexus = read_controlled("nexus-reader.password").strip()
    for component in ("java", "spa"):
        project = auth[f"baseline-{component}"]
        for name in ("dev", "master"):
            ensure_branch(project, name)
        robot = robots[f"ci-{component}-release"]
        set_variables(project, {
            "HARBOR_USER": robot["name"], "HARBOR_PASSWORD": robot["secret"],
            "CNPL_NEXUS_PASSWORD": nexus, "BASELINE_GITOPS_TOKEN": writers[component]["token"],
        })
    print("All Demo release credentials confirmed masked and protected")


if __name__ == "__main__":
    main()
