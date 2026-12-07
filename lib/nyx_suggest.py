"""nyx_suggest — "did you mean" for mistyped nyx commands.

  python nyx_suggest.py <bin/nyx path> <typed words...>

Reads the command names straight from bin/nyx's own case labels, so every new
command is suggested automatically. Prints the closest real command, or
nothing. It only suggests: nothing is ever run on a guess.
"""
import difflib
import re
import sys


def commands(path: str) -> list:
    top, sub, cur = [], [], None
    for line in open(path):
        m = re.match(r"^  ([a-z][^)\s]*)\)", line)          # top level:  "  name)"
        if m:
            cur = m.group(1).split("|")[0]
            top.append(cur)
            continue
        m = re.match(r"^      ([a-z][^)\s]*)\)", line)      # second level: "      name)"
        if m and cur:
            sub.append(f"{cur} {m.group(1).split('|')[0]}")
    return top + sub


def score(typed: str, cmd: str) -> float:
    r = lambda a, b: difflib.SequenceMatcher(None, a, b).ratio()
    tw, cw = typed.split(), cmd.split()
    if len(tw) == 1:                    # "statue" -> best of any command's last word
        return r(tw[0], cw[-1]) - (0.05 if len(cw) > 1 else 0)   # prefer top level on a tie
    if len(tw) == 2 and len(cw) == 2 and tw[0] == cw[0]:
        return r(tw[1], cw[1])          # "llm statue" -> only the llm subcommands
    return r(typed, cmd)


def main(argv: list) -> int:
    if len(argv) < 2:
        return 0
    raw = " ".join(argv[1:]).strip()
    typed = " ".join(w.lstrip("-") for w in argv[1:]).lower().strip()
    if not typed:
        return 0
    best = max(((score(typed, c), c) for c in commands(argv[0])), default=(0, ""))
    if best[0] >= 0.6 and best[1] != raw:
        print(best[1])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
