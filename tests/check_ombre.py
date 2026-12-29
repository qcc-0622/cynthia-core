"""Opt-in, offline checks against a trusted Ombre Brain source checkout."""

from contextlib import asynccontextmanager
import importlib
import json
import os
from pathlib import Path
from types import SimpleNamespace
import re
import shutil
import socket
import sys
import tempfile
import unittest

import httpx

from cynthia.ombre import Ombre
from ombre_lab import create_app
from tests.lab import Lab

TOKEN = "synthetic-brain-token"
FACT = "合成用户喜欢在周六去蓝松天文馆看星星。"
SESSION = "【用户】周六想去蓝松天文馆看星星。\n\n【助手】好呀，记得提前订票。"
FEEL = "看到合成用户期待观星，我也觉得开心。"
KEY = "a" * 32


def offline(event, args):
    if (event == "socket.getaddrinfo" or event == "subprocess.Popen"
            or event == "socket.connect" and args[0].family != socket.AF_UNIX):
        raise RuntimeError("Network and subprocesses disabled in Ombre checks")


def isolate(source, work):
    sys.addaudithook(offline)
    target = work / "app"
    target.mkdir()
    for name in ("server", "utils", "bucket_manager", "decay_engine", "dehydrator", "dreamer",
                 "embedding_engine", "embedding_engine_sqlite_fallback", "entity_index",
                 "import_memory", "portrait", "merge_budget"):
        shutil.copyfile(source / "app" / f"{name}.py", target / f"{name}.py")
    os.chdir(work)
    tempfile.tempdir = str(work)
    os.environ.clear()
    os.environ.update(HOME=str(work), OMBRE_HOOK_SKIP="1", OMBRE_BRAIN_TOKEN=TOKEN,
                      OMBRE_TRANSPORT="streamable-http", OPENBLAS_NUM_THREADS="1")
    sys.path.insert(0, str(target))
    sys.modules["gateway"] = None  # Exercise the standalone mode even on a shared PYTHONPATH.
    config = {
        "git": {"enabled": False}, "startup_warmup": False, "log_level": "ERROR",
        "dehydration": {"api_key": "fixture", "base_url": "https://models.invalid/v1",
                        "model": "fixture-summary"},
        "embedding": {"enabled": True, "model": "fixture-embedding"},
        "dreamer": {"timeline_continuation": False, "portrait_apply": False, "merge_apply": False},
    }
    (target / "config.yaml").write_text(json.dumps(config))


class Models:
    """Only replace the model network boundary. Exercise the SDK and Brain parsers."""

    def __init__(self):
        self.summaries = []
        self.dreams = []
        self.vectors = []
        self.reflect_ok = True
        self.items = [{"content": FACT, "name": "蓝松天文馆", "importance": 7}]

    def summarize(self, content):
        return self.items, "stop"

    def respond(self, request):
        import dehydrator
        import dreamer

        assert request.url.host == "models.invalid"
        body = json.loads(request.content)
        if request.url.path == "/v1/embeddings":
            text = body["input"]
            self.vectors.append(text)
            vector = [1., 0.] if "天文馆" in text or "观星" in text else [0., 1.]
            return httpx.Response(200, json={"object": "list", "model": body["model"],
                "data": [{"object": "embedding", "index": 0, "embedding": vector}],
                "usage": {"prompt_tokens": 3, "total_tokens": 3}})
        assert request.url.path == "/v1/chat/completions"
        prompt, content = [m["content"] for m in body["messages"][:2]]
        finish = "stop"
        if prompt == dehydrator.SESSION_SUMMARY_PROMPT:
            self.summaries.append(content)
            result, finish = self.summarize(content)
        elif prompt == dehydrator.ANALYZE_PROMPT:
            result = {"domain": ["日常"], "tags": ["观星"], "valence": 0.8, "arousal": 0.6}
        elif prompt == dehydrator.MERGE_PROMPT:
            result = FACT + "合成补充：已订票。"
        elif prompt == dehydrator.DEHYDRATE_PROMPT:
            result = FACT
        elif prompt == dreamer.DREAM_PROMPT:
            self.dreams.append(content)
            source = re.search(r"ID:(\S+)", content).group(1)
            result = {"digest": [source], "feels": [{"content": FEEL, "source_bucket": source,
                                                     "valence": 0.8, "arousal": 0.4}]} if self.reflect_ok else ""
        else:
            raise AssertionError("Unexpected model operation")
        if not isinstance(result, str):
            result = json.dumps(result, ensure_ascii=False)
        return httpx.Response(200, json={"id": "fixture", "object": "chat.completion",
            "created": 1, "model": body["model"], "choices": [{"index": 0, "finish_reason": finish,
            "message": {"role": "assistant", "content": result}}]})


