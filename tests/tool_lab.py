"""Run one synthetic question through two ASGI apps and two separate databases."""

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory

from cynthia.tools import CALENDAR, NAMES, WEATHER
from gateway_lab.app import create_gateway
from .lab import Lab

TOKEN = "internal-test-only"
QUESTION = "明天在杭州有什么安排？出门需要带伞吗？"
ANSWER = "明天下午三点去看展，杭州有雨，记得带伞。"


class ToolLab(Lab):
    def __init__(self, directory):
        super().__init__(Path(directory) / "core.db")
        self.ledger = Path(directory) / "gateway.db"
        self.reads = []
        self.steps = [(WEATHER, {"city": "杭州"}), (CALENDAR, {"day": "2026-12-29"})]

    async def weather(self, args):
        self.reads.append((WEATHER, args))
        return "模拟预报原文：有雨"

    async def calendar(self, args):
        self.reads.append((CALENDAR, args))
        return "模拟日历原文：15:00 看展"

    async def infer(self, payload):
        self.calls.append(payload)
        attempt = payload["attempt_id"]
        step = sum(block["type"] == "tool_result"
                   for msg in payload["messages"] for block in msg["content"])
        summary = payload["purpose"] == "summary"
        tool = None
        if not summary and payload["tool_names"] and step < len(self.steps):
            name, args = self.steps[step]
            tool = {"name": name, "args": args, "call_id": f"id-{step}", "attempt_id": attempt}
        receipt = {"attempt_id": attempt, "model": "fixture-1", "upstream": "local",
                   "stop": "tool_use" if tool else "end_turn", "billing": "settled",
                   "unit": "CNY", "input": 100, "output": 10, "cache_read": 0,
                   "cache_write": 0, "amount_micros": 300}
        return {"receipt": receipt, "text": "合成摘要" if summary else
                ("模拟中间步骤" if tool else ANSWER), "tool": tool}

    def service(self):
        return create_gateway(self.ledger, token=TOKEN, infer=self.infer,
                              models={"chat": ["demo"], "summary": ["summary-pool"],
                                      "mood": ["demo", "economy"], "outreach": ["economy", "demo"],
                                      "draft": ["demo"]},
                              draft_providers={"demo": self.infer},
                              outreach_providers={"demo": self.infer, "economy": self.infer},
                              mood_providers={"demo": self.infer, "economy": self.infer},
                              readers={CALENDAR: self.calendar, WEATHER: self.weather})

    def session(self, **options):
        return self.run(token=TOKEN, tools=NAMES, internal=self.service(), **options)


async def main():
    with TemporaryDirectory() as root:
        lab = ToolLab(root)
        async with lab.session() as client:
            turn = await lab.send(QUESTION)
            activity = await lab.wait(turn, memory="delivered")
            messages = (await client.get("/v1/messages")).json()["messages"]
            for item in messages:
                print(item["source"], item["content"])
            for tool in activity["tools"]:
                print(tool["name"], tool["state"])
            print(f"{len(messages)} 条消息，{len(activity['usage'])} 次模拟推理，"
                  f"{len(lab.queries)} 次模拟召回，{len(lab.exports)} 次模拟记忆提交。")


if __name__ == "__main__":
    asyncio.run(main())
