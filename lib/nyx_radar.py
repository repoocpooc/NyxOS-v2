"""nyx_radar - what's around you, what's new, and what's moving with you.

Stage 1: Wi-Fi (live) + places. Stage 2 adds Bluetooth through the same door.
Everything Radar records is sealed in the vault: scans can be added without
you; reading them needs your fingerprint. The ledger gets counts only.

"Moving with you" (a topological test, after BLE-Doubt and AirGuard): within
the window (default: the last 24 h, the whole day as AirGuard recommends), a
device seen at >= 3 of your distinct places, >= 840 m apart, over >= 10 min.
Your usual places (seen on >= 3 different days in 30) are labelled, so a
neighbour's network is easy to tell from something that travels with you.

  nyx radar                 scan now, then report (fingerprint)
  nyx radar report [hours]  report without scanning
  nyx radar watch [secs]    keep scanning; fingerprint once; alerts only
  nyx radar trust <id|name> never flag your own device (untrust to undo)
  nyx radar ingest [file]   add observations in the v1 contract (no fingerprint)
  nyx radar contract        print the v1 input contract (for the Kotlin bridge)
  nyx radar setup           create the vault (once)
"""
import json
import math
import os
import signal
import subprocess
import sys
import time

LIB = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, LIB)
import nyx_events as ev  # noqa: E402
import nyx_vault as vault  # noqa: E402
from nyx_approve import Refused  # noqa: E402

NYX = os.environ.get("NYX_HOME", os.path.dirname(LIB))
DIR = os.path.join(NYX, "logs", "radar")
TRUST = os.path.join(DIR, "trust.jsonl")
AAD_SCAN, AAD_TRUST = b"nyx-radar-scan-v1", b"nyx-radar-trust-v1"
PLACE_M, FOLLOW_M, FOLLOW_S, FOLLOW_PLACES = 250, 840, 600, 3
USUAL_DAYS, HISTORY_DAYS, MAX_ACC_M = 3, 30, 250
SOURCES = ("wifi", "ble", "bt")
CONTRACT = """nyx radar input contract v1 (for the Kotlin bridge and anything else)
One JSON object per line, sent to:  nyx radar ingest FILE   (or on stdin)
  src   "wifi" | "ble" | "bt"            required
  id    hardware address, aa:bb:cc:..     required
  t     time, ms since 1970               optional (default: now)
  name  network or device name            optional
  rssi  signal, dBm (int)                 optional
  lat, lon, acc   where it was seen (acc in metres)   optional
  vendor  maker name, if known            optional
  raw     advertisement bytes, base64 (BLE)  optional, for address linking
Lines are sealed into the vault at once; nothing is kept in the clear."""


# ---------- inputs ----------
def _api(cmd, timeout=40):
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout)
        return json.loads(p.stdout or b"null")
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None


def scan_wifi() -> list:
    d = _api(["termux-wifi-scaninfo"])
    if not isinstance(d, list):
        raise Refused("Wi-Fi scan failed (is Wi-Fi on, and Termux:API allowed location?)")
    out = []
    for n in d:
        if isinstance(n, dict) and n.get("bssid"):
            out.append({"src": "wifi", "id": str(n["bssid"]).lower(), "name": n.get("ssid") or "",
                        "rssi": n.get("rssi"), "freq": n.get("frequency_mhz"), "caps": n.get("capabilities", "")})
    return out


def locate():
    d = _api(["termux-location", "-p", "network", "-r", "once"], timeout=30)
    if isinstance(d, dict) and "latitude" in d:
        return {"lat": d["latitude"], "lon": d["longitude"], "acc": d.get("accuracy", 9999)}
    return None


