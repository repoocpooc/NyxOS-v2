"""nyx_guard_box — draws the nyx guard warning in a box, one part at a time
(received, then risk, then safer). Each part: a typewriter lays solid blocks, a ripple thins them through four
layers (█ ▓ ▒ ░), each letter shuffles while it searches, then lands with a
flash. The next part starts when the one before it has landed. The title
pulses once at the end.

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

DP, PU, LP, GO, BG, CY, DC, R = ("\033[38;5;54m", "\033[38;5;135m", "\033[38;5;183m",
                                 "\033[38;5;178m", "\033[1;38;5;220m", "\033[38;5;80m",
                                 "\033[38;5;30m", "\033[0m")
LABELS = {"received": (DC, BG), "risk": (DC, LP), "safer": (DC, CY)}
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


class Skip(Exception):
    pass


def rows_for(received: str, risk: str, safer: str, width: int) -> list:
    lines = [l for l in received.splitlines() if l.strip()] or [received]
    if len(lines) > 4:
        lines = lines[:3] + [f"… {len(lines) - 3} more lines"]
    rows = []
    for label, chunks in (("received", lines), ("risk", [risk]), ("safer", [safer])):
        first = True
        for chunk in chunks:
            for part in textwrap.wrap(chunk, width - 10) or [""]:
                rows.append((label, f"{label:<9} " if first else " " * 10, part))
                first = False
    return rows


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


def landed(rows: list) -> float:
    return max(len(l) + len(t) for _, l, t in rows) / SLOPE + len(LAYERS) + SHUFFLE + 2


def box(rows: list, inner: int, states: list, title_color: str) -> str:
    """states[i] = (stamped, wave) for row i, or None for a row not started."""
    tw = inner - 2
    title = " nyx guard "
    out = [f"{PU}╭─{R}{title_color}{title}{R}{PU}" + "─" * (inner - len(title) - 1) + f"╮{R}"]
    for (label, lab, txt), st in zip(rows, states):
        body = " " * tw if st is None else render_row(label, lab, txt, tw, *st)
        out.append(f"{PU}│{R} {body} {PU}│{R}")
    out.append(f"{PU}╰" + "─" * inner + f"╯{R}")
    return "\r\n".join(out) + "\r\n"


def draw(received: str, risk: str, safer: str, fast: bool = False, out=sys.stdout) -> None:
    cols = shutil.get_terminal_size((60, 20)).columns
    inner = max(30, min(cols - 4, 72))
    rows = rows_for(received, risk, safer, inner - 2)
    done = [(len(l) + len(t), (len(l) + len(t)) / SLOPE + len(LAYERS) + SHUFFLE + 2) for _, l, t in rows]
    speed = float(os.environ.get("NYX_GUARD_SPEED", "1") or 1) * (FAST if fast else 1)
    h = len(rows) + 2
    out.write("\r\n")
    try:
        tin = open("/dev/tty", "rb", buffering=0)
    except OSError:
        tin = None
    if os.environ.get("NYX_GUARD_PLAIN") or not out.isatty() or tin is None:
        out.write(box(rows, inner, done, BG))
        out.flush()
        return
    fd = tin.fileno()
    saved = termios.tcgetattr(fd) if termios else None
    first = [True]

    def show(states, color, pause):
        if not first[0]:
            out.write(f"\033[{h}A")
        first[0] = False
        out.write(box(rows, inner, states, color))
        out.flush()
        end = time.monotonic() + pause
        while True:                                   # wait, but any key skips
            left = end - time.monotonic()
            if left <= 0:
                return
            if select.select([fd], [], [], left)[0]:
                raise Skip

    try:
        if tty:
            tty.setcbreak(fd)                         # see keys at once, without echo
        states = [None] * len(rows)
        for label in ("received", "risk", "safer"):  # one part at a time; its wrapped lines move together
            idx = [i for i, r in enumerate(rows) if r[0] == label]
            n = max(done[i][0] for i in idx)
            sf = max(4, min(14, n // 2))              # stamp frames for this part
            for f in range(1, sf + 1):                # 1. typewriter lays blocks
                for i in idx:
                    states[i] = (round(done[i][0] * f / sf), 0)
                show(states, GO, STAMP_TIME / sf / speed)
            rf = int(max(done[i][1] for i in idx)) + 1   # 2. ripple, shuffle, land
            for w in range(rf):
                for i in idx:
                    states[i] = (done[i][0], w)
                show(states, GO, RIPPLE_TIME / rf / speed)
            for i in idx:
                states[i] = done[i]
            show(states, GO, ROW_GAP / speed)
        for color in (BG, DP, BG):                    # 3. title pulse
            show(done, color, PULSE / speed)
    except Skip:
        out.write(f"\033[{h}A" + box(rows, inner, done, BG))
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
