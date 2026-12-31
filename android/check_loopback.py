"""Run the Android JVM transport against an isolated, short-lived Core."""
import asyncio
import os
import sys
import tempfile
from pathlib import Path
from contextlib import asynccontextmanager

import httpx

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from cynthia.api import create_app
from cynthia.delivery import publish
from cynthia.runtime import mock_model
from cynthia.voice import Recognizer
from tests.test_live import local_server
from tests.tool_lab import TOKEN, ToolLab
from cynthia.tools import ASK, WEATHER
from cynthia.gateway import Gateway
from cynthia.integration import Services
from cynthia.ombre import Ombre


async def example_model(messages):
    if messages[-1]["content"] == "标签测试":
        for piece in ("<", "he", "art>窗边", "的花</he", "art>早安", "＜心", "声＞花开了＜/心声＞"):
            await asyncio.sleep(0.08)
            yield piece
        return
    async for piece in mock_model(messages):
        yield piece


async def fake_asr(raw, kind):
    assert raw.startswith(b"RIFF") and kind == "audio/wav"
    return "只存草稿", None


@asynccontextmanager
async def tool_server(tmp):
    class AskAfterWeather(ToolLab):
        async def infer(self, payload):
            result = await super().infer(payload)
            if result["tool"] and result["tool"]["name"] == ASK:
                self.steps = []
            return result

    lab = AskAfterWeather(tmp)
    lab.steps = [(WEATHER, {"city": "杭州"}), (ASK, {"question": "带哪把伞？", "options": ["黑色", "蓝色"]})]
    async with (
        httpx.AsyncClient(base_url="https://gateway.invalid", transport=httpx.ASGITransport(lab.service()),
                          headers={"Authorization": f"Bearer {TOKEN}"}) as gateway,
        httpx.AsyncClient(base_url="https://brain.invalid", transport=httpx.MockTransport(lab.brain)) as brain,
    ):
        services = Services(Gateway(gateway), Ombre(brain), "测试人设", "demo",
                            export_delay=None, tools=(WEATHER,), ask_user=True)
        app = create_app(lab.path, {"demo-phone": "phone"}, life_binding="phone", services=services)
        async with local_server(app) as server:
            yield server.base_url.port, lab


async def main():
    with tempfile.TemporaryDirectory() as tmp:
        app = create_app(Path(tmp) / "mock.sqlite3",
                         {"demo-phone": "phone", "demo-other": "other"}, life_binding="phone", model=example_model,
                         asr=Recognizer("mock","fixture",("audio/wav",),0,fake_asr))
        async with local_server(app) as server, tool_server(tmp) as (port, lab):
            runtime = app.state.runtime

            def welcome():
                with runtime.store._transaction(write=True) as db:
                    publish(runtime.store, db, "cynthia", "带件外套吧。")

            await runtime.write(welcome)
            env = dict(os.environ, CCR_LOOPBACK_PORT=str(server.base_url.port), CCR_TOOL_LOOPBACK_PORT=str(port))
            gradle = await asyncio.create_subprocess_exec(
                "./gradlew", *sys.argv[1:], ":app:testDebugUnitTest",
                "--tests", "*LoopbackTest", cwd=HERE, env=env,
            )
            code = await gradle.wait()
            if not code:
                assert lab.reads == [(WEATHER, {"city": "杭州"})]
                assert "主人选了 B（蓝色）" in str(lab.calls[-1]["messages"][-1])
            return code


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
