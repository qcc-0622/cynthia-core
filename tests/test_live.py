"""T03 uses a real loopback socket: ASGI test clients can buffer a whole stream."""

import asyncio
import json
import socket
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
import uvicorn

from cynthia.api import create_app


@asynccontextmanager
async def local_server(app):
    config = uvicorn.Config(
        app, log_config=None, access_log=False, ws="none", timeout_graceful_shutdown=2
    )
    server = uvicorn.Server(config)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(4):
                while not server.started:
                    if task.done():
                        await task
                        raise RuntimeError("Startup failed")
                    await asyncio.sleep(0.01)
            async with httpx.AsyncClient(
                base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=4
            ) as client:
                yield client
        finally:
            server.should_exit = True
            await asyncio.wait_for(task, 5)


async def frames(response):
    response.raise_for_status()
    frame = {}
    async for line in response.aiter_lines():
        if line.startswith(":"):
            continue
        if line:
            key, value = line.split(": ", 1)
            frame[key] = value
        elif frame:
            frame["data"] = json.loads(frame["data"])
            yield frame
            frame = {}


class LiveTests(unittest.IsolatedAsyncioTestCase):
    async def test_t03_disconnect_after_first_character(self):
        release = asyncio.Event()

        async def delayed(messages):
            yield "祝"
            await release.wait()
            yield "你顺利！"

        phone = {"Authorization": "Bearer device-a"}
        other = {"Authorization": "Bearer device-b"}
        with TemporaryDirectory() as directory:
            app = create_app(
                Path(directory) / "test.db",
                {"device-a": "phone", "device-b": "telegram-sim"},
                model=delayed,
            )
            async with local_server(app) as client:
                async with client.stream("GET", "/v1/events", headers=phone) as first:
                    sent = await client.post("/v1/messages", headers=phone, json={
                        "client_message_id": "1", "content": "今天去面试。",
                    })
                    self.assertEqual(sent.status_code, 202)
                    events = frames(first)
                    created, started, delta = [await anext(events) for _ in range(3)]
                    self.assertEqual(created["event"], "message.created")
                    self.assertEqual(started["event"], "turn.started")
                    self.assertEqual(delta["event"], "text.delta")
                    self.assertEqual(delta["data"]["text"], "祝")
                    self.assertNotIn("id", delta)
                # First device is now disconnected and no other client is listening.
                release.set()
                async with asyncio.timeout(3):
                    while True:
                        snapshot = (await client.get("/v1/messages", headers=other)).json()
                        if len(snapshot["messages"]) == 2:
                            break
                        await asyncio.sleep(0.01)
                self.assertEqual(snapshot["messages"][1]["content"], "祝你顺利！")
                headers = {**phone, "Last-Event-ID": started["id"]}
                async with client.stream("GET", "/v1/events?follow=false", headers=headers) as r:
                    resumed = [frame async for frame in frames(r)]
                self.assertEqual([e["event"] for e in resumed], ["message.created", "turn.completed"])
                self.assertEqual(resumed[0]["data"], snapshot["messages"][1])
                self.assertEqual(int(resumed[1]["id"]), snapshot["cursor"])