@asynccontextmanager
async def brain(root, models):
    from openai import AsyncOpenAI

    os.environ["OMBRE_BUCKETS_DIR"] = str(root / "memory")
    sys.modules.pop("server", None)
    server = importlib.import_module("server")
    assert Path(server.config["buckets_dir"]) == root / "memory"
    assert not server.bucket_mgr._git_enabled and server.OMBRE_HOOK_SKIP
    for engine in (server.dehydrator, server.embedding_engine):
        await engine.client.close()
        engine.client = AsyncOpenAI(api_key="fixture", base_url="https://models.invalid/v1",
                                    max_retries=0, http_client=httpx.AsyncClient(
                                        trust_env=False, transport=httpx.MockTransport(models.respond)))
    app = server.mcp.streamable_http_app()
    try:
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://127.0.0.1",
                                         trust_env=False, headers={"X-Brain-Token": TOKEN}) as client:
                yield server, client
    finally:
        await server.decay_engine.stop()
        await server.dehydrator.client.close()
        await server.embedding_engine.client.close()


class BrainChecks(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.models = Models()

    async def test_decay_counts_empty_and_multiple_archives(self):
        async with brain(self.root, self.models) as (server, _):
            decay = server.decay_engine
            self.assertEqual((await decay.run_decay_cycle())["strict_archived"], 0)
            decay.threshold = -1
            decay.strict_enabled = True
            decay.strict_min_days_idle = -1
            for i in range(2):
                await server.bucket_mgr.create(f"合成低权重记忆{i}", importance=1)
            stats = await decay.run_decay_cycle()
            self.assertEqual((stats["strict_archived"], stats["archived"]), (2, 2))

    async def test_dreamer_recovery_and_restart(self):
        async with brain(self.root, self.models) as (server, client):
            rejected = await client.post("/api/ingest-session", headers={"X-Brain-Token": "wrong"},
                                         json={"session_text": SESSION, "fingerprint": KEY})
            self.assertEqual(rejected.status_code, 401)
            self.assertEqual(await Ombre(client).ingest("b" * 32, "早安"), "skipped")
            self.assertEqual(self.models.summaries, [])
            self.assertEqual(await Ombre(client).ingest(KEY, SESSION), "delivered")
            source, = await server.bucket_mgr.list_all()
            self.models.reflect_ok = False
            first = (await client.get("/dreamer-hook")).raise_for_status().json()
            self.assertEqual(first["status"], "no_instructions")
            self.assertIsNone(server.dreamer.load_state()["last_dream_at"])
            self.assertEqual(len(await server.bucket_mgr.list_all()), 1)
            self.models.reflect_ok = True
            retry = (await client.get("/dreamer-hook")).raise_for_status().json()
            self.assertEqual((retry["status"], retry["digested"], retry["feels"]), ("ok", 1, 1))
            self.assertIn(FACT, self.models.dreams[-1])

        async with brain(self.root, self.models) as (server, client):
            state = server.dreamer.load_state()
            self.assertTrue(state["last_dream_at"])
            self.assertEqual(state["mood_baseline"]["valence"], 0.8)
            original = await server.bucket_mgr.get(source["id"])
            self.assertTrue(original["metadata"]["digested"])
            feel, = [b for b in await server.bucket_mgr.list_all() if b["metadata"]["type"] == "feel"]
            self.assertIn(FEEL, await server.bucket_mgr.get_content(feel["id"]))
            again = (await client.get("/dreamer-hook")).raise_for_status().json()
            self.assertEqual(again["status"], "no_new_buckets")
            self.assertEqual(len(self.models.dreams), 2)

    async def test_phone_to_second_device_after_restart(self):
        lab = Lab(self.root / "core.db")
        path = self.root / "receipts.db"
        prompt = "我很喜欢周六去蓝松天文馆看星星。"
        pair = f"【用户】{prompt}\n\n【助手】祝你顺利，结束了再聊！"

        def receipts(client):
            app = create_app(path, client, "internal-test")
            return httpx.AsyncClient(transport=httpx.ASGITransport(app), trust_env=False,
                                     base_url="https://receipts.invalid",
                                     headers={"Authorization": "Bearer internal-test"})

        async with brain(self.root, self.models) as (server, client), receipts(client) as ledger:
            ombre = Ombre(client, receipts=ledger)
            async with lab.run(ombre=ombre) as core:
                first = await lab.wait(await lab.send(prompt), memory="delivered")
                self.assertEqual(first["usage"][0]["recall_state"], "empty")
                self.assertEqual(self.models.summaries, [pair])
                key = first["memory"]["id"]
                bucket, = await server.bucket_mgr.list_all()
                self.assertEqual(bucket["metadata"]["activation_count"], 0)
                self.assertEqual(len((await core.get("/v1/messages")).json()["messages"]), 2)

        async with brain(self.root, self.models) as (server, client), receipts(client) as ledger:
            ombre = Ombre(client, receipts=ledger)
            self.assertEqual(await ombre.ingest(key, pair), "delivered")
            self.assertEqual(await ombre.lookup(key), "delivered")
            async with lab.run(ombre=ombre, delay=60) as core:
                query = "周六去哪里观星？"
                second = await lab.wait(await lab.send(query, device=2), memory="pending")
                self.assertEqual(second["usage"][0]["recall_state"], "ok")
                context, current = lab.calls[-1]["messages"][-1]["content"]
                self.assertIn(FACT, context["text"])
                self.assertIn("[bucket_id:" + bucket["id"] + "]", context["text"])
                self.assertEqual(current["text"], query)
                self.assertIn(query, self.models.vectors)
                updated = await server.bucket_mgr.get(bucket["id"])
                self.assertEqual(updated["metadata"]["activation_count"], 1)
                history = (await core.get("/v1/messages")).json()["messages"]
                self.assertEqual(len(history), 4)
                self.assertNotIn(FACT, str(history))
                self.assertNotIn(bucket["id"], str(history))
                await core.put("/v1/memory", json={"paused": True})
                vectors = list(self.models.vectors)
                paused = await lab.wait(await lab.send("继续观星", key="pause"))
                self.assertIsNone(paused["memory"])
                self.assertNotIn(FACT, str(lab.calls[-1]))
                self.assertEqual(self.models.vectors, vectors)
            self.assertEqual(self.models.summaries, [pair])

    async def test_entity_only_recall(self):
        async with brain(self.root, self.models) as (server, client):
            # Force an isolated entity match, without random drift, fuzzy or vector hits.
            server.random = SimpleNamespace(random=lambda: 1.)
            server.bucket_mgr.fuzzy_threshold = 101
            self.models.items[0]["content"] = "我想在[[霜叶]]天文馆观星。"
            ombre = Ombre(client)
            self.assertEqual(await ombre.ingest(KEY, SESSION), "delivered")
            bucket, = await server.bucket_mgr.list_all()
            self.assertEqual(server.entity_index.search_entities("霜叶"), [bucket["id"]])
            self.assertIn("霜叶", await ombre.recall("霜叶"))
            await server.bucket_mgr.archive(bucket["id"])
            self.assertEqual(await ombre.recall("霜叶"), "")

    async def test_legacy_summary_boundary(self):
        async with brain(self.root, self.models) as (_, client):
            self.models.items = []
            text = "【用户】" + "甲" * 4000 + "【助手】结尾"
            response = await client.post("/api/ingest-session",
                                         json={"fingerprint": KEY, "session_text": text})
            self.assertEqual(response.raise_for_status().json()["skipped"], "no memorable content")
            self.assertEqual(self.models.summaries, [text[:4000]])

    async def test_unaided_brain(self):
        async with brain(self.root, self.models) as (server, client):
            ombre = Ombre(client)
            self.assertEqual(await ombre.recall("蓝松天文馆"), "")
            self.assertEqual(await ombre.ingest(KEY, SESSION), "delivered")
            buckets = await server.bucket_mgr.list_all()
            self.assertEqual(len(buckets), 1)
            self.assertIn("天文馆", await ombre.recall("观星"))
            self.assertEqual(self.models.summaries, [SESSION])
            self.assertEqual(await ombre.ingest(KEY, SESSION), "delivered")
            self.assertEqual(self.models.summaries, [SESSION, SESSION])
            self.assertIn("合成补充", await server.bucket_mgr.get_content(buckets[0]["id"]))


def run_checks():
    if len(sys.argv) != 2:
        raise SystemExit(f"{sys.argv[0]} PATH_TO_TRUSTED_OMBRE")
    source = Path(sys.argv.pop()).resolve(strict=True)
    old = Path.cwd()
    with tempfile.TemporaryDirectory() as tmp:
        try:
            isolate(source, Path(tmp))
            unittest.main(verbosity=2)
        finally:
            os.chdir(old)


if __name__ == "__main__":
    run_checks()
