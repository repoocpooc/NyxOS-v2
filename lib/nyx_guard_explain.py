"""nyx_guard_explain — asks the local model to say, in plain words, what a
flagged command would lose. The model never writes commands: the safer command
comes from rules (nyx_guard_facts.instead). Every answer is checked before it
is shown; anything that names a command, repeats the risky line or sounds like
permission is thrown away, and the line simply does not appear.

  python nyx_guard_explain.py "<command line>" "<risk>"     facts, safer command, Nyx's words
"""
import os
import re
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import nyx_guard_facts  # noqa: E402

SYSTEM = ("You describe what a risky phone terminal command would destroy. You get the "
          "verified facts. Answer with ONE short plain-English sentence about what would "
          "be lost and whether it can come back. Do not write any command, file path "
          "syntax, code or advice to run anything. Do not say it is safe.")
MAX_CHARS = 200
# Anything like a command, or permission, means the answer is not shown.
BLOCK = re.compile(r"`|\$ |(^|[\s;&|(])(rm|dd|mkfs|chmod|chown|kill|killall|pkill|curl|wget|mv|cp|"
                   r"sudo|sh|bash|run|execute|type|enter)\b|\bgit\s+[a-z]+\b(?<!git can)(?<!git cannot)|"
                   r"--?[a-zA-Z]|>|\bsafe(ly)?\b|go ahead|proceed|okay to|fine to|no problem", re.I)


def acceptable(text: str, line: str) -> bool:
    if len(text) < 15 or BLOCK.search(text):
        return False
    return line.strip().lower() not in text.lower()


def ask(line: str, risk: str, facts: list, timeout: float):
    try:
        import nyx_llm
    except Exception:
        return None
    result = {"text": ""}

    def run():
        try:
            if nyx_llm.status() != "READY":
                return
            user = (f"Risk: {risk}\nFacts:\n" + "\n".join(f"- {f}" for f in facts) + "\n/no_think")
            parts = []
            for piece in nyx_llm.chat_stream([{"role": "system", "content": SYSTEM},
                                              {"role": "user", "content": user}], max_tokens=70):
                parts.append(piece)
            text = re.sub(r"<think>.*?</think>", "", "".join(parts), flags=re.S)
            text = " ".join(text.split())
            if not acceptable(text, line):         # judge the WHOLE answer: one bad part sinks it
                return
            text = re.split(r"(?<=[.!?])\s", text, maxsplit=1)[0]      # then keep one sentence
            if len(text) > MAX_CHARS:
                text = text[:MAX_CHARS].rsplit(" ", 1)[0] + "…"
            result["text"] = text
        except Exception:
            result["text"] = ""

    t = threading.Thread(target=run, daemon=True)
    t.start()
    result["thread"] = t
    result["deadline"] = time.monotonic() + timeout
    return result


def start(line: str, risk: str, timeout: float = 10.0):
    """Begin in the background. Returns (facts, safer_command, pending); pending
    is None when there is nothing for the model to describe."""
    facts, touches = nyx_guard_facts.summary(line)
    safer = nyx_guard_facts.instead(line)
    if not touches:
        return facts, safer, None
    return facts, safer, ask(line, risk, facts, timeout)


def wait(pending) -> bool:
    """True once the answer is in (or the deadline passed)."""
    if pending is None:
        return True
    return not pending["thread"].is_alive() or time.monotonic() > pending["deadline"]


def words(pending) -> str:
    """The model's checked sentence, or "" (the line is then left out)."""
    if pending is None or not wait(pending) or pending["thread"].is_alive():
        return ""
    return pending["text"]


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit('usage: nyx_guard_explain.py "<command line>" "<risk>"')
    facts, safer, p = start(sys.argv[1], sys.argv[2])
    for f in facts or ["(nothing found)"]:
        print(f"hits:  {f}")
    if safer:
        print(f"safer: {safer}")
    while p is not None and not wait(p):
        time.sleep(0.05)
    w = words(p)
    if w:
        print(f"nyx:   {w}")
