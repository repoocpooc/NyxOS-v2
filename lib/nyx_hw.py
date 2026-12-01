"""nyx hw — what hardware can Nyx reach on this phone?

  nyx hw probe            ask each source once, print a table
  nyx hw probe --json     same, as JSON

Read-only: nothing is switched on, sent or changed. Each source gets one
question with a time limit. Summaries leave out identifying values (no
coordinates, network names, hardware addresses or phone IDs). The last result
is saved to logs/hw_probe.json so the kernel can plan around what answered.
"""
import json
import os
import shutil
import subprocess
import sys
import time

NYX = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(NYX, "logs", "hw_probe.json")


def parse(text: str):
    """Last JSON value in the output (some tools print several), or None."""
    dec, i, last = json.JSONDecoder(), 0, None
    while i < len(text):
        j = min([k for k in (text.find("{", i), text.find("[", i)) if k >= 0], default=-1)
        if j < 0:
            break
        try:
            last, i = dec.raw_decode(text, j)
        except ValueError:
            i = j + 1
    return last


# ------------------------------------------------------------ summaries
def s_battery(d):
    return f"{d.get('percentage')}% {str(d.get('status', '')).lower()}, {d.get('temperature', '?')}°C"


def s_sensor_list(d):
    names = [n.lower() for n in d.get("sensors", [])]
    want = ["accelerometer", "gyroscope", "rotation vector", "magnetic", "proximity", "light", "pressure", "step"]
    have = [w for w in want if any(w in n for n in names)]
    return f"{len(names)} sensors; has: {', '.join(have) or 'none of the common ones'}"


def s_sample(d):
    if not isinstance(d, dict) or not d:
        raise ValueError("no reading")
    name, v = next(iter(d.items()))
    return f"{len(v.get('values', []))} values from '{name}'"


def s_wifi(d):
    if str(d.get("supplicant_state", "")).upper() != "COMPLETED":
        return f"not connected ({d.get('supplicant_state', '?')})"
    f = d.get("frequency_mhz") or 0
    band = "6 GHz" if f >= 5925 else "5 GHz" if f >= 4900 else "2.4 GHz" if f else "?"
    return f"connected, {d.get('rssi')} dBm, {band}, {d.get('link_speed_mbps')} Mbps"


def s_count(what):
    return lambda d: f"{len(d)} {what}"


def s_cells(d):
    types = sorted({str(c.get("type", "?")).upper() for c in d})
    return f"{len(d)} cells ({', '.join(types) or 'none'})"


def s_location(d):
    return f"fix via {d.get('provider', '?')}, ±{round(float(d.get('accuracy', 0)))} m"


def s_audio(d):
    return f"output rate {d.get('PROPERTY_OUTPUT_SAMPLE_RATE', '?')} Hz, {len(d)} fields"


def s_ir(d):
    return f"{len(d)} frequency ranges" if d else "no IR emitter"


# --------------------------------------------------- local (non-API) sources
def local_thermal():
    temps = []
    base = "/sys/class/thermal"
    for z in sorted(os.listdir(base)) if os.path.isdir(base) else []:
        try:
            with open(os.path.join(base, z, "temp")) as f:
                t = int(f.read().strip())
            temps.append(t / 1000 if t > 1000 else t)
        except (OSError, ValueError):
            pass
    if not temps:
        raise PermissionError("no readable thermal zones")
    real = [t for t in temps if -30 <= t <= 100]     # some zones report limits or other units
    hot = f"hottest {max(real):.0f}°C" if real else "no plausible temperatures"
    return f"{len(temps)} zones readable, {hot}"


def local_load():
    with open("/proc/loadavg") as f:
        a = f.read().split()
    return f"load {a[0]} {a[1]} {a[2]}, {os.cpu_count()} cores"


def local_battery_sys():
    with open("/sys/class/power_supply/battery/capacity") as f:
        return f"{f.read().strip()}% (direct read)"


def local_model():
    r = subprocess.run(["getprop", "ro.product.model"], capture_output=True, text=True, timeout=5)
    a = subprocess.run(["getprop", "ro.build.version.release"], capture_output=True, text=True, timeout=5)
    return f"{r.stdout.strip() or '?'}, Android {a.stdout.strip() or '?'}"


_SENSORS = None


def sensor_sample(*keys):
    """One reading from the first sensor whose real name contains a key.
    Uses the exact name from `termux-sensor -l`, since vendors name sensors differently."""
    global _SENSORS
    if _SENSORS is None:
        p = subprocess.run(["termux-sensor", "-l"], capture_output=True, text=True,
                           timeout=8, stdin=subprocess.DEVNULL)
        _SENSORS = (parse(p.stdout) or {}).get("sensors", [])
    for key in keys:
        name = next((n for n in _SENSORS if key in n.lower()), None)
        if name:
            p = subprocess.run(["termux-sensor", "-s", name, "-n", "1"], capture_output=True,
                               text=True, timeout=8, stdin=subprocess.DEVNULL)
            return s_sample(parse(p.stdout))
    raise LookupError("no such sensor listed")


