"""Fail closed on infrastructure access during Python offline tests."""
import os
from pathlib import Path
import sys


def install():
    forbidden = {'ssh', 'scp', 'sftp', 'kubectl', 'ceph', 'radosgw-admin', 'curl', 'wget', 'scutil'}
    controlled = [Path.home() / leaf for leaf in ('.cnpl-secrets', '.cnpl-pki')]
    controlled += [Path('/home/ops') / leaf for leaf in ('.cnpl-secrets', '.cnpl-pki')]
    dotenv = Path(__file__).resolve().parents[1] / '.env'

    def guard(event, args):
        if event == 'os.exec':
            raise RuntimeError('Offline tests blocked real legacy execution')
        if event in {'socket.connect', 'socket.bind', 'socket.getaddrinfo',
                     'socket.gethostbyname', 'socket.gethostbyaddr'}:
            raise RuntimeError('Offline tests blocked a real socket or DNS operation')
        if event == 'open' and isinstance(args[0], (str, bytes, os.PathLike)):
            path = Path(os.path.abspath(os.fsdecode(args[0])))
            if path == dotenv or any(path == root or root in path.parents for root in controlled):
                raise RuntimeError('Offline tests blocked real controlled material access')
        if event == 'subprocess.Popen':
            executable = Path(os.fsdecode(args[0])).name
            if executable in forbidden:
                raise RuntimeError('Offline tests blocked a real infrastructure executable')
    sys.addaudithook(guard)
