"""Drill for checks/local-engine-probe.py: a silent, refused or broken local route goes RED or UNKNOWN; a live one GREEN.

The unit state and the GPU lease are replaced so the drill needs no systemd and no GPU.
"""
from __future__ import annotations

import importlib.util
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

CHECK = Path(__file__).resolve().parent.parent / "checks" / "local-engine-probe.py"


@pytest.fixture()
def probe_module():
    spec = importlib.util.spec_from_file_location("local_engine_probe", CHECK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.unit_state = lambda unit: ("active", "success")
    return module


def serve(handler_body, delay: float = 0.0):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            import time
            time.sleep(delay)
            payload = handler_body.encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


def url_of(server) -> str:
    return f"http://127.0.0.1:{server.server_address[1]}/v1/chat/completions"


GOOD = json.dumps({"choices": [{"message": {"role": "assistant", "content": "ok"}}]})


def test_live_completion_is_green(probe_module):
    server = serve(GOOD)
    try:
        code, detail = probe_module.probe(url_of(server), "nanbeige-4.3-3b", 5.0)
    finally:
        server.shutdown()
    assert code == 0, detail


def test_silent_route_is_red_within_the_deadline(probe_module):
    server = serve(GOOD, delay=3.0)
    try:
        code, detail = probe_module.probe(url_of(server), "nanbeige-4.3-3b", 0.5)
    finally:
        server.shutdown()
    assert code == 2, detail
    assert "no answer" in detail


def test_refused_route_is_red(probe_module):
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    code, detail = probe_module.probe(f"http://127.0.0.1:{port}/v1/chat/completions", "m", 2.0)
    assert code == 2, detail


def test_non_chat_body_is_unknown(probe_module):
    server = serve(json.dumps({"status": "ok"}))
    try:
        code, detail = probe_module.probe(url_of(server), "m", 5.0)
    finally:
        server.shutdown()
    assert code == 3, detail


def test_failed_unit_is_red_without_a_completion(probe_module, monkeypatch):
    monkeypatch.setattr(probe_module, "unit_state", lambda unit: ("failed", "exit-code"))
    assert probe_module.main(["--url", "http://127.0.0.1:9/x", "--no-magnitude"]) == 2


def test_unit_stopped_for_the_gpu_lease_is_green(probe_module, monkeypatch):
    monkeypatch.setattr(probe_module, "unit_state", lambda unit: ("inactive", "success"))
    monkeypatch.setattr(probe_module, "leased_away",
                        lambda: (True, "inkling-server=inactive nanbeige-server=inactive"))
    assert probe_module.main(["--no-magnitude"]) == 0


def test_stopped_unit_without_a_lease_is_red(probe_module, monkeypatch):
    monkeypatch.setattr(probe_module, "unit_state", lambda unit: ("inactive", "success"))
    monkeypatch.setattr(probe_module, "leased_away", lambda: (False, "nanbeige-server=inactive"))
    assert probe_module.main(["--no-magnitude"]) == 2


def test_magnitude_stopped_or_leased_is_green(probe_module, monkeypatch):
    monkeypatch.setattr(probe_module, "unit_state", lambda unit: ("inactive", "success"))
    assert probe_module.magnitude_verdict("http://127.0.0.1:9/health", 2.0)[0] == 0


def test_magnitude_active_with_ready_health_is_green(probe_module, monkeypatch):
    class Health(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            payload = b'{"state": {"_tag": "Ready"}}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Health)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(probe_module, "unit_state", lambda unit: ("active", "success"))
    try:
        code, line = probe_module.magnitude_verdict(f"http://127.0.0.1:{server.server_address[1]}/health", 5.0)
    finally:
        server.shutdown()
    assert code == 0 and "state=Ready" in line


def test_magnitude_active_but_unreachable_health_is_red(probe_module, monkeypatch):
    monkeypatch.setattr(probe_module, "unit_state", lambda unit: ("active", "success"))
    code, line = probe_module.magnitude_verdict("http://127.0.0.1:9/health", 2.0)
    assert code == 2 and line.startswith("RED magnitude-server.service active")


def test_magnitude_failed_unit_is_red(probe_module, monkeypatch):
    monkeypatch.setattr(probe_module, "unit_state", lambda unit: ("failed", "exit-code"))
    assert probe_module.magnitude_verdict("http://127.0.0.1:9/health", 2.0)[0] == 2
