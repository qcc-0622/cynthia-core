"""Run the Android JVM transport against an isolated, short-lived Core."""
import asyncio
import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from cynthia.api import create_app
from tests.test_live import local_server


async def main():
    with tempfile.TemporaryDirectory() as tmp:
        app = create_app(Path(tmp) / "mock.sqlite3",
                         {"demo-phone": "phone", "demo-other": "other"}, life_binding="phone")
        async with local_server(app) as server:
            env = dict(os.environ, CCR_LOOPBACK_PORT=str(server.base_url.port))
            gradle = await asyncio.create_subprocess_exec(
                "./gradlew", *sys.argv[1:], ":app:testDebugUnitTest",
                "--tests", "*LoopbackTest", cwd=HERE, env=env,
            )
            return await gradle.wait()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
