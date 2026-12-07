"""nyx_guard_box — draws the nyx guard warning in a box, one part at a time:
received, risk, hits (what the command would really touch, from the
filesystem), safer (an exact command, built by rules) and nyx (the local
model's one-line description of the loss; it never writes commands, and an
answer that fails the check is left out). Each part: a typewriter lays solid blocks, a ripple thins them
through four layers (█ ▓ ▒ ░), each letter shuffles while it searches, then
lands with a flash. The title pulses once at the end.

  python nyx_guard_box.py [--fast] <received> <risk> <safer>

--fast plays it about 3x quicker (the guard uses it after the first warning
in a session). Any key skips to the finished box; that key, and anything
typed during the animation, is thrown away so it can never answer y/N.
NYX_GUARD_SPEED=2 doubles the speed; NYX_GUARD_PLAIN=1 draws instantly.
"""
import os
import random
import select
import shutil
import sys
import textwrap
import time

try:
    import termios
    import tty
except ImportError:                      # not a terminal platform
    termios = tty = None

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    import nyx_guard_explain
except Exception:                        # facts and advice are extras; the box works without them
    nyx_guard_explain = None

DP, PU, LP, GO, BG, CY, DC, R = ("\033[38;5;54m", "\033[38;5;135m", "\033[38;5;183m",
                                 "\033[38;5;178m", "\033[1;38;5;220m", "\033[38;5;80m",
                                 "\033[38;5;30m", "\033[0m")
LABELS = {"received": (DC, BG), "risk": (DC, LP), "safer": (DC, CY),
          "hits": (DC, "\033[38;5;252m"), "nyx": (DC, "\033[38;5;177m")}
ORDER = ("received", "risk", "hits", "safer", "nyx")
LAYERS = [("█", "\033[38;5;54m"), ("▓", "\033[38;5;91m"),    # thick, dark
          ("▒", "\033[38;5;135m"), ("░", "\033[38;5;183m")]   # thinning, lighter
SHUFFLE = 4            # frames each letter spends searching before it lands
SLOPE = 5              # cells per ripple step: how wide each layer band is
GLYPHS = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghkmnpqrstuvwxyz23456789#$%&*+=?<>/"
SEARCH, LAND = "\033[38;5;222m", "\033[1;97m"   # pale gold searching, white flash landing
STAMP_TIME = 0.50      # seconds to lay one part's blocks
RIPPLE_TIME = 0.85     # seconds for one part's ripple, shuffle and landing
ROW_GAP = 0.15         # pause after a part lands
PULSE = 0.12           # seconds per title-pulse frame
FAST = 3.0             # --fast multiplier
THINK = 10.0           # most seconds to wait for the model's advice


class Skip(Exception):
    pass


def rows_for(parts: list, width: int) -> list:
    rows = []
    for label, chunks in parts:
        if label == "received":
            lines = [l for l in chunks[0].splitlines() if l.strip()] or chunks
            chunks = lines[:3] + [f"… {len(lines) - 3} more lines"] if len(lines) > 4 else lines
        first = True
        for chunk in chunks:
            for part in textwrap.wrap(chunk, width - 10) or [""]:
                rows.append((label, f"{label:<9} " if first else " " * 10, part))
                first = False
    return rows


def finish(row) -> tuple:
    n = len(row[1]) + len(row[2])
    return n, n / SLOPE + len(LAYERS) + SHUFFLE + 2


def render_row(label: str, lab: str, txt: str, tw: int, stamped: int, wave: float) -> str:
    """stamped: blocks laid so far; wave: how far the ripple has rolled."""
    lc, tc = LABELS[label]
    full = lab + txt
    body = ""
    for j, ch in enumerate(full):
        if j >= stamped:
            body += " "
            continue
        k = int(wave - j / SLOPE) - len(LAYERS)       # < 0: still a block layer
        if k >= 0 and ch == " ":
            body += " "
        elif k < 0:
            g, c = LAYERS[max(k + len(LAYERS), 0)]
            body += c + g + R
        elif k < SHUFFLE:
            body += SEARCH + random.choice(GLYPHS) + R
        elif k == SHUFFLE:
            body += LAND + ch + R
        else:
            body += (lc if j < len(lab) else tc) + ch + R
    return body + " " * (tw - len(full))


def box(rows: list, inner: int, states: list, title_color: str) -> str:
    """states[i] = (stamped, wave), "raw" for text drawn as is, or None."""
    tw = inner - 2
    title = " nyx guard "
    out = [f"{PU}╭─{R}{title_color}{title}{R}{PU}" + "─" * (inner - len(title) - 1) + f"╮{R}"]
    for (label, lab, txt), st in zip(rows, states):
        if st is None:
            body = " " * tw
        elif st == "raw":
            body = f"{DC}{lab}{R}{DP}{txt}{R}" + " " * (tw - len(lab) - len(txt))
        else:
            body = render_row(label, lab, txt, tw, *st)
        out.append(f"{PU}│{R} {body} {PU}│{R}")
    out.append(f"{PU}╰" + "─" * inner + f"╯{R}")
    return "\r\n".join(out) + "\r\n"


