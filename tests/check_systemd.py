"""Exercise the actual systemd command without systemd or live network access."""
import json
import os
from pathlib import Path
from secrets import token_urlsafe
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time

import httpx

from gateway_lab.rehearsal import require

GUARD = """
import sys
def guard(event, args):
    if event in ("socket.connect", "socket.getaddrinfo", "socket.sendto"):
        raise RuntimeError("Outbound networking disabled in service test")
    if event == "socket.bind" and args[1] != ("127.0.0.1", PORT):
        raise RuntimeError("Not the expected test listener")
sys.addaudithook(guard)
"""


def run(root, source):
    core = Path(__file__).resolve().parents[1]
    host, state = root/"host", root/"state"
    state.mkdir()
    for path in (source/"gateway").rglob("*.py"):
        require(path.is_file() and not path.is_symlink(), "Expected a regular source file")
        dest = host/path.relative_to(source)
        dest.parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(path,dest)
    (host/"gateway/static").mkdir(exist_ok=True)
    (host/"data").mkdir()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        port = sock.getsockname()[1]
    (root/"sitecustomize.py").write_text(GUARD.replace("PORT",str(port)))
    phone = token_urlsafe()
    (root/"profile.txt").write_text("Synthetic test profile.")
    (root/"config.json").write_text(json.dumps(dict(phone_token=phone, brain_token=token_urlsafe(),
        brain_url="https://brain.invalid", directory=str(state), persona_file=str(root/"profile.txt"),
        chat="local::fixture")))
    env = dict(HOME=str(root), PYTHONPATH=os.pathsep.join((str(root),str(core))),
               STATE_DIRECTORY=str(state), CYNTHIA_CONFIG=str(root/"config.json"), LUNE_PORT=str(port),
               GATEWAY_API_KEY=token_urlsafe(), ADMIN_PASSWORD=token_urlsafe(),
               ADMIN_SECRET_KEY=token_urlsafe(), KEEPALIVE_ENABLED="false")
    init = """
from gateway import upstream, settings
upstream.save_upstreams([upstream.Upstream(name="local",api_format="openai",api_key="fixture",
    base_url="https://local.invalid/v1",default_model="fixture")])
settings.update_settings(model_prices=[dict(model="fixture",upstream="local",
    input=0,output=0,cache_read=0,cache_write=0)])
"""
    command = [sys.executable, "-sB"]
    subprocess.run([*command,"-c",init],cwd=host,env=env,check=True)
    for _ in range(2):
        proc = subprocess.Popen([*command,"-m","gateway_lab.systemd_entry"], cwd=host, env=env)
        try:
            with httpx.Client(base_url=f"http://127.0.0.1:{port}",trust_env=False,timeout=2) as client:
                deadline = time.monotonic()+20
                while True:
                    require(proc.poll() is None, "Server exited early")
                    require(time.monotonic()<deadline, "Service did not become ready")
                    try:
                        result = client.get("/health")
                    except httpx.ConnectError:
                        time.sleep(.1)
                        continue
                    result.raise_for_status()
                    break
                url = "/api/companion/v1/messages"
                require(client.get(url).status_code==401, "Missing device authentication")
                response = client.get(url, headers={"Authorization":"Bearer "+phone})
                require(response.raise_for_status().json()["messages"]==[], "Unexpected history")
                require((state/"core.db").exists() and (state/"inference.db").exists(), "Missing state")
        finally:
            proc.terminate()
            try:
                proc.wait(12)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                raise
        require(proc.returncode in (0, -signal.SIGTERM), "Failed to stop")
    print("PASS isolated systemd entry, legacy health, device auth, SIGTERM and restart")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Pass the trusted Gateway source directory")
    with tempfile.TemporaryDirectory() as tmp:
        run(Path(tmp).resolve(), Path(sys.argv[1]).resolve(strict=True))
