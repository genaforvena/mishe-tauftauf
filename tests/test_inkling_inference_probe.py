"""Drill for checks/inkling-inference-probe.py: a silent or failing local route goes RED, a live answer GREEN.

Uses loopback servers the test owns, so no live Inkling route is touched.
"""
from __future__ import annotations

import importlib.util
import json
import os
import socket
import time
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace

CHECK = Path(__file__).resolve().parent.parent / "checks" / "inkling-inference-probe.py"
# Keep the live server log out of the drills: the probe reads it for prefill progress.
os.environ["INKLING_SERVER_LOG"] = "/nonexistent/inkling-drill-server.log"
# The real check also reads the unit's ExecStart file; drills must not inherit the host's copy.
os.environ["INKLING_LIVE_PROXY"] = "/nonexistent/inkling-drill-proxy.py"


def _load():
    spec = importlib.util.spec_from_file_location("inkling_inference_probe", CHECK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _Answer(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802 - stdlib naming
        self.rfile.read(int(self.headers.get("content-length", 0)))
        body = json.dumps({"choices": [{"index": 0, "message": {"role": "assistant", "content": "pong"}}]}).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def _serve(handler):
    server = HTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def test_live_answer_is_green():
    check = _load()
    server = _serve(_Answer)
    try:
        verdict, detail = check.probe(f"http://127.0.0.1:{server.server_port}/v1/chat/completions", "m", 5.0, None)
    finally:
        server.shutdown()
        server.server_close()
    assert verdict == "GREEN", detail


def test_silent_route_is_red_within_the_deadline():
    # A listening socket that never reads or answers stands in for a route that accepts and then stalls.
    check = _load()
    silent = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    silent.bind(("127.0.0.1", 0))
    silent.listen(1)
    try:
        verdict, detail = check.probe(f"http://127.0.0.1:{silent.getsockname()[1]}/v1/chat/completions", "m", 1.0, None)
    finally:
        silent.close()
    assert verdict == "RED", detail
    assert "silent" in detail


def test_refused_connection_is_red():
    check = _load()
    probe_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe_sock.bind(("127.0.0.1", 0))
    port = probe_sock.getsockname()[1]
    probe_sock.close()  # nothing listens on this port now
    verdict, detail = check.probe(f"http://127.0.0.1:{port}/v1/chat/completions", "m", 2.0, None)
    assert verdict == "RED", detail


def test_http_error_is_red():
    class Broken(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            self.send_response(500)
            self.send_header("content-length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    check = _load()
    server = _serve(Broken)
    try:
        verdict, detail = check.probe(f"http://127.0.0.1:{server.server_port}/v1/chat/completions", "m", 5.0, None)
    finally:
        server.shutdown()
        server.server_close()
    assert verdict == "RED" and "500" in detail, detail


def test_a_crashing_installed_shim_is_red_before_any_completion(tmp_path, monkeypatch):
    """The 2026-11-29 review found a TypeError in the pinned shim that this probe never exercised."""
    check = _load()
    broken = tmp_path / "inkling_proxy.py"
    broken.write_text("def parse_calls(text, tool_names):\n    return text, sorted(tool_names, key=len)\n")
    monkeypatch.setattr(check, "PROXY_SOURCE", str(broken))
    posts = []

    class Route(_Answer):
        def do_POST(self):  # noqa: N802 - stdlib naming
            posts.append(1)
            super().do_POST()

    server = _serve(Route)
    try:
        verdict, detail = check.probe(f"http://127.0.0.1:{server.server_port}/v1/chat/completions",
                                      check.DEFAULT_MODEL, 5, None)
    finally:
        server.shutdown()
        server.server_close()
    assert verdict == "RED" and "nameless" in detail, detail
    assert posts == [], "a known-broken shim must not spend a completion before reporting RED"


def test_a_hanging_shim_import_is_unknown_within_the_five_second_bound(tmp_path, monkeypatch):
    """Review of release 89c1d33: shim_guard's docstring promised a 5 s bound but loaded in-process."""
    check = _load()
    hung = tmp_path / "inkling_proxy.py"
    hung.write_text("import time\ntime.sleep(60)\ndef parse_calls(text, tool_names):\n    return text, []\n")
    monkeypatch.setattr(check, "PROXY_SOURCE", str(hung))
    started = time.monotonic()
    verdict, detail = check.shim_guard()
    elapsed = time.monotonic() - started
    assert verdict == "UNKNOWN" and "exceeded" in detail, detail
    assert elapsed < check.SHIM_GUARD_TIMEOUT_S + 3, elapsed


def test_a_crashing_running_shim_is_red_even_when_the_tracked_shim_is_fixed(tmp_path, monkeypatch):
    """The unit runs /var/tmp/inkling2/proxy.py, not the release's tools/inkling_proxy.py."""
    check = _load()
    broken = tmp_path / "running_proxy.py"
    broken.write_text("def parse_calls(text, tool_names):\n    return text, sorted(tool_names, key=len)\n")
    monkeypatch.setattr(check, "LIVE_PROXY", str(broken))
    posts = []

    class Route(_Answer):
        def do_POST(self):  # noqa: N802 - stdlib naming
            posts.append(1)
            super().do_POST()

    server = _serve(Route)
    try:
        verdict, detail = check.probe(f"http://127.0.0.1:{server.server_port}/v1/chat/completions",
                                      check.DEFAULT_MODEL, 5, None)
    finally:
        server.shutdown()
        server.server_close()
    assert verdict == "RED" and "nameless" in detail, detail
    assert posts == [], "a known-broken running shim must be reported without a completion"


def test_execstart_cutover_is_followed_while_the_stale_copy_stays_broken(tmp_path, monkeypatch):
    """DM 306455: after a pinned cutover, judge ExecStart and not the leftover /var/tmp shim."""
    check = _load()
    pinned = tmp_path / "pinned_proxy.py"
    pinned.write_text("def parse_calls(text, tool_names):\n    return text, []\n")
    stale = tmp_path / "proxy.py"
    stale.write_text("def parse_calls(text, tool_names):\n    return text, sorted(tool_names, key=len)\n")

    monkeypatch.delenv("INKLING_LIVE_PROXY", raising=False)
    started = time.time() - 600
    os.utime(pinned, (started - 10, started - 10))
    shown = (f"ExecStart={{ path=/usr/bin/python3 ; argv[]=/usr/bin/python3 -I {pinned} ; "
             f"ignore_errors=no }}\nMainPID={os.getpid()}\n")
    monkeypatch.setattr(check.subprocess, "run",
                        lambda *a, **kw: SimpleNamespace(stdout=shown, returncode=0))
    monkeypatch.setattr(check, "process_started", lambda pid: started)
    path, resolved = check.resolve_live_proxy()
    assert path == str(pinned) and resolved == started
    monkeypatch.setattr(check, "LIVE_PROXY", path)
    monkeypatch.setattr(check, "LIVE_PROXY_STARTED", started)

    posts = []

    class Route(_Answer):
        def do_POST(self):  # noqa: N802 - stdlib naming
            posts.append(1)
            super().do_POST()

    server = _serve(Route)
    try:
        verdict, detail = check.probe(f"http://127.0.0.1:{server.server_port}/v1/chat/completions",
                                      check.DEFAULT_MODEL, 5, None)
    finally:
        server.shutdown()
        server.server_close()
    assert verdict == "GREEN", detail
    assert len(posts) == 1, "a healthy pinned shim must not be judged by the stale broken copy"


def test_no_execstart_read_falls_back_to_the_legacy_path(monkeypatch):
    check = _load()
    monkeypatch.delenv("INKLING_LIVE_PROXY", raising=False)

    def refuse(*args, **kwargs):
        raise OSError("systemctl unavailable")

    monkeypatch.setattr(check.subprocess, "run", refuse)
    assert check.resolve_live_proxy_path() == "/var/tmp/inkling2/proxy.py"


def test_a_dead_main_pid_leaves_the_process_start_unknown(monkeypatch):
    """No running process means no claim about which bytes it loaded: UNKNOWN, not stale.

    A promotion repoints the symlink and the unit keeps running; a stopped unit has no start time to
    compare the shim against, and that is undecidable rather than a fault.
    """
    check = _load()
    monkeypatch.delenv("INKLING_LIVE_PROXY", raising=False)
    shown = "ExecStart={ path=/usr/bin/python3 ; argv[]=/usr/bin/python3 -I /shim.py }}\nMainPID=0\n"
    monkeypatch.setattr(check.subprocess, "run",
                        lambda *a, **kw: SimpleNamespace(stdout=shown, returncode=0))
    assert check.resolve_live_proxy()[1] is None
    assert check.process_started("") is None
    assert check.process_started("not-a-pid") is None


def test_a_shim_written_after_start_is_red_without_a_completion(tmp_path, monkeypatch):
    """A shim rewritten in place after the process started leaves older code running: not GREEN."""
    shim = tmp_path / "proxy.py"
    shim.write_text("def parse_calls(text, tool_names):\n    return text, []\n")
    monkeypatch.setenv("INKLING_LIVE_PROXY", str(shim))
    monkeypatch.setenv("INKLING_PROXY_STARTED", str(time.time() - 60))
    check = _load()
    verdict, detail = check.probe("http://127.0.0.1:1/v1/chat/completions", check.DEFAULT_MODEL, 1, None)
    assert verdict == "RED" and "restart the unit" in detail, detail


def test_a_promoted_symlink_swaps_bytes_without_pausing_running_code(tmp_path, monkeypatch):
    """A promotion after the process started makes the file newer without rewriting running code.

    Evidence 2026-11-30 14:02Z: inkling-inference-probe read RED, "shim at .../runtime/current/tools/
    inkling_proxy.py written 8895s after the proxy started", while the unit's ExecStart and its process
    were both healthy; the promotion at 13:51:48Z came 8883 s after the unit's 11:23:34Z start. A drill
    that writes the file before the fake start never exercises that ordering.
    """
    old = tmp_path / "release-old"
    old.mkdir()
    shim = old / "proxy.py"
    shim.write_text("def parse_calls(text, tool_names):\n    return text, []\n")
    started = time.time() - 600
    os.utime(shim, (started - 10, started - 10))
    link = tmp_path / "current"
    link.symlink_to(old, target_is_directory=True)

    new = tmp_path / "release-new"
    new.mkdir()
    promoted = new / "proxy.py"
    promoted.write_text("def parse_calls(text, tool_names):\n    return text, []\n")
    staged = tmp_path / "current.next"
    staged.symlink_to(new, target_is_directory=True)
    os.replace(staged, link)
    assert promoted.stat().st_mtime > started + 5
    assert link.lstat().st_mtime > started + 5

    monkeypatch.setenv("INKLING_LIVE_PROXY", str(link / "proxy.py"))
    monkeypatch.setenv("INKLING_PROXY_STARTED", str(started))
    check = _load()
    server = _serve(_Answer)
    try:
        verdict, detail = check.probe(f"http://127.0.0.1:{server.server_port}/v1/chat/completions",
                                      check.DEFAULT_MODEL, 5, None)
    finally:
        server.shutdown()
        server.server_close()
    assert verdict == "GREEN", detail

def test_a_rewrite_after_a_promotion_is_red(tmp_path):
    """A promoted file rewritten in place later leaves stale running code, despite the repoint."""
    old = tmp_path / "release-old"
    old.mkdir()
    (old / "proxy.py").write_text("x = 1\n")
    new = tmp_path / "release-new"
    new.mkdir()
    shim = new / "proxy.py"
    shim.write_text("x = 1\n")
    started = time.time() - 600
    os.utime(shim, (started + 10, started + 10))
    link = tmp_path / "current"
    link.symlink_to(old, target_is_directory=True)
    staged = tmp_path / "current.next"
    staged.symlink_to(new, target_is_directory=True)
    os.replace(staged, link)
    assert link.lstat().st_mtime > shim.stat().st_mtime
    check = _load()
    assert check.shim_freshness(str(link / "proxy.py"), started) is None

    shim.write_text("x = 2\n")
    after_repoint = link.lstat().st_mtime + 10
    os.utime(shim, (after_repoint, after_repoint))
    assert shim.stat().st_mtime > link.lstat().st_mtime
    verdict, detail = check.shim_freshness(str(link / "proxy.py"), started)
    assert verdict == "RED" and "restart the unit" in detail, detail


def test_an_in_place_rewrite_through_a_stable_symlink_is_red(tmp_path, monkeypatch):
    """A stable link means the path the unit imported was rewritten: its running bytes are stale."""
    release = tmp_path / "release"
    release.mkdir()
    shim = release / "proxy.py"
    shim.write_text("def parse_calls(text, tool_names):\n    return text, []\n")
    link = tmp_path / "stable"
    link.symlink_to(release, target_is_directory=True)
    started = time.time()
    os.utime(shim, (started + 10, started + 10))
    assert link.lstat().st_mtime <= started

    monkeypatch.setenv("INKLING_LIVE_PROXY", str(link / "proxy.py"))
    monkeypatch.setenv("INKLING_PROXY_STARTED", str(started))
    check = _load()
    verdict, detail = check.probe("http://127.0.0.1:1/v1/chat/completions", check.DEFAULT_MODEL, 1, None)
    assert verdict == "RED" and "restart the unit" in detail, detail


def test_unverifiable_running_bytes_are_unknown(tmp_path, monkeypatch):
    """No start time means no claim about the bytes the process loaded."""
    shim = tmp_path / "proxy.py"
    shim.write_text("def parse_calls(text, tool_names):\n    return text, []\n")
    monkeypatch.setenv("INKLING_LIVE_PROXY", str(shim))
    monkeypatch.delenv("INKLING_PROXY_STARTED", raising=False)
    check = _load()
    verdict, detail = check.probe("http://127.0.0.1:1/v1/chat/completions", check.DEFAULT_MODEL, 1, None)
    assert verdict == "UNKNOWN" and "unverified" in detail, detail


def test_a_shim_older_than_the_unit_start_reaches_the_route(tmp_path, monkeypatch):
    """A clean, written-before-start shim must not be called stale before the route is judged."""
    shim = tmp_path / "proxy.py"
    shim.write_text("def parse_calls(text, tool_names):\n    return text, []\n")
    started = time.time() - 60
    os.utime(shim, (started - 10, started - 10))
    monkeypatch.setenv("INKLING_LIVE_PROXY", str(shim))
    monkeypatch.setenv("INKLING_PROXY_STARTED", str(started))
    check = _load()
    server = _serve(_Answer)
    try:
        verdict, detail = check.probe(f"http://127.0.0.1:{server.server_port}/v1/chat/completions",
                                      check.DEFAULT_MODEL, 5, None)
    finally:
        server.shutdown()
        server.server_close()
    assert verdict == "GREEN", detail


def test_non_completion_body_is_unknown():
    class Odd(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            body = b"<html>proxy login</html>"
            self.send_response(200)
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    check = _load()
    server = _serve(Odd)
    try:
        verdict, detail = check.probe(f"http://127.0.0.1:{server.server_port}/v1/chat/completions", "m", 5.0, None)
    finally:
        server.shutdown()
        server.server_close()
    assert verdict == "UNKNOWN", detail


def test_exit_codes_match_duty_registration():
    check = _load()
    assert check.main(["--url", "http://127.0.0.1:1/v1/chat/completions", "--deadline", "1"]) == 2


def _activity_server(reading, pinged):
    class Route(_Answer):
        def do_GET(self):  # noqa: N802
            body = json.dumps(reading).encode()
            self.send_response(200 if reading is not None else 404)
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):  # noqa: N802
            pinged.append(1)
            super().do_POST()

    return _serve(Route)


def _judge(reading):
    check, pinged = _load(), []
    server = _activity_server(reading, pinged)
    try:
        verdict, detail = check.probe(f"http://127.0.0.1:{server.server_port}/v1/chat/completions", "m", 5.0, None)
    finally:
        server.shutdown()
        server.server_close()
    return verdict, detail, bool(pinged)


def test_a_route_busy_and_producing_is_green_without_a_ping():
    """The route serves one request at a time: a ping during a wake waits behind it and misses its deadline."""
    verdict, detail, pinged = _judge({"busy": True, "quiet_s": 40.0, "since_agent_reply_s": 900.0})
    assert (verdict, pinged) == ("GREEN", False), detail


def test_a_route_busy_and_silent_too_long_is_red():
    verdict, detail, pinged = _judge({"busy": True, "quiet_s": 200.0, "since_agent_reply_s": 900.0})
    assert (verdict, pinged) == ("RED", False) and "silent" in detail, detail


def test_a_busy_silent_route_whose_server_still_logs_progress_is_green(tmp_path):
    """A long prefill (18k+ tokens) is silent at the proxy for 400 s while the server logs its progress."""
    module = _load()
    log = tmp_path / "server.log"
    log.write_text("prefill->decode: released 360 MiB\n")
    module.SERVER_LOG = str(log)
    server = _activity_server({"busy": True, "quiet_s": 400.0, "since_agent_reply_s": 900.0}, [])
    try:
        url = f"http://127.0.0.1:{server.server_port}/v1/chat/completions"
        verdict, detail = module.from_activity(url, 20.0)
        assert verdict == "GREEN" and "prefill" in detail, detail
        old = time.time() - 600
        os.utime(log, (old, old))
        verdict, detail = module.from_activity(url, 20.0)
        assert verdict == "RED" and "silent" in detail, detail
    finally:
        server.shutdown()


def test_a_recent_agent_reply_is_evidence_and_the_cached_context_is_left_alone():
    """A ping between a wake's turns evicts its cached context (about 80 s per turn at 70k tokens, 2026-11-27)."""
    verdict, detail, pinged = _judge({"busy": False, "quiet_s": None, "since_agent_reply_s": 300.0})
    assert (verdict, pinged) == ("GREEN", False), detail


def test_an_idle_route_is_still_pinged():
    for reading in ({"busy": False, "quiet_s": None, "since_agent_reply_s": 1200.0},
                    {"busy": False, "quiet_s": None, "since_agent_reply_s": None}, {"unexpected": 1}, None):
        verdict, detail, pinged = _judge(reading)
        assert (verdict, pinged) == ("GREEN", True), (reading, detail)


def _proxy_stub(reading):
    """A proxy stub: /activity returns the reading; any completion counts as a ping and fails the test."""
    pings = []

    class Proxy(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            body = json.dumps(reading).encode()
            self.send_response(200)
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):  # noqa: N802
            pings.append(self.path)
            self.rfile.read(int(self.headers.get("content-length", 0)))
            self.send_response(502)
            self.send_header("content-length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    return _serve(Proxy), pings


def test_a_busy_or_recently_answered_proxy_is_red_when_its_upstream_is_refused():
    """2026-11-29 01:19-01:22Z: the proxy said busy/recent while the model server was down; the probe stayed GREEN."""
    module = _load()
    server, _ = _proxy_stub({"busy": False, "quiet_s": None, "since_agent_reply_s": 300.0})
    try:
        proxy = f"http://127.0.0.1:{server.server_address[1]}/v1/chat/completions"
        dead = socket.socket()
        dead.bind(("127.0.0.1", 0))
        dead_port = dead.getsockname()[1]
        dead.close()  # nothing listens here: connection refused
        verdict, detail = module.probe(proxy, "m", 5.0, f"http://127.0.0.1:{dead_port}/health")
        assert verdict == "RED" and "upstream" in detail, detail
    finally:
        server.shutdown()


def test_a_live_upstream_keeps_the_activity_shortcut_without_a_ping():
    module = _load()
    server, pings = _proxy_stub({"busy": False, "quiet_s": None, "since_agent_reply_s": 300.0})
    class Upstream(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            self.send_response(200)
            self.send_header("content-length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *args):
            pass

    upstream = _serve(Upstream)
    try:
        port = server.server_address[1]
        up_port = upstream.server_address[1]
        verdict, detail = module.probe(f"http://127.0.0.1:{port}/v1/chat/completions", "m", 5.0,
                                       f"http://127.0.0.1:{up_port}/health")
        assert verdict == "GREEN" and pings == [], (verdict, detail, pings)
    finally:
        server.shutdown()
        upstream.shutdown()
