"""Synthetic model responses used by the gateway and companion tests."""

import asyncio
import json

from .tool_lab import ToolLab


CARE = dict(pleasure=-.3, arousal=.25, dominance=-.1, emotions={"担心": .45},
            drives={"care": .55}, worry="身体状况", space="keep")
HOME = dict(pleasure=.4, arousal=-.3, dominance=.1, emotions={"安心": .55},
            drives={}, worry="clear", space="release")


class MoodLab(ToolLab):
    def __init__(self, directory):
        super().__init__(directory)
        self.responses = []
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.release.set()

    async def infer(self, payload):
        raw = await super().infer(payload)
        if payload["purpose"] == "draft":
            raw["text"] = self.responses.pop(0)
        if payload["purpose"] in ("mood", "outreach"):
            self.started.set()
            await self.release.wait()
            response = self.responses.pop(0)
            raw["text"] = json.dumps(response, ensure_ascii=False)
            raw["receipt"].update(input=42, model=payload["model_ref"], amount_micros=7)
        return raw
