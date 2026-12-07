"""nyx_llm.py — the one shared entry point for local LLM calls in NyxOS.

Every component calls this module instead of talking to the model server
directly. Dependency-free (Python standard library only).

    from nyx_llm import ask, ask_json, stream, status, Session

    ask("Summarize this log: ...")                       -> str
    ask_json("Extract the IPs", schema={...})           -> dict / list
    for piece in stream("Tell me a story"): print(piece, end="")
    for piece in chat_stream(messages): ...             # streaming, full message list
    status()                                             -> "READY" | "LOADING" | "DOWN"
    s = Session("You are the hive coordinator."); s.ask("hi"); s.ask("and?")

Design (from how Google AICore, Apple Foundation Models, Microsoft Foundry
Local and the OpenAI SDK approach this):
  * Speaks the OpenAI-compatible protocol, so the backend (llama-server today,
    something else later) can be swapped by config without touching callers.
  * Check availability before use (status/require), optional warmup().
  * Timeouts on every call; retries with exponential backoff + jitter, only
    for errors that can succeed on retry (connection, 408/409/429/5xx).
  * Structured output via JSON schema, enforced by the server's grammar.
  * Sessions keep instructions + history, trimmed to a token budget.
  * Thinking mode off by default (fast agents); on per call when wanted.
  * Local-only by default: refuses non-loopback servers unless explicitly allowed.
  * Every call is written to the event ledger (nyx log): who asked, tokens,
    seconds, speed. Never the prompt or the answer. If the ledger cannot be
    written, the call goes ahead exactly the same.

Config (environment variables):
  NYX_LLM_URL           server base URL      (default http://127.0.0.1:8080)
  NYX_LLM_KEY           API key, if the server was started with --api-key
  NYX_LLM_TIMEOUT       seconds per request  (default 120)
  NYX_LLM_ALLOW_REMOTE  set to 1 to allow a non-local server (default off)
"""
from __future__ import annotations

import ipaddress
import json
import os
import random
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

__version__ = "1.2.0"

BASE_URL = os.environ.get("NYX_LLM_URL", "http://127.0.0.1:8080").rstrip("/")
API_KEY = os.environ.get("NYX_LLM_KEY", "")
TIMEOUT = float(os.environ.get("NYX_LLM_TIMEOUT", "120"))
ALLOW_REMOTE = os.environ.get("NYX_LLM_ALLOW_REMOTE", "") == "1"

MAX_RETRIES = 2            # same default as the OpenAI SDK: 3 attempts total
BACKOFF_START = 0.5        # seconds, doubles each retry
BACKOFF_CAP = 8.0
RETRY_STATUS = {408, 409, 429, 500, 502, 503, 504}


class LLMError(Exception):
    """The request reached the server but failed (bad input, server error)."""


class LLMUnavailable(LLMError):
    """The server is not running, still loading, or unreachable."""


@dataclass
class Reply:
    text: str
    reasoning: str = ""                        # thinking text, if think=True
    finish_reason: str = ""
    usage: dict = field(default_factory=dict)  # prompt/completion token counts
    timings: dict = field(default_factory=dict)  # llama-server speed stats


# ---------------------------------------------------------------- ledger
def _caller() -> str:
    """who is asking: the script that imported us (nyx_notify.py -> notify)."""
    import sys
    name = os.path.splitext(os.path.basename(sys.argv[0] if sys.argv and sys.argv[0] else ""))[0]
    name = {"nyx_llm": "ask", "nyx_guard_box": "guard", "nyx_guard_explain": "guard",
            "nyx-wsp": "wsp"}.get(name, name)
    if not name or name.startswith("-"):              # python -c, or no script at all
        return "python"
    return name[4:] if name.startswith("nyx_") else name


def _ledger(kind: str, msg: str, **data) -> None:
    """record one event; never lets a ledger problem reach the caller."""
    try:
        import sys
        here = os.path.dirname(os.path.abspath(__file__))
        if here not in sys.path:
            sys.path.insert(0, here)
        import nyx_events
        nyx_events.emit("llm", kind, msg, by=_caller(), **{k: v for k, v in data.items() if v is not None})
    except Exception:
        pass


# ---------------------------------------------------------------- transport
def _check_local(url: str) -> None:
    if ALLOW_REMOTE:
        return
    host = urllib.parse.urlparse(url).hostname or ""
    try:
        if host == "localhost" or ipaddress.ip_address(host).is_loopback:
            return
    except ValueError:
        pass
    raise LLMError(f"refusing non-local LLM server {host!r} "
                   "(set NYX_LLM_ALLOW_REMOTE=1 to override)")


