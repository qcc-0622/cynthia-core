"""Wire-level P2 inference tests using HTTPX mock transports only."""

import json
import unittest

import httpx

from cynthia.gateway import Gateway, GatewayError


REQUEST = {"run_id": "t8", "attempt_id": "a8-1", "stream": True, "tool_names": []}
RECEIPT = {
    "attempt_id": "a8-1", "stop": "end_turn", "model": "demo",
    "input": 210, "cache_read": 1024, "cache_write": 0, "output": 25,
    "unit": "CNY", "amount_micros": 12000, "billing": "settled",
}
SSE = {"Content-Type": "text/event-stream; charset=utf-8"}


def completed(**changes):
    return b"event: inference.completed\ndata: " + json.dumps(RECEIPT | changes).encode() + b"\n\n"


class Fragmented(httpx.AsyncByteStream):
    async def __aiter__(self):
        for byte in ': ping\r\n\r\nevent: text.delta\r\ndata: {"text":\r\ndata: "你好"}\r\n\r\n'.encode():
            yield bytes([byte])
        yield b'event: text.delta\ndata:{"text":"!"}\n\n' + completed().replace(b"\n", b"\r")
        raise AssertionError("Gateway consumed bytes after the terminal frame")


class GatewayTests(unittest.IsolatedAsyncioTestCase):
    async def gateway(self, handler):
        client = httpx.AsyncClient(
            base_url="https://gateway.invalid", transport=httpx.MockTransport(handler),
            headers={"Authorization": "Bearer test-only"}, follow_redirects=True,
        )
        self.addAsyncCleanup(client.aclose)
        return Gateway(client)

    async def test_stream_and_reconcile(self):
        def handle(request):
            self.assertEqual(request.headers["authorization"], "Bearer test-only")
            if request.method == "POST":
                self.assertEqual(request.url.path, "/internal/v1/inferences")
                self.assertEqual(request.headers["accept"], "text/event-stream")
                self.assertEqual(json.loads(request.content), REQUEST)
                return httpx.Response(200, headers=SSE, stream=Fragmented())
            self.assertEqual(request.method, "GET")
            self.assertEqual(request.url.path, "/internal/v1/inferences/a8-1")
            return httpx.Response(200, json=RECEIPT)

        gateway = await self.gateway(handle)
        self.assertEqual([item async for item in gateway.infer(REQUEST)], ["你好", "!", RECEIPT])
        self.assertEqual(await gateway.lookup("a8-1"), RECEIPT)

    async def test_no_commit_without_valid_terminal(self):
        for suffix in [
            b"", completed().rstrip(), b"event: inference.failed\ndata: sensitive\n\n",
            b"event: tool.request\ndata: {}\n\n", b"event: text.delta\ndata: {\n\n",
            b'event: text.delta\ndata: {"text": 3}\n\n', completed(attempt_id="another"),
            b'event: text.delta\ndata: {"text":"bad","attempt_id":"other"}\n\n',
            completed(stop="tool_use"), completed(stop="max_tokens"), completed(unit="USD"),
            completed(billing="pending"), completed(amount_micros=-1), completed(input=True),
            completed(output=1.2), completed(cache_write="4"), completed(model="  "),
        ]:
            with self.subTest(suffix=suffix):
                body = b'event: text.delta\ndata: {"text":"preview"}\n\n' + suffix
                gateway = await self.gateway(lambda _: httpx.Response(200, headers=SSE, content=body))
                items = []
                with self.assertRaises(GatewayError) as caught:
                    async for item in gateway.infer(REQUEST):
                        items.append(item)
                self.assertNotIn("sensitive", str(caught.exception))
                self.assertEqual(items, ["preview"])

    async def test_reconcile_unknown_pending_and_invalid(self):
        for status in (404, 202):
            gateway = await self.gateway(lambda _: httpx.Response(status))
            self.assertIsNone(await gateway.lookup("a8-1"))
        credits = RECEIPT | {"unit": "credits"}
        gateway = await self.gateway(lambda _: httpx.Response(200, json=credits))
        self.assertEqual(await gateway.lookup("a8-1"), credits)
        with self.assertRaises(GatewayError):
            await gateway.lookup("different-attempt")
        with self.assertRaises(GatewayError):
            await gateway.lookup("../unsafe")

    async def test_no_redirect_retry_fallback_or_raw_error(self):
        for outcome in (307, 503, 200, "timeout"):
            requests = []

            def handle(request):
                requests.append(request.url.path)
                if outcome == "timeout":
                    raise httpx.ReadTimeout("sensitive")
                return httpx.Response(outcome, headers={"location": "/other"}, text="sensitive")

            gateway = await self.gateway(handle)
            with self.assertRaises(GatewayError) as caught:
                await anext(gateway.infer(REQUEST))
            self.assertNotIn("sensitive", str(caught.exception))
            with self.assertRaises(GatewayError) as caught:
                await gateway.lookup("a8-1")
            self.assertNotIn("sensitive", str(caught.exception))
            self.assertEqual(requests, ["/internal/v1/inferences", "/internal/v1/inferences/a8-1"])

    async def test_bounded_stream_of_individually_valid_small_frames(self):
        frame = b'event: text.delta\ndata: {"text":"' + b'x' * 4096 + b'"}\n\n'
        response = httpx.Response(200, headers=SSE, content=frame * 520 + completed())
        gateway = await self.gateway(lambda _: response)
        with self.assertRaisesRegex(GatewayError, "Oversized inference stream"):
            async for _ in gateway.infer(REQUEST):
                pass
