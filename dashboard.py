#!/usr/bin/env python3
"""Live dashboard for a Nissan Consult I ECU (S15 200SX SR20DET).

Reads the ECU over the Consult cable and serves a live dashboard page in your
browser. Read only: it uses the same handshake and register reads as
consult_stream.py and never sends commands that change the car.

Usage:
  py dashboard.py                    open the dashboard; pick the port and press Connect
  py dashboard.py --port COM3        connect to COM3 straight away
  py dashboard.py --demo             start with simulated data, no car needed
  py dashboard.py --debug            also record raw ECU bytes to consult_debug.log
"""

import argparse
import csv
import json
import re
import math
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import serial
from serial.tools import list_ports

from consult_stream import Consult, ConsultError, __version__


def u16(b):
    return (b[0] << 8) | b[1]


# key, label, registers, decoder, unit, gauge min, gauge max, decimals,
# warn below, warn above (None = no warning). Scaling from the Nissan Technical
# egroup SR20 register table.
PARAMS = [
    ("rpm", "Engine speed", [0x00, 0x01], lambda b: u16(b) * 12.5, "rpm", 0, 8000, 0, None, 7000),
    ("speed", "Road speed", [0x0B], lambda b: b[0] * 2, "km/h", 0, 260, 0, None, None),
    ("coolant", "Coolant temp", [0x08], lambda b: b[0] - 50, "°C", -10, 120, 0, None, 105),
    ("battery", "Battery", [0x0C], lambda b: b[0] * 0.08, "V", 10, 16, 2, 12.0, 15.0),
    ("tps", "Throttle sensor", [0x0D], lambda b: b[0] * 0.02, "V", 0, 5, 2, None, None),
    ("maf", "Airflow meter", [0x04, 0x05], lambda b: u16(b) * 0.005, "V", 0, 5, 2, None, 4.8),
    ("inj", "Injector pulse", [0x14, 0x15], lambda b: u16(b) / 100, "ms", 0, 15, 2, None, None),
    ("timing", "Ignition timing", [0x16], lambda b: 110 - b[0], "°BTDC", -10, 50, 0, None, None),
    ("aac", "Idle air valve", [0x17], lambda b: b[0] / 2, "%", 0, 100, 1, None, None),
    ("o2", "O2 sensor", [0x09], lambda b: b[0] * 0.01, "V", 0, 1, 2, None, None),
    ("alpha", "Fuel trim", [0x1A], lambda b: b[0], "%", 50, 150, 0, 75, 125),
    # Reads a constant 128 on this ECU; meaning not confirmed yet, so no warning.
    ("alpha_learn", "Self-learn (unconfirmed)", [0x1C], lambda b: b[0], "%", 50, 150, 0, None, None),
    # 0-100 on the 93F00 scan; assumed to be percent open.
    ("purge", "Purge valve", [0x25], lambda b: b[0], "%", 0, 100, 0, None, None),
    # Switch and relay bits, shown as indicator lights (see LIGHTS), not tiles.
    ("sw", "Switches", [0x13], lambda b: b[0], "bits", 0, 255, 0, None, None),
    ("out1", "Outputs 1", [0x1E], lambda b: b[0], "bits", 0, 255, 0, None, None),
    ("out2", "Outputs 2", [0x1F], lambda b: b[0], "bits", 0, 255, 0, None, None),
    # Environmental and boost. Many ECUs, likely including the stock S15 one,
    # have no sensor for some of these; the probe drops any the ECU ignores.
    ("iat", "Intake air temp", [0x11], lambda b: b[0] - 50, "°C", -10, 80, 0, None, 60),
    ("fuel_temp", "Fuel temp", [0x0F], lambda b: b[0] - 50, "°C", -10, 80, 0, None, 60),
    ("egt", "Exhaust temp sensor", [0x12], lambda b: b[0] * 0.02, "V", 0, 5, 2, None, None),
    # Volts until we know which sensor is fitted; PSI needs its calibration.
    ("boost_v", "Boost sensor", [0x29], lambda b: b[0] * 0.02, "V", 0, 5, 2, None, None),
]