def _request(method: str, path: str, body: dict | None = None,
             timeout: float | None = None, stream: bool = False):
    url = BASE_URL + path
    _check_local(url)
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json"}
    if API_KEY:
        headers["Authorization"] = f"Bearer {API_KEY}"

    delay = BACKOFF_START
    for attempt in range(MAX_RETRIES + 1):
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            resp = urllib.request.urlopen(req, timeout=timeout or TIMEOUT)
            if stream:
                return resp
            with resp:
                return json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")[:300]
            if e.code not in RETRY_STATUS or attempt == MAX_RETRIES:
                if e.code == 503:
                    raise LLMUnavailable(f"server busy or loading: {detail}") from None
                raise LLMError(f"HTTP {e.code}: {detail}") from None
            retry_after = e.headers.get("Retry-After", "")
            wait = float(retry_after) if retry_after.isdigit() and int(retry_after) <= 60 else delay
        except (urllib.error.URLError, ConnectionError, socket.timeout, TimeoutError) as e:
            if attempt == MAX_RETRIES:
                raise LLMUnavailable(
                    f"cannot reach LLM server at {BASE_URL} ({e}). Is it running? "
                    "Start it with: nyx-llm > ~/nyx_gpu/logs/server.log 2>&1 &") from None
            wait = delay
        time.sleep(wait * random.uniform(0.75, 1.25))   # +/-25% jitter
        delay = min(delay * 2, BACKOFF_CAP)


# ---------------------------------------------------------------- availability
def status() -> str:
    """READY, LOADING or DOWN. Never raises, never retries."""
    url = BASE_URL + "/health"
    try:
        _check_local(url)
        with urllib.request.urlopen(url, timeout=3) as r:
            return "READY" if r.status == 200 else "LOADING"
    except urllib.error.HTTPError as e:
        return "LOADING" if e.code == 503 else "DOWN"
    except Exception:
        return "DOWN"


def require(wait: float = 0) -> None:
    """Raise LLMUnavailable unless READY. Optionally wait up to `wait` seconds."""
    deadline = time.monotonic() + wait
    while True:
        s = status()
        if s == "READY":
            return
        if time.monotonic() >= deadline:
            raise LLMUnavailable(f"LLM server status: {s}")
        time.sleep(1)


def warmup() -> None:
    """Run a tiny request so the first real call isn't slowed by GPU setup."""
    ask("ok", max_tokens=1)


# ---------------------------------------------------------------- core calls
def _payload(messages, think, max_tokens, temperature, schema, seed, stream_):
    body = {
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "stream": stream_,
        "chat_template_kwargs": {"enable_thinking": bool(think)},
    }
    if schema is not None:
        body["response_format"] = {"type": "json_schema", "schema": schema}
    if seed is not None:
        body["seed"] = seed
    return body


def chat(messages: list[dict], *, think: bool = False, max_tokens: int = 512,
         temperature: float = 0.7, schema: dict | None = None,
         seed: int | None = None, timeout: float | None = None) -> Reply:
    """Full control: OpenAI-style message list in, Reply out."""
    t0 = time.monotonic()
    try:
        data = _request("POST", "/v1/chat/completions",
                        _payload(messages, think, max_tokens, temperature, schema, seed, False),
                        timeout=timeout)
    except LLMError as e:
        _ledger("error", type(e).__name__, secs=round(time.monotonic() - t0, 1))
        raise
    try:
        choice = data["choices"][0]
        msg = choice["message"]
    except (KeyError, IndexError, TypeError):
        raise LLMError(f"unexpected response: {str(data)[:300]}") from None
    reply = Reply(text=(msg.get("content") or "").strip(),
                  reasoning=(msg.get("reasoning_content") or "").strip(),
                  finish_reason=choice.get("finish_reason", ""),
                  usage=data.get("usage", {}), timings=data.get("timings", {}))
    u, tm = reply.usage or {}, reply.timings or {}
    _ledger("ask", "answered", tokens_in=u.get("prompt_tokens"), tokens_out=u.get("completion_tokens"),
            secs=round(time.monotonic() - t0, 1),
            tps=round(tm["predicted_per_second"], 1) if tm.get("predicted_per_second") else None,
            think=bool(think))
    return reply


def ask(prompt: str, *, system: str | None = None, **kw) -> str:
    """One question in, answer text out."""
    msgs = ([{"role": "system", "content": system}] if system else [])
    msgs.append({"role": "user", "content": prompt})
    return chat(msgs, **kw).text


