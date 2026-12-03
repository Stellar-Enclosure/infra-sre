"""Syntax check the migrated source tree without importing or running it."""

import os
from pathlib import Path
import py_compile
import re
import subprocess
import tempfile


ROOTS = ("lib", "ops", "modules", "drills")
PYTHON = re.compile(rb"^#![ \t]*(?:/usr/bin/env[ \t]+|/[^ \t]*/?)?python(?:[0-9.]+)?(?:[ \t\r\n]|$)")
SHELL = re.compile(rb"^#![ \t]*(?:/usr/bin/env[ \t]+|/[^ \t]*/?)?(?:bash|sh)(?:[ \t\r\n]|$)")


def source_files():
    for name in ROOTS:
        root = Path(name)
        if not root.is_dir():
            raise FileNotFoundError(root)
        for path in sorted(root.rglob("*")):
            if path.is_file() and not path.is_symlink() and "__pycache__" not in path.parts:
                with path.open("rb") as entry:
                    first_line = entry.readline(256)
                if path.suffix == ".py" or PYTHON.match(first_line):
                    yield "Python", path
                elif path.suffix == ".sh" or SHELL.match(first_line):
                    yield "Shell", path


def main():
    counts = {"Python": 0, "Shell": 0}
    env = {key: value for key, value in os.environ.items() if key not in {"BASH_ENV", "ENV"}}
    with tempfile.TemporaryDirectory(prefix="pveprod-lint-") as scratch:
        for kind, path in source_files():
            if kind == "Python":
                py_compile.compile(str(path), cfile=str(Path(scratch) / f"{counts[kind]}.pyc"), doraise=True)
            else:
                subprocess.run(["bash", "--noprofile", "--norc", "-n", str(path)], check=True, env=env)
            counts[kind] += 1
    for kind, count in counts.items():
        print(f"{kind} syntax: {count} files")


if __name__ == "__main__":
    main()