# Indicator lights: (bit register key, bit number, label). Bit meanings from the
# PLMS generic register table; 1 = on.
LIGHTS = [
    ("sw", 0, "Idle switch"), ("sw", 2, "Park/Neutral"), ("sw", 1, "Starter"),
    ("sw", 3, "Power steering"), ("sw", 4, "A/C switch"),
    ("out1", 6, "Fuel pump"), ("out1", 5, "VTC"), ("out1", 7, "A/C relay"),
    ("out1", 0, "Fan low"), ("out1", 1, "Fan high"),
    ("out2", 5, "Wastegate sol."), ("out2", 3, "FICD"), ("out2", 6, "Fuel press. valve"),
]

MAX_STREAM_BYTES = 20  # Consult limit per stream request


def lights_for(params):
    keys = {p[0] for p in params}
    return [{"key": k, "bit": b, "label": label} for k, b, label in LIGHTS if k in keys]


def meta(p):
    key, label, _, _, unit, lo, hi, dec, warn_lo, warn_hi = p
    return {"key": key, "label": label, "unit": unit, "min": lo, "max": hi,
            "decimals": dec, "warnLow": warn_lo, "warnHigh": warn_hi}


class Live:
    """Latest readings, shared between the ECU thread and the web server."""

    def __init__(self):
        self.lock = threading.Lock()
        self.status = "Starting"
        self.part = None
        self.params = []
        self.missing = []  # labels of values this ECU does not report
        self.lights = []
        self.values = {}
        self.rate = 0.0
        self.port = None  # what the user connected to, or None

        self.log = None  # SessionLog, set by main

    def set(self, **kw):
        with self.lock:
            changed = {k: v for k, v in kw.items() if getattr(self, k, None) != v}
            for k, v in kw.items():
                setattr(self, k, v)
        if self.log:
            for k in ("status", "part"):
                if k in changed and changed[k]:
                    self.log.event(changed[k] if k == "status" else f"ECU {changed[k]}")
            if changed.get("missing"):
                self.log.event("Not reported by this ECU: " + ", ".join(changed["missing"]))

    def update_values(self, values, rate=None):
        with self.lock:
            self.values = values
            if rate is not None:
                self.rate = rate
        if self.log:
            self.log.sample(values)

    def snapshot(self):
        with self.lock:
            return {"status": self.status, "part": self.part, "params": self.params,
                    "missing": self.missing, "lights": self.lights, "values": dict(self.values), "rate": round(self.rate, 1),
                    "port": self.port, "version": __version__,
                    "session": self.log.current_summary() if self.log else None}


def ecu_loop(port, live, stop, log_path=None):
    """Connect, stream, and reconnect until stopped (e.g. when the ignition is cycled)."""
    while not stop.is_set():
        ecu = None
        try:
            live.set(status=f"Opening {port}")
            ecu = Consult(port, log_path=log_path)
            live.set(status="Handshaking with ECU")
            ecu.handshake()
            try:
                info = ecu.ecu_info()
                live.set(part="23710-" + info[-5:].decode("ascii", errors="replace"))
            except ConsultError:
                pass

            live.set(status="Checking which values this ECU supports")
            answered = []
            for p in PARAMS:
                if stop.is_set():
                    return
                if ecu.probe(p[2]):
                    answered.append(p)
            # One stream carries at most 20 bytes; PARAMS is in priority order.
            supported, registers, layout = [], [], []
            for p in answered:
                if len(registers) + len(p[2]) > MAX_STREAM_BYTES:
                    continue
                supported.append(p)
                layout.append((p[0], len(registers), len(p[2]), p[3]))
                registers.extend(p[2])
            missing = [p[1] for p in PARAMS if p not in answered]
            missing += [p[1] + " (over the 20-byte limit)" for p in answered if p not in supported]
            live.set(params=[meta(p) for p in supported], lights=lights_for(supported),
                     missing=missing, status="Live")

            frames, t0 = 0, time.monotonic()
            for frame in ecu.stream(registers):
                if stop.is_set():
                    return
                values = {k: decode(frame[o:o + n]) for k, o, n, decode in layout}
                frames += 1
                now = time.monotonic()
                rate = None
                if now - t0 >= 1:
                    rate, frames, t0 = frames / (now - t0), 0, now
                live.update_values(values, rate)
        except serial.SerialException as e:
            live.set(status=f"Serial port problem on {port} ({e}). Retrying")
        except ConsultError as e:
            live.set(status=f"No ECU response ({e}). Is the ignition on? Retrying")
        finally:
            if ecu is not None:
                try:
                    ecu.close()
                except Exception:
                    pass
        stop.wait(2)


