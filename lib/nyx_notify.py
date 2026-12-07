"""nyx notify — talk to Nyx from the notification drop-down.

  nyx notify          post the Nyx notification with a Reply box
  nyx notify off      remove it
  (internal)  reply   handle a Direct Reply; text arrives on stdin
  nyx notify history [n]   print the last n exchanges in full (default 10)
  nyx notify history clear delete the full record (all months)
  full record: logs/notify_chat_YYYY-MM.jsonl, finished months gzipped
  (internal)  reset   forget the conversation (the full record is kept)

Safety: Termux:API pastes the typed reply into the button's command as raw
text (tested 2026-11-30: a reply with quotes broke the command). So the reply
is fenced inside a quoted here-document whose end marker is random and new on
every post. The shell never interprets what was typed; it only reaches this
script as data on stdin. Nothing typed here is ever run as a command.
"""
import fcntl
import gzip
import json
import os
import secrets
import shutil
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import nyx_llm  # noqa: E402

PREFIX = os.environ.get("PREFIX", "/data/data/com.termux/files/usr")
NYX = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ME = os.path.abspath(__file__)
PY = os.path.join(PREFIX, "bin", "python")
NOTIFY = os.path.join(PREFIX, "bin", "termux-notification")
REMOVE = os.path.join(PREFIX, "bin", "termux-notification-remove")
NID = "nyx"
HIST = os.path.join(NYX, "logs", "notify_history.json")
LOG = os.path.join(NYX, "logs", "notify.log")
LOCK = os.path.join(NYX, "logs", "notify.lock")
LOGS = os.path.join(NYX, "logs")
OLD_CHAT = os.path.join(LOGS, "notify_chat.jsonl")   # single-file record from before monthly files
SYSTEM = ("You are Nyx, a concise assistant running locally on the user's phone. "
          "Your answers appear in a phone notification, so keep them under 80 words. "
          "You have no internet access. If you are not sure, say so.")
KEEP = 6              # messages of history kept (3 exchanges)
UPDATE_EVERY = 1.5    # seconds between live updates while answering
MAX_IN = 2000         # characters of a reply that are used


def reply_action() -> str:
    fence = "NYX_" + secrets.token_hex(12)
    return f"{PY} {ME} reply <<'{fence}'\n$REPLY\n{fence}\n"


def post(text: str) -> None:
    args = [NOTIFY, "--id", NID, "-t", "Nyx", "-c", text, "--alert-once",
            "--button1", "Reply", "--button1-action", reply_action(),
            "--button2", "Clear", "--button2-action", f"{PY} {ME} reset"]
    subprocess.run(args, stdin=subprocess.DEVNULL, timeout=20, check=False)