# ---------- sealed storage ----------
def _append(path: str, blob: str) -> None:
    os.makedirs(DIR, mode=0o700, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a") as f:
        f.write(json.dumps({"v": 1, "s": blob}) + "\n")


def store(scan: dict) -> None:
    month = time.strftime("%Y-%m", time.localtime(scan["t"] / 1000))
    _append(os.path.join(DIR, f"obs_{month}.jsonl"), vault.seal(json.dumps(scan).encode(), AAD_SCAN))


def _read(path: str, opener, aad: bytes):
    bad = 0
    try:
        with open(path) as f:
            for line in f:
                try:
                    yield json.loads(opener.open(json.loads(line)["s"], aad))
                except Exception:
                    bad += 1
    except OSError:
        return
    if bad:
        print(f"  ({bad} record(s) in {os.path.basename(path)} did not open - changed or damaged)", file=sys.stderr)


def load(opener) -> list:
    since = (time.time() - HISTORY_DAYS * 86400) * 1000
    files = sorted(f for f in os.listdir(DIR) if f.startswith("obs_")) if os.path.isdir(DIR) else []
    scans = [s for f in files[-2:] for s in _read(os.path.join(DIR, f), opener, AAD_SCAN) if s.get("t", 0) >= since]
    return sorted(scans, key=lambda s: s["t"])


def trusted(opener) -> set:
    keys = set()
    for r in _read(TRUST, opener, AAD_TRUST):
        (keys.add if r.get("op") == "add" else keys.discard)(r.get("key", "").lower())
    return keys


# ---------- analysis ----------
def meters(a, b) -> float:
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 12742000 * math.asin(math.sqrt(h))


def places(scans: list):
    """assign each located scan to a place (within PLACE_M of its first visit)"""
    centers, days, where = [], [], {}
    for i, s in enumerate(scans):
        loc = s.get("loc")
        if not loc or loc.get("acc", 9999) > MAX_ACC_M:
            continue
        p = (loc["lat"], loc["lon"])
        near = min(range(len(centers)), key=lambda k: meters(p, centers[k]), default=None)
        if near is None or meters(p, centers[near]) > PLACE_M:
            centers.append(p)
            days.append(set())
            near = len(centers) - 1
        days[near].add(time.strftime("%Y-%m-%d", time.localtime(s["t"] / 1000)))
        where[i] = near
    usual = {k for k, d in enumerate(days) if len(d) >= USUAL_DAYS}
    return centers, usual, where


def _label(k, centers, usual) -> str:
    if k in usual:
        return f"usual place {chr(65 + sorted(usual).index(k) % 26)}"
    if usual:
        a = min(usual, key=lambda u: meters(centers[k], centers[u]))
        return f"place {k + 1} ({meters(centers[k], centers[a]) / 1000:.1f} km from {_label(a, centers, usual)})"
    return f"place {k + 1}"


def _randomized(mac: str) -> bool:
    try:
        return bool(int(mac.split(":")[0], 16) & 2)     # locally administered: phones, hotspots
    except ValueError:
        return False


def analyze(scans: list, trust: set, hours: float = 24, now_ms: float = None) -> dict:
    now_ms = now_ms or time.time() * 1000
    since = now_ms - hours * 3600 * 1000
    centers, usual, where = places(scans)
    first, seen, last_scan = {}, {}, (scans[-1]["t"] if scans else 0)
    for i, s in enumerate(scans):
        for o in s.get("obs", []):
            dev = o["id"]
            first.setdefault(dev, s["t"])
            if s["t"] >= since and dev not in trust and (o.get("name") or "").lower() not in trust:
                seen.setdefault(dev, []).append((s["t"], where.get(i), o))
    yours = {where[i] for i, s in enumerate(scans) if s["t"] >= since and i in where}
    following, new = [], []
    for dev, hits in seen.items():
        at = [(t, k) for t, k, _ in hits if k is not None]
        ks = {k for _, k in at}
        name, src = hits[-1][2].get("name") or "(hidden)", hits[-1][2]["src"]
        if first[dev] == last_scan and hits[-1][0] == last_scan:
            new.append((dev, name, src, hits[-1][2].get("rssi")))
        if len(ks) < FOLLOW_PLACES:
            continue
        spread = max(meters(centers[a], centers[b]) for a in ks for b in ks)
        span = (max(t for t, _ in at) - min(t for t, _ in at)) / 1000
        if spread >= FOLLOW_M and span >= FOLLOW_S:
            following.append({"id": dev, "name": name, "src": src, "places": len(ks), "of": len(yours),
                              "km": spread / 1000, "hours": span / 3600, "random": _randomized(dev),
                              "where": [_label(k, centers, usual) for k in sorted(ks)], "ks": ks})
    together = [(a["name"], b["name"]) for i, a in enumerate(following) for b in following[i + 1:]
                if a["src"] != b["src"] and len(a["ks"] & b["ks"]) >= FOLLOW_PLACES]
    return {"following": following, "new": new, "together": together, "nets": len(scans[-1]["obs"]) if scans else 0,
            "located": bool(scans and scans[-1].get("loc")), "places": len(yours), "usual": len(usual)}


def report(r: dict, hours: float) -> None:
    print(f"{r['nets']} nearby in the last scan. You were at {r['places']} place(s) in the last {hours:g} h"
          f" ({r['usual']} usual place(s) learned).")
    if not r["located"]:
        print("  (no location for the last scan: places and 'moving with you' need location)")
    if r["new"]:
        print(f"{len(r['new'])} new here, never seen before:")
        for dev, name, src, rssi in sorted(r["new"], key=lambda x: -(x[3] or -999))[:8]:
            tag = "  randomized address: a phone or portable hotspot" if src == "wifi" and _randomized(dev) else ""
            print(f"  {name[:28]:<28} {src:<4} {rssi if rssi is not None else '?':>4} dBm{tag}")
    if r["following"]:
        print(f"{len(r['following'])} may be MOVING WITH YOU:")
        for f in r["following"]:
            kind = (", phone/portable hotspot" if f["random"] else ", fixed router-style address") if f["src"] == "wifi" else ""
            print(f"  {f['name'][:28]} ({f['src']}{kind}): seen at {f['places']} of your {f['of']} places,"
                  f" {f['km']:.1f} km apart, over {f['hours']:.1f} h")
            print(f"    where: {', '.join(f['where'])}")
            print(f"    yours? mark it: nyx radar trust {f['id']}")
    else:
        print("Nothing is moving with you.")
    for a, b in r["together"]:
        print(f"  NOTE: {a} and {b} travel together (different radios, same places)")


# ---------- commands ----------
def _summary(r: dict) -> dict:
    return {"nets": r["nets"], "new": len(r["new"]), "following": len(r["following"]),
            "located": "yes" if r["located"] else "no"}


def cmd_scan(hours: float) -> int:
    obs, loc = scan_wifi(), locate()
    store({"t": int(time.time() * 1000), "via": "wifi", "loc": loc, "obs": obs})
    o = vault.unlock("Read Nyx Radar findings")
    r = analyze(load(o), trusted(o), hours)
    report(r, hours)
    ev.emit("radar", "scan", "scanned", **_summary(r))
    return 0


def cmd_report(hours: float) -> int:
    o = vault.unlock("Read Nyx Radar findings")
    r = analyze(load(o), trusted(o), hours)
    report(r, hours)
    return 0


def cmd_watch(every: int) -> int:
    every = max(30, every)
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))   # nyx coop stops it cleanly
    o = vault.unlock("Start Nyx Radar watch")
    scans, trust, told = load(o), trusted(o), set()
    ev.emit("radar", "watch", "watch started", every=every)
    print(f"watching every {every} s - Ctrl-C (or nyx coop) to stop")
    try:
        while True:
            try:
                s = {"t": int(time.time() * 1000), "via": "wifi", "loc": locate(), "obs": scan_wifi()}
                store(s)
                scans.append(s)
                r = analyze(scans, trust)
                fresh = [f for f in r["following"] if f["id"] not in told]
                print(time.strftime("%H:%M"), f"{r['nets']} nearby, {len(r['new'])} new, {len(r['following'])} moving with you")
                if fresh:
                    told.update(f["id"] for f in fresh)
                    subprocess.run(["termux-notification", "--id", "nyxradar", "--priority", "high",
                                    "-t", "Nyx Radar", "-c", "Something may be moving with you - run: nyx radar report"],
                                   capture_output=True, timeout=10)
                    ev.emit("radar", "alert", "moving with you", count=len(fresh))
            except Refused as e:
                print(f"  {e}", file=sys.stderr)
            time.sleep(every)
    except KeyboardInterrupt:
        print()
    finally:
        ev.emit("radar", "watch", "watch stopped")
    return 0


