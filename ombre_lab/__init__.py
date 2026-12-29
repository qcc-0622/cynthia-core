"""Isolated receipt service for synthetic Core → Ombre integration checks."""

import asyncio
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import secrets
import sqlite3

import httpx
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from cynthia.ombre import Ombre


class Receipts:
    """Commit a reservation before calling Brain. Never take over an unfinished one."""

    def __init__(self, path: Path):
        self.path = path
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS receipts(
                fingerprint TEXT PRIMARY KEY NOT NULL,
                digest BLOB NOT NULL,
                state TEXT NOT NULL DEFAULT 'unknown'
                    CHECK(state IN ('unknown','delivered','skipped','failed'))
            )""")
            # A linked Gateway may deduplicate by only this prefix.
            db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS receipt_prefix
                          ON receipts(substr(fingerprint,1,16))""")

    def claim(self, key, digest):
        with closing(sqlite3.connect(self.path)) as db, db:
            if db.execute("""INSERT INTO receipts(fingerprint,digest) VALUES(?,?)
                             ON CONFLICT DO NOTHING""", (key, digest)).rowcount:
                return True, None
            row = db.execute("SELECT state FROM receipts WHERE fingerprint=? AND digest=?",
                             (key, digest)).fetchone()
            return False, row[0] if row else None

    def finish(self, key, state):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE receipts SET state=? WHERE fingerprint=? AND state='unknown'",
                       (state, key))

    def lookup(self, key):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT state FROM receipts WHERE fingerprint=?", (key,)).fetchone()
            return row[0] if row else None


def create_app(path: Path, brain: httpx.AsyncClient, token: str):
    if not token or not token.isascii() or token.strip() != token:
        raise ValueError("Missing or invalid internal token")
    ledger = Receipts(path)
    upstream = Ombre(brain)

    async def handle(request: Request):
        if not secrets.compare_digest(request.headers.get("authorization", "").encode(),
                                      f"Bearer {token}".encode()):
            return Response(status_code=401)
        key = request.path_params["key"]
        if not re.fullmatch("[a-f0-9]{32}", key):
            return Response(status_code=400)
        if request.method == "POST":
            try:
                data = await request.json()
                if (not isinstance(data, dict) or set(data) != {"session_text"}
                        or not isinstance(data["session_text"], str) or not data["session_text"].strip()):
                    return Response(status_code=400)
                text = data["session_text"]
                digest = hashlib.sha256(text.encode()).digest()
            except (json.JSONDecodeError, UnicodeError):
                return Response(status_code=400)
            claimed, state = await asyncio.to_thread(ledger.claim, key, digest)
            if claimed:
                # No SQLite lock held during the potentially long model call.
                state = await upstream.ingest(key, text)
                if state != "unknown":
                    await asyncio.to_thread(ledger.finish, key, state)
            elif state is None:
                return Response(status_code=409)
        else:
            state = await asyncio.to_thread(ledger.lookup, key)
            if state is None:
                return Response(status_code=404)
        return JSONResponse({"fingerprint": key, "state": state},
                            status_code=202 if state == "unknown" else 200,
                            headers={"Cache-Control": "no-store"})

    return Starlette(routes=[Route("/internal/v1/exports/{key}", handle, methods=["GET", "POST"])])
