"""Loopback-only dashboard. Only allowlisted assets and aggregate snapshots can be served."""

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import msvcrt
import subprocess
import sys
import threading
import traceback
from urllib.parse import urlsplit

from dashboard import CUTOFF, PRIVATE, ROOT
from settings import get_port

ASSETS = {"/": "index.html", "/app.js": "app.js", "/style.css": "style.css"}
SNAPS = {"/data.json": "dashboard.json", "/latest.json": "latest-dashboard.json"}
state = {"state": "idle"}
status_lock = threading.Lock()


@contextmanager
def updater_lock():
    with (PRIVATE / "update.lock").open("a+b") as stream:
        if stream.tell() == 0:
            stream.write(b"1")
            stream.flush()
        stream.seek(0)
        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        try:
            yield
        finally:
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


def run_update(latest):
    try:
        with updater_lock():
            args = [sys.executable, str(ROOT / "dashboard.py")]
            if latest:
                stamp = datetime.now(timezone.utc).isoformat()
                args += [
                    "--cutoff",
                    stamp,
                    "--db",
                    str(PRIVATE / "latest-usage.sqlite3"),
                    "--out",
                    str(PRIVATE / "latest-dashboard.json"),
                ]
            else:
                args += ["--cutoff", CUTOFF]
            with (PRIVATE / "update-errors.log").open("a", encoding="utf-8") as log:
                subprocess.run(
                    args, cwd=ROOT, stdout=subprocess.DEVNULL, stderr=log, check=True
                )
        result = {"state": "done"}
    except Exception:
        with (PRIVATE / "update-errors.log").open("a", encoding="utf-8") as stream:
            traceback.print_exc(file=stream)
        result = {
            "state": "failed",
            "message": "更新未完成；上个看板快照仍可使用。详细原因见本机 .private/update-errors.log。",
        }
    with status_lock:
        state.clear()
        state.update(result)


class Handler(BaseHTTPRequestHandler):
    server_version = "UsageAnalytics"

    def local(self):
        allowed = {
            f"127.0.0.1:{self.server.server_port}",
            f"localhost:{self.server.server_port}",
        }
        return self.headers.get("Host", "") in allowed

    def send_bytes(self, code, data, content_type):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; connect-src 'self'; img-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'",
        )
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def obj(self, code, obj):
        self.send_bytes(
            code,
            json.dumps(obj, ensure_ascii=False).encode(),
            "application/json; charset=utf-8",
        )

    def do_GET(self):
        if not self.local():
            return self.obj(403, {"error": "loopback Host required"})
        path = urlsplit(self.path).path
        if path == "/api/status":
            with status_lock:
                return self.obj(200, dict(state))
        if path == "/health":
            return self.obj(
                200,
                {
                    "app": "chatgpt-usage-analytics",
                    "ready": (PRIVATE / "dashboard.json").is_file(),
                },
            )
        if path in ASSETS:
            file = ROOT / "site/public" / ASSETS[path]
        elif path in SNAPS:
            file = PRIVATE / SNAPS[path]
        else:
            return self.obj(404, {"error": "unknown route"})
        try:
            data = file.read_bytes()
        except FileNotFoundError:
            return self.obj(404, {"error": "snapshot unavailable"})
        types = {
            ".js": "text/javascript",
            ".css": "text/css",
            ".html": "text/html",
            ".json": "application/json",
        }
        self.send_bytes(200, data, types[file.suffix] + "; charset=utf-8")

    do_HEAD = do_GET

    def do_POST(self):
        origin = self.headers.get("Origin")
        if (
            not self.local()
            or (origin is not None and origin != "http://" + self.headers["Host"])
            or self.headers.get("X-Usage-Audit") != "refresh"
        ):
            return self.obj(403, {"error": "same-origin update required"})
        if self.path not in ("/api/refresh", "/api/refresh-latest"):
            return self.obj(404, {"error": "unknown route"})
        with status_lock:
            if state["state"] == "running":
                return self.obj(409, {"state": "running"})
            state.clear()
            state["state"] = "running"
        threading.Thread(
            target=run_update, args=(self.path.endswith("-latest"),), daemon=True
        ).start()
        self.obj(202, {"state": "running"})

    def log_message(self, fmt, *args):
        pass


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--port", type=int, default=get_port())
    opts = cli.parse_args()
    PRIVATE.mkdir(exist_ok=True)
    with ThreadingHTTPServer(("127.0.0.1", opts.port), Handler) as server:
        print(f"http://127.0.0.1:{opts.port}/", flush=True)
        server.serve_forever()
