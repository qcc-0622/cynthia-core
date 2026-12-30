"""Check the candidate location on loopback with synthetic HTTP and SSE. No live nginx config."""
import argparse
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import signal
import socket
import subprocess
from tempfile import TemporaryDirectory
from threading import Event, Thread
import time

import httpx


def check(ok):
    if not ok:
        raise RuntimeError("Unexpected proxy behavior")


class Upstream(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path != "/api/companion/v1/events?after=17" or self.headers.get("Authorization") != "Bearer test":
            self.send_error(401)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.write(b"data: first\n\n")
        self.wfile.flush()
        # Wait for the client to actually see the first frame before finishing the response.
        if self.server.seen.wait(5):
            self.wfile.write(b"data: last\n\n")


@contextmanager
def proxy(binary, temp, upstream):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    snippet = (Path(__file__).resolve().parents[1]/"deploy/systemd/nginx-location.conf").read_text()
    check(snippet.count("http://127.0.0.1:18765;") == 1)
    snippet = snippet.replace("127.0.0.1:18765", f"127.0.0.1:{upstream}")
    (temp/"nginx.conf").write_text("""
daemon off;
worker_processes 1;
error_log stderr;
pid nginx.pid;
events { worker_connections 64; }
http {
  access_log off;
  client_body_temp_path client;
  proxy_temp_path proxy;
  fastcgi_temp_path fastcgi;
  scgi_temp_path scgi;
  uwsgi_temp_path uwsgi;
  server {
    listen 127.0.0.1:PORT;
    location /api/ { return 204; }
    SNIPPET
  }
}
""".replace("PORT", str(port)).replace("SNIPPET", snippet))
    cmd = [binary, "-p", str(temp)+"/", "-e", "stderr", "-c", "nginx.conf"]
    subprocess.run([*cmd, "-t"], check=True)
    proc = subprocess.Popen(cmd)
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=7) as client:
            for _ in range(80):
                check(proc.poll() is None)
                try:
                    check(client.get("/api/legacy").status_code == 204)
                    break
                except httpx.ConnectError:
                    time.sleep(.05)
            else:
                raise TimeoutError("nginx did not start")
            yield client
    finally:
        proc.send_signal(signal.SIGQUIT)
        try:
            proc.wait(8)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("nginx")
    args = parser.parse_args()
    with TemporaryDirectory() as tmp, ThreadingHTTPServer(("127.0.0.1",0), Upstream) as server:
        server.seen = Event()
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            with proxy(args.nginx, Path(tmp), server.server_port) as client:
                path = "/api/companion/v1/events?after=17"
                check(client.get(path).status_code == 401)
                with client.stream("GET", path, headers={"Authorization":"Bearer test"}) as response:
                    lines = response.raise_for_status().iter_lines()
                    check(next(lines) == "data: first")
                    server.seen.set()
                    check("data: last" in lines)
        finally:
            server.shutdown()
            worker.join()
    print("PASS location selection, unchanged path and query, auth, incremental SSE")
