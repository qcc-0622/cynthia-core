"""Run the Android JVM transport against an isolated, short-lived Core."""
import asyncio
import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from cynthia.api import create_app
from cynthia.delivery import publish
from cynthia.runtime import mock_model
from cynthia.voice import Recognizer
from tests.test_live import local_server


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


async def main():
    with tempfile.TemporaryDirectory() as tmp:
        app = create_app(Path(tmp) / "mock.sqlite3",
                         {"demo-phone": "phone", "demo-other": "other"}, life_binding="phone", model=example_model,
                         asr=Recognizer("mock","fixture",("audio/wav",),0,fake_asr))
        async with local_server(app) as server:
            runtime = app.state.runtime

            def welcome():
                with runtime.store._transaction(write=True) as db:
                    publish(runtime.store, db, "cynthia", "带件外套吧。")

            await runtime.write(welcome)
            env = dict(os.environ, CCR_LOOPBACK_PORT=str(server.base_url.port))
            gradle = await asyncio.create_subprocess_exec(
                "./gradlew", *sys.argv[1:], ":app:testDebugUnitTest",
                "--tests", "*LoopbackTest", cwd=HERE, env=env,
            )
            return await gradle.wait()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
