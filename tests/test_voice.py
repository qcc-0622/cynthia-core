import asyncio
import io
import json
import struct
import unittest
import wave
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event

import httpx
from fastapi.testclient import TestClient

from cynthia.api import create_app
from cynthia.audio import MAX_BYTES, InvalidAudio, probe
from gateway_lab.asr import AsrSettings, recognizer
from gateway_lab.report import companion_rows
from .test_profile import OWNER, OTHER, BINDINGS


def wav(ms=1000):
    output = io.BytesIO()
    with wave.open(output, "wb") as audio:
        audio.setparams((1, 2, 16000, 0, "NONE", "PCM"))
        audio.writeframes(bytes(ms * 32))
    return output.getvalue()


class VoiceTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "voice.db"

    def client(self, handler=None, provider="doubao"):
        cfg = AsrSettings(provider=provider, key_id="example", secret="test-secret", micros_per_minute=60000)
        asr = recognizer(cfg, transport=httpx.MockTransport(handler)) if handler else None
        app = create_app(self.path, BINDINGS, life_binding="phone", asr=asr)
        client = self.enterContext(TestClient(app))
        self.store = app.state.runtime.store
        return client

    def post(self, client, raw, mime="audio/wav", auth=OWNER):
        return client.post("/v1/transcribe", headers={**auth, "Content-Type": mime}, content=raw)

    def test_disabled(self):
        client = self.client()
        self.assertEqual(self.post(client, wav()).status_code, 503)
        self.assertIsNone(client.get("/v1/bootstrap", headers=OWNER).json()["transcribe"])

    def test_container_boundaries(self):
        def page(flags, granule, data):
            return (b"OggS" + bytes([0, flags]) + struct.pack("<q", granule) + bytes(12)
                    + bytes([1, len(data)]) + data)
        ogg = page(2, 0, b"OpusHead" + bytes([1, 1]) + bytes(9)) + page(4, 48000, b"sample")
        self.assertEqual(probe(ogg, "audio/ogg"), 1000)
        with self.assertRaises(InvalidAudio):
            probe(ogg[:-1], "audio/ogg")

        def box(name, payload):
            return struct.pack(">I4s", len(payload) + 8, name) + payload
        head = box(b"mvhd", bytes(12) + struct.pack(">II", 1000, 750) + bytes(12))
        sample = box(b"stsd", bytes(8) + box(b"mp4a", bytes(28)))
        info = box(b"minf", box(b"stbl", sample))
        media = box(b"mdia", box(b"hdlr", bytes(8) + b"soun") + info)
        movie = box(b"moov", head + box(b"trak", media))
        mp4 = box(b"ftyp", b"M4A ") + movie + box(b"mdat", b"sample")
        self.assertEqual(probe(mp4, "audio/mp4"), 750)
        for invalid in (mp4[:-1], mp4.replace(b"soun", b"vide"), mp4.replace(b"mp4a", b"avc1")):
            with self.assertRaises(InvalidAudio):
                probe(invalid, "audio/mp4")

    def test_input_and_permissions(self):
        calls = []
        client = self.client(calls.append)
        self.assertEqual(self.post(client, wav(), auth=OTHER).status_code, 403)
        self.assertEqual(self.post(client, wav(), auth={}).status_code, 401)
        self.assertEqual(self.post(client, wav(), "audio/mp4").status_code, 415)
        for raw, code in [(wav(199), "audio_too_short"), (wav(60001), "audio_too_long"),
                          (wav()[:-3], "invalid_audio"), (b"bad", "invalid_audio"),
                          (bytes(MAX_BYTES+1), "audio_too_large")]:
            self.assertEqual(self.post(client, raw).json()["code"], code)
        self.assertEqual(calls, [])

    def test_success_is_metadata_only(self):
        def recognize(request):
            self.assertEqual(request.url.host, "openspeech.bytedance.com")
            self.assertEqual(request.headers["X-Api-Access-Key"], "test-secret")
            return httpx.Response(200, headers={"X-Api-Status-Code": "20000000"},
                                  json={"result": {"text": "只放进草稿"}, "audio_info": {"duration": 1234}})
        client = self.client(recognize)
        boot = client.get("/v1/bootstrap", headers=OWNER).json()
        self.assertTrue(boot["features"]["transcribe"])
        self.assertNotIn("test-secret", str(boot))
        answer = self.post(client, wav(), "audio/x-wav; codecs=pcm")
        self.assertEqual(answer.json(), {"provider": "doubao", "text": "只放进草稿", "duration_ms": 1234})
        self.assertEqual(answer.headers["Cache-Control"], "no-store")
        self.assertFalse(self.store.snapshot()["messages"])
        with self.store._transaction() as db:
            row = dict(db.execute("SELECT * FROM transcriptions").fetchone())
            self.assertEqual(set(row), {"id", "created_at", "provider", "engine", "duration_ms", "amount_micros"})
            self.assertEqual(row["amount_micros"], 1234)
        rows, pending, totals = companion_rows(self.store, datetime(2000,1,1,tzinfo=timezone.utc))
        self.assertEqual(rows["asr"][0]["messages"], 1)
        self.assertEqual(totals["asr"]["CNY"], 1234)
        self.assertEqual(pending["asr"], 0)

    def test_tencent_empty_and_busy(self):
        started, finish = Event(), Event()

        async def recognize(request):
            self.assertTrue(request.headers["Authorization"].startswith("TC3-HMAC-SHA256 "))
            self.assertEqual(json.loads(request.content)["DataLen"],len(wav()))
            started.set()
            await asyncio.to_thread(finish.wait, 5)
            return httpx.Response(200, json={"Response": {"Result": ""}})

        client = self.client(recognize, "hunyuan")
        with ThreadPoolExecutor(1) as pool:
            first = pool.submit(self.post, client, wav())
            try:
                self.assertTrue(started.wait(3))
                self.assertEqual(self.post(client, wav()).status_code, 429)
            finally:
                finish.set()
            self.assertEqual(first.result().json(), {"text": "", "provider": "hunyuan", "duration_ms": 1000})

    def test_failure_no_automatic_replay(self):
        outcomes = [httpx.Response(500, text="private"), httpx.ReadTimeout("private")]
        def fail(request):
            outcome = outcomes.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome
        client = self.client(fail)
        for code in (502,504):
            reply = self.post(client, wav())
            self.assertEqual(reply.status_code, code)
            self.assertNotIn("private", reply.text)
        _, pending, _ = companion_rows(self.store, datetime(2000,1,1,tzinfo=timezone.utc))
        self.assertEqual(pending["asr"], 2)
