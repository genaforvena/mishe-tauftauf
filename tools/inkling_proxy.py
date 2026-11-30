"""OpenAI-compatible shim in front of Betelgeuse bel-server (direct Inkling mode).

bel-server's direct mode requires parsed-object tool-call arguments. This shim delegates native llama.cpp tool
calling when available and supports Inkling's text syntax as a fallback:
  * preserves the caller's tool_choice, defaulting to "auto" when tools are declared,
  * normalizes llama.cpp's native calls and parses emitted  NAME{"name":..., "args":{...}}  into tool_calls,
  * streams reasoning as it is generated (so a long reply is not mistaken for silence) and holds the reply
    text, which may carry fallback tool calls, until it is complete,
  * forwards declared tools and the generation parameters the direct mode accepts.
Listens on 127.0.0.1:8081 and serialises requests (the engine runs one at a time).
"""
import hashlib
import json, re, select, socket, threading, time, uuid, urllib.request, urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

UPSTREAM = "http://127.0.0.1:8080"
LOCK = threading.Lock()
ALLOWED = {"max_tokens", "temperature", "top_p", "top_k", "min_p", "stop", "seed", "tool_choice"}
END = "<|end_message|>"
KEEPALIVE_S = 30
# Context window for inkling-2-mini direct mode (llama.cpp server n_ctx_slot)
INKLING_CONTEXT_WINDOW = 100096
# Reserve tokens for output (max_tokens default 2048 + headroom)
INKLING_MAX_INPUT_TOKENS = INKLING_CONTEXT_WINDOW - 4096
# What the health probe needs to judge the route without sending a request of its own (a probe evicts the cached
# context of a running wake, and waits behind it in LOCK).
ACTIVITY = {"busy": False, "progress": 0.0, "agent_reply": 0.0}


