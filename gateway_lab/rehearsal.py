"""One-shot, synthetic Gateway + Lune + simulated Ombre exercise. Run as a separate process."""
import argparse
import asyncio
import json
import logging
import os
from pathlib import Path
import resource
from secrets import token_urlsafe
import shutil
import socket
import sys
import tempfile
from contextlib import AsyncExitStack, asynccontextmanager
from unittest.mock import patch

import httpx
import uvicorn
from fastapi import FastAPI, Request, Response

from .embedded import PREFIX
from .systemd_entry import application
from .snapshot import copy_pair
from cynthia.store import Store


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def prepare(source, work, allowed):
    """Import only the trusted checkout's Python modules from a new, private directory."""
    def guard(event, args):
        if event == "socket.connect" and args[1] not in allowed:
            raise RuntimeError("Rehearsal blocked an unexpected connection")
        if event == "socket.getaddrinfo" and args[0] not in (b"127.0.0.1", "127.0.0.1"):
            raise RuntimeError("Rehearsal blocked a DNS lookup")
        if event == "socket.bind" and args[1] != ("127.0.0.1", 0):
            raise RuntimeError("Rehearsal may only bind an ephemeral loopback socket")

    sys.addaudithook(guard)
    require("gateway" not in sys.modules, "Run in a fresh interpreter")
    package = source / "gateway"
    require(not package.is_symlink() and (package / "main.py").is_file(), "Missing Gateway sources")
    work.mkdir(mode=0o700)
    for path in package.rglob("*.py"):
        require(not path.is_symlink() and path.is_file(), "Expected regular Python files")
        dest = work / path.relative_to(source)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, dest)
    (work / "gateway/static").mkdir(exist_ok=True)
    os.chdir(work)
    tempfile.tempdir = str(work)
    sys.path.insert(0, str(work))
    os.environ.clear()
    os.environ.update(HOME=str(work), KEEPALIVE_ENABLED="false",
                      GATEWAY_API_KEY=token_urlsafe(), ADMIN_PASSWORD=token_urlsafe(),
                      ADMIN_SECRET_KEY=token_urlsafe(), HTTP_PROXY="http://127.0.0.1:1")


@asynccontextmanager
async def serve(app, allowed):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        addr = sock.getsockname()
        allowed.add(addr)
        server = uvicorn.Server(uvicorn.Config(app, ws="none", http="h11", access_log=False,
                                log_config=None, proxy_headers=False, timeout_graceful_shutdown=3))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(10):
                while not server.started:
                    if task.done():
                        await task
                        raise RuntimeError("Test listener did not start")
                    await asyncio.sleep(.02)
            yield addr[1]
        finally:
            server.should_exit = True
            await task
            allowed.discard(addr)


def memory(token):
    app = FastAPI()

    @app.post("/mcp")
    async def rpc(request: Request):
        require(request.headers.get("X-Brain-Token") == token, "Missing test brain token")
        data = await request.json()
        if data["method"] == "notifications/initialized":
            return Response(status_code=202)
        if data["method"] == "initialize":
            result = {"protocolVersion": "2025-03-26"}
        else:
            require(data["method"] == "tools/call" and data["params"]["name"] == "breath",
                    "Unexpected memory operation")
            result = {"content":[{"type":"text", "text":"蓝松天文馆"}]}
        return {"jsonrpc":"2.0", "id":data["id"], "result":result}
    return app


def model(request):
    payload = json.loads(request.content)
    require(request.url.host == "local.invalid" and payload["stream"] and
            "蓝松天文馆" in str(payload["messages"]), "Synthetic recall missing")
    frame = {"id":"demo", "model":"fixture",
             "choices":[{"index":0, "delta":{"content":"一起去蓝松天文馆。"}, "finish_reason":"stop"}],
             "usage":{"prompt_tokens":50,"completion_tokens":8,"total_tokens":58}}
    return httpx.Response(200, headers={"Content-Type":"text/event-stream"},
                          text="data: "+json.dumps(frame)+"\n\ndata: [DONE]\n\n")


