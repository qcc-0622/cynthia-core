"""Opt-in integration of the chat guard patch with a trusted, isolated Gateway copy."""

import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import httpx

from cynthia.integration import SummaryPolicy
from cynthia.tools import CALENDAR, NAMES, SCHEMAS, WEATHER
from gateway_lab.app import create_gateway
from gateway_lab.pool import SummaryPool
from gateway_lab.mcp import McpReads, ReadDenied
from .check_gateway_pool import isolate
from gateway_lab.pricing import Price, normalize
from gateway_lab.providers import StreamProvider
from .test_providers import MODEL, RATES, Packets, events
from .tool_lab import ANSWER, QUESTION, TOKEN, ToolLab


class McpChecks(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        f = runpy.run_path("tests/test_mcp_client.py")
        await f["_fresh_db"]()
        self.client, self.reg = f["mcp_client"], f["reg"]
        self.db, self.settings = f["db_module"].get_db(), f["settings_module"]
        self.addAsyncCleanup(f["db_module"].close_db)
        self.addAsyncCleanup(self.client.close_all)
        self.rpc = []
        self.mode = "ok"
        self.fake = f["FakeMcpServer"]()
        self.base = self.fake.transport()
        self.enterContext(patch.object(self.client, "_build_client", lambda:
                            httpx.AsyncClient(transport=httpx.MockTransport(self.route))))
        self.lab = ToolLab(self.enterContext(tempfile.TemporaryDirectory()))
        self.access = McpReads(self.client, self.reg, lambda: self.settings.get("mcp_enabled", False))
        self.urls = {}
        for name in NAMES:
            _, host, method = name.split(".")
            self.fake.tools = [{"name": method, "description": "合成测试",
                                "inputSchema": SCHEMAS[name].model_json_schema()}]
            self.urls[name] = url = f"http://127.0.0.1:18001/{host}"
            sid = await f["_mk_server"](name=host, url=url, allowlist=[method])
            await self.client.discover(await self.client.get_server(sid))
            await self.db.execute("UPDATE mcp_tools_cache SET risk='readonly' WHERE server=?", (host,))
            await self.db.commit()
            await self.access.authorize(name, url=url)

    async def route(self, request):
        body = json.loads(request.content)
        if body["method"] != "tools/call":
            if body["method"] == "initialize" and self.mode == "revoke":
                self.access.revoke(WEATHER)
            return await self.base.handle_async_request(request)
        self.rpc.append(body["params"])
        if self.mode == "lost":
            raise httpx.ReadTimeout("receipt missing")
        if self.mode == "stale":
            return httpx.Response(404, json={"message": "session expired"})
        text = "天气原文" if body["params"]["name"] == "forecast" else "日历原文"
        msg = {"jsonrpc": "2.0", "id": -1 if self.mode == "wrong" else body["id"],
               "result": {"content": [{"type": "text", "text": text}]}}
        if text == "天气原文":
            return httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                                  text=f"data: {json.dumps(msg)}\n\n")
        return httpx.Response(200, json=msg)

    def session(self):
        app = create_gateway(self.lab.ledger, token=TOKEN, models={"chat": ["demo"]},
                             infer=self.lab.infer, mcp=self.access)
        return self.lab.run(internal=app, token=TOKEN, tools=NAMES)

    async def test_streams_with_gateway_prices_and_chat_registry(self):
        from gateway import costs
        from gateway.services.proxy import _cache_aware_usage

        entry = dict(RATES, upstream="site", model=MODEL, token="group")
        base = dict(RATES, upstream="site", model=MODEL, input=10)
        self.settings.update_settings(model_prices=[base, entry])
        self.enterContext(patch.object(costs, "load_auto_prices", return_value={"prices": []}))
        price = Price.from_gateway(costs, upstream="site", model=MODEL, unit="CNY", token_label="group")
        with self.assertRaises(ValueError):
            Price.from_gateway(costs, upstream="unknown", model=MODEL, unit="CNY")
        for protocol, usage in [
            ("openai", {"prompt_tokens": 20, "prompt_tokens_details": {"cached_tokens": 12},
                        "completion_tokens": 3}),
            ("anthropic", {"input_tokens": 8, "output_tokens": 3,
                           "cache_creation_input_tokens": 2, "cache_read_input_tokens": 12}),
        ]:
            counts = normalize(protocol, usage)
            inp, cw, cr = _cache_aware_usage(usage, protocol)
            self.assertEqual((counts["input"], counts["cache_write"], counts["cache_read"]), (inp, cw, cr))
            expected = round(costs.compute_cost(entry, inp, 3, cw, cr)[0] * 1_000_000)
            self.assertEqual(price.micros(counts), expected)
            wires = ["".join(events(protocol, name=WEATHER, args='{"city":"杭州"}')),
                     "".join(events(protocol, text=ANSWER))]
            requests = []

            def handler(request):
                requests.append(json.loads(request.content))
                return httpx.Response(200, stream=Packets(wires.pop(0)),
                                      headers={"Content-Type": "text/event-stream"})

            async with httpx.AsyncClient(transport=httpx.MockTransport(handler),
                                         base_url="https://site.invalid") as client:
                provider = StreamProvider(client, protocol=protocol, upstream="site",
                                          model=MODEL, price=price)
                app = create_gateway(self.lab.ledger, token=TOKEN, models={"chat": ["demo"]},
                                     infer=provider, mcp=self.access)
                async with self.lab.run(internal=app, token=TOKEN, tools=NAMES):
                    turn = await self.lab.send(QUESTION, key=protocol)
                    info = await self.lab.wait(turn, memory="delivered")
            self.assertEqual([u["amount_micros"] for u in info["usage"]], [expected, expected])
            self.assertEqual(len(info["tools"]), 1)
            self.assertIn("天气原文", str(requests[-1]))
            self.assertNotIn("天气原文", str(self.lab.exports))
        self.assertEqual(len(self.rpc), 2)

    async def test_actual_registry_chat_trace_no_raw_args(self):
        async with self.session():
            info = await self.lab.wait(await self.lab.send(QUESTION), memory="delivered")
        self.assertEqual(self.rpc, [{"name": name.split(".")[-1], "arguments": args}
                                    for name, args in self.lab.steps])
        rows = await self.reg.list_tool_audit(source="chat")
        self.assertEqual([r["trace_id"] for r in reversed(rows)], [t["audit_id"] for t in info["tools"]])
        self.assertEqual([r["status"] for r in rows], ["success", "success"])
        self.assertEqual([r["args_digest"] for r in rows], ["{}", "{}"])
        self.assertIn("日历原文", str(self.lab.calls[-1]))
        self.assertNotIn("日历原文", str(self.lab.exports))
        self.assertEqual(len(info["usage"]), 3)

    async def test_registry_chat_cannot_forge_core_grant(self):
        with self.assertRaises(self.reg.ToolExecutionError):
            await self.reg.invoke(WEATHER, {"city": "上海"}, source="chat")
        self.assertFalse(self.rpc)
        self.assertNotIn("上海", str([dict(r) for r in await self.reg.list_tool_audit()]))

    async def test_change_risk_even_with_write_enabled(self):
        self.settings.update_settings(automation_allow_write=True)
        await self.db.execute("UPDATE mcp_tools_cache SET risk='write'")
        await self.db.commit()
        self.assertFalse(await self.access.available())
        with self.assertRaises(ReadDenied):
            await self.access.authorize(WEATHER, url=self.urls[WEATHER])

    async def test_server_identity_schema_and_allowlist_changes(self):
        row = await self.client.get_server_by_name("weather")
        await self.client.update_server(row["id"], {"url": "http://127.0.0.1:18001/other"})
        self.assertEqual(await self.access.available(), {CALENDAR})
        await self.db.execute("UPDATE mcp_tools_cache SET schema_json='{}' WHERE server='calendar'")
        await self.db.commit()
        self.assertFalse(await self.access.available())
        await self.client.update_server(row["id"], {"url": self.urls[WEATHER], "tool_allowlist": []})
        with self.assertRaises(ReadDenied):
            await self.access.authorize(WEATHER, url=self.urls[WEATHER])

    async def test_revoked_after_inference_and_before_execution(self):
        infer = self.lab.infer

        async def revoke(payload):
            self.access.revoke(WEATHER)
            return await infer(payload)

        self.lab.infer = revoke
        async with self.session():
            info = await self.lab.wait(await self.lab.send(QUESTION), "failed")
        self.assertEqual(info["tools"][0]["state"], "failed")
        self.assertFalse(self.rpc)

    async def test_regrant_does_not_revive_prior_request(self):
        infer = self.lab.infer

        async def replace(payload):
            self.access.revoke(WEATHER)
            await self.access.authorize(WEATHER, url=self.urls[WEATHER])
            return await infer(payload)

        self.lab.infer = replace
        async with self.session():
            info = await self.lab.wait(await self.lab.send(QUESTION), "failed")
        self.assertEqual(info["tools"][0]["state"], "failed")
        self.assertFalse(self.rpc)

    async def test_disabled_mcp_keeps_text_chat_available(self):
        self.settings.update_settings(mcp_enabled=False)
        async with self.session():
            info = await self.lab.wait(await self.lab.send(QUESTION))
        self.assertFalse(info["tools"])
        self.assertEqual(self.lab.calls[0]["tool_names"], [])
        self.assertFalse(self.rpc)

    async def test_real_resolver_failover_and_all_cooled_with_chat_reads(self):
        from gateway import summarizer, upstream

        summarizer._pool_cursor = 0
        summarizer._pool_cooldowns.clear()
        sites = [upstream.Upstream(name=n, base_url=f"https://{n}.invalid",
                                  api_key="test", api_format="anthropic", default_model="m-" + n)
                 for n in ("a", "b", "chat")]
        self.settings.update_settings(summary_pool=["a::m-a", "b::m-b"],
                                      summary_pool_mode="round_robin", summary_pool_cooldown_sec=600)
        self.enterContext(patch.object(upstream, "load_upstreams", return_value=sites))
        sent = []

        async def send(site, body):
            sent.append(site.name)
            ok = site.name == "b"
            return {"text": "合成摘要" if ok else "", "retryable": not ok, "receipt": {
                "attempt_id": body["attempt_id"], "model": body["model_ref"], "upstream": site.name,
                "stop": "end_turn" if ok else "failed", "unit": "credits", "billing": "settled",
                "input": 10, "cache_write": 0, "cache_read": 0, "output": 1,
                "amount_micros": 20 if ok else 3,
            }}

        pool = SummaryPool(model_ref="summary-pool", send=send, unit="credits", max_calls=2,
                           resolve=lambda: summarizer.resolve_summary_targets(sites[-1]),
                           cool=summarizer.mark_summary_target_failed, allowed={("a", "m-a"), ("b", "m-b")})
        app = create_gateway(self.lab.ledger, token=TOKEN, mcp=self.access, infer=self.lab.infer,
                             summary_pool=pool, models={"chat": ["demo"], "summary": ["summary-pool"]})
        infos = []
        with patch("cynthia.context.RECENT_PAIRS", 1):
            async with self.lab.run(internal=app, token=TOKEN, tools=NAMES,
                                    summary=SummaryPolicy("summary-pool")):
                for i in range(5):
                    if i == 4:
                        summarizer.mark_summary_target_failed("b", "m-b")
                    turn = await self.lab.send(QUESTION, key=str(i))
                    infos.append(await self.lab.wait(turn, memory="delivered"))
        self.assertEqual(sent, ["a", "b", "b"])
        self.assertIn("a::m-a", summarizer._pool_cooldowns)
        summaries = [r for info in infos for r in info["usage"] if r["purpose"] == "summary"]
        self.assertEqual([r["amount_micros"] for r in summaries], [23, 20, 0])
        self.assertEqual([len(r["charges"]) for r in summaries], [2, 1, 0])
        self.assertEqual(len(self.rpc), 10)
        self.assertEqual(len(self.lab.exports), 5)
        self.assertEqual(len(self.lab.calls), 15)

    async def test_revoked_during_session_handshake(self):
        self.mode = "revoke"
        await self.client.close_all()
        self.client.reset_states()
        async with self.session():
            info = await self.lab.wait(await self.lab.send(QUESTION), "failed")
        self.assertEqual(info["tools"][0]["state"], "failed")
        self.assertFalse(self.rpc)

    async def failed_rpc(self, mode):
        self.mode = mode
        async with self.session():
            info = await self.lab.wait(await self.lab.send(QUESTION), "failed")
        self.assertEqual(info["tools"][0]["state"], "unknown")
        self.assertEqual(len(self.rpc), 1)
        self.assertEqual(len(self.lab.calls), 1)
        self.assertFalse(self.lab.exports)

    async def test_lost_receipt(self):
        await self.failed_rpc("lost")

    async def test_session_404_no_retry(self):
        await self.failed_rpc("stale")
        before = len([method for method, _ in self.fake.calls if method == "initialize"])
        self.mode = "ok"
        async with self.session():
            await self.lab.wait(await self.lab.send(QUESTION, key="next"), memory="delivered")
        after = len([method for method, _ in self.fake.calls if method == "initialize"])
        self.assertEqual(after, before + 1)
        self.assertEqual(len(self.rpc), 3)

    async def test_mismatched_rpc_id(self):
        await self.failed_rpc("wrong")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("python -B -m tests.check_gateway_mcp PATH_TO_TRUSTED_GATEWAY")
    source = Path(sys.argv.pop()).resolve(strict=True)
    root = Path(__file__).resolve().parents[1]
    old = Path.cwd()
    with tempfile.TemporaryDirectory() as tmp:
        try:
            isolate(source, Path(tmp))
            subprocess.run(["patch", "--batch", "--fuzz=0", "-p1", "-i",
                            root / "docs/experiments/gateway-mcp-436af11.patch"], check=True)
            unittest.main(verbosity=2)
        finally:
            os.chdir(old)
