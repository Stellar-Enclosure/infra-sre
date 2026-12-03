#!/usr/bin/env python3
"""Build and validate the nested DR artifact lock archive without network access."""
import argparse
import gzip
from pathlib import Path
import re
import tarfile
import zlib


OBSERVABILITY_LOCKS = ("charts.tsv", "images.tsv", "packages.tsv")
SECURITY_DR_LOCKS = ("admin-tools.tsv", "charts.tsv", "images.tsv")
LEGACY_REQUIRED = frozenset(
    [f"pveprod/12-observability/artifacts/{name}" for name in OBSERVABILITY_LOCKS]
    + [f"pveprod/13-security-and-recovery/artifacts/{name}" for name in SECURITY_DR_LOCKS]
)
MODULES_REQUIRED = frozenset(
    [f"pveprod/modules/observability/artifacts/{name}" for name in OBSERVABILITY_LOCKS]
    + [f"pveprod/modules/security-dr/artifacts/{name}" for name in SECURITY_DR_LOCKS]
    + [
        "pveprod/modules/delivery/argocd/materials.lock.json",
        "pveprod/modules/delivery/argo-rollouts/materials.lock.json",
        "pveprod/modules/delivery/artifacts/admin-tools.tsv",
        "pveprod/modules/delivery/artifacts/charts.tsv",
        "pveprod/modules/delivery/artifacts/images.tsv",
        "pveprod/modules/observability/foundation/metrics-server.lock.json",
    ]
)
LEGACY_STAGE = re.compile(r"(?:0[1-9]|1[0-3])-[a-z0-9-]+\Z")
CHUNK = 64 * 1024


def is_lock(parts):
    return parts[-1].endswith(".lock.json") or (
        len(parts) > 1 and parts[-2] == "artifacts" and parts[-1].endswith(".tsv")
    )


def require_locks(names, layout):
    # Legacy readback is independent of later modules-layout inventory additions.
    required = LEGACY_REQUIRED if layout == "legacy" else MODULES_REQUIRED
    missing = required.difference(names)
    if missing:
        raise RuntimeError(f"Required {layout} artifact locks missing: {', '.join(sorted(missing))}")


def validate_archive(path):
    """Require one complete layout and validate every member and the gzip trailer."""
    names = set()
    layouts = set()
    data_end = 0
    try:
        with gzip.open(path, "rb") as stream, tarfile.open(fileobj=stream, mode="r:") as archive:
            for entry in archive:
                name = entry.name.removeprefix("./")
                parts = name.split("/")
                if (len(parts) < 2 or parts[0] != "pveprod" or "\\" in name
                        or any(part in {"", ".", ".."} or not part.isprintable() for part in parts)
                        or not is_lock(parts)):
                    raise RuntimeError("Unexpected artifact lock archive path")
                if name in names or not entry.isfile() or entry.issparse() or entry.size <= 0:
                    raise RuntimeError("Duplicate, empty or invalid artifact lock member")
                names.add(name)
                if parts[1] == "modules":
                    layouts.add("modules")
                elif LEGACY_STAGE.fullmatch(parts[1]):
                    layouts.add("legacy")

                with archive.extractfile(entry) as contents:
                    while contents.read(CHUNK):
                        pass
                data_end = entry.offset_data + (
                    (entry.size + tarfile.BLOCKSIZE - 1) // tarfile.BLOCKSIZE * tarfile.BLOCKSIZE
                )

            # Tar iteration can stop at a zero or malformed header without
            # reading the gzip footer. Check both tar end blocks and drain gzip.
            stream.seek(data_end)
            terminator = bytes(tarfile.BLOCKSIZE * 2)
            if stream.read(len(terminator)) != terminator:
                raise RuntimeError("Artifact lock archive has an invalid tar terminator")
            while trailing := stream.read(CHUNK):
                if trailing.strip(b"\0"):
                    raise RuntimeError("Artifact lock archive has unexpected data after the tar terminator")
    except (tarfile.TarError, OSError, EOFError, zlib.error) as error:
        raise RuntimeError("Artifact lock archive is unreadable or corrupt") from error

    if len(layouts) != 1:
        raise RuntimeError("Artifact locks require one complete layout, legacy or modules")
    layout = layouts.pop()
    require_locks(names, layout)
    return layout


def write_archive(root, destination):
    """Collect lock files under the source modules and stable common directories."""
    modules = root / "modules"
    if not modules.is_dir() or modules.is_symlink():
        raise RuntimeError("Expected the pveprod modules source directory")
    paths = sorted(
        path for directory in (modules, root / "ansible", root / "ci", root / "inventory")
        if directory.is_dir() and not directory.is_symlink()
        for path in directory.rglob("*")
        if not path.is_symlink() and path.is_file() and is_lock(path.relative_to(root).parts)
    )
    entries = {(Path("pveprod") / path.relative_to(root)).as_posix(): path for path in paths}
    require_locks(entries, "modules")
    created = False
    try:
        with tarfile.open(destination, "x:gz") as archive:
            created = True
            for name, path in entries.items():
                archive.add(path, arcname=name, recursive=False)
        if validate_archive(destination) != "modules":
            raise RuntimeError("Generated artifact locks must use the modules layout")
    except Exception:
        if created:
            destination.unlink()
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="pveprod source directory")
    parser.add_argument("destination", type=Path, help="new tar.gz file")
    args = parser.parse_args()
    write_archive(args.root, args.destination)


if __name__ == "__main__":
    main()
