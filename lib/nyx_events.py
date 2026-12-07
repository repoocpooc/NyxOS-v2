"""nyx_events — the NyxOS event ledger.

Every Nyx event is one line appended to logs/events/events_YYYY-MM.jsonl.
Each record carries the sha256 of the record before it, so the whole history
is one chain: an edited, deleted or reordered line breaks it, and verify says
exactly where. Append-only and safe with several writers at once. Stays on
the phone (git-ignored). Never put private text (what you typed or said) in
an event; record that something happened, not the content.

  nyx log [n]              last n events (default 20)
  nyx log -f               watch live
  nyx log verify           check the whole chain
  nyx log emit SRC KIND "message" [key=value ...]

From Python:  import nyx_events; nyx_events.emit("wsp", "start", "listening")
"""
import fcntl
import hashlib
import json
import os
import sys
import time

NYX = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIR = os.path.join(NYX, "logs", "events")
LOCK = os.path.join(DIR, ".lock")
HEAD = os.path.join(DIR, "HEAD")              # last seq and hash, so writes stay fast
GENESIS = "0" * 64
FIELDS = ("seq", "t", "src", "kind", "msg", "data", "prev")


def _digest(rec: dict) -> str:
    body = json.dumps({k: rec[k] for k in FIELDS}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(body.encode()).hexdigest()


def files() -> list:
    try:
        names = sorted(n for n in os.listdir(DIR) if n.startswith("events_") and n.endswith(".jsonl"))
    except FileNotFoundError:
        return []
    return [os.path.join(DIR, n) for n in names]


def _last_record():
    for path in reversed(files()):
        with open(path, "rb") as f:
            lines = [l for l in f.read().splitlines() if l.strip()]
        if lines:
            return json.loads(lines[-1])
    return None


def _head() -> tuple:
    try:
        with open(HEAD) as f:
            seq, h = f.read().split()
            return int(seq), h
    except (OSError, ValueError):
        last = _last_record()                 # HEAD missing or damaged: rebuild it from the log
        return (last["seq"], last["hash"]) if last else (0, GENESIS)


def emit(src: str, kind: str, msg: str = "", **data) -> dict:
    """Append one event. Returns the record written."""
    os.makedirs(DIR, exist_ok=True)
    with open(LOCK, "a") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        seq, prev = _head()
        now = time.time()
        rec = {"seq": seq + 1,
               "t": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now)) + f".{int(now % 1 * 1000):03d}",
               "src": str(src)[:16], "kind": str(kind)[:16], "msg": str(msg)[:300],
               "data": {str(k): v if isinstance(v, (int, float, bool)) or v is None else str(v)[:200]
                        for k, v in data.items()},
               "prev": prev}
        rec["hash"] = _digest(rec)
        path = os.path.join(DIR, f"events_{rec['t'][:7]}.jsonl")
        with open(path, "a") as f:
            f.write(json.dumps(rec, separators=(",", ":")) + "\n")
            f.flush()
            os.fsync(f.fileno())
        tmp = HEAD + ".tmp"
        with open(tmp, "w") as f:
            f.write(f"{rec['seq']} {rec['hash']}\n")
        os.replace(tmp, HEAD)
    return rec


def records():
    """every record as (file, line number, text), in seq order across all months
    (so a phone clock that jumps back across a month boundary cannot confuse it)."""
    out = []
    for path in files():
        with open(path) as f:
            for n, line in enumerate(f, 1):
                if line.strip():
                    try:
                        seq = json.loads(line).get("seq", 0)
                    except ValueError:
                        seq = 0
                    out.append((seq, path, n, line))
    out.sort(key=lambda r: r[0])
    return [(p, n, l) for _, p, n, l in out]


