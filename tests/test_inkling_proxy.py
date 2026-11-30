"""Contract tests for the tracked Inkling OpenAI shim, without a live upstream."""
from __future__ import annotations

import http.client
import json
import threading

import pytest

from tools import inkling_proxy as proxy


@pytest.fixture(autouse=True)
def no_proxy_log(monkeypatch):
    monkeypatch.setattr(proxy, "dbg", lambda *args: None)


@pytest.fixture
def local_proxy():
    server = proxy.ThreadingHTTPServer(("127.0.0.1", 0), proxy.H)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_port
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_native_calls_are_normalized_and_finished():
    msg = {"content": "", "reasoning_content": "thinking", "tool_calls": [
        {"id": "call-1", "type": "function",
         "function": {"name": "bash", "arguments": {"command": "echo OK"}}},
        {"id": "call-2", "type": "function",
         "function": {"name": "write", "arguments": '{"path":"wall.md","content":"done"}'}},
        {"id": "call-3", "type": "function",
         "function": {"name": "undeclared", "arguments": "{}"}},
    ]}
    expected = [
        {"id": "call-1", "type": "function",
         "function": {"name": "bash", "arguments": '{"command":"echo OK"}'}},
        {"id": "call-2", "type": "function",
         "function": {"name": "write", "arguments": '{"path":"wall.md","content":"done"}'}},
    ]

    assert proxy.native_tool_calls(msg, {"bash", "write"}) == expected
    out, finish = proxy.finished(msg, {"bash", "write"}, "tool_calls")
    assert finish == "tool_calls"
    assert out == {"role": "assistant", "content": None, "reasoning_content": "thinking",
                   "tool_calls": expected}


def test_declared_tools_use_auto_tool_choice():
    tools = [{"type": "function", "function": {"name": "bash"}}]
    req = {"messages": [{"role": "user", "content": "go"}], "tools": tools, "stream": True}

    body = json.loads(proxy.upstream_request(req, True).data)

    assert body["tool_choice"] == "auto"
    assert body["tools"] == tools
    assert body["stream"] is True
    assert body["stream_options"] == {"include_usage": True}


def test_handoff_preserves_text_only_choice_and_adds_guidance():
    tools = [{"type": "function", "function": {"name": "bash"}}]
    req = {"messages": [{"role": "user", "content": "Write a handoff document for another instance."}],
           "tools": tools, "tool_choice": "none", "stream": True}

    body = json.loads(proxy.upstream_request(req, True).data)

    assert body["tool_choice"] == "none"
    assert body["messages"][:-1] == req["messages"]
    assert body["messages"][-1]["role"] == "user"
    assert body["messages"][-1]["content"].startswith("[harness]")
    assert "handoff" in body["messages"][-1]["content"].lower()


def test_every_request_uses_xhigh_reasoning():
    normal = {"messages": [{"role": "user", "content": "go"}], "reasoning_effort": "low"}
    handoff = {"messages": [{"role": "user", "content": "Write a handoff document for another instance."}],
               "reasoning_effort": "low"}

    for req in (normal, handoff):
        body = json.loads(proxy.upstream_request(req, True).data)
        assert body["chat_template_kwargs"] == {"reasoning_effort": "xhigh"}


@pytest.mark.parametrize("body", [b'{"messages":', b"not json", b'"unterminated'])
def test_malformed_json_returns_400_without_upstream(local_proxy, monkeypatch, body):
    upstream_calls = []

    def unexpected_upstream(*args, **kwargs):
        upstream_calls.append((args, kwargs))
        raise AssertionError("malformed JSON reached the upstream")

    monkeypatch.setattr(proxy.urllib.request, "urlopen", unexpected_upstream)
    conn = http.client.HTTPConnection("127.0.0.1", local_proxy, timeout=5)
    try:
        conn.request("POST", "/v1/chat/completions", body=body,
                     headers={"Content-Type": "application/json", "Connection": "close"})
        response = conn.getresponse()
        payload = json.loads(response.read())
    finally:
        conn.close()

    assert response.status == 400
    assert response.getheader("Content-Type") == "application/json"
    assert payload == {"error": {"message": "invalid JSON body", "type": "invalid_request_error",
                                 "param": None, "code": "invalid_json"}}
    assert upstream_calls == []


def test_nameless_declared_tool_does_not_break_parsing():
    assert proxy.parse_calls("hello", {"bash", None}) == ("hello", [])
    out, finish = proxy.finished({"content": "hello"}, {"bash", None}, "stop")
    assert out == {"role": "assistant", "content": "hello"}
    assert finish == "stop"


def test_nameless_declaration_returns_a_completion_over_http(local_proxy, monkeypatch):
    """The review's crash dropped a non-stream connection; the consumer path must return a chat completion."""
    class Upstream:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return json.dumps({"choices": [{"index": 0, "message": {"role": "assistant", "content": "hello"},
                                            "finish_reason": "stop"}]}).encode()

    def fake_urlopen(request, timeout=None):
        return Upstream()

    monkeypatch.setattr(proxy.urllib.request, "urlopen", fake_urlopen)
    body = json.dumps({"model": "inkling-2-mini", "messages": [{"role": "user", "content": "go"}],
                       "tools": [{"type": "function", "function": {"name": "bash"}},
                                 {"type": "function", "function": {}}], "stream": False}).encode()
    conn = http.client.HTTPConnection("127.0.0.1", local_proxy, timeout=5)
    try:
        conn.request("POST", "/v1/chat/completions", body=body,
                     headers={"Content-Type": "application/json", "Connection": "close"})
        response = conn.getresponse()
        payload = json.loads(response.read())
    finally:
        conn.close()
    assert response.status == 200, payload
    assert payload["choices"][0]["message"] == {"role": "assistant", "content": "hello"}
