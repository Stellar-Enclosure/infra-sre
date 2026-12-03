"""Shared command planning and execution guards for the Day-2 adapters."""

import json
import os
import pwd
import shlex
import socket
import sys

from .cmd import CommandError, kubectl_cmd, redacted_argv
from .paths import PveprodPaths


CLUSTER_UID = "d0273516-a649-4372-8292-01e7b69f9b79"
CLUSTER_UID_QUERY = ("get", "namespace", "kube-system", "-o", "jsonpath={.metadata.uid}")
KUBE_REQUEST_TIMEOUT = "--request-timeout=30s"


class OperationsError(RuntimeError):
    """An operator-facing failure with a message safe to print."""


def require_admin():
    if socket.gethostname().partition(".")[0] != "admin" or pwd.getpwuid(os.geteuid()).pw_name != "ops":
        raise OperationsError("Run on PVE prod admin as ops.")


def require_legacy_paths(paths, *settings):
    """Fail clearly if a delegated script would ignore a path override."""
    defaults = PveprodPaths.from_env(environ={})
    variables = {"secrets_dir": "CNPL_SECRETS_DIR", "pki_dir": "CNPL_PKI_DIR", "kubeconfig": "CNPL_KUBECONFIG"}
    for setting in settings:
        if getattr(paths, setting) != getattr(defaults, setting):
            raise OperationsError(f"This legacy operation has a pinned path. Unset {variables[setting]} before delegating.")


def preview(*commands):
    for command in commands:
        print(shlex.join(redacted_argv(command)))


def python_argv(script, *arguments, interpreter=None):
    # Leave the script's own directory importable, but ignore PYTHONPATH and
    # PYTHONOPTIMIZE. The original RGW script relies on assert for safety.
    return (interpreter or sys.executable, "-E", "-B", str(script), *map(str, arguments))


def exec_legacy(command):
    # Use the existing procedure's signal handling and rollback. An outer
    # subprocess timeout could terminate a rotation before rollback runs.
    os.execv(command[0], command)


def kube_preview(paths, *args):
    return ("kubectl", "--kubeconfig", str(paths.kubeconfig), KUBE_REQUEST_TIMEOUT, *args)


def kube_read(paths, *args):
    return kubectl_cmd(args, paths=paths, timeout=35).stdout


def kube_json(paths, *args):
    return json.loads(kube_read(paths, *args, "-o", "json"))


def require_cluster(paths):
    if kube_read(paths, *CLUSTER_UID_QUERY).strip() not in {CLUSTER_UID, CLUSTER_UID.encode()}:
        raise OperationsError("Unexpected Kubernetes identity. Stopped before querying the operation targets.")


def cli(main):
    """Report expected operational failures without echoing output or inputs."""
    try:
        return main()
    except (OperationsError, CommandError) as error:
        print(error, file=sys.stderr)
        return 1
    except (OSError, RuntimeError, ValueError, KeyError, TypeError) as error:
        print(f"Operation stopped ({type(error).__name__}).", file=sys.stderr)
        return 1