def log(**event) -> None:
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    event["t"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    with open(LOG, "a") as f:
        f.write(json.dumps(event) + "\n")


def load_history() -> list:
    try:
        with open(HIST) as f:
            h = json.load(f)
        return h if isinstance(h, list) else []
    except (OSError, ValueError):
        return []


def save_history(h: list) -> None:
    tmp = HIST + ".tmp"
    with open(tmp, "w") as f:
        json.dump(h[-KEEP:], f)
    os.replace(tmp, HIST)


def chat_file(month: str) -> str:
    """Full record, one file per month; phone only, git-ignored."""
    return os.path.join(LOGS, f"notify_chat_{month}.jsonl")


def tidy() -> None:
    """Move the old single file into monthly files; gzip every finished month once."""
    os.makedirs(LOGS, exist_ok=True)
    if os.path.exists(OLD_CHAT):
        with open(OLD_CHAT) as f:
            for line in f:
                if line.strip():
                    with open(chat_file(json.loads(line)["t"][:7]), "a") as out:
                        out.write(line if line.endswith("\n") else line + "\n")
        os.remove(OLD_CHAT)
    now = time.strftime("%Y-%m")
    for name in sorted(os.listdir(LOGS)):
        if name.startswith("notify_chat_") and name.endswith(".jsonl") and name[12:19] != now:
            p = os.path.join(LOGS, name)
            with open(p, "rb") as f, gzip.open(p + ".gz", "ab") as z:   # append keeps any earlier part
                shutil.copyfileobj(f, z)
            os.remove(p)


def record(you: str, nyx: str) -> None:
    """Append one exchange to this month's file. Nothing is ever dropped."""
    tidy()
    line = json.dumps({"t": time.strftime("%Y-%m-%d %H:%M"), "you": you, "nyx": nyx})
    with open(chat_file(time.strftime("%Y-%m")), "a") as f:
        f.write(line + "\n")


def chat_files() -> list:
    names = [n for n in os.listdir(LOGS) if n.startswith("notify_chat_")
             and (n.endswith(".jsonl") or n.endswith(".jsonl.gz"))]
    return [os.path.join(LOGS, n) for n in sorted(names, key=lambda n: (n[12:19], n.endswith(".jsonl")))]


def history(args: list) -> int:
    tidy()
    if args and args[0] == "clear":
        for p in chat_files():
            os.remove(p)
        print("full record deleted (all months)")
        return 0
    try:
        n = int(args[0]) if args else 10
    except ValueError:
        print("usage: nyx notify history [n | clear]", file=sys.stderr)
        return 2
    rows = []
    for p in chat_files():
        opener = gzip.open if p.endswith(".gz") else open
        with opener(p, "rt") as f:
            rows += [json.loads(x) for x in f if x.strip()]
    if not rows:
        print("no history yet - ask Nyx something from the notification")
        return 0
    for r in rows[-n:]:
        print(f"--- {r['t']} ---\nyou: {r['you']}\nnyx: {r['nyx']}\n")
    return 0


def short(s: str, n: int = 60) -> str:
    s = " ".join(s.split())
    return s if len(s) <= n else s[: n - 1] + "…"


def reply() -> int:
    text = sys.stdin.read().strip()[:MAX_IN]
    if not text:
        post("Tap Reply to ask Nyx something.")
        return 0
    os.makedirs(os.path.dirname(LOCK), exist_ok=True)
    with open(LOCK, "w") as lk:
        try:
            fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log(event="busy")
            return 1                       # an answer is already being written
        state = nyx_llm.status()
        if state != "READY":
            post(f"You: {short(text)}\n\nThe model is {state}. Start it with: nyx llm start")
            log(event="down", state=state)
            return 1
        hist = load_history()
        msgs = [{"role": "system", "content": SYSTEM}] + hist + [{"role": "user", "content": text}]
        head = f"You: {short(text)}\n\n"
        post(head + "thinking…")
        parts, last, t0 = [], time.monotonic(), time.monotonic()
        try:
            for piece in nyx_llm.chat_stream(msgs, max_tokens=300):
                parts.append(piece)
                if time.monotonic() - last >= UPDATE_EVERY:
                    post(head + "".join(parts).strip() + " …")
                    last = time.monotonic()
        except nyx_llm.LLMError as e:
            post(head + f"nyx: {e}")
            log(event="error", error=type(e).__name__)
            return 1
        answer = "".join(parts).strip() or "(no answer)"
        save_history(hist + [{"role": "user", "content": text},
                             {"role": "assistant", "content": answer}])
        post(head + answer)
        record(text, answer)
        log(event="answer", in_chars=len(text), out_chars=len(answer),
            seconds=round(time.monotonic() - t0, 1))
        return 0


def main(argv: list) -> int:
    cmd = argv[0] if argv else "on"
    if cmd == "on":
        post("Tap Reply to ask Nyx something.")
        return 0
    if cmd == "off":
        subprocess.run([REMOVE, NID], timeout=20, check=False)
        return 0
    if cmd == "reply":
        return reply()
    if cmd == "reset":
        try:
            os.remove(HIST)
        except FileNotFoundError:
            pass
        post("Conversation cleared. Tap Reply to start fresh.")
        return 0
    if cmd == "history":
        return history(argv[1:])
    print("usage: nyx notify [on|off|history [n | clear]]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
