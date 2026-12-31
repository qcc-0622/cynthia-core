"""Start the actual unprivileged upgrade entry twice against a synthetic loopback gateway."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread

import httpx

from deploy.systemd.check_trial import check
from gateway_lab.ledger import Ledger
from gateway_lab.rehearsal import require
from gateway_lab.snapshot import copy_pair
from .test_relay import seed, PHONE, MODEL, RATES


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass

    def do_GET(self):
        if self.headers.get("x-api-key") != "fake-key":
            self.send_error(401)
            return
        if self.path == "/v1/models":
            data = {"data":[{"id":"local::"+MODEL}]}
        elif self.path.startswith("/api/usage/daily?"):
            data = {"today":{}, "daily":[]}
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type","application/json")
        self.end_headers()
        self.wfile.write(json.dumps(data).encode())


def exercise(root, gateway_port):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        port = sock.getsockname()[1]
    state = root/"state"
    state.mkdir()
    seed(state, 3)
    Ledger(state/"inference.db")
    copy_pair(state, root/"backup")
    (root/"key").write_text("fake-key")
    (root/"persona").write_text("本地模拟人设")
    (root/"old").write_text(json.dumps(dict(chat="local::"+MODEL, phone_token=PHONE)))
    (root/"prices").write_text(json.dumps({"model_prices":[dict(RATES,model=MODEL,upstream="local")]}))
    env = dict(PYTHONPATH=str(Path(__file__).resolve().parents[1]), HOME=str(root),
               STATE_DIRECTORY=str(state), CYNTHIA_CONFIG=str(root/"new"),
               LUNE_PORT=str(port), LUNE_PERSONA=str(root/"persona"))
    cmd = [sys.executable,"-sB","-m"]
    subprocess.run([*cmd,"gateway_lab.relay_setup","--port",str(gateway_port),"--profile","old",
                    "--key-file","key","--prices","prices","--output","new"],check=True,cwd=root,env=env)
    require((root/"new").stat().st_mode & 0o077 == 0,"Config permissions")
    for _ in range(2):
        proc = subprocess.Popen([*cmd,"gateway_lab.relay"],env=env,cwd=root)
        try:
            with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False,
                              transport=httpx.HTTPTransport(retries=4,trust_env=False)) as client:
                check(client,PHONE,relay=True)
                page = client.get("/api/companion/v1/messages",headers={"Authorization":"Bearer "+PHONE})
                require(len(page.raise_for_status().json()["messages"])==6,"Trial history missing")
                require(client.get("/v1/models").status_code==404,"Unexpected proxy")
        finally:
            proc.terminate()
            proc.wait(timeout=12)
    print("PASS upgrade config, backup, private credential, history, process restart, owner-only report")


if __name__=="__main__":
    with TemporaryDirectory() as tmp, ThreadingHTTPServer(("127.0.0.1",0),Handler) as gateway:
        Thread(target=gateway.serve_forever,daemon=True).start()
        try:
            exercise(Path(tmp),gateway.server_port)
        finally:
            gateway.shutdown()
