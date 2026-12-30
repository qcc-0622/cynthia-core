"""Verified cold copies of Gateway and Ombre mounts. Use only stopped or frozen sources.

This tool never stops services, replaces existing data or contacts a storage provider.
The destination contains private plaintext. Use a protected encrypted filesystem.
"""
import argparse
from hashlib import file_digest
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
from contextlib import closing
from tempfile import TemporaryDirectory


def _regular(path):
    if path.is_symlink() or not (path.is_dir() or path.is_file()):
        raise ValueError("Unsupported link, missing path or special file in archive")


def _scan(roots):
    result = {}

    def visit(src, name):
        _regular(src)
        stat = src.stat()
        result[name] = (src, stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
        if src.is_dir():
            for entry in sorted(src.iterdir()):
                visit(entry, name + "/" + entry.name)

    for name, path in roots.items():
        if not re.fullmatch(r"[a-z][a-z0-9_-]{0,62}", name):
            raise ValueError("Use lowercase, non-sensitive mount names")
        if path.is_file() and any(Path(str(path)+suffix).exists() for suffix in ("-wal", "-journal")):
            raise ValueError("Back up the parent directory to include SQLite sidecars")
        visit(path, name)
    return result


def _manifest(data):
    items = _scan({entry.name:entry for entry in data.iterdir()})
    if not items:
        raise ValueError("No backup sources found")
    result = {}
    for name, (entry, *_) in items.items():
        if entry.is_dir():
            result[name] = None
        else:
            with entry.open("rb") as inp:
                result[name] = file_digest(inp, "sha256").hexdigest()
    return {"version":1, "files":result}


def _check_databases(data):
    # SQLite can create sidecar files on read. Only open writable scratch copies.
    count = 0
    with TemporaryDirectory(dir=data.parent) as temp:
        for path in data.rglob("*"):
            if not path.is_file():
                continue
            with path.open("rb") as inp:
                if inp.read(16) != b"SQLite format 3\0":
                    if path.suffix.lower() in (".db", ".sqlite", ".sqlite3"):
                        raise ValueError("Unrecognized database header")
                    continue
            with TemporaryDirectory(dir=temp) as work:
                scratch = Path(work)/"copy.db"
                shutil.copyfile(path, scratch)
                for suffix in ("-wal", "-journal"):
                    sidecar = Path(str(path)+suffix)
                    if sidecar.is_file():
                        shutil.copyfile(sidecar, str(scratch)+suffix)
                with closing(sqlite3.connect(scratch)) as db:
                    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                        raise ValueError("Failed SQLite verification")
                count += 1
    return count


def _destination(destination, sources):
    if destination.is_symlink() or destination.exists():
        raise FileExistsError("Destination must not already exist")
    dest = destination.parent.resolve(strict=True) / destination.name
    for path in sources:
        if not path.is_absolute() or path.is_symlink() or path.resolve(strict=True) == Path("/"):
            raise ValueError("Use absolute, non-root source paths without links")
        if dest.is_relative_to(path.resolve()):
            raise ValueError("Keep archives separate from sources")
    return dest


def _publish(stage, dest):
    if dest.is_symlink() or dest.exists():
        raise FileExistsError("Destination already exists")
    stage.rename(dest)


def _copy(items, target):
    target.mkdir(mode=0o700)
    for name, (src, *_) in items.items():
        out = target/name
        if src.is_dir():
            out.mkdir(mode=0o700)
        else:
            with src.open("rb") as inp, out.open("xb") as dst:
                shutil.copyfileobj(inp, dst)
            out.chmod(0o600)
            # Check copied bytes against the frozen source, without retaining its absolute path.
            with src.open("rb") as inp, out.open("rb") as dst:
                if file_digest(inp,"sha256").digest() != file_digest(dst,"sha256").digest():
                    raise ValueError("Copy failed verification")


def backup(roots, destination):
    dest = _destination(destination, roots.values())
    original = _scan(roots)
    with TemporaryDirectory(dir=dest.parent) as tmp:
        stage = Path(tmp)/"stage"
        stage.mkdir(mode=0o700)
        data = stage/"data"
        _copy(original, data)
        if original != _scan(roots):
            raise ValueError("Sources changed. Use a stopped service or consistent snapshot")
        count = _check_databases(data)
        manifest = stage/"manifest.json"
        manifest.write_text(json.dumps(_manifest(data), sort_keys=True), encoding="utf-8")
        manifest.chmod(0o600)
        _publish(stage, dest)
        return count


def restore(archive, destination):
    dest = _destination(destination, [archive])
    data, manifest = archive/"data", archive/"manifest.json"
    _regular(data)
    _regular(manifest)
    expected = json.loads(manifest.read_text(encoding="utf-8"))
    if expected != _manifest(data):
        raise ValueError("Damaged archive or incomplete file list")
    with TemporaryDirectory(dir=dest.parent) as tmp:
        stage = Path(tmp)/"stage"
        _copy(_scan({p.name:p for p in data.iterdir()}), stage)
        if _manifest(stage) != expected:
            raise ValueError("Staged data does not match the manifest")
        count = _check_databases(stage)
        _publish(stage, dest)
        return count


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    make = commands.add_parser("backup")
    make.add_argument("--sources-frozen", action="store_true", required=True)
    make.add_argument("mapping", type=Path)
    load = commands.add_parser("restore")
    load.add_argument("archive", type=Path)
    for command in (make, load):
        command.add_argument("destination", type=Path)
    args = parser.parse_args()
    if args.command == "backup":
        mapping = json.loads(args.mapping.read_text(encoding="utf-8"))
        count = backup({name:Path(path) for name,path in mapping.items()}, args.destination)
    else:
        count = restore(args.archive.absolute(), args.destination)
    print(f"Verified files and {count} SQLite databases in a new directory. No services changed.")


if __name__ == "__main__":
    main()
