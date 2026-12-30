"""Offline integration with two trusted source copies and real Qwen3 GGUF inference."""

import asyncio
import json
import logging
import os
import sys
import tempfile
from contextlib import AsyncExitStack
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi import FastAPI, Request
from starlette.responses import Response

from cynthia.ombre import Ombre
from cynthia.outreach import Adapters, Endpoint, TZ
from gateway_lab.contact_sources import calendar_reader, memory_reader
from gateway_lab.connected import connected_services
from gateway_lab.embedded import PREFIX, mount_companion
from tests import check_ombre, check_gateway_pool

MODEL = "Qwen3-0.6B"
REF = "local::" + MODEL
PERSONA = "你的名字是晴川。说自然简短的中文。关心朋友，喜欢一起去天文馆观星。"


def local_endpoint(llm, requests):
    from llama_cpp import LlamaGrammar
    app = FastAPI()

    @app.post("/v1/chat/completions")
    async def complete(req: Request):
        body = await req.json()
        assert req.headers["authorization"] == "Bearer local-fixture"
        assert body["model"] == MODEL and body["stream"] and not body.get("tools")
        requests.append(body)
        prompt = "".join("<|im_start|>" + m["role"] + "\n" + m["content"] + "<|im_end|>\n"
                         for m in body["messages"])
        prompt += "<|im_start|>assistant\n<think>\n\n</think>\n\n"
        grammar = None
        if body["max_tokens"] in (96, 160):
            # Constrain structure only. Both contact and wait remain possible.
            grammar = LlamaGrammar.from_string(
                r'root ::= "{" " "? "\"channel\"" ":" " "? ("\"cynthia\"" | "null") " "? "}"', verbose=False)
        raw = await asyncio.to_thread(llm, prompt, max_tokens=min(120, body["max_tokens"]),
                                      stop=["<|im_end|>"], temperature=0, grammar=grammar)
        choice = raw["choices"][0]
        if body["max_tokens"] == 256:
            print("Synthetic draft candidate:", repr(choice["text"]), flush=True)
        frame = {"id": raw["id"], "model": MODEL, "choices": [
            {"index": 0, "delta": {"content": choice["text"]}, "finish_reason": choice["finish_reason"]}],
                 "usage": raw["usage"]}
        return Response("data: " + json.dumps(frame) + "\n\ndata: [DONE]\n\n",
                        media_type="text/event-stream")
    return app


