"""Offline, no-overwrite snapshots of the companion database and its inference ledger."""
import argparse
import fcntl
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from cynthia.store import Store

FILES = {"core.db":{"turns","messages","usage","deployment"},
         "inference.db":{"inferences","dispatches","actions"}}


def check(conn, name):
    if [row[0] for row in conn.execute("PRAGMA integrity_check")]!=["ok"] or conn.execute(
            "PRAGMA foreign_key_check").fetchone():
        raise ValueError("Invalid SQLite snapshot")
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not FILES[name] <= tables:
        raise ValueError("Not a companion database pair")
    if name=="core.db" and conn.execute("SELECT mode FROM deployment").fetchone()[0]!="integration":
        raise ValueError("Expected integrated deployment")


def copy_pair(source, destination, *, stage=False):
    source = source.resolve(strict=True)
    if destination.exists() or destination.is_symlink():
        raise FileExistsError("Use a new destination")
    if any(not (source/name).is_file() or (source/name).is_symlink() for name in FILES):
        raise ValueError("Missing state files or symlink")
    with (source/"core.db.lock").open("a") as lock, TemporaryDirectory(dir=destination.parent) as work:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        root = Path(work)/"validated"
        root.mkdir(mode=0o700)
        for name in FILES:
            with closing(sqlite3.connect((source/name).as_uri()+"?mode=ro",uri=True)) as src, \
                    closing(sqlite3.connect(root/name)) as dst:
                src.backup(dst)
                check(dst,name)
                if stage and name == "core.db" and dst.execute(
                        "SELECT 1 FROM turns WHERE state IN ('queued','running')").fetchone():
                    raise ValueError("Drain pending requests before staging this backup")
            (root/name).chmod(0o600)
        if stage:
            store=Store(root/"core.db")
            store.initialize(mode="integration")
            with store._transaction(write=True) as db:
                # An old backup must never replay external deliveries after a cutover.
                db.execute("""UPDATE deliveries SET state='skipped',reason='restored'
                              WHERE state='queued'""")
                check(db,"core.db")
        if destination.exists() or destination.is_symlink():
            raise FileExistsError("Use a new destination")
        root.rename(destination)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("action",choices=("backup","stage"))
    parser.add_argument("source",type=Path)
    parser.add_argument("destination",type=Path)
    args=parser.parse_args()
    os.umask(0o077)
    copy_pair(args.source,args.destination,stage=args.action=="stage")
    print("Validated both databases in a new directory. No running service was changed.")