def draw(received: str, risk: str, safer: str, fast: bool = False, out=sys.stdout) -> None:
    cols = shutil.get_terminal_size((60, 20)).columns
    inner = max(30, min(cols - 4, 72))
    facts, specific, pending = [], "", None
    if nyx_guard_explain:
        try:
            facts, specific, pending = nyx_guard_explain.start(received, risk, THINK)
        except Exception:
            facts, specific, pending = [], "", None
    parts = [("received", [received]), ("risk", [risk])]
    if facts:
        parts.append(("hits", facts))
    parts.append(("safer", [specific or safer]))   # the rules' exact command when there is one

    def advice():
        """the model's checked sentence, or None to leave the line out"""
        if pending is None:
            return None
        return nyx_guard_explain.words(pending) or None

    def build(nyx_text):
        p = parts + ([("nyx", [nyx_text])] if nyx_text is not None else [])
        return rows_for(p, inner - 2)

    speed = float(os.environ.get("NYX_GUARD_SPEED", "1") or 1) * (FAST if fast else 1)
    out.write("\r\n")
    try:
        tin = open("/dev/tty", "rb", buffering=0)
    except OSError:
        tin = None
    if os.environ.get("NYX_GUARD_PLAIN") or not out.isatty() or tin is None:
        while pending is not None and not nyx_guard_explain.wait(pending):
            time.sleep(0.05)
        rows = build(advice())
        out.write(box(rows, inner, [finish(r) for r in rows], BG))
        out.flush()
        return
    fd = tin.fileno()
    saved = termios.tcgetattr(fd) if termios else None
    shown_h = [0]

    def show(rows, states, color, pause):
        if shown_h[0]:
            out.write(f"\033[{shown_h[0]}A")
        out.write(box(rows, inner, states, color) + "\033[J")   # clear below, in case the box shrank
        out.flush()
        shown_h[0] = len(rows) + 2
        end = time.monotonic() + pause
        while True:                                   # wait, but any key skips
            left = end - time.monotonic()
            if left <= 0:
                return
            if select.select([fd], [], [], left)[0]:
                raise Skip

    def animate(rows, states, label):
        idx = [i for i, r in enumerate(rows) if r[0] == label]
        done = {i: finish(rows[i]) for i in idx}
        n = max(done[i][0] for i in idx)
        sf = max(4, min(14, n // 2))                  # 1. typewriter lays blocks
        for f in range(1, sf + 1):
            for i in idx:
                states[i] = (round(done[i][0] * f / sf), 0)
            show(rows, states, GO, STAMP_TIME / sf / speed)
        rf = int(max(done[i][1] for i in idx)) + 1    # 2. ripple, shuffle, land
        for w in range(rf):
            for i in idx:
                states[i] = (done[i][0], w)
            show(rows, states, GO, RIPPLE_TIME / rf / speed)
        for i in idx:
            states[i] = done[i]
        show(rows, states, GO, ROW_GAP / speed)

    try:
        if tty:
            tty.setcbreak(fd)                         # see keys at once, without echo
        rows = build("thinking" if pending is not None else None)
        states = [None] * len(rows)
        for label in ORDER:
            if label == "nyx" and pending is not None:
                i, dots = len(rows) - 1, 0            # the model is still thinking
                while not nyx_guard_explain.wait(pending):
                    rows[i] = ("nyx", "nyx       ", "thinking " + "░▒▓▒"[dots % 4] * 3)
                    states[i] = "raw"
                    show(rows, states, GO, 0.12)
                    dots += 1
                rows = build(advice())
                states = states[:len(rows)] + [None] * (len(rows) - len(states))
                for i, r in enumerate(rows):
                    if r[0] == "nyx":
                        states[i] = None
                show(rows, states, GO, 0)
            if any(r[0] == label for r in rows):
                animate(rows, states, label)
        for color in (BG, DP, BG):                    # 3. title pulse
            show(rows, [finish(r) for r in rows], color, PULSE / speed)
    except Skip:
        rows = build(advice())
        out.write((f"\033[{shown_h[0]}A" if shown_h[0] else "") + box(rows, inner, [finish(r) for r in rows], BG) + "\033[J")
        out.flush()
    finally:
        if termios:
            termios.tcflush(fd, termios.TCIFLUSH)     # nothing typed so far can answer y/N
            termios.tcsetattr(fd, termios.TCSADRAIN, saved)
        tin.close()


if __name__ == "__main__":
    a = sys.argv[1:]
    fast = bool(a) and a[0] == "--fast"
    a = a[1:] if fast else a
    if len(a) != 3:
        sys.exit("usage: nyx_guard_box.py [--fast] <received> <risk> <safer>")
    draw(*a, fast=fast)
