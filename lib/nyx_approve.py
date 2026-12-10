"""nyx_approve - one approval queue for NyxOS v2 (Phase 1 kernel).

Every "may I?" becomes ledger events (src "approve"):
  pending -> approved | hold | not_approved,   approved -> ran
The ledger never holds the command text: only a keyed fingerprint of it
(HMAC-SHA256, key in ~/.nyx, so short commands can't be guessed back).

Approving needs your fingerprint. A key inside the phone's security chip
(Android Keystore, usable only 5 s after a fingerprint or unlock) signs
"id | command fingerprint | time"; the signature goes in the ledger and is
checked before a held command runs. A held command is stored encrypted
(AES-256-GCM) with a key the chip re-creates from your fingerprint: the key
itself is never saved. The model can request; only you can approve.

  nyx approvals [list]      pending and held requests
  nyx approvals audit       re-check every approval signature with the chip
  nyx approvals setup       create the keys (once)
  nyx approve <id>          show a held command, then approve and run it
  nyx deny <id>             not approved; a held command is destroyed

Dependency with a reason: python-cryptography (from pkg, not pip) for
AES-GCM, which the standard library lacks. Only holds need it; without it
holds are refused and approvals still work (fail closed).
"""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time

LIB = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, LIB)
import nyx_events as ev  # noqa: E402

NYX = os.environ.get("NYX_HOME", os.path.dirname(LIB))
HOLD_DIR = os.path.join(NYX, "logs", "approvals")
KEY_DIR = os.path.expanduser(os.environ.get("NYX_KEY_DIR", "~/.nyx"))
MAC_KEY = os.path.join(KEY_DIR, "approve.key")
SIGN_KEY, HOLD_KEY = "nyx-approve", "nyx-hold"
WINDOW = 5                                    # seconds a chip key works after a fingerprint
FINAL = ("ran", "not_approved")
SECRETS = [r"AKIA[0-9A-Z]{16}", r"\bgh[pousr]_[A-Za-z0-9]{30,}", r"\bgithub_pat_\w{20,}",
           r"\bsk-(ant-)?[A-Za-z0-9_\-]{20,}", r"\bxox[abprs]-[A-Za-z0-9\-]{10,}",
           r"\bhf_[A-Za-z0-9]{30,}", r"(?i)authorization:\s*(bearer|basic)\s+\S+",
           r"(?i)\b(password|passwd|token|secret|api[_-]?key)\s*=\s*\S{6,}"]


class Refused(Exception):
    pass


