"""Exercise the real pinned gateway routes via TCP, isolated from every live service."""
import asyncio
from contextlib import AsyncExitStack
import json
import logging
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

from fastapi import FastAPI
import httpx

from gateway_lab.rehearsal import prepare, require, serve
from gateway_lab.relay import build
from gateway_lab.relay_setup import verify
from deploy.systemd.check_trial import check
from .test_relay import CARD, MODEL, PHONE, config, response, seed, send


async def run(root, allowed):
    from gateway import db, memory, settings, summarizer, upstream
    from gateway.routers import anthropic_proxy, usage_api, models
    from gateway.services import proxy

    upstream.save_upstreams([upstream.Upstream(name="local",api_format="anthropic",api_key="unused",
        base_url="https://fixture.invalid/v1", default_model=MODEL, cached_models=[MODEL],
        extra_keys=[{"label":"chosen", "key":"group-fixture", "purpose":"chat","models":[MODEL]}])])
    settings.update_settings(model_prices=[dict(model=MODEL,upstream="local",
        input=2,output=8,cache_read=0.5,cache_write=2.5)], bp3_frozen_rounds=8, bp3_live_rounds=24,
        summary_pool=["local::pool-a","local::pool-b"], summary_pool_mode="round_robin")
    host = FastAPI()
    host.include_router(anthropic_proxy.router)
    host.include_router(usage_api.router)
    host.include_router(models.router)
    captured, recalled, fed, summaries = [], [], [], []

    def upstream_call(req):
        require(req.url.host == "fixture.invalid" and req.headers["x-api-key"] == "group-fixture",
                "Gateway lost the selected model group")
        captured.append(json.loads(req.content))
        if len(captured) == 2:
            return response(name="core.ask_user", args=json.dumps(CARD))
        return response(text="收到来自原网关的回复")

    async def recall(messages, **kwargs):
        recalled.append(len(messages))
        return messages

    async def feed(**kwargs):
        fed.append(kwargs["user_content"])

    def summary_call(req):
        body = json.loads(req.content)
        summaries.append(body["model"])
        require("已有的滚动摘要" in str(body),"The Gateway lost prior summary context")
        if body["model"] == "pool-a":
            return httpx.Response(503, text="fixture unavailable")
        return response(text="新的滚动摘要")

    state = root/"state"
    state.mkdir()
    seed(state,40)
    anchor = [{"role":role,"content":[{"type":"text","text":role+"-fixture-"+str(i)}]}
              for i in range(2) for role in ("user","assistant")]
    fp = summarizer.derive_conv_fingerprint(anchor)
    async with AsyncExitStack() as stack:
        await db.init_db()
        stack.push_async_callback(db.close_db)
        await db.save_summary_at(fp,16,"已有的滚动摘要")
        mock = await stack.enter_async_context(httpx.AsyncClient(transport=httpx.MockTransport(upstream_call)))
        stack.enter_context(patch.object(proxy,"get_client",return_value=mock))
        stack.enter_context(patch.object(memory,"maybe_recall_memories",recall))
        stack.enter_context(patch.object(memory,"feed_pair_to_ombre",feed))
        pool = await stack.enter_async_context(httpx.AsyncClient(transport=httpx.MockTransport(summary_call)))
        stack.enter_context(patch.object(summarizer,"get_client",return_value=pool))
        gateway_port = await stack.enter_async_context(serve(host,allowed))
        cfg = config(gateway_port=gateway_port,gateway_key=os.environ["GATEWAY_API_KEY"])
        stack.enter_context(patch.object(models.model_sync,"auto_refresh_if_due",return_value=None))
        await asyncio.to_thread(verify,cfg)
        phone_port = await stack.enter_async_context(serve(build(cfg,state,"合成人设"),allowed))
        client = await stack.enter_async_context(httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{phone_port}/api/companion/v1/",
            headers={"Authorization":"Bearer "+PHONE},trust_env=False))
        def probe():
            with httpx.Client(base_url=f"http://127.0.0.1:{phone_port}",trust_env=False) as c:
                check(c,PHONE,relay=True)
        await asyncio.to_thread(probe)
        require(not captured and not fed and not recalled,"Probe invoked a provider")
        turn = await send(client,"one","第一次联调")
        require(turn["state"]=="completed", "Gateway chat failed")
        require("已有的滚动摘要" in str(captured[0]["messages"][0]),"BP2 did not inject the prior summary")
        require("user-fixture-0'" not in str(captured[0]),"Covered history leaked")
        async with asyncio.timeout(6):
            while not fed or (await db.get_summary_at_or_before(fp,64))[1] != 64:
                await asyncio.sleep(.04)
        require(len(recalled)==len(fed)==1 and summaries==["pool-a","pool-b"],"Duplicate processing")
        require((await send(client,"two","这周末呢"))["state"]=="completed","Tool call failed")
        body = captured[1]
        require(body["model"]==MODEL and "新的滚动摘要" in str(body["messages"][0]),"Missing BP2 refresh")
        require(body["tools"][0]["name"]=="core__ask_user","Question tool missing")
        for part in (body["tools"],body["system"],body["messages"][17],body["messages"][-2]):
            require("cache_control" in str(part),"Missing cache breakpoint")
        require(str(body).count("cache_control") == 4,"Invalid cache slots")
        answer = (await client.get("messages")).json()["messages"][-1]
        turn = await send(client,"three","B. 山里",ask_answer={"ask_id":answer["ask"]["ask_id"],"choice":1})
        require(turn["state"]=="completed" and "山里" in str(captured[-1]["messages"][-1]),"Missing choice")
        require(len(captured)==len(recalled)==3,"Wrong upstream or recall count")
        report = (await client.get("usage/daily")).raise_for_status().json()
        require(report["source"]=="gateway_archive","Usage did not use the Gateway")
        require((await client.get("usage/latest")).json()["latest"]["cache_read"]==12,"Cache lost")
        require(len(fed)==3,"Unexpected archive count")
        print("PASS real Gateway /v1/messages, 40 pairs, BP2 16->64, summary pool failover, cache markers, recall and feed hooks,"
              " grouped key, question and answer, daily usage")


if __name__=="__main__":
    source = Path(sys.argv[1]).resolve(strict=True)
    old = Path.cwd()
    logging.basicConfig(level=logging.WARNING)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        allowed = set()
        try:
            prepare(source,root/"host",allowed)
            asyncio.run(run(root,allowed))
        finally:
            os.chdir(old)
