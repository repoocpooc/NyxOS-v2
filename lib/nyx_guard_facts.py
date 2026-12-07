"""nyx_guard_facts — works out exactly what a flagged command would touch,
from the filesystem and git (never from the model). Read-only: it only looks;
the one thing it runs is git's own dry run (git clean -n) and git status.

  python nyx_guard_facts.py "<command line>"     prints the facts, one per line

summary(line) returns (facts_list, any_target_exists); instead(line) returns one
specific safer command, built by rules (never by the model).
"""
import glob
import os
import shlex
import subprocess
import sys
import time

HOME = os.path.expanduser("~")
OPS = {";", "&&", "||", "|", "&", "(", ")", "\n"}


def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def short(p: str) -> str:
    p = os.path.abspath(p)
    return "~" + p[len(HOME):] if p == HOME or p.startswith(HOME + "/") else p


def git(args: list, cwd: str = ".") -> str:
    try:
        r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=3)
        return r.stdout if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def walk(path: str, budget: float = 1.5):
    """files, bytes, 3 biggest, notable kinds; stops early on huge trees."""
    files, size, big, kinds, cut = 0, 0, [], set(), False
    end = time.monotonic() + budget
    for root, dirs, names in os.walk(path):
        if ".git" in dirs:
            kinds.add("a git repository")
        for n in names:
            fp = os.path.join(root, n)
            try:
                s = os.lstat(fp).st_size
            except OSError:
                continue
            files += 1
            size += s
            big.append((s, os.path.relpath(fp, path)))
            low = n.lower()
            if low.endswith((".gguf", ".safetensors")) or (low.startswith("ggml-") and low.endswith(".bin")):
                kinds.add("model files")
            elif low.endswith((".m4a", ".wav", ".mp3", ".opus")):
                kinds.add("recordings")
        if time.monotonic() > end:
            cut = True
            break
    big.sort(reverse=True)
    return files, size, big[:3], kinds, cut


def recoverable(path: str) -> str:
    d = path if os.path.isdir(path) else os.path.dirname(os.path.abspath(path))
    top = git(["rev-parse", "--show-toplevel"], d).strip()
    if not top:
        return "not in git, so it cannot be restored"
    rel = os.path.relpath(os.path.abspath(path), top)
    tracked = len(git(["ls-files", "--", rel], top).split())
    if tracked == 0:
        return "not tracked by git, so it cannot be restored"
    dirty = len(git(["status", "--porcelain", "--", rel], top).splitlines())
    left = f", but {dirty} changed file(s) are not committed and would be lost" if dirty else ""
    return f"{tracked} file(s) committed in git and restorable{left}"


def describe(path: str) -> tuple:
    name = short(path)
    if not os.path.lexists(path):
        return f"{name}: does not exist, so nothing there would be touched", False
    if os.path.isdir(path) and not os.path.islink(path):
        files, size, big, kinds, cut = walk(path)
        s = f"{name}: {'at least ' if cut else ''}{files} files, {human(size)}"
        if big:
            s += ", biggest " + ", ".join(f"{b} ({human(n)})" for n, b in big[:2])
        if kinds:
            s += "; holds " + " and ".join(sorted(kinds))
    else:
        s = f"{name}: one file, {human(os.lstat(path).st_size)}"
    return s + "; " + recoverable(path), True


def commands(line: str) -> list:
    try:
        lex = shlex.shlex(line, posix=True, punctuation_chars=";&|()")
        lex.whitespace_split = True
        toks = list(lex)
    except ValueError:
        toks = line.split()
    out, cur = [], []
    for t in toks:
        if t in OPS or set(t) <= set(";&|()"):
            if cur:
                out.append(cur)
            cur = []
        else:
            cur.append(t)
    if cur:
        out.append(cur)
    clean = []
    for c in out:
        while c and c[0] in ("sudo", "xargs", "exec", "time", "command", "nohup", "env"):
            c = c[1:]
        if c:
            clean.append(c)
    return clean


def paths(args: list) -> list:
    out = []
    for a in args:
        e = os.path.expanduser(a)
        hits = glob.glob(e)
        out += hits or [e]
    return out