# name, command, timeout seconds, summary  (or name, function, None, None)
PROBES = [
    ("device",          local_model, None, None),
    ("cpu load",        local_load, None, None),
    ("thermal",         local_thermal, None, None),
    ("battery (direct)", local_battery_sys, None, None),
    ("battery",         ["termux-battery-status"], 8, s_battery),
    ("sensors",         ["termux-sensor", "-l"], 8, s_sensor_list),
    ("accelerometer",   lambda: sensor_sample("accel"), None, None),
    ("rotation vector", lambda: sensor_sample("rotation vector", "game rotation"), None, None),
    ("wifi link",       ["termux-wifi-connectioninfo"], 8, s_wifi),
    ("wifi scan",       ["termux-wifi-scaninfo"], 15, s_count("networks seen")),
    ("cell towers",     ["termux-telephony-cellinfo"], 10, s_cells),
    ("location",        ["termux-location", "-p", "network", "-r", "once"], 20, s_location),
    ("audio",           ["termux-audio-info"], 8, s_audio),
    ("volume",          ["termux-volume"], 8, s_count("audio streams")),
    ("cameras",         ["termux-camera-info"], 8, s_count("cameras")),
    ("speech engines",  ["termux-tts-engines"], 25, s_count("TTS engines")),
    ("usb",             ["termux-usb", "-l"], 8, s_count("USB devices")),
    ("infrared",        ["termux-infrared-frequencies"], 8, s_ir),
]


def run_probe(name, how, limit, summarize):
    t0 = time.monotonic()
    res = {"source": name}
    try:
        if callable(how):
            res["status"], res["summary"] = "ok", how()
        elif shutil.which(how[0]) is None:
            res["status"], res["summary"] = "missing", f"{how[0]} not installed"
        else:
            p = subprocess.run(how, capture_output=True, text=True, timeout=limit,
                               stdin=subprocess.DEVNULL)
            data = parse(p.stdout)
            if isinstance(data, dict) and "error" in data:
                err = str(data["error"])
                if "android.permission." in err:
                    err = "needs permission " + err.split("android.permission.")[1].split()[0].strip(".,")
                res["status"], res["summary"] = "denied", err[:80]
            elif data is None and p.returncode == 0 and not (p.stdout + p.stderr).strip():
                res["status"], res["summary"] = "none", "nothing reported (not on this phone)"
            elif data is None:
                msg = (p.stderr or p.stdout).strip().splitlines()
                res["status"] = "error"
                res["summary"] = (msg[-1] if msg else f"no output (exit {p.returncode})")[:80]
            else:
                try:
                    res["status"], res["summary"] = "ok", summarize(data)
                except Exception:
                    res["status"], res["summary"] = "ok", "answered (format not recognised)"
    except OSError as e:
        res["status"], res["summary"] = "blocked", f"not readable ({e.strerror or type(e).__name__})"
    except subprocess.TimeoutExpired:
        res["status"] = "timeout"
        res["summary"] = f"no answer in {limit or 8}s (a permission prompt may be waiting)"
    except Exception as e:
        res["status"], res["summary"] = "error", f"{type(e).__name__}: {e}"[:80]
    res["ms"] = round((time.monotonic() - t0) * 1000)
    return res


def probe(as_json=False):
    results = []
    try:
        for name, how, limit, summ in PROBES:
            if not as_json:
                print(f"  probing {name}…", end="\r", flush=True, file=sys.stderr)
            results.append(run_probe(name, how, limit, summ))
    finally:
        if shutil.which("termux-sensor"):        # make sure no sensor is left listening
            subprocess.run(["termux-sensor", "-c"], capture_output=True, timeout=8,
                           stdin=subprocess.DEVNULL, check=False)
    report = {"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "results": results}
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w") as f:
        json.dump(report, f, indent=1)
    if as_json:
        print(json.dumps(report, indent=1))
    else:
        print(" " * 40, end="\r", file=sys.stderr)
        w = max(len(r["source"]) for r in results)
        for r in results:
            print(f"{r['source']:<{w}}  {r['status']:<7} {r['ms']:>6} ms  {r['summary']}")
        ok = sum(r["status"] in ("ok", "none") for r in results)
        print(f"\n{ok}/{len(results)} sources answered. Saved to logs/hw_probe.json")
    return 0


def main(argv):
    if argv[:1] == ["probe"]:
        return probe("--json" in argv[1:])
    print("usage: nyx hw probe [--json]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
