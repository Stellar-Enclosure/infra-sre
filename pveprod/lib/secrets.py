"""Owned 0700 directories, no-follow 0600 files, locks and atomic JSON writes."""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import stat
import tempfile


class SecretError(RuntimeError):
    """A controlled file failed a safety check; never includes its contents."""


def _directory(path):
    try:
        meta = path.lstat()
    except OSError:
        raise SecretError('Controlled directory is unavailable') from None
    if (not stat.S_ISDIR(meta.st_mode) or meta.st_uid != os.getuid()
            or stat.S_IMODE(meta.st_mode) != 0o700):
        raise SecretError('Controlled directories must be owned regular 0700 directories')


def _target(path, root):
    path = Path(os.path.abspath(path))
    root = Path(os.path.abspath(root if root is not None else path.parent))
    try:
        relative = path.relative_to(root)
    except ValueError:
        raise SecretError('Controlled file is outside its configured root') from None
    if not relative.parts:
        raise SecretError('Controlled target must name a file')
    _directory(root)
    current = root
    for part in relative.parts[:-1]:
        current /= part
        _directory(current)
    return path


def _open(path, flags):
    try:
        fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    except OSError:
        raise SecretError('Controlled file cannot be opened safely') from None
    meta = os.fstat(fd)
    if (not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.getuid()
            or stat.S_IMODE(meta.st_mode) != 0o600):
        os.close(fd)
        raise SecretError('Controlled files must be owned regular 0600 files')
    return fd


def read_text(path, *, root=None):
    path = _target(path, root)
    try:
        with os.fdopen(_open(path, os.O_RDONLY), 'r', encoding='utf-8') as stream:
            return stream.read()
    except (OSError, UnicodeError):
        raise SecretError('Controlled file could not be read') from None


def read_json(path, *, root=None):
    try:
        return json.loads(read_text(path, root=root))
    except (ValueError, TypeError):
        raise SecretError('Controlled JSON is invalid') from None


def write_json(path, data, *, root=None):
    path = _target(path, root)
    if path.exists() or path.is_symlink():
        fd = _open(path, os.O_RDONLY)
        os.close(fd)
    try:
        content = json.dumps(data, ensure_ascii=False, indent=2) + '\n'
    except (ValueError, TypeError):
        raise SecretError('Controlled JSON cannot be serialized') from None
    temporary = None
    try:
        fd, temporary = tempfile.mkstemp(prefix='.credential-', dir=path.parent)
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        temporary = None
        directory_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    except OSError:
        raise SecretError('Controlled JSON could not be stored atomically') from None
    finally:
        if temporary is not None:
            os.unlink(temporary)


@contextmanager
def locked(path, *, root=None):
    path = _target(path, root)
    fd = _open(path, os.O_RDWR | os.O_CREAT)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    except OSError:
        raise SecretError('Controlled file lock failed') from None
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