async def exercise(root, allowed, trial=False):
    from gateway import db, settings, upstream

    async def disabled():
        pass

    async with AsyncExitStack() as stack:
        if trial:
            os.environ["LUNE_COMPANION_ONLY"] = "1"
        else:
            for target in ("gateway.main.keepalive_loop", "gateway.main.balance_monitor_loop",
                           "gateway.main.price_sync_loop", "gateway.services.balance_guard.balance_watch_loop",
                           "gateway.services.reprice.reprice_now"):
                stack.enter_context(patch(target, disabled))
        stack.push_async_callback(db.close_db)
        for name in (db.DB_PATH, upstream.UPSTREAMS_FILE, settings._SETTINGS_FILE):
            require(Path(name).resolve().is_relative_to(root), "Gateway storage escaped rehearsal")
        upstream.save_upstreams([upstream.Upstream(name="local", api_format="openai", api_key="fixture",
                                  base_url="https://local.invalid/v1", default_model="fixture")])
        settings.update_settings(model_prices=[dict(model="fixture", upstream="local",
                                 input=0, output=0, cache_read=0, cache_write=0)])
        profile = root / "profile.txt"
        profile.write_text("本机演练，请简短回复。", encoding="utf-8")
        phone, secret = token_urlsafe(), token_urlsafe()
        port = await stack.enter_async_context(serve(memory(secret), allowed))
        state = root / "state"
        state.mkdir(mode=0o700)
        config = root / "config.json"
        config.write_text(json.dumps(dict(phone_token=phone, brain_token=secret, brain_loopback_port=port,
                          brain_url=f"http://127.0.0.1:{port}", directory=str(state),
                          persona_file=str(profile), chat="local::fixture")), encoding="utf-8")
        os.environ.update(STATE_DIRECTORY=str(state), CYNTHIA_CONFIG=str(config),
                          LUNE_PORT="18765" if port != 18765 else "18766")
        app, _ = application(model_transport=httpx.MockTransport(model))
        gateway_port = await stack.enter_async_context(serve(app, allowed))
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{gateway_port}{PREFIX}/v1/",
                                     trust_env=False, follow_redirects=False) as client:
            for auth in ("", "Bearer "+os.environ["GATEWAY_API_KEY"]):
                require((await client.get("messages", headers={"Authorization":auth})).status_code == 401,
                        "Unbound client accepted")
            client.headers["Authorization"] = "Bearer "+phone
            response = await client.post("messages", json={"client_message_id":"one", "content":"周末去哪？"})
            tid = response.raise_for_status().json()["turn_id"]
            store = app.routes[-1].app.state.companion.state.runtime.store
            async with asyncio.timeout(15):
                while store.turn(tid)["state"] in ("queued","running"):
                    await asyncio.sleep(.05)
            require(store.turn(tid)["state"] == "completed", "Chat did not complete")
            messages = (await client.get("messages")).raise_for_status().json()["messages"]
            require(len(messages) == 2 and messages[-1]["content"] == "一起去蓝松天文馆。", "Wrong reply")
            events = (await client.get("events?after=0&follow=false")).raise_for_status()
            require(events.headers["content-type"].startswith("text/event-stream")
                    and "message.created" in events.text, "SSE replay failed")
            latest = (await client.get("usage/latest")).raise_for_status().json()["latest"]
            require(latest["input"] == 50 and latest["output"] == 8, "Wrong usage")
            alerts = (await client.get("life/alerts?wait=1")).raise_for_status().json()
            require(alerts == {"latest":None, "wait_supported":True}, "Unexpected delivery")
            require(not store.exports(), "Unexpected export")
    copy_pair(state, root/"backup")
    copy_pair(root/"backup", root/"stage", stage=True)
    restored = Store(root/"stage/core.db")
    require(restored.snapshot()["messages"] == messages and restored.latest_usage() == latest,
            "Restore verification failed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("gateway", type=Path, help="trusted Gateway checkout, Python sources only")
    parser.add_argument("--companion-only", action="store_true")
    args = parser.parse_args()
    source = args.gateway.resolve(strict=True)
    os.umask(0o077)
    old = Path.cwd()
    allowed = set()
    logging.disable(logging.INFO)
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp).resolve()
        try:
            prepare(source, work/"host", allowed)
            asyncio.run(exercise(work, allowed, trial=args.companion_only))
        finally:
            os.chdir(old)
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    print(f"PASS synthetic auth, local MCP recall, chat, SSE, usage, alerts, backup and restore. Peak RSS {rss:.1f} MiB")


if __name__ == "__main__":
    main()