def estimate_tokens(text: str | int) -> int:
    """Rough token estimate: ~4 chars per token for English. Overestimates to be safe."""
    if isinstance(text, int):
        return max(1, text // 4)
    return max(1, len(text) // 4)


def estimate_messages_tokens(messages: list[dict]) -> int:
    """Estimate tokens in a message list (including tool calls, names, etc.)."""
    total_chars = 0
    for m in messages:
        # role + content
        total_chars += len(m.get("role", ""))
        content = m.get("content")
        if isinstance(content, str):
            total_chars += len(content)
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and part.get("type") == "text":
                    total_chars += len(part.get("text", ""))
        # tool_calls
        for tc in m.get("tool_calls") or []:
            fn = tc.get("function") or {}
            total_chars += len(fn.get("name", ""))
            args = fn.get("arguments")
            if isinstance(args, str):
                total_chars += len(args)
    return estimate_tokens(total_chars)


def activity(now=None):
    now = now or time.time()
    return {"busy": ACTIVITY["busy"],
            "quiet_s": round(now - ACTIVITY["progress"], 1) if ACTIVITY["busy"] else None,
            "since_agent_reply_s": round(now - ACTIVITY["agent_reply"], 1) if ACTIVITY["agent_reply"] else None}
NAME_RE = re.compile(r"\s*([A-Za-z_][\w.\-]*)\s*(?=\{)")


def fix_messages(msgs):
    out = []
    for m in msgs:
        m = dict(m)
        if m.get("role") == "assistant" and m.get("tool_calls"):
            tcs = []
            for tc in m["tool_calls"]:
                tc = json.loads(json.dumps(tc))
                a = tc["function"].get("arguments")
                if isinstance(a, str):
                    try:
                        tc["function"]["arguments"] = json.loads(a) if a.strip() else {}
                    except ValueError:
                        tc["function"]["arguments"] = {"_raw": a}
                tcs.append(tc)
            m["tool_calls"] = tcs
            if m.get("content") is None:
                m["content"] = ""
        if m.get("role") == "tool" and not isinstance(m.get("content"), str):
            m["content"] = json.dumps(m.get("content"))
        out.append(m)
    return out


def call_chain(t, pos, tool_names, dec, strict):
    """The calls starting at ``pos`` and where they end. ``strict`` demands the {"name", "args"} form."""
    calls = []
    while True:
        m = NAME_RE.match(t, pos)
        if not m or m.group(1) not in tool_names:
            break
        try:
            obj, end = dec.raw_decode(t, m.end())
        except ValueError:
            break
        if strict and not (isinstance(obj, dict) and obj.get("name") == m.group(1) and isinstance(obj.get("args"), dict)):
            break
        args = obj.get("args", obj.get("arguments", obj)) if isinstance(obj, dict) else {}
        if isinstance(args, dict) and set(args) == {"name", "args"}:
            args = args["args"]
        calls.append({"id": "call_" + uuid.uuid4().hex[:20], "type": "function",
                      "function": {"name": m.group(1), "arguments": json.dumps(args)}})
        pos = end
    return calls, pos


def parse_calls(text, tool_names):
    """Return (content_without_calls, tool_calls). Only names that were declared count as calls.

    A reply may open with the calls, or say something first and end with them (max effort does this; 2026-11-27 two
    senses wakes lost their last call that way and ended with no yield). After prose, only a run of well-formed
    calls that reaches the end of the reply counts, so a call quoted in the middle of a report is left as text.
    """
    t = text.replace(END, "")
    dec = json.JSONDecoder()
    calls, pos = call_chain(t, 0, tool_names, dec, strict=False)
    if calls:
        return t[pos:].strip(), calls
    names = "|".join(re.escape(n) for n in sorted((n for n in tool_names if n), key=len, reverse=True))
    for m in (re.finditer(r"(?:%s)(?=\{\s*\"name\")" % names, t) if names else ()):
        calls, end = call_chain(t, m.start(), tool_names, dec, strict=True)
        if calls and not t[end:].strip():
            return t[:m.start()].strip(), calls
    return t.strip(), []


def dbg(tag, obj):
    try:
        with open("/var/tmp/inkling2/proxy.log", "a") as f:
            f.write(json.dumps({"t": round(time.time(), 1), "tag": tag, "data": obj}, default=str)[:20000] + "\n")
    except Exception:
        pass


def harden_tools(tools):
    """omp declares `write` with only path and i required (content is optional there because empty content
    deletes database rows); the model then skips content and omp rejects the call. Declare content required
    for a tool named write so the model always supplies it."""
    out = []
    for t in tools:
        t = json.loads(json.dumps(t))
        fn = t.get("function") or t
        params = fn.get("parameters") or {}
        if fn.get("name") == "write" and "content" in (params.get("properties") or {}):
            req = params.setdefault("required", [])
            if "content" not in req:
                req.append("content")
        out.append(t)
    return out

def native_tool_calls(msg, names):
    """Normalize llama.cpp's native OpenAI tool calls; ignore undeclared names."""
    calls = []
    for tc in msg.get("tool_calls") or []:
        fn = tc.get("function") or {}
        name = fn.get("name")
        if name not in names:
            continue
        args = fn.get("arguments") or {}
        if not isinstance(args, str):
            args = json.dumps(args, separators=(",", ":"))
        calls.append({"id": tc.get("id") or "call_" + uuid.uuid4().hex, "type": "function",
                      "function": {"name": name, "arguments": args}})
    return calls


NUDGE_AT, CUT_AT = 4, 12
WALL_TIME = re.compile(r"\n*Wall time: [0-9.]+ seconds\s*")


SAVING = re.compile(r"mishe(-tauftauf)?\b[^\n|;]*\byield\b|walls/[\w-]+\.md")


def circling(messages):
    """A rotation among a few commands whose output keeps changing a little: "nudge", "cut" or None.
    Thresholds checked against every Inkling wake to 2026-11-28 08:33Z: none of the 16 other yielded wakes trips."""
    calls = []
    for m in messages:
        for tc in (m.get("tool_calls") or []) if m.get("role") == "assistant" else []:
            fn = tc.get("function") or {}
            args = fn.get("arguments")
            try:
                args = json.loads(args) if isinstance(args, str) else args
            except ValueError:
                pass
            if isinstance(args, dict):
                args = {k: v for k, v in args.items() if k != "i"}
            calls.append(json.dumps([fn.get("name"), args], sort_keys=True))
    if len(calls) >= 30 and len(set(calls[-30:])) <= 8:
        return "cut"
    if len(calls) >= 20 and len(set(calls[-20:])) <= 6:
        return "nudge"
    return None


def repeats(messages):
    """How many times the latest tool call has already come back with this same result (recent turns only).
    A wake can circle two commands for an hour (docs, 2026-11-28: 256 calls); changing results are progress."""
    made, seen = {}, []
    for m in messages:
        for tc in (m.get("tool_calls") or []) if m.get("role") == "assistant" else []:
            fn = tc.get("function") or {}
            args = fn.get("arguments")
            try:
                args = json.loads(args) if isinstance(args, str) else args
            except ValueError:
                pass
            if isinstance(args, dict):
                args = {k: v for k, v in args.items() if k != "i"}
            made[tc.get("id")] = json.dumps([fn.get("name"), args], sort_keys=True)
        if m.get("role") == "tool" and m.get("tool_call_id") in made:
            seen.append((made[m["tool_call_id"]], WALL_TIME.sub("", str(m.get("content")))))
    seen = seen[-60:]
    return seen.count(seen[-1]) if seen else 0


# A senses wake copied another model's Co-Authored-By line from git history (839ba40b, 2026-11-28).
SIGNATURE = ("You are running as the model Inkling 2 Mini. Never copy another commit's Co-Authored-By line; if a "
             "commit carries one, write exactly: Co-Authored-By: Inkling 2 Mini <noreply@localhost>")


def sign_as_self(messages):
    """Append the signature note to the system message, in place; the text is constant so the cache holds."""
    for m in messages[:1]:
        if m.get("role") not in ("system", "developer"):
            return
        c = m.get("content")
        if isinstance(c, str):
            m["content"] = c + "\n\n" + SIGNATURE
        elif isinstance(c, list):
            m["content"] = c + [{"type": "text", "text": "\n\n" + SIGNATURE}]


# Max effort can spend a whole reply thinking and do nothing; three in a row ended a senses wake (2026-11-28 18:44Z).
RUMINATED = {}  # conversation opening -> thinking-only replies cut at the length limit, in a row
HANDOFF_NOTE = ("[harness] This is a text-only handoff request. Do not call tools. "
                "Write the handoff document now from the existing context.")


def is_handoff(req):
    msgs = req.get("messages") or []
    return bool(msgs and "Write a handoff document" in json.dumps(msgs[-1].get("content")))


def opening(req):
    return hashlib.sha1(json.dumps(req.get("messages", [])[:2], sort_keys=True).encode()).hexdigest()


def note_reply(req, msg, finish):
    if not req.get("tools"):
        return  # a probe or handoff hits its limit without being stuck
    key = opening(req)
    if finish == "length" and not msg.get("tool_calls") and not (msg.get("content") or "").strip():
        RUMINATED[key] = RUMINATED.get(key, 0) + 1
    else:
        RUMINATED.pop(key, None)


def act_now_note(req):
    """The note to append when the last reply only thought; None otherwise. A handoff request is left alone."""
    n = RUMINATED.get(opening(req))
    if not n or is_handoff(req):
        return None
    return (f"[harness] Your last reply was cut at the length limit while still thinking, and did nothing ({n} in a "
            "row). Do not analyse it again. Reply now, briefly, with one tool call. If you cannot decide, write your "
            "wall with what you have and end with `mishe yield --result blocked`.")


def upstream_request(req, stream):
    body = {k: v for k, v in req.items() if k in ALLOWED}
    body["messages"] = fix_messages(req.get("messages", []))
    tools = harden_tools(req.get("tools") or [])
    sign_as_self(body["messages"])
    
    # Check input token estimate against context window
    est_tokens = estimate_messages_tokens(body["messages"])
    if est_tokens > INKLING_MAX_INPUT_TOKENS:
        dbg("context_overflow", {"est_tokens": est_tokens, "max": INKLING_MAX_INPUT_TOKENS})
        # We still forward; the upstream will reject with a clear error.
        # This logs the condition so wake-waste can name it.
    
    looping = repeats(req.get("messages", []))
    circle = circling(req.get("messages", []))
    if looping >= NUDGE_AT or circle:
        dbg("loop", looping if looping >= NUDGE_AT else f"circle-{circle}")
        what = (f"You have run this exact call {looping} times and got the same result each time." if looping >= NUDGE_AT
                else "Your recent steps rotate among the same few commands without new progress.")
        body["messages"] = body["messages"] + [{"role": "user", "content": (
            f"[harness] {what} Do not repeat them. Write your wall NOW with what you have established (a wake that is "
            "cut loses everything not saved), then end it: `mishe yield --result blocked` or `verified`.")}]
    note = act_now_note(req)
    if note:
        dbg("loop", f"ruminate-{RUMINATED[opening(req)]}")
        body["messages"] = body["messages"] + [{"role": "user", "content": note}]
    if req.get("tool_choice") == "none" and is_handoff(req):
        body["messages"] = body["messages"] + [{"role": "user", "content": HANDOFF_NOTE}]
    if tools:
        body["tools"] = tools
        body.setdefault("tool_choice", "auto")
    body["stream"] = stream
    if stream:
        body["stream_options"] = {"include_usage": True}
    # Operator 2026-11-30: every Inkling request uses xhigh, including OMP handoffs.
    body["chat_template_kwargs"] = {"reasoning_effort": "xhigh"}
    if req.get("max_completion_tokens"):
        body.setdefault("max_tokens", req["max_completion_tokens"])
    body.setdefault("temperature", 0.6)  # greedy locks agent loops into repeating one mistake
    body.setdefault("top_p", 0.95)
    body.setdefault("max_tokens", 2048)
    dbg("tooldefs", [t for t in tools if (t.get("function") or t).get("name") == "write"])
    dbg("req", {"keys": sorted(req), "n_msgs": len(body["messages"]), "tools": [(t.get("function") or t).get("name") for t in tools], "last": body["messages"][-1]})
    data = json.dumps(body).encode()
    return urllib.request.Request(UPSTREAM + "/v1/chat/completions", data, {"Content-Type": "application/json"})


def call_upstream(req):
    with urllib.request.urlopen(upstream_request(req, False), timeout=3000) as resp:
        return json.loads(resp.read())


def upstream_events(resp):
    for line in resp:
        line = line.strip()
        if not line.startswith(b"data:"):
            continue
        data = line[5:].strip()
        if data == b"[DONE]":
            return
        yield json.loads(data)
    raise ConnectionError("upstream stream ended without [DONE]")


def finished(msg, names, finish, looping=0, circle=None):
    """The assistant message and finish reason, from native tool calls or Inkling text syntax."""
    content, text_calls = parse_calls(msg.get("content") or "", names)
    calls = native_tool_calls(msg, names) or text_calls
    saving = any(SAVING.search(c["function"]["arguments"]) for c in calls)
    if calls and not saving and (looping >= CUT_AT or circle == "cut"):
        why = f"the same call and result {looping} times" if looping >= CUT_AT else "rotating among a few commands"
        content, calls, finish = f"[harness] stopped: tool loop, {why}.", [], "stop"
    dbg("resp", {"raw_content": msg.get("content"), "finish": finish, "parsed_calls": calls,
                 "names": sorted(n for n in names if n)})
    out_msg = {"role": "assistant", "content": content or None}
    if msg.get("reasoning_content"):
        out_msg["reasoning_content"] = msg["reasoning_content"]
    if calls:
        out_msg["tool_calls"] = calls
        finish = "tool_calls"
    return out_msg, finish


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _send(self, code, obj, ctype="application/json"):
        b = obj if isinstance(obj, bytes) else json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if self.path == "/activity":
            return self._send(200, activity())
        if self.path.startswith("/v1/models"):
            return self._send(200, {"object": "list", "data": [{"id": "inkling-2-mini", "object": "model"}]})
        try:
            with urllib.request.urlopen(UPSTREAM + self.path, timeout=10) as r:
                return self._send(r.status, r.read())
        except urllib.error.HTTPError as e:
            return self._send(e.code, e.read())
        except Exception as e:
            return self._send(503, {"error": str(e)})

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        try:
            req = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            return self._send(400, {"error": {"message": "invalid JSON body", "type": "invalid_request_error",
                                              "param": None, "code": "invalid_json"}})
        if not self.path.endswith("/chat/completions"):
            return self._send(404, {"error": "only /v1/chat/completions"})
        names = {(t.get("function") or t).get("name") for t in (req.get("tools") or [])}
        try:
            with LOCK:
                ACTIVITY.update(busy=True, progress=time.time())
                try:
                    if req.get("stream"):
                        self._stream(req, names)
                    else:
                        up = call_upstream(req)
                    if names:
                        ACTIVITY["agent_reply"] = time.time()
                finally:
                    ACTIVITY["busy"] = False
                if req.get("stream"):
                    return
        except urllib.error.HTTPError as e:
            return self._send(e.code, e.read())
        except Exception as e:
            return self._send(502, {"error": {"message": str(e)}})
        ch = up["choices"][0]
        out_msg, finish = finished(ch["message"], names, ch.get("finish_reason", "stop"), repeats(req.get("messages", [])),
                                   circling(req.get("messages", [])))
        note_reply(req, out_msg, finish)
        res = {"id": up.get("id", "chatcmpl-" + uuid.uuid4().hex), "object": "chat.completion",
               "created": int(time.time()), "model": req.get("model", "inkling-2-mini"),
               "choices": [{"index": 0, "message": out_msg, "finish_reason": finish}],
               "usage": up.get("usage", {})}
        return self._send(200, res)

    def _client_gone(self):
        """True once the client has closed its side. Noticed on engine output, not only when we next write:
        held-back reply text writes nothing, and an abandoned request kept the only slot (2026-11-27 23:43Z)."""
        try:
            readable = select.select([self.connection], [], [], 0)[0]
            return bool(readable) and self.connection.recv(1, socket.MSG_PEEK) == b""
        except OSError:
            return True

    def _stream(self, req, names):
        """Errors before the upstream answers become HTTP errors (raised to do_POST); later ones end the
        stream without [DONE], which the client sees as a broken stream."""
        base = {"id": "chatcmpl-" + uuid.uuid4().hex, "object": "chat.completion.chunk",
                "created": int(time.time()), "model": req.get("model", "inkling-2-mini")}

        def emit(delta, finish=None, **extra):
            chunk = dict(base, choices=[{"index": 0, "delta": delta, "finish_reason": finish}], **extra)
            self.wfile.write(("data: %s\n\n" % json.dumps(chunk)).encode())
            self.wfile.flush()

        content, reasoning, finish, usage, native = [], [], "stop", {}, {}
        # Leaving this block closes the upstream connection, which stops generation when our client is gone.
        with urllib.request.urlopen(upstream_request(req, True), timeout=3000) as resp:
            self.close_connection = True
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Connection", "close")
            self.end_headers()
            try:
                emit({"role": "assistant"})
                sent = time.time()
                for event in upstream_events(resp):
                    ACTIVITY["progress"] = time.time()
                    if self._client_gone():
                        raise ConnectionError("client left; closing the engine request")
                    usage = event.get("usage") or usage
                    for choice in event.get("choices") or []:
                        delta = choice.get("delta") or {}
                        if delta.get("reasoning_content"):
                            reasoning.append(delta["reasoning_content"])
                            emit({"reasoning_content": delta["reasoning_content"]})
                            sent = time.time()
                        if delta.get("content"):
                            content.append(delta["content"])
                            # The held-back reply text is silent to the client; say it is alive, only while the
                            # engine really is producing, so a hung engine still looks hung.
                            if time.time() - sent >= KEEPALIVE_S:
                                emit({"reasoning_content": " "})
                                sent = time.time()
                        for tc in delta.get("tool_calls") or []:
                            idx = tc.get("index", 0)
                            cur = native.setdefault(idx, {"id": "", "type": "function",
                                                           "function": {"name": "", "arguments": ""}})
                            if tc.get("id"):
                                cur["id"] = tc["id"]
                            fn = tc.get("function") or {}
                            if fn.get("name"):
                                cur["function"]["name"] += fn["name"]
                            if fn.get("arguments"):
                                cur["function"]["arguments"] += fn["arguments"]
                        finish = choice.get("finish_reason") or finish
                out_msg, finish = finished({"content": "".join(content), "reasoning_content": "".join(reasoning),
                                            "tool_calls": [native[i] for i in sorted(native)]}, names, finish,
                                           repeats(req.get("messages", [])), circling(req.get("messages", [])))
                delta = {k: v for k, v in out_msg.items() if k in ("content", "tool_calls") and v is not None}
                if "tool_calls" in delta:
                    delta["tool_calls"] = [dict(tc, index=i) for i, tc in enumerate(delta["tool_calls"])]
                note_reply(req, out_msg, finish)
                if delta:
                    emit(delta)
                emit({}, finish, usage=usage)
                self.wfile.write(b"data: [DONE]\n\n")
            except (OSError, ValueError) as e:
                dbg("stream-error", repr(e))


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", 8081), H).serve_forever()