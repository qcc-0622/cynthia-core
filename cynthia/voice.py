"""In-memory transcription. Persist only billing metadata, never audio or text."""
import asyncio
from dataclasses import dataclass
from typing import Awaitable, Callable

import httpx

SCHEMA = """
CREATE TABLE IF NOT EXISTS transcriptions (
    id INTEGER PRIMARY KEY,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    provider TEXT NOT NULL,
    engine TEXT NOT NULL,
    duration_ms INTEGER NOT NULL,
    amount_micros INTEGER
);
CREATE INDEX IF NOT EXISTS transcriptions_time ON transcriptions(created_at)
"""


@dataclass(frozen=True)
class Recognizer:
    provider: str
    engine: str
    formats: tuple[str, ...]
    micros_per_minute: int
    recognize: Callable[[bytes, str], Awaitable[tuple[str, int | None]]]


class Failed(Exception):
    pass


class Timeout(Exception):
    pass


def _reserve(store, asr, duration):
    with store._transaction(write=True) as db:
        return db.execute("INSERT INTO transcriptions(provider,engine,duration_ms) VALUES(?,?,?)",
                          (asr.provider, asr.engine, duration)).lastrowid


def _settle(store, key, duration, rate):
    with store._transaction(write=True) as db:
        db.execute("UPDATE transcriptions SET duration_ms=?,amount_micros=? WHERE id=?",
                   (duration, (duration * rate + 30000) // 60000, key))


async def transcribe(runtime, asr: Recognizer, raw: bytes, kind: str, duration: int):
    key = await runtime.write(_reserve, runtime.store, asr, duration)
    # An ambiguous failure is kept pending. Retrying here could bill the owner twice.
    try:
        text, reported = await asyncio.wait_for(asr.recognize(raw, kind), 30)
        if not isinstance(text, str) or len(text) > 16384:
            raise ValueError
        if reported is not None and (type(reported) is not int or not 0 <= reported <= 61000):
            raise ValueError
    except (asyncio.TimeoutError, httpx.TimeoutException):
        raise Timeout from None
    except Exception:
        raise Failed from None
    duration = reported or duration
    await runtime.write(_settle, runtime.store, key, duration, asr.micros_per_minute)
    return {"text": text, "duration_ms": duration, "provider": asr.provider}
