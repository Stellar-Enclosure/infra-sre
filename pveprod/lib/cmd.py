"""Bounded argv-only commands with offline previews and non-disclosing errors."""
import json
import math
import os
from pathlib import Path
import re
import shlex
import subprocess
from urllib.parse import urlsplit, urlunsplit

from .paths import PveprodPaths


class CommandError(RuntimeError):
    """A command failed; raw argv, input and child output are deliberately omitted."""


SENSITIVE = re.compile(r'(?i)(password|passwd|token|secret|authorization|credential|private[-_]?key)')


def redacted_argv(args, sensitive_values=()):
    result = []
    hide_next = False
    for argument in args:
        value = os.fspath(argument)
        if hide_next:
            result.append('<redacted>')
            hide_next = False
            continue
        if value in {'-H', '--header', '-u', '--user'}:
            result.append(value)
            hide_next = True
            continue
        if value.startswith(('--header=', '--user=')):
            result.append(value.partition('=')[0] + '=<redacted>')
            continue
        if value.startswith(('-H', '-u')) and len(value) > 2:
            result.append(value[:2] + '<redacted>')
            continue
        key, separator, _ = value.partition('=')
        if SENSITIVE.search(key):
            if separator:
                value = key + '=<redacted>'
            elif value.startswith('-'):
                hide_next = True
            else:
                value = '<redacted>'
        if '://' in value:
            try:
                url = urlsplit(value)
                if url.username is not None or url.password is not None:
                    value = urlunsplit((url.scheme, '<redacted>@' + (url.hostname or ''), url.path, '', ''))
                elif url.query or url.fragment:
                    value = urlunsplit((url.scheme, url.netloc, url.path, '<redacted>', ''))
            except ValueError:
                value = '<redacted>'
        for secret in sensitive_values:
            if secret:
                value = value.replace(str(secret), '<redacted>')
        result.append(value)
    return result


def run_cmd(args, *, dry_run=False, timeout=60, input=None, env=None, cwd=None,
            check=True, sensitive_values=()):
    if isinstance(args, (str, bytes)):
        raise ValueError('Pass an argv sequence, not a shell command')
    argv = [os.fspath(arg) for arg in args]
    if not argv or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError('A command and positive finite timeout are required')
    if dry_run:
        safe = redacted_argv(argv, sensitive_values)
        return subprocess.CompletedProcess(safe, 0, json.dumps({'dry_run': True, 'argv': safe}) + '\n', '')
    try:
        result = subprocess.run(argv, input=input, text=True, capture_output=True,
                                timeout=timeout, cwd=cwd,
                                env=None if env is None else {**os.environ, **env}, check=False)
    except subprocess.TimeoutExpired:
        raise CommandError('Command exceeded its time limit') from None
    except (OSError, subprocess.SubprocessError):
        raise CommandError('Command could not be executed') from None
    if check and result.returncode:
        raise CommandError(f'Command failed (exit status {result.returncode})') from None
    return result


def kubectl_cmd(args, *, paths=None, **kwargs):
    paths = paths or PveprodPaths.from_env()
    return run_cmd(['kubectl', '--kubeconfig', str(paths.kubeconfig),
                    '--request-timeout=30s', *args], **kwargs)


def ssh_cmd(host, args, *, paths=None, **kwargs):
    if not re.fullmatch(r'[a-zA-Z0-9_.@:-]+', host) or host.startswith('-'):
        raise ValueError('Invalid SSH host')
    if isinstance(args, (str, bytes)):
        raise ValueError('Pass remote argv, not a shell command')
    # Redact before joining so the remote command retains option boundaries.
    remote_args = list(args)
    if kwargs.get('dry_run'):
        remote_args = redacted_argv(remote_args, kwargs.get('sensitive_values', ()))
    # SSH necessarily hands a command to the remote shell; quote each argument.
    return run_cmd(['ssh', '-oBatchMode=yes', '-oStrictHostKeyChecking=yes',
                    '-oConnectTimeout=8', host, shlex.join(map(os.fspath, remote_args))], **kwargs)
