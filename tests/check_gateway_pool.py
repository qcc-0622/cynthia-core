"""Opt-in offline checks against a trusted copy of Cynthia Gateway.

python -B -m tests.check_gateway_pool ../cynthia-gataway
Install the gateway dependencies first. Only the test process imports gateway code.
"""
import json
import os
from pathlib import Path
import runpy
import shutil
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch

import httpx

from cynthia.api import sse
from cynthia.integration import SummaryPolicy
from .lab import Lab
from .tool_lab import QUESTION, ToolLab


def offline(event, args):
    if event == "socket.getaddrinfo" or (
        event == "socket.connect" and args[0].family != socket.AF_UNIX
    ):
        raise RuntimeError("External network disabled in Gateway checks")


def isolate(source: Path, work: Path):
    """Copy Python sources only. Never load a checkout's .env, settings or database."""
    sys.addaudithook(offline)
    for path in (source / "gateway").rglob("*.py"):
        target = work / path.relative_to(source)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
    (work / "tests").mkdir()
    for name in ("test_mcp_client.py", "test_summarizer.py"):
        shutil.copyfile(source / "tests" / name, work / "tests" / name)
    sys.path.insert(0, str(work))
    os.chdir(work)
    tempfile.tempdir = str(work)
    os.environ.clear()
    os.environ.update(HOME=str(work), KEEPALIVE_ENABLED="false", DB_PATH=str(work / "test.db"))


