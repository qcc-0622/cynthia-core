"""Official wire shapes over synthetic HTTPX byte streams. No network or API keys."""

import asyncio
import json
from tempfile import TemporaryDirectory
import unittest

import httpx

from cynthia.gateway import Gateway, GatewayError
from cynthia.tools import ASK, NAMES, WEATHER
from gateway_lab.app import create_gateway
from gateway_lab.pricing import Price, normalize
from gateway_lab.providers import StreamProvider, alias
from .test_internal import BODY
from .test_live import local_server
from .tool_lab import ANSWER, QUESTION, TOKEN, ToolLab

RATES = {"input": "2", "output": 8, "cache_read": "0.5", "cache_write": "2.5"}
MODEL = "synthetic-model"


def events(protocol, *, name=None, args="", text="", reason=None):
    def frame(event="", **obj):
        prefix = f"event: {event}\r\n" if event else ""
        if event:
            obj["type"] = event
        return prefix + "data: " + json.dumps(obj, ensure_ascii=False) + "\r\n\r\n"

    if protocol == "openai":
        def chunk(delta, stop=None):
            return frame(id="msg", model=MODEL, choices=[
                {"index": 0, "delta": delta, "finish_reason": stop}])
        yield chunk({"role": "assistant"})
        if text:
            yield chunk({"content": text})
        if name:
            yield chunk({"tool_calls": [{"index": 0, "type": "function", "id": "call01",
                                         "function": {"name": alias(name), "arguments": args[:4]}}]})
            yield chunk({"tool_calls": [{"index": 0, "function": {"arguments": args[4:]}}]})
        yield chunk({}, reason or ("tool_calls" if name else "stop"))
        yield frame(model=MODEL, id="msg", choices=[], usage={"prompt_tokens": 20, "completion_tokens": 3,
                    "total_tokens": 23, "prompt_tokens_details": {"cached_tokens": 12}})
        yield "data: [DONE]\r\n\r\n"
        return
    yield frame("message_start", message={"role": "assistant", "id": "msg", "model": MODEL,
                "usage": {"input_tokens": 8, "cache_read_input_tokens": 12,
                          "cache_creation_input_tokens": 2, "output_tokens": 1}})
    if text:
        yield frame("content_block_start", index=0, content_block={"type": "text", "text": ""})
        yield frame("content_block_delta", index=0, delta={"type": "text_delta", "text": text})
        yield frame("content_block_stop", index=0)
    if name:
        i = int(bool(text))
        yield frame("content_block_start", index=i, content_block={
            "type": "tool_use", "id": "call01", "name": alias(name), "input": {}})
        for part in [args[:4], args[4:]]:
            yield frame("content_block_delta", index=i, delta={"type": "input_json_delta", "partial_json": part})
        yield frame("content_block_stop", index=i)
    yield frame("message_delta", delta={"stop_reason": reason or ("tool_use" if name else "end_turn")},
                usage={"output_tokens": 3})
    yield frame("message_stop")


class Packets(httpx.AsyncByteStream):
    def __init__(self, wire):
        self.wire = wire

    async def __aiter__(self):
        for byte in self.wire.encode():
            yield bytes([byte])


class ProviderTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.requests = []
        self.wires = []

    def provider(self, protocol):
        def handle(request):
            self.requests.append((request.url.path, json.loads(request.content)))
            return httpx.Response(200, stream=Packets(self.wires.pop(0)),
                                  headers={"content-type": "text/event-stream; charset=utf-8"})
        client = httpx.AsyncClient(base_url="https://fixture.invalid", transport=httpx.MockTransport(handle))
        self.addAsyncCleanup(client.aclose)
        return StreamProvider(client, protocol=protocol, upstream="local", model=MODEL, price=Price(RATES, "CNY"))

    async def test_public_summary_only_on_committed_message(self):
        wire = "".join(events("openai", text=ANSWER))
        self.wires = [wire.replace('"content":', '"reasoning_content":"PRIVATE", "reasoning_summary":"公开概要", "content":')]
        with TemporaryDirectory() as root:
            lab = ToolLab(root)
            app = create_gateway(lab.ledger, token=TOKEN, infer=self.provider("openai"), models={"chat":["demo"]})
            async with lab.run(internal=app, token=TOKEN, delay=None) as client:
                await lab.wait(await lab.send("帮我想想"))
                snapshot = (await client.get("/v1/messages")).json()
                self.assertEqual(snapshot["messages"][-1]["thinking_summary"], "公开概要")
                self.assertEqual(snapshot["messages"][-1]["content"], ANSWER)
                self.assertNotIn("PRIVATE", str(snapshot))
                replay = await client.get("/v1/events?after=0&follow=false")
                self.assertIn("公开概要",replay.text)
                self.assertNotIn("PRIVATE",replay.text)

    async def test_mood_refs_dispatch_to_distinct_providers_or_share_chat(self):
        from .mood_lab import CARE
        with TemporaryDirectory() as root:
            lab = ToolLab(root)
            primary = self.provider("anthropic")
            cheap = self.provider("openai")
            models = {"chat": ["demo"], "mood": ["economy", "demo"]}
            with self.assertRaises(ValueError):
                create_gateway(lab.ledger, token=TOKEN, infer=primary, models=models)
            app = create_gateway(lab.ledger, token=TOKEN, infer=primary, models=models,
                                 mood_providers={"demo": primary, "economy": cheap})
            async with lab.run(internal=app, token=TOKEN, life_binding="phone", delay=None,
                               mood_models=("economy", "demo")) as client:
                for index, (name, protocol) in enumerate([("economy", "openai"), ("demo", "anthropic")]):
                    self.wires = ["".join(events("anthropic", text=ANSWER)),
                                  "".join(events(protocol, text=json.dumps(CARE)))]
                    cfg = {"revision": index, "settings": {"mood_enabled": True, "mood_model": name}}
                    (await client.put("/v1/life/settings", json=cfg)).raise_for_status()
                    await lab.wait(await lab.send(QUESTION, key=str(index)))
                    async with asyncio.timeout(3):
                        while (await client.get("/v1/life/mood")).json()["latest"]["status"] != "applied":
                            await asyncio.sleep(.01)
            self.assertEqual([p for p, _ in self.requests], ["/v1/messages", "/v1/chat/completions",
                                                              "/v1/messages", "/v1/messages"])
            self.assertEqual([b["max_tokens"] for _, b in self.requests], [2048, 384, 2048, 384])
            self.assertTrue(all("tools" not in b for _, b in self.requests))

    async def test_both_protocols_ask_without_text_and_receive_answer(self):
        card = {"question":"周末去哪儿？", "options":["海边","山里"]}
        for protocol in ("openai","anthropic"):
            with self.subTest(protocol=protocol), TemporaryDirectory() as root:
                lab = ToolLab(root)
                self.requests.clear()
                self.wires = ["".join(events(protocol,name=ASK,args=json.dumps(card))),
                              "".join(events(protocol,text="那我们去爬山。"))]
                app = create_gateway(lab.ledger, token=TOKEN, infer=self.provider(protocol),
                                     models={"chat": ["demo"]})
                async with lab.run(internal=app, token=TOKEN, ask_user=True, life_binding="phone",delay=None) as client:
                    turn = await lab.send("周末有空")
                    await lab.wait(turn)
                    spec = self.requests[0][1]["tools"][0]
                    spec = spec.get("function",spec)
                    self.assertEqual(spec["name"], "core__ask_user")
                    self.assertIn("单选",spec["description"])
                    snapshot = (await client.get("/v1/messages")).json()
                    ask = snapshot["open_ask"]
                    self.assertEqual(ask["options"],card["options"])
                    tid = snapshot["messages"][-1]["tools"][0]["tool_id"]
                    detail = await client.get(f"/v1/turns/{turn}/tools/{tid}")
                    self.assertEqual(detail.json()["args"],card)
                    response = await client.post("/v1/messages",json={"content":"B. 山里","client_message_id":"2",
                        "ask_answer":{"ask_id":ask["ask_id"], "choice":1}})
                    await lab.wait(response.json()["turn_id"])
                    self.assertIn("主人选了 B（山里）",str(self.requests[1][1]["messages"]))
                    self.assertFalse(lab.reads)
                    self.assertIsNone((await client.get("/v1/messages")).json()["open_ask"])

    async def test_both_protocols_complete_a_tool_round_trip(self):
        for protocol, cost in [("openai", 46), ("anthropic", 51)]:
            with self.subTest(protocol=protocol), TemporaryDirectory() as root:
                lab = ToolLab(root)
                self.requests.clear()
                self.wires = [
                    "".join(events(protocol, name=WEATHER, args='{"city":"杭州"}', text="中间文字")),
                    "".join(events(protocol, text=ANSWER)),
                ]
                app = create_gateway(lab.ledger, token=TOKEN, infer=self.provider(protocol),
                                     models={"chat": ["demo"]}, readers={WEATHER: lab.weather})
                async with lab.run(internal=app, token=TOKEN, tools=NAMES) as client:
                    info = await lab.wait(await lab.send(QUESTION), memory="delivered")
                    self.assertNotIn("中间文字", (await client.get("/v1/messages")).text)
                self.assertEqual(lab.reads, [(WEATHER, {"city": "杭州"})])
                self.assertEqual([row["amount_micros"] for row in info["usage"]], [cost, cost])
                self.assertEqual([row["input"] for row in info["usage"]], [8, 8])
                self.assertEqual([row["output"] for row in info["usage"]], [3, 3])
                self.assertEqual(len(lab.exports), 1)
                path, body = self.requests[-1]
                self.assertNotIn("attempt_id", str(body))
                self.assertEqual(len(body["tools"]), 1)
                use, result = body["messages"][-2:]
                if protocol == "openai":
                    self.assertEqual(path, "/v1/chat/completions")
                    self.assertTrue(body["stream_options"]["include_usage"])
                    call = use["tool_calls"][0]
                    self.assertEqual(call["id"], result["tool_call_id"])
                    self.assertEqual(result["role"], "tool")
                    self.assertEqual(json.loads(call["function"]["arguments"]), {"city": "杭州"})
                else:
                    self.assertEqual(path, "/v1/messages")
                    call = use["content"][-1]
                    self.assertEqual(call["id"], result["content"][0]["tool_use_id"])
                    self.assertEqual(call["input"], {"city": "杭州"})
                self.assertIn("模拟预报原文", str(result))

    async def test_no_action_before_end_and_complete_usage(self):
        for protocol in ("anthropic", "openai"):
            parts = list(events(protocol, name=WEATHER, args='{"city":"杭州"}'))
            for wire in ("".join(parts[:-1]), "".join(parts[:-2] + parts[-1:]),
                         "".join(parts).replace('"index": 0', '"index": 1', 1)):
                with self.subTest(protocol=protocol), self.assertRaises((ValueError, KeyError)):
                    self.wires.append(wire)
                    await self.provider(protocol)(BODY)

    async def test_bad_or_truncated_json_preserves_known_charges(self):
        for protocol in ("openai", "anthropic"):
            for raw in ['{"city":"杭州"', '{"city":"杭州","city":"苏州"}', '{"x":"杭州"}']:
                self.wires.append("".join(events(protocol, name=WEATHER, args=raw)))
                reply = await self.provider(protocol)(BODY)
                self.assertEqual(reply["receipt"]["stop"], "failed")
                self.assertIsNone(reply["tool"])
            reason = "length" if protocol == "openai" else "max_tokens"
            self.wires.append("".join(events(protocol, name=WEATHER, args="{}", reason=reason)))
            reply = await self.provider(protocol)(BODY)
            self.assertEqual(reply["receipt"]["stop"], "max_tokens")
            self.assertIsNone(reply["tool"])

    async def test_loopback_forwards_text_before_provider_finishes(self):
        release = asyncio.Event()

        class Gated(httpx.AsyncByteStream):
            async def __aiter__(self):
                frames = list(events("openai", text="首字"))
                yield "".join(frames[:2]).encode()
                await release.wait()
                yield "".join(frames[2:]).encode()

        def handle(request):
            return httpx.Response(200, stream=Gated(), headers={"Content-Type": "text/event-stream"})

        with TemporaryDirectory() as root:
            lab = ToolLab(root)
            async with httpx.AsyncClient(base_url="https://fixture.invalid",
                                         transport=httpx.MockTransport(handle)) as client:
                model = StreamProvider(client, protocol="openai", upstream="local",
                                       model=MODEL, price=Price(RATES, "CNY"))
                app = create_gateway(lab.ledger, token=TOKEN, infer=model, models={"chat": ["demo"]})
                async with local_server(app) as local:
                    local.headers["Authorization"] = f"Bearer {TOKEN}"
                    gateway = Gateway(local)
                    stream = gateway.infer(BODY | {"tool_names": [], "toolset_revision": "none-v1"})
                    try:
                        self.assertEqual(await asyncio.wait_for(anext(stream), 2), "首字")
                        self.assertIsNone(await gateway.lookup(BODY["attempt_id"]))
                    finally:
                        release.set()
                    self.assertEqual((await anext(stream))["amount_micros"], 46)
                    await stream.aclose()

    async def test_interrupted_stream_sends_no_terminal_or_tool(self):
        with TemporaryDirectory() as root:
            lab = ToolLab(root)
            wire = list(events("anthropic", name=WEATHER, text="未完成", args='{"city":"杭州"}'))
            self.wires.append("".join(wire[:-1]))
            app = create_gateway(lab.ledger, token=TOKEN, infer=self.provider("anthropic"),
                                 models={"chat": ["demo"]}, readers={WEATHER: lab.weather})
            async with httpx.AsyncClient(base_url="https://local.invalid", transport=httpx.ASGITransport(app),
                                         headers={"Authorization": f"Bearer {TOKEN}"}) as client:
                gateway = Gateway(client)
                chunks = gateway.infer(BODY | {"tool_names": [WEATHER]})
                self.assertEqual(await anext(chunks), "未完成")
                with self.assertRaises(GatewayError):
                    await anext(chunks)
                self.assertIsNone(await gateway.lookup(BODY["attempt_id"]))
            self.assertFalse(lab.reads)

    def test_price_and_usage_checks(self):
        for entry in [None, {}, {"input": 3}, RATES | {"output": "-1"},
                      RATES | {"input": "NaN"}, RATES | {"cache_write": True}]:
            with self.assertRaises(ValueError):
                Price(entry, "CNY")
        fixed = Price({"price_type": "per_call", "price_per_call": "0.0000125"}, "credits")
        self.assertEqual(fixed.micros({}), 13)
        for read in [101, True, "2", -7]:
            with self.assertRaises(ValueError):
                normalize("openai", {"prompt_tokens": 100, "completion_tokens": 1,
                                     "prompt_tokens_details": {"cached_tokens": read}})
