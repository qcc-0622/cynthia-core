"""Transport contract checks using only fabricated Ombre responses."""

import json
import unittest

import httpx

from cynthia.ombre import Ombre, OmbreError


def client_for(handler):
    return httpx.AsyncClient(
        base_url="https://test.invalid/brain/", trust_env=False,
        headers={"X-Brain-Token": "fixture"}, transport=httpx.MockTransport(handler),
    )


def rpc(request_id, result):
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def answer(request, result):
    data = json.loads(request.content)
    if data["method"] == "initialize":
        return httpx.Response(200, json=rpc(1, {"protocolVersion": "2025-03-26"}))
    if data["method"] == "notifications/initialized":
        return httpx.Response(202)
    return httpx.Response(200, json=result)


class EventStream(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield b': ping\r\n\r\ndata: {"jsonrpc":"2.0","method":"notifications/progress"}\n\n'
        yield b'event: message\ndata: {"jsonrpc":"2.0", "id":2,\n'
        yield b'data: "result":{"content":[{"type":"text","text":"some memory"}]}}\n\n'
        raise AssertionError("Should stop once the matching result arrives")


class OmbreTests(unittest.IsolatedAsyncioTestCase):
    async def test_stateful_handshake_sse_and_cleanup(self):
        calls = []

        def handler(req):
            self.assertEqual(req.url.path, "/brain/mcp")
            self.assertEqual(req.headers["X-Brain-Token"], "fixture")
            self.assertIn("text/event-stream", req.headers["accept"])
            if calls:
                self.assertEqual(req.headers["Mcp-Session-Id"], "s")
                self.assertEqual(req.headers["MCP-Protocol-Version"], "2025-03-26")
            if req.method == "DELETE":
                calls.append("close")
                return httpx.Response(405)
            data = json.loads(req.content)
            calls.append(data["method"])
            if data["method"] == "initialize":
                return httpx.Response(
                    200, json=rpc(1, {"protocolVersion": "2025-03-26"}),
                    headers={"Mcp-Session-Id": "s"},
                )
            if data["method"] == "notifications/initialized":
                self.assertNotIn("id", data)
                return httpx.Response(202)
            self.assertEqual(data["params"]["name"], "breath")
            self.assertEqual(data["params"]["arguments"]["query"], "面试")
            return httpx.Response(
                200, headers={"Content-Type": "text/event-stream; charset=utf-8"},
                stream=EventStream(),
            )

        async with client_for(handler) as client:
            self.assertEqual(await Ombre(client).recall("面试"), "some memory")
        self.assertEqual(calls, ["initialize", "notifications/initialized", "tools/call", "close"])

    async def test_stateless_json_no_matches_and_bounds(self):
        for value, expected in (("未找到相关记忆。", ""), ("例" * 7000, "例" * 4000)):
            packet = rpc(2, {"content": [{"type": "text", "text": value}]})
            async with client_for(lambda req: answer(req, packet)) as client:
                self.assertEqual(await Ombre(client).recall("query"), expected)
        async with client_for(lambda req: self.fail("Unexpected request")) as client:
            self.assertEqual(await Ombre(client).recall("  "), "")

    async def test_mcp_errors_are_not_context(self):
        for packet in (
            rpc(2, {"content": [{"type": "text", "text": "检索过程出错，请稍后重试。"}]}),
            rpc(2, {"isError": True, "content": [{"type": "text", "text": "error"}]}),
            rpc(3, {"content": []}),
            {"jsonrpc": "2.0", "id": 2, "error": {"code": -32000}},
        ):
            async with client_for(lambda req: answer(req, packet)) as client:
                with self.assertRaises(OmbreError):
                    await Ombre(client).recall("query")

    async def test_full_session_boundary_preserves_unicode_pair(self):
        key = "a" * 32
        legacy = "🔭" * 4000
        paths = []

        def handler(request):
            text = json.loads(request.content)["session_text"]
            paths.append(request.url.path)
            body = {"items": 1, "created": 1, "merged": 0}
            if len(paths) == 1:
                self.assertEqual(text, legacy)
            else:
                self.assertEqual(text, legacy + "末")
                body.update(fingerprint=key, input_bytes=len(text.encode()))
            return httpx.Response(200, json=body)

        async with client_for(handler) as client:
            self.assertEqual(await Ombre(client).ingest(key, legacy), "delivered")
            self.assertEqual(await Ombre(client).ingest(key, legacy + "末"), "delivered")
        self.assertEqual(paths, ["/brain/api/ingest-session", "/brain/api/ingest-session/full"])

    async def test_full_session_requires_coverage_and_never_falls_back(self):
        key = "a" * 32
        text = "甲" * 4001
        ok = {"items": 1, "created": 1, "merged": 0,
              "input_bytes": len(text.encode()), "fingerprint": key}
        for status, data, expected in (
            (404, {}, "failed"),
            (413, {}, "failed"),
            (307, {}, "unknown"),
            (200, {"items": 1, "created": 1, "merged": 0}, "unknown"),
            (200, dict(ok, fingerprint="b" * 32), "unknown"),
            (200, dict(ok, input_bytes=len(text)), "unknown"),
            (200, dict(ok, input_bytes=float(len(text.encode()))), "unknown"),
            (200, dict(ok, items=2), "unknown"),
            (200, dict(ok, items=0, created=0, skipped="too short"), "unknown"),
            (200, dict(ok, items=0, created=0, skipped="no memorable content"), "skipped"),
        ):
            with self.subTest(status=status, data=data):
                calls = []

                def handler(request):
                    calls.append(request.url.path)
                    return httpx.Response(status, json=data, headers={"location": "/api/ingest-session"})

                async with client_for(handler) as client:
                    self.assertEqual(await Ombre(client).ingest(key, text), expected)
                self.assertEqual(calls, ["/brain/api/ingest-session/full"])

    async def test_ingest_exactly_one_attempt_per_submission(self):
        for response, expected in (
            (httpx.Response(200, json={"items": 1, "created": 1, "merged": 0}), "delivered"),
            (httpx.Response(200, json={"items": 1, "created": 0, "merged": 1}), "delivered"),
            (httpx.Response(200, json={"skipped": "no memorable content"}), "skipped"),
            (httpx.Response(200, json={"items": 2, "created": 1, "merged": 0}), "unknown"),
            (httpx.Response(200, json={"items": True, "created": 1, "merged": 0}), "unknown"),
            (httpx.Response(200, json={"created": 1, "merged": 0}), "unknown"),
            (httpx.Response(200, json={"skipped": "already_fed"}), "unknown"),
            (httpx.Response(200, json={"skipped": "too short", "created": 1}), "unknown"),
            (httpx.Response(200, text="malformed"), "unknown"),
            (httpx.Response(401), "failed"),
            (httpx.Response(502), "unknown"),
            (httpx.ReadTimeout("ambiguous"), "unknown"),
            (httpx.WriteTimeout("ambiguous"), "unknown"),
            (httpx.ConnectError("offline"), "failed"),
        ):
            with self.subTest(expected=expected, response=response):
                attempts = []

                def handler(req):
                    attempts.append(req.url.path)
                    self.assertEqual(req.headers["X-Brain-Token"], "fixture")
                    self.assertEqual(json.loads(req.content), {
                        "session_text": "example", "fingerprint": "id",
                    })
                    if isinstance(response, Exception):
                        raise response
                    return response

                async with client_for(handler) as client:
                    self.assertEqual(await Ombre(client).ingest("id", "example"), expected)
                self.assertEqual(attempts, ["/brain/api/ingest-session"])