class PoolChecks(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from gateway import settings, summarizer, upstream

        self.pool = summarizer
        self.pool._pool_cursor = 0
        self.pool._pool_cooldowns.clear()
        self.targets = [
            upstream.Upstream(name=name, base_url=f"https://{name}.invalid", api_key="dummy",
                              api_format=fmt, default_model=f"model-{name}")
            for name, fmt in [("a", "anthropic"), ("b", "openai"), ("chat", "anthropic")]
        ]
        self.config = {"summary_pool": ["a::model-a", "b::model-b"],
                       "summary_pool_mode": "round_robin", "summary_pool_cooldown_sec": 600}
        self.enterContext(patch.object(settings, "get", self.config.get))
        self.enterContext(patch.object(upstream, "load_upstreams", return_value=self.targets))
        self.enterContext(patch("gateway.notifier.fire_notify"))
        self.calls, self.replies = [], []
        self.fixtures = runpy.run_path("tests/test_summarizer.py")
        client = httpx.AsyncClient(transport=httpx.MockTransport(self.provider), trust_env=False)
        self.addAsyncCleanup(client.aclose)
        self.enterContext(patch.object(summarizer, "get_client", return_value=client))

    def provider(self, request):
        body = json.loads(request.content)
        self.calls.append((request.url.host.split(".")[0], body))
        result = self.replies.pop(0) if self.replies else "summary-ok"
        if isinstance(result, Exception):
            raise result
        if isinstance(result, int):
            return httpx.Response(result, text="synthetic error")
        if isinstance(result, bytes):
            return httpx.Response(200, content=result)
        if not body["stream"]:
            return httpx.Response(200, json=self.fixtures["_ns_json"](result))
        fmt = "_openai_sse_bytes" if request.url.host == "b.invalid" else "_sse_bytes"
        return httpx.Response(200, content=self.fixtures[fmt](result),
                              headers={"Content-Type": "text/event-stream"})

    async def summarize(self):
        return await self.pool.summarize_messages(
            [{"role": "user", "content": "合成问题"}], self.targets[-1]
        )

    async def test_429_cooldown_and_recovery(self):
        self.config["summary_pool_mode"] = "failover"
        self.replies = [429, "ok-b", "still-b", "back-to-a"]
        self.assertEqual(await self.summarize(), "ok-b")
        self.assertEqual(await self.summarize(), "still-b")
        self.assertIn("a::model-a", self.pool._pool_cooldowns)
        self.pool._pool_cooldowns["a::model-a"] = 0
        self.assertEqual(await self.summarize(), "back-to-a")
        self.assertEqual([host for host, _ in self.calls], ["a", "b", "b", "a"])

    async def test_interrupted_stream_tries_same_host_before_next(self):
        self.replies = [httpx.ReadTimeout("fixture"), 503, "ok-b"]
        self.assertEqual(await self.summarize(), "ok-b")
        self.assertEqual([(host, b["stream"]) for host, b in self.calls],
                         [("a", True), ("a", False), ("b", True)])

    async def test_explicit_truncation_stops_without_retry(self):
        self.replies = [self.fixtures["_sse_bytes"]("partial", "max_tokens")]
        with self.assertRaisesRegex(ValueError, "max_tokens"):
            await self.summarize()
        self.assertEqual(len(self.calls), 1)

    async def test_exhausted_pool_cools_both_failed_targets(self):
        self.replies = [429, 503]
        with self.assertRaises(httpx.HTTPStatusError):
            await self.summarize()
        self.assertEqual([host for host, _ in self.calls], ["a", "b"])
        self.assertSetEqual(set(self.pool._pool_cooldowns), {"a::model-a", "b::model-b"})

    async def test_compression_keeps_original_on_missing_stop(self):
        original = "old complete summary " * 100
        self.replies = [
            b'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"PARTIAL"}}\n\n'
        ]
        result = await self.pool.compress_summary(original, self.targets[-1])
        self.assertTrue(result == original, "Compression accepted an unterminated response")

    async def seed_history(self, count):
        from gateway import db
        from gateway.pipeline import common

        common._clear_rebuild_backoff("fp_global")
        self.enterContext(patch.object(db, "DB_PATH", str(Path.cwd() / (self._testMethodName + ".db"))))
        self.enterContext(patch("gateway.notifier.notify"))
        self.addAsyncCleanup(db.close_db)
        await db.init_db()
        connection = db.get_db()
        turns = [{"role": ("user", "assistant")[i % 2], "content": f"合成对话第{i}条"}
                 for i in range(count)]
        await connection.executemany(
            """INSERT INTO conversations(conversation_id, timestamp, role, content)
               VALUES ('fixture', '2026-01-01T00:00:00', ?, ?)""",
            [(turn["role"], turn["content"]) for turn in turns],
        )
        await connection.commit()
        return turns

    async def test_first_global_summary_should_start_with_no_prior_text(self):
        from gateway import db
        from gateway.pipeline import unified

        await self.seed_history(30)
        self.config["unified_brain_enabled"] = True
        self.assertEqual(await db.get_global_summary(), (None, 0))
        await unified._rebuild_global_summary_background(self.targets[-1], 0, 30)
        self.assertEqual(await db.get_global_summary(), ("summary-ok", 30))

    async def test_missing_stop_must_not_advance_summary_coverage(self):
        from gateway import db
        from gateway.pipeline import summary, unified

        turns = await self.seed_history(4)
        # Give the global path a valid earlier summary to isolate it from cold start.
        await db.save_global_summary(2, "valid")
        # Nonempty SSE data followed by clean EOF, with no semantic termination.
        self.replies = [
            b'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"PARTIAL"}}\n\n',
            b'data: {"choices":[{"delta":{"content":"PARTIAL"},"finish_reason":null}]}\n\n',
        ]
        await summary._rebuild_summaries_background(turns, self.targets[-1], "fp_test", 2, 1)
        await unified._rebuild_global_summary_background(self.targets[-1], 2, 4)
        results = {"session": await db.get_latest_summary("fp_test"),
                   "global": await db.get_global_summary()}
        self.assertEqual(results, {"session": (None, 0), "global": ("valid", 2)})

    async def test_all_cooled_uses_configured_single_target(self):
        for name in ("a", "b"):
            self.pool.mark_summary_target_failed(name, f"model-{name}")
        await self.summarize()
        self.config["summary_model"] = "b::backup"
        await self.summarize()
        self.assertEqual([(h, b["model"]) for h, b in self.calls],
                         [("chat", "model-chat"), ("b", "backup")])

    async def test_core_rolls_summary_across_two_providers(self):
        # This is a test bridge only. Gateway has no deployed /internal/v1 route.
        # Exercise the real pool, stream readers, Core ledger and context together.
        lab = Lab(Path("core.db").resolve())
        self.replies = [f"前情{i}" for i in range(1, 5)]
        requests = []

        async def bridge(request):
            if request.method != "POST":
                return await lab.gateway(request)
            body = json.loads(request.content)
            if body["purpose"] == "chat":
                return await lab.gateway(request)
            self.assertEqual(request.url.path, "/internal/v1/inferences")
            self.assertEqual(body["model_ref"], "summary-pool")
            self.assertEqual(body["tool_names"], [])
            requests.append(body)
            data = json.loads(body["messages"][0]["content"][0]["text"])
            turns = [{"role": role, "content": pair[role]} for pair in data["pairs"]
                     for role in ("user", "assistant")]
            text = await self.pool.summarize_messages(turns, self.targets[-1], data["previous"])
            attempt = body["attempt_id"]
            receipt = {"attempt_id": attempt, "model": self.calls[-1][1]["model"],
                       "stop": "end_turn", "billing": "settled", "unit": "credits",
                       "input": 10, "cache_read": 0, "cache_write": 0, "output": 5,
                       "amount_micros": 12}
            lab.receipts[attempt] = receipt
            return httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                                  text=sse("text.delta", {"text": text})
                                  + sse("inference.completed", receipt))

        with patch("cynthia.context.RECENT_PAIRS", 1):
            async with lab.run(gateway=bridge, summary=SummaryPolicy("summary-pool")) as client:
                charges = []
                for i in range(6):
                    turn = await lab.send(f"演示问题{i}", key=str(i), device=i % 2 + 1)
                    report = await lab.wait(turn, memory="delivered")
                    charges.extend(report["usage"])
                history = (await client.get("/v1/messages")).json()["messages"]
        self.assertEqual([h for h, _ in self.calls], ["a", "b", "a", "b"])
        self.assertEqual(len(history), 12)
        self.assertEqual(len(lab.exports), 6)
        self.assertEqual(len(lab.queries), 6)
        self.assertNotIn("前情", str(history) + str(lab.exports))
        self.assertEqual(len({r["attempt_id"] for r in charges}), 10)
        self.assertEqual([r["model"] for r in charges if r["purpose"] == "summary"],
                         ["model-a", "model-b", "model-a", "model-b"])
        self.assertEqual([r["model"] for r in charges if r["purpose"] == "chat"], ["demo"] * 6)
        for i, body in enumerate(requests):
            data = json.loads(body["messages"][0]["content"][0]["text"])
            self.assertEqual(data["previous"], f"前情{i}" if i else "")
            self.assertEqual(data["pairs"][0]["user"], f"演示问题{i}")
            self.assertEqual(str(lab.calls[i + 2]).count(f"前情{i + 1}"), 1)

    async def test_internal_gateway_tool_steps_do_not_advance_summary_pool(self):
        # Happy path only. A legacy retry would break the one-physical-call invariant.
        lab = ToolLab(self.enterContext(tempfile.TemporaryDirectory()))
        infer = lab.infer

        async def provider(payload):
            reply = await infer(payload)
            if payload["purpose"] == "summary":
                source = json.loads(payload["messages"][0]["content"][0]["text"])
                turns = [{"role": role, "content": pair[role]} for pair in source["pairs"]
                         for role in ("user", "assistant")]
                before = len(self.calls)
                reply["text"] = await self.pool.summarize_messages(
                    turns, self.targets[-1], source["previous"]
                )
                if len(self.calls) != before + 1:
                    raise AssertionError("unexpected summary retry")
                name, body = self.calls[-1]
                reply["receipt"].update(upstream=name, model=body["model"])
            return reply

        lab.infer = provider
        self.replies = [f"前情{i}" for i in range(1, 5)]
        with patch("cynthia.context.RECENT_PAIRS", 1):
            async with lab.session(summary=SummaryPolicy("summary-pool")) as client:
                charges, tools = [], []
                for i in range(6):
                    turn = await lab.send(QUESTION, key=str(i), device=i % 2 + 1)
                    info = await lab.wait(turn, memory="delivered")
                    charges.extend(info["usage"])
                    tools.extend(info["tools"])
                history = (await client.get("/v1/messages")).json()["messages"]
        self.assertEqual(len({c["attempt_id"] for c in charges}), 22)
        self.assertEqual([c["upstream"] for c in charges if c["purpose"] == "summary"],
                         ["a", "b", "a", "b"])
        self.assertEqual([c["model_ref"] for c in charges if c["purpose"] == "summary"],
                         ["summary-pool"] * 4)
        self.assertEqual(len(lab.reads), 12)
        self.assertEqual(len(tools), 12)
        self.assertEqual(len(history), 12)
        self.assertEqual(len(lab.exports), 6)
        self.assertEqual(len(lab.queries), 6)
        self.assertNotIn("前情", str(history) + str(lab.exports))
        self.assertNotIn("模拟日历原文", str(self.calls))

    async def test_chat_cannot_invoke_discovered_readonly_mcp(self):
        f = runpy.run_path("tests/test_mcp_client.py")
        self.addAsyncCleanup(f["db_module"].close_db)
        await f["_fresh_db"]()
        server = f["FakeMcpServer"]()
        self.enterContext(patch.object(f["mcp_client"], "_build_client",
                                      lambda: httpx.AsyncClient(transport=server.transport())))
        sid = await f["_mk_server"](allowlist=["breath"])
        mcp = f["mcp_client"]
        row = await mcp.get_server(sid)
        await mcp.discover(row)
        db = f["db_module"].get_db()
        await db.execute("UPDATE mcp_tools_cache SET risk='readonly' WHERE original_name='breath'")
        await db.commit()
        await mcp.register_server_tools(row)
        registry = f["reg"]
        self.assertEqual(registry.get("mcp.srv.breath").risk, "readonly")
        with self.assertRaises(registry.ToolDenied):
            await registry.invoke("mcp.srv.breath", {"query": "合成问题"}, source="chat")
        self.assertNotIn("tools/call", [name for name, _ in server.calls])


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("python -B -m tests.check_gateway_pool PATH_TO_TRUSTED_GATEWAY")
    checkout = Path(sys.argv.pop()).resolve(strict=True)
    old_cwd = Path.cwd()
    with tempfile.TemporaryDirectory() as tmp:
        try:
            isolate(checkout, Path(tmp))
            unittest.main(verbosity=2)
        finally:
            os.chdir(old_cwd)
