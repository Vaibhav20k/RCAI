"""SDK tests (REAL-LOCAL: real HTTP to a capture server in this process)."""
import json
import logging
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "sdk" / "python"))
from rcai_logging import RCAIHandler  # noqa: E402


@pytest.fixture
def capture():
    got = []

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            got.append((self.path, self.headers.get("X-RCAI-Ingest-Token"), json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            self.send_response(202)
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *a):
            pass
    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}", got
    srv.shutdown()


def test_python_handler_batches_with_token_and_exception(capture):
    url, got = capture
    lg = logging.getLogger("sdk-test")
    h = RCAIHandler(url, "tok-1", "shop-api", version="2.0.0", flush_interval=0.2)
    lg.addHandler(h)
    try:
        raise KeyError("x")
    except KeyError:
        lg.error("order failed", exc_info=True, extra={"trace_id": "abc"})
    for _ in range(50):
        if got:
            break
        time.sleep(0.1)
    h.close()
    path, token, body = got[0]
    rec = body["logs"][0]
    assert path == "/api/v1/ingest/logs" and token == "tok-1"
    assert rec["service"] == "shop-api" and rec["trace_id"] == "abc" and "KeyError" in rec["exception"] and rec["version"] == "2.0.0"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_node_logger_posts_batch(capture):
    url, got = capture
    js = f"""
    const {{ RCAILogger }} = require({json.dumps(str(ROOT / 'sdk' / 'node' / 'rcai-logger.js'))});
    const log = new RCAILogger({{ baseUrl: {json.dumps(url)}, token: "tok-2", service: "web" }});
    log.error("payment failed", {{ trace_id: "t9", err: new Error("boom") }});
    log.close().then(() => console.log("done"));
    """
    out = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    _, token, body = got[0]
    assert token == "tok-2" and body["logs"][0]["exception"] == "Error: boom" and body["logs"][0]["trace_id"] == "t9"