def summary(line: str) -> tuple:
    facts, touches = [], False
    for c in commands(line):
        name, args = c[0], c[1:]
        if name == "rm":
            ops = [a for a in args if not a.startswith("-") or a == "-"]
            for p in paths(ops)[:3]:
                f, t = describe(p)
                facts.append(f)
                touches |= t
        elif name in ("chmod", "chown"):
            ops = [a for a in args if not a.startswith("-")]
            for p in paths(ops[1:])[:3]:
                f, t = describe(p)
                facts.append(f.split(";")[0] + "; every file below would change")
                touches |= t
        elif name == "git" and args[:1] == ["clean"]:
            flags = "".join(a.lstrip("-") for a in args[1:] if a.startswith("-"))
            dry = ["clean", "-n"] + (["-d"] if "d" in flags else []) + (["-x"] if "x" in flags else [])
            gone = [l[len("Would remove "):] for l in git(dry).splitlines() if l.startswith("Would remove ")]
            size = 0
            for g in gone:
                for root, _, names in os.walk(g) if os.path.isdir(g) else [("", [], [g])]:
                    for n in names:
                        try:
                            size += os.lstat(os.path.join(root, n)).st_size
                        except OSError:
                            pass
            shown = ", ".join(gone[:4]) + (f" and {len(gone) - 4} more" if len(gone) > 4 else "")
            facts.append(f"git clean would delete {len(gone)} item(s), {human(size)}: {shown or 'nothing'}"
                         "; none of it is in git, so it cannot be restored")
            touches |= bool(gone)
        elif name == "git" and args[:1] == ["reset"] and "--hard" in args:
            ch = [l for l in git(["status", "--porcelain"]).splitlines() if not l.startswith("??")]
            facts.append(f"{len(ch)} uncommitted change(s) would be thrown away"
                         + (": " + ", ".join(l[3:] for l in ch[:4]) if ch else ""))
            touches |= bool(ch)
        elif name == "git" and args[:1] == ["push"]:
            facts.append("would overwrite the branch history on GitHub")
            touches = True
        elif name == "dd":
            of = [a[3:] for a in args if a.startswith("of=")]
            for p in of[:1]:
                f, t = describe(os.path.expanduser(p)) if not p.startswith("/dev/") else (f"{p}: a device", True)
                facts.append("dd would overwrite " + f)
                touches |= t
        elif name in ("kill", "killall"):
            mine = sum(1 for d in os.listdir("/proc") if d.isdigit())
            facts.append(f"{mine} running process(es) visible to you, Termux included")
            touches = True
        elif name in ("curl", "wget"):
            urls = [a for a in args if "://" in a]
            facts.append(f"would download and run {urls[0] if urls else 'a script'} without showing it")
            touches = True
    if ">" in line:
        for rc in (".bashrc", ".bash_profile", ".profile"):
            p = os.path.join(HOME, rc)
            if rc in line and os.path.exists(p):
                n = sum(1 for _ in open(p, errors="replace"))
                facts.append(f"~/{rc} has {n} line(s) that would be replaced, including the nyx setup")
                touches = True
    return facts[:3], touches


def q(p: str) -> str:
    """a path you can paste: ~/... when under home, quoted if it has odd characters."""
    s = short(p)
    if s.startswith("~/") and shlex.quote(s[2:]) == s[2:]:
        return s
    return shlex.quote(os.path.abspath(p))


def instead(line: str) -> str:
    """One specific, safer command, built by rules from the facts. Never from the model."""
    day = time.strftime("%Y%m%d")
    for c in commands(line):
        name, args = c[0], c[1:]
        if name == "rm":
            ops = [a for a in args if not a.startswith("-")]
            real = [p for p in paths(ops) if os.path.lexists(p)]
            if not real:
                return "ls -d " + " ".join(shlex.quote(a) for a in ops) + "   (check the name first)"
            arch = os.path.join(HOME, "nyx_gpu", "archive")
            p = real[0]
            dest = os.path.join(arch, f"{os.path.basename(os.path.normpath(p))}_{day}")
            more = f"   (then the other {len(real) - 1})" if len(real) > 1 else ""
            return f"mkdir -p ~/nyx_gpu/archive && mv {q(p)} {q(dest)}{more}"
        if name in ("chmod", "chown"):
            ops = [a for a in args if not a.startswith("-")]
            if len(ops) >= 2:
                return f"{name} {ops[0]} {' '.join(q(p) for p in paths(ops[1:])[:1])}   (just the folder itself)"
        if name == "git" and args[:1] == ["clean"]:
            flags = "".join(a.lstrip("-") for a in args[1:] if a.startswith("-"))
            return "git clean -n" + "".join(f for f in "dx" if f in flags) + "   (lists what would go, deletes nothing)"
        if name == "git" and args[:1] == ["reset"] and "--hard" in args:
            return "git stash   (sets your changes aside; git stash pop brings them back)"
        if name == "git" and args[:1] == ["push"]:
            return "git pull --rebase && git push"
        if name == "dd":
            of = [a[3:] for a in args if a.startswith("of=")]
            return f"ls -l {shlex.quote(of[0]) if of else ''}   (check the target first)"
        if name == "killall":
            return f"pkill -x {shlex.quote(args[-1]) if args else 'NAME'}   (or nyx coop to stop just Nyx)"
        if name == "kill":
            return "nyx coop   (stops just Nyx)"
        if name in ("curl", "wget"):
            urls = [a for a in args if "://" in a]
            u = shlex.quote(urls[0]) if urls else "URL"
            return f"curl -fsSL {u} -o install.sh && less install.sh   (read it before running it)"
    if ">" in line:
        for rc in (".bashrc", ".bash_profile", ".profile"):
            if rc in line:
                return line.replace(">", ">>", 1) if ">>" not in line else ""
    return ""


if __name__ == "__main__":
    line = " ".join(sys.argv[1:])
    f, _ = summary(line)
    print("\n".join(f) or "(nothing found)")
    i = instead(line)
    if i:
        print("instead: " + i)