def ask_json(prompt: str, schema: dict | None = None, *, system: str | None = None, **kw):
    """Answer as parsed JSON. With `schema`, the server forces matching output."""
    kw.setdefault("temperature", 0.2)
    text = ask(prompt, system=system, schema=schema if schema is not None else {}, **kw)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        raise LLMError(f"model did not return valid JSON: {text[:300]}") from None


def stream(prompt: str, *, system: str | None = None, **kw):
    """Yield answer text piece by piece as it is generated."""
    msgs = ([{"role": "system", "content": system}] if system else [])
    msgs.append({"role": "user", "content": prompt})
    yield from chat_stream(msgs, **kw)


def chat_stream(messages: list[dict], *, think: bool = False, max_tokens: int = 512,
                temperature: float = 0.7, seed: int | None = None,
                timeout: float | None = None):
    """Like chat(), but yields the answer text piece by piece."""
    t0, pieces, outcome = time.monotonic(), 0, "stopped"   # stays "stopped" if the caller quits early
    try:
        resp = _request("POST", "/v1/chat/completions",
                        _payload(messages, think, max_tokens, temperature, None, seed, True),
                        timeout=timeout, stream=True)
        with resp:
            for raw in resp:
                line = raw.decode(errors="replace").strip()
                if not line.startswith("data:"):
                    continue
                chunk = line[5:].strip()
                if chunk == "[DONE]":
                    break
                try:
                    delta = json.loads(chunk)["choices"][0].get("delta", {})
                except (json.JSONDecodeError, KeyError, IndexError):
                    continue
                if delta.get("content"):
                    pieces += 1
                    yield delta["content"]
        outcome = "answered"
    except LLMError as e:
        outcome = "error:" + type(e).__name__
        raise
    except Exception as e:                            # e.g. the connection dropped mid-answer
        outcome = "error:" + type(e).__name__
        raise
    finally:
        secs = round(time.monotonic() - t0, 1)
        if outcome.startswith("error:"):
            _ledger("error", outcome[6:], secs=secs, streamed=True)
        else:
            _ledger("ask" if outcome == "answered" else "stopped", outcome, tokens_out=pieces, secs=secs,
                    tps=round(pieces / secs, 1) if secs else None, streamed=True, think=bool(think))


# ---------------------------------------------------------------- sessions
class Session:
    """Multi-turn conversation with fixed instructions and trimmed history."""

    def __init__(self, instructions: str = "", *, max_history_chars: int = 16000, **defaults):
        self.instructions = instructions
        self.history: list[dict] = []
        self.max_history_chars = max_history_chars   # ~4 chars per token
        self.defaults = defaults

    def _trim(self) -> None:
        while (sum(len(m["content"]) for m in self.history) > self.max_history_chars
               and len(self.history) > 2):
            del self.history[:2]                       # drop oldest user+assistant pair

    def ask(self, prompt: str, **kw) -> str:
        self.history.append({"role": "user", "content": prompt})
        self._trim()
        msgs = ([{"role": "system", "content": self.instructions}] if self.instructions else [])
        try:
            reply = chat(msgs + self.history, **{**self.defaults, **kw})
        except Exception:
            self.history.pop()                         # keep history consistent on failure
            raise
        self.history.append({"role": "assistant", "content": reply.text})
        return reply.text

    def stream(self, prompt: str, **kw):
        """Like ask(), but yields pieces. History is kept only if the answer completes."""
        self.history.append({"role": "user", "content": prompt})
        self._trim()
        msgs = ([{"role": "system", "content": self.instructions}] if self.instructions else [])
        parts, done = [], False
        try:
            for piece in chat_stream(msgs + self.history, **{**self.defaults, **kw}):
                parts.append(piece)
                yield piece
            done = True
        finally:
            if done:
                self.history.append({"role": "assistant", "content": "".join(parts).strip()})
            else:
                self.history.pop()                     # failed or stopped: forget the question

    def reset(self) -> None:
        self.history.clear()


# ---------------------------------------------------------------- CLI
if __name__ == "__main__":
    import sys
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        print("usage: nyx_llm.py --status | nyx_llm.py [--think] \"your prompt\"")
        sys.exit(0)
    if args[0] == "--status":
        print(status())
        sys.exit(0 if status() == "READY" else 1)
    think = args[0] == "--think"
    prompt = " ".join(args[1:] if think else args)
    try:
        for piece in stream(prompt, think=think):
            print(piece, end="", flush=True)
        print()
    except LLMError as e:
        print(f"nyx_llm: {e}", file=sys.stderr)
        sys.exit(1)