async def exercise(root, gateway_root, brain_root, llm, question, require_draft, publish=False, launcher=False):
    gw = root / "site"
    gw.mkdir()
    check_ombre.isolate(brain_root, root)
    async with AsyncExitStack() as stack:
        server, memory = await stack.enter_async_context(check_ombre.brain(root, check_ombre.Models()))
        assert await Ombre(memory).ingest(check_ombre.KEY, check_ombre.SESSION) == "delivered"
        server.portrait_mgr.write_portrait("persona", {"scope": "persona"},
                                          "## 稳定特征 stable\n- 和朋友聊天时习惯用简短问句。")
        sys.modules.pop("gateway", None)
        check_gateway_pool.isolate(gateway_root, gw)
        (gw / "gateway" / "static").mkdir()
        from gateway import db, main, settings, upstream

        async def noop():
            pass

        for target in ("gateway.main.keepalive_loop", "gateway.main.balance_monitor_loop",
                       "gateway.main.price_sync_loop", "gateway.services.balance_guard.balance_watch_loop",
                       "gateway.services.reprice.reprice_now"):
            stack.enter_context(patch(target, noop))
        stack.push_async_callback(db.close_db)
        assert Path(db.DB_PATH).resolve().is_relative_to(root)
        assert Path(upstream.UPSTREAMS_FILE).resolve().is_relative_to(root)
        assert settings._SETTINGS_FILE.resolve().is_relative_to(root)
        upstream.save_upstreams([upstream.Upstream(name="local", api_format="openai",
            api_key="local-fixture", base_url="https://local.invalid/v1", default_model=MODEL)])
        settings.update_settings(model_prices=[dict(model=MODEL, upstream="local",
                                 input=0, output=0, cache_read=0, cache_write=0)])
        profile = root / "profile.txt"
        profile.write_text(PERSONA)
        requests = []
        transport = httpx.ASGITransport(local_endpoint(llm,requests))
        host = main.app
        now = datetime(2026, 6, 13, 9, 30, tzinfo=TZ).timestamp()
        event = now + 4 * 3600

        async def appointments(start, end):
            return [(event, event + 3600)]

        async def snapshot():
            return [{"resolved": False, "review_at": event - 3600, "expires_at": event}]

        readers={"calendar":calendar_reader(appointments),"memory":memory_reader(snapshot)}
        phone="fixture"
        if launcher:
            from gateway_lab.launch import Settings, build
            phone="synthetic-testing-phone-token"
            config=Settings.model_validate_json(json.dumps(dict(phone_token=phone,brain_token=check_ombre.TOKEN,
                brain_url="https://127.0.0.1",persona_file=str(profile),directory=str(root),
                chat=REF,outreach=[REF],draft=[REF],include_portrait=True,ccr_delivery=publish)))
            assert isinstance(memory._transport,httpx.ASGITransport)
            app=build(host,config,model_transport=transport,brain_transport=memory._transport)
        else:
            services = await stack.enter_async_context(connected_services(
                ledger=root / "inference.db",persona_file=profile,brain_client=memory,chat=REF,
                outreach=(REF,),drafts=(REF,),include_portrait=True,transport=transport))
            mount_companion(host,path=root / "core.db",bindings={phone:"phone"},owner="phone",
                            services=services,enable_ccr_delivery=publish,
                            outreach=Adapters({"cynthia":Endpoint("phone",lambda:True)},readers=readers))
            app=host
        await stack.enter_async_context(app.router.lifespan_context(app))
        client = await stack.enter_async_context(httpx.AsyncClient(base_url="http://local" + PREFIX,
            transport=httpx.ASGITransport(app), headers={"Authorization": "Bearer "+phone}))
        rt = host.state.companion.state.runtime
        life = rt.store.life
        if launcher:
            life.adapters.readers.update(readers)
        life.clock = lambda: now
        cfg = dict(keepalive_enabled=True, min_minutes=180, max_minutes=180, quiet_start=0, quiet_end=0,
                   outreach=dict(channels=["cynthia"], sources=["calendar", "memory"], model=REF,
                                 draft_model=REF, deliver=["cynthia"] if publish else []))
        (await client.put("/v1/life/settings", json={"settings": cfg, "revision": 0})).raise_for_status()
        result = await client.post("/v1/messages", json={"client_message_id": "one",
                                    "content": question})
        tid = result.raise_for_status().json()["turn_id"]
        async with asyncio.timeout(65):
            while rt.store.turn(tid)["state"] in ("running", "queued"):
                await asyncio.sleep(.05)
        assert rt.store.turn(tid)["state"] == "completed", rt.store.usage()
        assert check_ombre.FACT in str(requests[0]) and PERSONA in str(requests[0])
        assert "习惯用简短问句" in str(requests[0])
        assert rt.store.usage()[0]["recall_state"] == "ok"
        reply = rt.store.snapshot()["messages"][-1]["content"]
        print("Model reply:", reply, flush=True)
        now += 10800
        await life.scan(rt)
        report = (await client.get("/v1/life/checks")).json()["items"][0]
        previews = (await client.get("/v1/life/initiative")).json()
        print("Contact decision:", report["decision_reason"], flush=True)
        if report["action"] == "wait" and not require_draft and not publish:
            assert report["decision_reason"] in ("model_wait", "draft_withheld"), report
            assert not previews["drafts"] and len(rt.store.snapshot()["messages"]) == 2
            assert not rt.store.exports() and not rt.store.pending_usage()
            print("No draft retained. Model abstained or its draft was filtered.")
            return
        assert report["action"] == "contact", report
        assert PERSONA in str(requests[-1]) and reply in requests[-1]["messages"][-2]["content"]
        messages = rt.store.snapshot()["messages"]
        if publish:
            assert report["delivery"] == "sent" and not previews["drafts"], report
            assert len(messages) == 3 and messages[-1]["source"] == "initiative:cynthia"
            alert = (await client.get("/v1/life/alerts")).json()["latest"]
            assert alert == {key: messages[-1][key] for key in ("seq", "id")}
            print("Isolated CCR delivery:", messages[-1]["content"], flush=True)
        else:
            assert len(previews["drafts"]) == 1 and len(messages) == 2
            print("Private draft:", previews["drafts"][0]["body"], flush=True)
        assert not rt.store.exports()
        assert [e["purpose"] for e in rt.store.usage()] == ["chat", "outreach", "draft"]
        daily = (await client.get("/v1/usage/daily")).raise_for_status().json()
        assert daily["draft_usage"]["today"]["messages"] == 1
        assert daily["outreach_usage"]["today"]["messages"] == 1
        assert daily["today"]["messages"] == 1
        print("OK: isolated gateway, memory retrieval, persona, model, choice, draft and daily report")


if __name__ == "__main__":
    import argparse

    if not __debug__:
        raise SystemExit("Enable assertions for this check")
    parser = argparse.ArgumentParser()
    parser.add_argument("gateway_root", type=Path)
    parser.add_argument("brain_root", type=Path)
    parser.add_argument("weights", type=Path)
    parser.add_argument("--launcher", action="store_true")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--require-draft", action="store_true")
    mode.add_argument("--require-ccr", action="store_true", help="Publish to the temporary CCR timeline only")
    parser.add_argument("--scenario", choices=["trip", "packing"], default="trip")
    opts = parser.parse_args()
    question = ("周六去哪里观星？已经有点期待啦。" if opts.scenario == "trip" else
                "周六去哪里观星？我正在收拾背包，还没想好带什么。")
    from llama_cpp import Llama
    gateway_root, brain_root, weights = [p.resolve(strict=True) for p in (opts.gateway_root, opts.brain_root, opts.weights)]
    llm = Llama(model_path=str(weights), n_ctx=4096, n_threads=3, verbose=False)
    logging.disable(logging.INFO)
    original = Path.cwd()
    with tempfile.TemporaryDirectory() as temp:
        try:
            asyncio.run(exercise(Path(temp), gateway_root, brain_root, llm, question, opts.require_draft, opts.require_ccr, opts.launcher))
        finally:
            os.chdir(original)
            llm.close()