def demo_loop(live, stop):
    """Simulated engine warming up and being revved, for trying the page without a car."""
    live.set(part="23710-93F00 (demo)", params=[meta(p) for p in PARAMS],
             lights=lights_for(PARAMS), status="Live (demo data)")
    start = time.monotonic()
    while not stop.is_set():
        t = time.monotonic() - start
        rev = max(0.0, math.sin(t / 3)) ** 3
        rpm = 800 + 5800 * rev + 20 * math.sin(t * 7)
        live.update_values(rate=25.0, values={
            "rpm": round(rpm / 12.5) * 12.5,
            "speed": round(60 * rev) * 2,
            "coolant": min(25 + t * 0.8, 84),
            "battery": 14.1 + 0.1 * math.sin(t),
            "tps": 0.46 + 3.6 * rev,
            "maf": 1.3 + 3.2 * rev,
            "inj": 2.4 + 9 * rev,
            "timing": 15 + 20 * rev - 12 * rev ** 4,
            "aac": 32 - 10 * rev,
            "o2": 0.45 + 0.4 * math.sin(t * 4),
            "alpha": 100 + 6 * math.sin(t / 2),
            "alpha_learn": 98,
            "iat": 32 + 6 * rev,
            "fuel_temp": 30,
            "egt": 1.2 + 2.2 * rev,
            "boost_v": 1.0 + 2.6 * rev,
            "purge": round(40 * rev),
            "sw": (0b101 if rev < 0.05 else 0b100) | (0b10000 if t % 30 > 15 else 0),
            "out1": 0b1000000 | (0b100000 if rpm > 4500 else 0) | (1 if t > 40 else 0),
            "out2": 0,
        })
        time.sleep(0.04)


# Inside the packaged .exe, bundled files live in a temporary folder and the
# log goes next to the .exe; when run as a script, both sit next to this file.
FROZEN = getattr(sys, "frozen", False)
PAGE = Path(getattr(sys, "_MEIPASS", Path(__file__).parent)) / "dashboard.html"
BASE = Path(sys.executable).parent if FROZEN else Path(__file__).parent
LOG = BASE / "consult_debug.log"
LOG_DIR = BASE / "logs"
RETENTION_DAYS = 84  # 12 weeks
SAMPLE_INTERVAL = 0.2  # seconds between CSV rows (5 per second)


