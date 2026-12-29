"""Run a synthetic two-device chat without servers, secrets or network access."""

import argparse
import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

from cynthia.api import create_app, sse
from cynthia.gateway import Gateway
from cynthia.integration import Services, SummaryPolicy
from cynthia.ombre import Ombre


class Lab:
    def __init__(self, path):
        self.path = path
        self.queries = []
        self.exports = []
        self.calls = []
        self.receipts = {}
        self.lookups = []

    async def gateway(self, request):
        path = "/internal/v1/inferences"
        if request.method == "GET" and request.url.path.startswith(path + "/"):
            attempt = request.url.path.split("/")[-1]
            self.lookups.append(attempt)
            if attempt not in self.receipts:
                return httpx.Response(404)
            return httpx.Response(200, json=self.receipts[attempt])
        if request.method != "POST" or request.url.path != path:
            raise AssertionError("Unexpected inference route")
        data = json.loads(request.content)
        self.calls.append(data)
        attempt = data["attempt_id"]
        if attempt in self.receipts:
            return httpx.Response(409)
        receipt = self.receipts[attempt] = {
            "attempt_id": attempt, "stop": "end_turn", "model": data["model_ref"],
            "input": 100, "cache_read": 0, "cache_write": 0, "output": 8,
            "unit": "CNY", "amount_micros": 300, "billing": "settled",
        }
        history = data["messages"][:-1]
        interview = any("面试" in msg["content"][-1]["text"] for msg in history)
        answer = "辛苦了，面试怎么样？" if interview else "祝你顺利，结束了再聊！"
        if data["purpose"] == "summary":
            source = json.loads(data["messages"][0]["content"][0]["text"])
            answer = source["previous"] + "".join(p["user"][:12] + "。" for p in source["pairs"])
        stream = sse("text.delta", {"text": answer}) + sse("inference.completed", receipt)
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, text=stream)

    async def brain(self, request):
        data = json.loads(request.content)
        if request.url.path in ("/api/ingest-session", "/api/ingest-session/full"):
            self.exports.append(data)
            if len(data["session_text"].strip()) < 20:
                return httpx.Response(200, json={"skipped": "too short", "items": 0,
                                                 "created": 0, "merged": 0})
            result = {"created": 1, "merged": 0, "items": 1}
            if request.url.path.endswith("/full"):
                result.update(fingerprint=data["fingerprint"], input_bytes=len(data["session_text"].encode()))
            return httpx.Response(200, json=result)
        if request.url.path != "/mcp":
            raise AssertionError("Unexpected memory route")
        if data["method"] == "initialize":
            result = {"protocolVersion": "2025-03-26"}
        elif data["method"] == "notifications/initialized":
            return httpx.Response(202)
        elif data["method"] == "tools/call" and data["params"]["name"] == "breath":
            self.queries.append(data["params"]["arguments"]["query"])
            result = {"content": [{"type": "text", "text": "测试记忆，喜欢喝茶。"}]}
        else:
            raise AssertionError("Unexpected MCP request")
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": data["id"], "result": result})

    @asynccontextmanager
    async def run(self, *, gateway=None, brain=None, ombre=None, model="demo", delay=0, timeout=2,
                  internal=None, token=None, approval_token=None, life_binding=None, **options):
        async with (
            httpx.AsyncClient(base_url="https://gateway.invalid", trust_env=False,
                              headers={"Authorization": f"Bearer {token}"} if token else {},
                              transport=(httpx.ASGITransport(internal) if internal else
                                         httpx.MockTransport(gateway or self.gateway))) as g,
            httpx.AsyncClient(base_url="https://brain.invalid", trust_env=False,
                              transport=httpx.MockTransport(brain or self.brain)) as b,
        ):
            services = Services(Gateway(g, approval_token=approval_token), ombre or Ombre(b), "测试人设。", model,
                                export_delay=delay, recall_timeout=timeout, **options)
            app = create_app(self.path, {"device1": "phone", "device2": "telegram-sim"},
                             services=services, life_binding=life_binding)
            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://local",
                                 headers={"Authorization": "Bearer device1"}) as client,
            ):
                self.client = client
                yield client

    async def send(self, text, key="1", device=1):
        response = await self.client.post(
            "/v1/messages", json={"client_message_id": key, "content": text},
            headers={"Authorization": f"Bearer device{device}"},
        )
        response.raise_for_status()
        return response.json()["turn_id"]

    async def wait(self, turn, state="completed", *, memory=None, billing=None):
        path = "/v1/turns/" + turn
        async with asyncio.timeout(4):
            while True:
                info = (await self.client.get(path)).raise_for_status().json()
                activity = (await self.client.get(path + "/activity")).raise_for_status().json()
                usage = activity["usage"]
                if (info["state"] == state
                        and (not memory or (activity["memory"] or {}).get("state") == memory)
                        and (not billing or (usage and usage[0]["billing"] == billing))):
                    return activity
                await asyncio.sleep(0.01)


async def main():
    with TemporaryDirectory() as root:
        lab = Lab(Path(root) / "lab.db")
        async with lab.run() as client:
            for device, text in enumerate(["下午去面试", "结束啦"], 1):
                await lab.wait(await lab.send(text, device=device), memory="delivered")
            history = (await client.get("/v1/messages")).json()["messages"]
            for message in history:
                print(message["source"], message["content"])
            print(f"模拟推理 {len(lab.calls)} 次，模拟回执 {len(lab.receipts)} 条，"
                  f"记忆查询 {len(lab.queries)} 次，模拟投递 {len(lab.exports)} 次。")


async def rolling(model):
    with TemporaryDirectory() as root:
        lab = Lab(Path(root) / "lab.db")
        async with lab.run(summary=SummaryPolicy(model), delay=0) as client:
            totals = {}
            for i in range(15):
                turn = await lab.send(f"合成话题{i + 1:02}", key=str(i), device=1 + i % 2)
                activity = await lab.wait(turn, memory="delivered")
                for item in activity["usage"]:
                    key = item["purpose"], item["model"], item["unit"]
                    count, micros = totals.get(key, (0, 0))
                    totals[key] = count + 1, micros + item["amount_micros"]
            history = (await client.get("/v1/messages")).json()["messages"]
            print(f"15 轮离线对话，{len(history)} 条消息，{len(lab.exports)} 次模拟记忆投递。")
            for (purpose, name, unit), (count, micros) in totals.items():
                print(f"{purpose}  {name}  {count} 次  虚构金额 {micros / 1_000_000:.6f} {unit}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--summary", choices=["demo", "economy"], help="Synthetic summary model")
    args = parser.parse_args()
    asyncio.run(rolling(args.summary) if args.summary else main())
