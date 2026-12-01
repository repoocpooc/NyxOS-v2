"""Tests for nyx_llm.py against a stand-in OpenAI-compatible server.

Run:  python test_nyx_llm.py            (mock server, no model needed)
      python test_nyx_llm.py --live     (against the real nyx-llm server)
"""
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LIVE = "--live" in sys.argv
if not LIVE:
    os.environ["NYX_LLM_URL"] = "http://127.0.0.1:18089"
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import nyx_llm  # noqa: E402

STATE = {"fail_next": 0, "last_body": None, "loading": False}


class Mock(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if self.path == "/health":
            if STATE["loading"]:
                return self._send(503, {"error": {"code": 503, "message": "Loading model"}})
            return self._send(200, {"status": "ok"})
        self._send(404, {})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        STATE["last_body"] = body
        if STATE["fail_next"]:
            STATE["fail_next"] -= 1
            return self._send(503, {"error": "busy"})
        user = body["messages"][-1]["content"]
        if user == "BAD":
            return self._send(400, {"error": "bad request"})
        if "response_format" in body:
            content = json.dumps({"ips": ["10.0.0.1"]})
        else:
            content = f"echo:{user}|n={len(body['messages'])}"
        if body.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for piece in [content[:5], content[5:]]:
                chunk = {"choices": [{"delta": {"content": piece}}]}
                self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
            self.wfile.write(b"data: [DONE]\n\n")
            return
        self._send(200, {"choices": [{"finish_reason": "stop",
                                      "message": {"role": "assistant", "content": content}}],
                         "usage": {"total_tokens": 7}, "timings": {"predicted_per_second": 42}})


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    return bool(cond)


def run_mock():
    srv = ThreadingHTTPServer(("127.0.0.1", 18089), Mock)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    nyx_llm.BACKOFF_START = 0.01
    ok = True
    ok &= check("status READY", nyx_llm.status() == "READY")
    STATE["loading"] = True
    ok &= check("status LOADING on 503", nyx_llm.status() == "LOADING")
    STATE["loading"] = False

    ok &= check("ask returns text", nyx_llm.ask("hi") == "echo:hi|n=1")
    b = STATE["last_body"]
    ok &= check("thinking off by default", b["chat_template_kwargs"]["enable_thinking"] is False)
    nyx_llm.ask("hi", think=True)
    ok &= check("think=True passes through", STATE["last_body"]["chat_template_kwargs"]["enable_thinking"])

    ok &= check("system prompt included", nyx_llm.ask("x", system="be brief").endswith("n=2"))
    r = nyx_llm.chat([{"role": "user", "content": "q"}])
    ok &= check("chat returns usage+timings", r.usage["total_tokens"] == 7 and r.timings)

    ok &= check("ask_json parses + sends schema",
                nyx_llm.ask_json("ips?", {"type": "object"}) == {"ips": ["10.0.0.1"]}
                and STATE["last_body"]["response_format"]["type"] == "json_schema")

    ok &= check("stream yields pieces", "".join(nyx_llm.stream("s")) == "echo:s|n=1")

    STATE["fail_next"] = 2
    ok &= check("retries 503 then succeeds", nyx_llm.ask("retry") == "echo:retry|n=1")

    STATE["fail_next"] = 5
    try:
        nyx_llm.ask("x"); ok &= check("gives up after max retries", False)
    except nyx_llm.LLMUnavailable:
        ok &= check("gives up after max retries -> LLMUnavailable", True)
    STATE["fail_next"] = 0

    t0 = time.monotonic()
    try:
        nyx_llm.ask("BAD"); ok &= check("400 not retried", False)
    except nyx_llm.LLMError as e:
        ok &= check("400 raises LLMError without retry",
                    "400" in str(e) and not isinstance(e, nyx_llm.LLMUnavailable))

    s = nyx_llm.Session("you are nyx")
    s.ask("one"); r2 = s.ask("two")
    ok &= check("session keeps history", r2.endswith("n=4"))
    s2 = nyx_llm.Session(max_history_chars=10)
    for i in range(5):
        s2.ask(f"msg{i}")
    ok &= check("session trims old turns", len(s2.history) <= 4)

    s3 = nyx_llm.Session("you are nyx")
    ok &= check("session.stream yields pieces", "".join(s3.stream("one")) == "echo:one|n=2")
    ok &= check("session.stream keeps history", s3.ask("two").endswith("n=4"))
    STATE["fail_next"] = 5
    try:
        list(s3.stream("lost")); ok &= check("failed stream raises", False)
    except nyx_llm.LLMUnavailable:
        ok &= check("failed stream leaves history clean", len(s3.history) == 4)
    STATE["fail_next"] = 0
    g = s3.stream("stop early"); next(g); g.close()
    ok &= check("stopped stream leaves history clean", len(s3.history) == 4)

    old = nyx_llm.BASE_URL
    nyx_llm.BASE_URL = "http://192.168.1.5:8080"
    try:
        nyx_llm.ask("x"); ok &= check("blocks non-local server", False)
    except nyx_llm.LLMError as e:
        ok &= check("blocks non-local server", "non-local" in str(e))
    nyx_llm.BASE_URL = "http://127.0.0.1:1"
    ok &= check("status DOWN when nothing listening", nyx_llm.status() == "DOWN")
    try:
        nyx_llm.ask("x"); ok &= check("unreachable -> LLMUnavailable", False)
    except nyx_llm.LLMUnavailable as e:
        ok &= check("unreachable -> LLMUnavailable with start hint", "nyx-llm" in str(e))
    nyx_llm.BASE_URL = old
    srv.shutdown()
    return ok


def run_live():
    ok = True
    if not check("server READY", nyx_llm.status() == "READY"):
        print("     start it first:  nyx-llm > ~/nyx_gpu/logs/server.log 2>&1 &")
        return False
    t = time.monotonic(); nyx_llm.warmup()
    print(f"     warmup {time.monotonic() - t:.2f}s")
    a = nyx_llm.ask("What is 2+2? Answer with just the number.", max_tokens=10, seed=1)
    ok &= check(f"ask -> {a!r}", "4" in a)
    j = nyx_llm.ask_json("List three primary colors.",
                         {"type": "object", "properties": {"colors": {"type": "array",
                          "items": {"type": "string"}}}, "required": ["colors"]})
    ok &= check(f"ask_json -> {j}", isinstance(j, dict) and len(j.get("colors", [])) >= 1)
    pieces = list(nyx_llm.stream("Say hello in five words.", max_tokens=20))
    ok &= check(f"stream -> {''.join(pieces)!r} ({len(pieces)} pieces)", len(pieces) > 1)
    s = nyx_llm.Session("You are terse.")
    s.ask("My name is Coco.", max_tokens=30)
    n = s.ask("What is my name? One word.", max_tokens=10)
    ok &= check(f"session memory -> {n!r}", "coco" in n.lower())
    r = nyx_llm.chat([{"role": "user", "content": "Count to five."}], max_tokens=30)
    print(f"     speed: {r.timings.get('predicted_per_second', 0):.1f} tok/s")
    return ok


if __name__ == "__main__":
    result = run_live() if LIVE else run_mock()
    print("\nALL PASS" if result else "\nSOME TESTS FAILED")
    sys.exit(0 if result else 1)