class SessionLog:
    """Logs each connection: events, summary metrics, and readings as CSV.

    Each session is logs/session-<start>.json (summary and events, rewritten as
    it goes so a closed window loses at most a few seconds) plus
    logs/session-<start>.csv (readings). Files older than 12 weeks are deleted.
    """

    def __init__(self, folder):
        self.dir = folder
        self.dir.mkdir(exist_ok=True)
        self.lock = threading.Lock()
        self.cur = None
        self.csv_file = self.writer = None
        self.last_row = self.last_save = 0.0

    def start(self, port):
        with self.lock:
            self._end()
            now = time.time()
            sid = time.strftime("session-%Y%m%d-%H%M%S", time.localtime(now))
            self.cur = {"id": sid, "start": now, "end": now, "port": port,
                        "demo": port == "demo", "part": None, "frames": 0,
                        "events": [], "stats": {}, "csv": None}
        self.event(f"Connect pressed ({'demo' if port == 'demo' else port})")

    def end(self):
        with self.lock:
            self._end()

    def _end(self):
        if not self.cur:
            return
        self.cur["events"].append({"t": time.time(), "text": "Disconnected"})
        self._save()
        if self.csv_file:
            self.csv_file.close()
        self.cur, self.csv_file, self.writer = None, None, None

    def event(self, text):
        with self.lock:
            if not self.cur:
                return
            now = time.time()
            # While the ECU is unreachable the same few messages repeat every
            # couple of seconds; count repeats instead of logging each one.
            for e in self.cur["events"][-3:]:
                if e["text"] == text:
                    e["n"], e["last"] = e.get("n", 1) + 1, now
                    if now - self.last_save >= 10:
                        self._save()
                    return
            self.cur["events"].append({"t": now, "text": text})
            if text.startswith("ECU "):
                self.cur["part"] = text[4:]
            self._save()

    def sample(self, values):
        with self.lock:
            c = self.cur
            if not c:
                return
            c["frames"] += 1
            for k, v in values.items():
                st = c["stats"].setdefault(k, {"min": v, "max": v, "sum": 0.0, "n": 0})
                st["min"], st["max"] = min(st["min"], v), max(st["max"], v)
                st["sum"] += v
                st["n"] += 1
            now = time.time()
            if now - self.last_row >= SAMPLE_INTERVAL:
                self.last_row = now
                if not self.writer:
                    c["csv"] = c["id"] + ".csv"
                    self.csv_file = open(self.dir / c["csv"], "w", newline="", encoding="utf-8")
                    self.writer = csv.writer(self.csv_file)
                    self.columns = list(values)
                    self.writer.writerow(["time"] + self.columns)
                self.writer.writerow([time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now))
                                      + f".{int(now % 1 * 10)}"]
                                     + [round(values.get(k, 0), 3) for k in self.columns])
            if now - self.last_save >= 10:
                self._save()

    def _save(self):
        c = self.cur
        c["end"] = time.time()
        self.last_save = c["end"]
        if self.csv_file:
            self.csv_file.flush()
        (self.dir / (c["id"] + ".json")).write_text(json.dumps(c), encoding="utf-8")

    def current_summary(self):
        with self.lock:
            return summarize(self.cur) if self.cur else None

    def history(self):
        """Finished sessions, newest first (the running one is in the snapshot)."""
        with self.lock:
            running = self.cur["id"] if self.cur else None
        out = []
        for f in sorted(self.dir.glob("session-*.json"), reverse=True):
            if f.stem == running:
                continue
            try:
                out.append(summarize(json.loads(f.read_text(encoding="utf-8")), events=True))
            except (OSError, ValueError):
                continue
        return out

    def cleanup(self):
        cutoff = time.time() - RETENTION_DAYS * 86400
        for f in self.dir.iterdir():
            if f.is_file() and f.stat().st_mtime < cutoff:
                f.unlink(missing_ok=True)


def summarize(c, events=False):
    """The fields the metrics panel shows, from a session record."""
    issues = sum(e.get("n", 1) for e in c["events"]
                 if e["text"].startswith(("No ECU response", "Serial port problem")))
    st = {k: {"min": v["min"], "max": v["max"], "avg": v["sum"] / v["n"] if v["n"] else None}
          for k, v in c["stats"].items()}
    out = {"id": c["id"], "start": c["start"], "seconds": round(c["end"] - c["start"]),
           "port": c["port"], "demo": c["demo"], "part": c["part"], "frames": c["frames"],
           "issues": issues, "csv": c["csv"], "stats": st}
    if events:
        out["events"] = c["events"]
    return out


class Controller:
    """Starts and stops the ECU (or demo) connection for the Connect button."""

    def __init__(self, live, log_path):
        self.live, self.log_path = live, log_path
        self.lock = threading.Lock()
        self.thread, self.stop = None, threading.Event()

    def connect(self, port):
        with self.lock:
            self._disconnect()
            self.stop = threading.Event()
            if port == "demo":
                args = (demo_loop, (self.live, self.stop))
            else:
                args = (ecu_loop, (port, self.live, self.stop, self.log_path))
            if self.live.log:
                self.live.log.start(port)
            self.live.set(port=port, status="Connecting")
            self.thread = threading.Thread(target=args[0], args=args[1], daemon=True)
            self.thread.start()

    def disconnect(self):
        with self.lock:
            self._disconnect()

    def _disconnect(self):
        if self.thread:
            self.stop.set()
            self.thread.join(timeout=8)  # let it close the serial port
            self.thread = None
        if self.live.log:
            self.live.log.end()
        self.live.set(port=None, status="Not connected", part=None, params=[], lights=[],
                      missing=[], values={}, rate=0.0)