def verify() -> tuple:
    """(ok, message). Walks every record: its own hash, its link to the one before, its number."""
    prev, seq, count = GENESIS, 0, 0
    for path, n, line in records():
        where = f"{os.path.basename(path)} line {n}"
        try:
            rec = json.loads(line)
        except ValueError:
            return False, f"BROKEN at {where}: not a valid record"
        if rec.get("hash") != _digest(rec):
            return False, f"BROKEN at {where} (#{rec.get('seq')}): record was changed"
        if rec["prev"] != prev:
            return False, f"BROKEN at {where} (#{rec['seq']}): the record before it is missing or changed"
        if rec["seq"] != seq + 1:
            return False, f"BROKEN at {where}: expected #{seq + 1}, found #{rec['seq']}"
        prev, seq, count = rec["hash"], rec["seq"], count + 1
    try:
        with open(HEAD) as f:
            head_seq = int(f.read().split()[0])
        if head_seq > seq:
            return False, f"BROKEN: the newest {head_seq - seq} event(s) are missing (last was #{head_seq})"
    except (OSError, ValueError, IndexError):
        pass
    return True, f"OK: {count} events, chain intact" + (f", newest #{seq}" if count else "")


# --- display -------------------------------------------------------------
R, DIM = "\033[0m", "\033[38;5;242m"
COLORS = {"guard": "\033[38;5;214m", "coop": "\033[38;5;203m", "wsp": "\033[38;5;80m",
          "llm": "\033[38;5;135m", "notify": "\033[38;5;177m", "nyx": "\033[38;5;220m"}


def line_for(rec: dict, color: bool) -> str:
    t = rec["t"][11:23]
    extra = " ".join(f"{k}={v}" for k, v in rec.get("data", {}).items())
    text = rec["msg"] + (f"  {extra}" if extra else "")
    if not color:
        return f"{t}  #{rec['seq']:<5} {rec['src']:<7} {rec['kind']:<9} {text}"
    c = COLORS.get(rec["src"], "\033[38;5;252m")
    return f"{DIM}{t}  #{rec['seq']:<5}{R} {c}{rec['src']:<7}{R} {c}{rec['kind']:<9}{R} {text}"


def tail(n: int) -> list:
    out = []
    for path in reversed(files()):
        with open(path) as f:
            lines = [l for l in f if l.strip()]
        out = [json.loads(l) for l in lines] + out
        if len(out) >= n:
            break
    return sorted(out, key=lambda r: r["seq"])[-n:]


def follow(color: bool, poll: float = 0.25) -> None:
    for rec in tail(10):
        print(line_for(rec, color), flush=True)
    print(f"{DIM}-- watching live; Ctrl-C to stop --{R}" if color else "-- watching live; Ctrl-C to stop --", flush=True)
    seen = {p: os.path.getsize(p) for p in files()}      # bytes already shown, per month file
    while True:
        for path in files():
            size = os.path.getsize(path)
            pos = seen.get(path, 0)
            if size > pos:
                with open(path) as f:
                    f.seek(pos)
                    chunk = f.read()
                done = chunk.rfind("\n") + 1      # only whole lines
                for l in chunk[:done].splitlines():
                    if l.strip():
                        print(line_for(json.loads(l), color), flush=True)
                seen[path] = pos + len(chunk[:done].encode())
        time.sleep(poll)


def main(argv: list) -> int:
    color = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
    cmd = argv[0] if argv else "20"
    if cmd.isdigit():
        for rec in tail(int(cmd)):
            print(line_for(rec, color))
        if not files():
            print("no events yet - try: nyx log emit test hello \"first event\"")
        return 0
    if cmd in ("-f", "follow"):
        try:
            follow(color)
        except KeyboardInterrupt:
            print()
        return 0
    if cmd == "verify":
        ok, msg = verify()
        print(msg)
        return 0 if ok else 1
    if cmd == "emit" and len(argv) >= 3:
        data = dict(a.split("=", 1) for a in argv[4:] if "=" in a)
        rec = emit(argv[1], argv[2], argv[3] if len(argv) > 3 else "", **data)
        print(f"#{rec['seq']} written")
        return 0
    print('usage: nyx log [n] | nyx log -f | nyx log verify | nyx log emit SRC KIND "message" [key=value ...]',
          file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
