"""Deterministic local HTTP image provider for subprocess workflow tests."""
from __future__ import annotations

import base64
import json
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


@contextmanager
def serve(fixture: Path):
    calls: list[dict] = []
    payload = base64.b64encode(Path(fixture).read_bytes()).decode("ascii")

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("content-length", "0"))
            calls.append(json.loads(self.rfile.read(length)))
            body = json.dumps({"data": [{"b64_json": payload}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/draw", calls
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