def ports():
    """Serial ports, FTDI (the Consult cable) first."""
    found = [{"device": p.device, "description": p.description,
              "ftdi": p.vid == 0x0403} for p in list_ports.comports()]
    return sorted(found, key=lambda p: (not p["ftdi"], p["device"]))


def make_handler(live, controller):
    class Handler(BaseHTTPRequestHandler):
        def _trusted(self):
            """Only answer this machine's browser on our own address.

            The Host check stops DNS rebinding (a website pointing its own name at
            127.0.0.1 to read the data); the Origin check stops other websites from
            pressing Connect/Disconnect through the browser (CSRF).
            """
            port = self.server.server_address[1]
            ours = {f"localhost:{port}", f"127.0.0.1:{port}"}
            origin = self.headers.get("Origin")
            if self.headers.get("Host") not in ours or (
                    origin is not None and origin.removeprefix("http://") not in ours):
                self.send_error(403)
                return False
            return True

        def do_GET(self):
            if not self._trusted():
                return
            if self.path == "/":
                body = PAGE.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path == "/events":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                try:
                    while True:
                        data = json.dumps(live.snapshot())
                        self.wfile.write(f"data: {data}\n\n".encode())
                        self.wfile.flush()
                        time.sleep(1 / 15)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass
            elif self.path == "/api/ports":
                self._json(ports())
            elif self.path == "/api/sessions":
                scans = [{"name": f.name, "time": f.stat().st_mtime}
                         for f in sorted(LOG_DIR.glob("scan-*.txt"), reverse=True)]
                self._json({"retentionDays": RETENTION_DAYS, "folder": str(LOG_DIR),
                            "sessions": live.log.history(), "scans": scans})
            elif re.fullmatch(r"/logs/(session|scan)-[0-9-]+\.(csv|txt)", self.path):
                f = LOG_DIR / self.path.rsplit("/", 1)[1]
                if not f.exists():
                    return self.send_error(404)
                data = f.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/csv" if f.suffix == ".csv" else "text/plain")
                self.send_header("Content-Disposition", f'attachment; filename="{f.name}"')
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            else:
                self.send_error(404)

        def do_POST(self):
            if not self._trusted():
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if not 0 <= length <= 1024:
                    raise ValueError("body too large")
                body = json.loads(self.rfile.read(length) or b"{}")
                port = body.get("port") if isinstance(body, dict) else None
            except ValueError:
                return self.send_error(400)
            if self.path == "/api/connect":
                # Only a serial port this PC actually has, or the demo.
                if port != "demo" and port not in {p["device"] for p in ports()}:
                    return self.send_error(400, "unknown port")
                controller.connect(port)
                self._json({"ok": True})
            elif self.path == "/api/disconnect":
                controller.disconnect()
                self._json({"ok": True})
            else:
                self.send_error(404)

        def _json(self, obj):
            data = json.dumps(obj).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    return Handler


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    src = ap.add_mutually_exclusive_group()
    src.add_argument("--port", help="serial port, e.g. COM3")
    src.add_argument("--demo", action="store_true", help="simulated data, no car needed")
    ap.add_argument("--http-port", type=int, default=8000)
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--debug", action="store_true",
                    help="record raw ECU bytes to consult_debug.log")
    args = ap.parse_args()

    url = f"http://localhost:{args.http_port}"
    live = Live()
    log = SessionLog(LOG_DIR)
    log.cleanup()

    def daily_cleanup():
        while True:
            time.sleep(86400)
            log.cleanup()
    threading.Thread(target=daily_cleanup, daemon=True).start()
    controller = Controller(live, LOG if args.debug else None)
    try:
        server = ThreadingHTTPServer(("127.0.0.1", args.http_port), make_handler(live, controller))
    except OSError:
        # Already running (e.g. the app was double-clicked twice): just show it.
        print(f"The dashboard is already running at {url}")
        webbrowser.open(url)
        return
    server.daemon_threads = True
    live.log = log  # only once the server is ours, so a second copy logs nothing
    if args.demo:
        controller.connect("demo")
    elif args.port:
        controller.connect(args.port)
    else:
        controller.disconnect()  # sets the "Not connected" status
    print(f"S15 Consult {__version__} dashboard running at {url}")
    print("Close this window to quit.")
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