# ---------- small helpers ----------
def _run(cmd, data=b"", timeout=60):
    try:
        p = subprocess.run(cmd, input=data, capture_output=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Refused(f"{cmd[0]} failed: {e}")
    return p.returncode, p.stdout, p.stderr


def _mac_key() -> bytes:
    try:
        with open(MAC_KEY, "rb") as f:
            return f.read()
    except OSError:
        raise Refused("no approval keys yet - run: nyx approvals setup")


def fingerprint(cmd: str) -> str:
    """keyed fingerprint of the exact command (never the text)"""
    return hmac.new(_mac_key(), cmd.encode(), hashlib.sha256).hexdigest()[:32]


def has_secret(cmd: str) -> bool:
    return any(re.search(p, cmd) for p in SECRETS)


def _sign(alias: str, alg: str, data: bytes) -> bytes:
    rc, out, err = _run(["termux-keystore", "sign", alias, alg], data)
    if rc != 0 or not out:
        raise Refused("the security chip refused to sign (no recent fingerprint)")
    return out


def _verify(alias: str, alg: str, data: bytes, sig: bytes) -> bool:
    os.makedirs(HOLD_DIR, mode=0o700, exist_ok=True)
    fd, path = tempfile.mkstemp(dir=HOLD_DIR, suffix=".sig")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(sig)
        rc, out, _ = _run(["termux-keystore", "verify", alias, alg, path], data)
        return rc == 0 and out.strip() == b"true"
    finally:
        os.unlink(path)


def touch(why: str) -> None:
    """ask for a fingerprint; opens the chip's 5-second window.
    termux-fingerprint sometimes answers an instant FAILURE (no prompt shown, no
    attempts, no errors), seen on the Fold 8 on every other call: retry those.
    Retrying never lowers the bar: only a real SUCCESS gets through."""
    r = {}
    for _ in range(3):
        t0 = time.monotonic()
        rc, out, _ = _run(["termux-fingerprint", "-t", "Nyx approval", "-d", why[:120]], timeout=90)
        try:
            r = json.loads(out or b"{}")
        except ValueError:
            r = {"auth_result": "AUTH_RESULT_SUCCESS" if b"AUTH_RESULT_SUCCESS" in out else ""}
        if r.get("auth_result") == "AUTH_RESULT_SUCCESS":
            return
        if r.get("errors") or r.get("failed_attempts") or time.monotonic() - t0 > 3:
            break                                 # a real answer from you: don't ask again
        time.sleep(1)
    errs = ", ".join(map(str, r.get("errors") or []))
    raise Refused("fingerprint not accepted" + (f" ({errs})" if errs else ""))


def _hold_key() -> bytes:
    """re-created by the chip each time (RSA signatures are deterministic); never stored"""
    return hashlib.sha256(b"nyx-hold-v1|" + _sign(HOLD_KEY, "SHA256withRSA", b"nyx-hold-key-v1\n")).digest()


def _aesgcm():
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        return AESGCM
    except ImportError:
        raise Refused("holding is off: encryption library missing - run: pkg install python-cryptography")


# ---------- ledger view (derived, never stored) ----------
def _records():
    """ev.records() gives (file, line number, text) in seq order: parse the text"""
    out = []
    for _, _, line in ev.records():
        try:
            r = json.loads(line)
        except ValueError:
            continue                              # a damaged line; nyx log verify reports it
        if isinstance(r, dict):
            out.append(r)
    return out


def state() -> dict:
    """id -> {"state", "from", "what", "cmd", "t", "sig", "at", "by"} from the ledger"""
    out = {}
    for r in _records():
        if r.get("src") != "approve":
            continue
        d = r.get("data") or {}
        i = d.get("id")
        if not i:
            continue
        cur = out.setdefault(i, {"t": r.get("t", "")})
        cur["state"] = r.get("kind")
        for k in ("from", "cmd", "at", "sig", "by"):
            if k in d:
                cur[k] = d[k]
        if r.get("kind") == "pending":
            cur["what"] = r.get("msg", "")
    return out


def _new_id() -> str:
    used = state()
    while True:
        i = "a" + secrets.token_hex(2)
        if i not in used:
            return i


def _payload(i: str, mac: str, at: str) -> bytes:
    return f"nyx-approve-v1|{i}|{mac}|{at}".encode()


# ---------- the queue ----------
def request(src: str, what: str, cmd: str) -> tuple:
    i, mac = _new_id(), fingerprint(cmd)
    ev.emit("approve", "pending", what, id=i, **{"from": src}, cmd=mac)
    return i, mac


def approve(i: str, mac: str, by: str) -> None:
    """call within WINDOW seconds of touch(): the chip signs this exact request"""
    at = time.strftime("%Y-%m-%dT%H:%M:%S")
    sig = _sign(SIGN_KEY, "SHA256withECDSA", _payload(i, mac, at))
    ev.emit("approve", "approved", "approved", id=i, by=by, cmd=mac, at=at,
            sig=base64.b64encode(sig).decode())


def deny(i: str, by: str) -> None:
    p = os.path.join(HOLD_DIR, i + ".hold")
    if os.path.exists(p):
        os.unlink(p)
    ev.emit("approve", "not_approved", "not approved", id=i, by=by)


def hold(i: str, mac: str, cmd: str, by: str) -> None:
    """call within WINDOW seconds of touch()"""
    if has_secret(cmd):
        raise Refused("it contains what looks like a key or password - approve or refuse it now")
    AESGCM = _aesgcm()
    nonce = secrets.token_bytes(12)
    blob = json.dumps({"cmd": cmd, "cwd": os.getcwd()}).encode()
    ct = AESGCM(_hold_key()).encrypt(nonce, blob, i.encode())
    os.makedirs(HOLD_DIR, mode=0o700, exist_ok=True)
    p = os.path.join(HOLD_DIR, i + ".hold")
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({"n": base64.b64encode(nonce).decode(), "c": base64.b64encode(ct).decode()}, f)
    ev.emit("approve", "hold", "on hold", id=i, by=by, cmd=mac)


def unhold(i: str) -> dict:
    """call within WINDOW seconds of touch(); returns {"cmd", "cwd"}"""
    AESGCM = _aesgcm()
    try:
        with open(os.path.join(HOLD_DIR, i + ".hold")) as f:
            h = json.load(f)
        blob = AESGCM(_hold_key()).decrypt(base64.b64decode(h["n"]), base64.b64decode(h["c"]), i.encode())
    except Refused:
        raise
    except Exception:
        raise Refused("held command is missing or was tampered with")
    return json.loads(blob)


def check(i: str, cmd: str) -> bool:
    """the gate before running: approved, unused, same command, chip signature valid"""
    s = state().get(i, {})
    if s.get("state") != "approved" or s.get("cmd") != fingerprint(cmd):
        return False
    try:
        sig = base64.b64decode(s.get("sig", ""))
    except ValueError:
        return False
    return _verify(SIGN_KEY, "SHA256withECDSA", _payload(i, s["cmd"], s.get("at", "")), sig)


# ---------- entry points ----------
def guard(choice: str, what: str, cmd: str) -> int:
    """called by nyx guard with the typed line on stdin: yes | hold | no"""
    try:
        i, mac = request("guard", what, cmd)
    except Refused as e:
        print(f"  nyx approve: {e}", file=sys.stderr)
        return 1
    try:
        if choice == "yes":
            touch("Run this flagged command")
            approve(i, mac, "terminal")
            if not check(i, cmd):
                raise Refused("approval did not verify with the chip")
            ev.emit("approve", "ran", "ran", id=i)
            return 0
        if choice == "hold":
            touch("Hold this command (stored encrypted)")
            hold(i, mac, cmd, "terminal")
            try:
                subprocess.run(["termux-notification", "--id", "nyxapprove", "-t", "Nyx: held for you",
                                "-c", f"{i}: {what[:80]} - nyx approvals"], capture_output=True, timeout=10)
            except (OSError, subprocess.TimeoutExpired):
                pass
            print(f"  held as {i}", file=sys.stderr)
            return 0
    except Refused as e:
        print(f"  nyx approve: {e}", file=sys.stderr)
        deny(i, "refused")
        return 1
    deny(i, "terminal")
    return 1


def cli_approve(i: str) -> int:
    s = state().get(i)
    if not s or s.get("state") != "hold":
        print(f"nyx approve: {i} is not on hold" + (f" (it is {s['state']})" if s else ""), file=sys.stderr)
        return 1
    touch(f"Show held command {i}")
    h = unhold(i)
    if fingerprint(h["cmd"]) != s.get("cmd"):
        print("nyx approve: held command does not match its ledger fingerprint - refused", file=sys.stderr)
        return 1
    print(f"  held {i}: {s.get('what', '')}\n  folder:  {h['cwd']}\n  command: {h['cmd']}")
    if input("  run it? [y/N] ").strip().lower() != "y":
        print("  left on hold")
        return 0
    touch(f"Approve and run {i}")
    approve(i, s["cmd"], "terminal")
    if not check(i, h["cmd"]):
        print("nyx approve: approval did not verify - not run", file=sys.stderr)
        return 1
    os.unlink(os.path.join(HOLD_DIR, i + ".hold"))
    rc = subprocess.run(["bash", "-c", h["cmd"]], cwd=h["cwd"] if os.path.isdir(h["cwd"]) else None).returncode
    ev.emit("approve", "ran", "ran", id=i, rc=rc)
    return rc


def cli_list() -> int:
    open_ = {i: s for i, s in state().items() if s.get("state") in ("pending", "hold")}
    if not open_:
        print("no pending or held approvals")
        return 0
    for i, s in sorted(open_.items(), key=lambda x: x[1]["t"]):
        print(f"  {i}  {s['state']:<8} {s['t'][:16].replace('T', ' ')}  {s.get('from', '?'):<6} {s.get('what', '')[:60]}")
    print("  approve: nyx approve <id>    refuse: nyx deny <id>")
    return 0


def cli_audit() -> int:
    good = bad = 0
    for i, s in state().items():
        if "sig" not in s:
            continue
        try:
            ok = _verify(SIGN_KEY, "SHA256withECDSA", _payload(i, s["cmd"], s.get("at", "")), base64.b64decode(s["sig"]))
        except Refused:
            ok = False
        good, bad = good + ok, bad + (not ok)
        if not ok:
            print(f"  BAD signature: {i}")
    print(f"audit: {good} approvals verified by the chip, {bad} bad")
    return 0 if bad == 0 else 1


def setup() -> int:
    os.makedirs(KEY_DIR, mode=0o700, exist_ok=True)
    if not os.path.exists(MAC_KEY):
        fd = os.open(MAC_KEY, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(secrets.token_bytes(32))
        print("  made the fingerprint key (~/.nyx/approve.key)")
    _, out, _ = _run(["termux-keystore", "list"])
    have = out.decode(errors="replace")
    for alias, alg, size in ((SIGN_KEY, "EC", "256"), (HOLD_KEY, "RSA", "2048")):
        if f'"{alias}"' in have:
            print(f"  chip key {alias}: already there")
            continue
        rc, _, err = _run(["termux-keystore", "generate", alias, "-a", alg, "-s", size, "-u", str(WINDOW)])
        if rc != 0:
            print(f"  chip key {alias}: FAILED {err.decode(errors='replace')[:200]}", file=sys.stderr)
            return 1
        print(f"  chip key {alias}: made ({alg}, works {WINDOW} s after a fingerprint)")
    return 0


def main(argv: list) -> int:
    cmd, args = (argv[0] if argv else "approvals"), argv[1:]
    try:
        if cmd == "guard" and len(args) >= 3 and args[1] == "--what":
            return guard(args[0], args[2], sys.stdin.read())
        if cmd == "approvals":
            sub = args[0] if args else "list"
            return {"list": cli_list, "audit": cli_audit, "setup": setup}.get(sub, lambda: _usage())()
        if cmd in ("approve", "deny") and len(args) == 1:
            if cmd == "deny":
                s = state().get(args[0])
                if not s or s.get("state") not in ("pending", "hold"):
                    print(f"nyx deny: {args[0]} is not pending or held", file=sys.stderr)
                    return 1
                deny(args[0], "terminal")
                print(f"  {args[0]}: not approved" + (" - held command destroyed" if s["state"] == "hold" else ""))
                return 0
            return cli_approve(args[0])
    except Refused as e:
        print(f"nyx {cmd}: {e}", file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):
        print()
        return 1
    return _usage()


def _usage() -> int:
    print("usage: nyx approvals [list|audit|setup] | nyx approve <id> | nyx deny <id>", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