def cmd_trust(key: str, add: bool) -> int:
    _append(TRUST, vault.seal(json.dumps({"op": "add" if add else "del", "key": key.lower(),
                                          "t": int(time.time() * 1000)}).encode(), AAD_TRUST))
    print(f"  {'trusted' if add else 'no longer trusted'}: {key}")
    return 0


def cmd_ingest(path: str) -> int:
    f = sys.stdin if path in (None, "-") else open(path)
    obs, bad, now = [], 0, int(time.time() * 1000)
    for line in f:
        try:
            o = json.loads(line)
            assert o.get("src") in SOURCES and isinstance(o.get("id"), str) and o["id"]
        except (ValueError, AssertionError, AttributeError):
            bad += bool(line.strip())
            continue
        o["id"], o["t"] = o["id"].lower(), int(o.get("t") or now)
        obs.append(o)
    groups = {}
    for o in obs:                                    # one sealed scan per minute of observations
        groups.setdefault(o["t"] // 60000, []).append(o)
    for minute, g in sorted(groups.items()):
        located = [o for o in g if "lat" in o and "lon" in o]
        loc = ({"lat": located[0]["lat"], "lon": located[0]["lon"], "acc": located[0].get("acc", 9999)}
               if located else None)
        clean = [{k: v for k, v in o.items() if k not in ("lat", "lon", "acc", "t")} for o in g]
        store({"t": g[0]["t"], "via": "ingest", "loc": loc, "obs": clean})
    ev.emit("radar", "ingest", "observations added", n=len(obs), bad=bad)
    print(f"  ingested {len(obs)} observation(s) into {len(groups)} sealed scan(s); {bad} bad line(s) skipped")
    return 0 if not bad else 1


def main(argv: list) -> int:
    cmd, args = (argv[0] if argv else "scan"), argv[1:]
    try:
        if cmd == "scan":
            return cmd_scan(24)
        if cmd == "report":
            return cmd_report(float(args[0]) if args else 24)
        if cmd == "watch":
            return cmd_watch(int(args[0]) if args else 120)
        if cmd in ("trust", "untrust") and len(args) == 1:
            return cmd_trust(args[0], cmd == "trust")
        if cmd == "ingest":
            return cmd_ingest(args[0] if args else None)
        if cmd == "contract":
            print(CONTRACT)
            return 0
        if cmd == "setup":
            return vault.setup()
    except Refused as e:
        print(f"nyx radar: {e}", file=sys.stderr)
        return 1
    except (ValueError, OSError) as e:
        print(f"nyx radar: {e}", file=sys.stderr)
        return 1
    print("usage: nyx radar [scan|report [h]|watch [s]|trust X|untrust X|ingest [file]|contract|setup]",
          file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
