#!/usr/bin/env python3
"""Find every live-data register this ECU answers, then record its values.

Read only: it uses the same read-register command as the dashboard (0x5A) for
registers 0x00-0x7F, and never touches active tests or fault code clearing.
The ECU does not publish a list of what it supports, so the only way to find
out is to ask for each register and see whether it answers.

Run it with the engine idling, and blip the throttle a few times while it
records. It writes scan_report.txt next to this script (or app), plus a
dated copy in the logs folder.

Usage:
  py scan_registers.py               uses the Consult cable it finds
  py scan_registers.py --port COM3
"""

import argparse
import sys
import time
from pathlib import Path

from serial.tools import list_ports

from consult_stream import Consult, ConsultError, __version__

# Names from the Nissan Technical egroup generic register table. Not every ECU
# uses every register, and a few meanings differ between ECUs.
KNOWN = {
    0x00: "CAS position RPM (MSB)", 0x01: "CAS position RPM (LSB)",
    0x02: "CAS reference RPM (MSB)", 0x03: "CAS reference RPM (LSB)",
    0x04: "MAF voltage LH (MSB)", 0x05: "MAF voltage LH (LSB)",
    0x06: "MAF voltage RH (MSB)", 0x07: "MAF voltage RH (LSB)",
    0x08: "Coolant temp", 0x09: "O2 sensor LH", 0x0A: "O2 sensor RH",
    0x0B: "Vehicle speed", 0x0C: "Battery voltage", 0x0D: "Throttle position",
    0x0F: "Fuel temp", 0x11: "Intake air temp", 0x12: "Exhaust gas temp",
    0x13: "Digital bits (switches)", 0x14: "Injection time LH (MSB)",
    0x15: "Injection time LH (LSB)", 0x16: "Ignition timing",
    0x17: "AAC valve (idle air)", 0x1A: "A/F alpha LH", 0x1B: "A/F alpha RH",
    0x1C: "A/F alpha LH (self-learn)", 0x1D: "A/F alpha RH (self-learn)",
    0x1E: "Digital control bits 1", 0x1F: "Digital control bits 2",
    0x21: "M/R F/C monitor (lean/rich)", 0x22: "Injection time RH (MSB)",
    0x23: "Injection time RH (LSB)", 0x28: "Wastegate solenoid",
    0x29: "Turbo boost sensor", 0x2A: "Engine mount", 0x2E: "Position counter",
    0x25: "Purge volume control valve", 0x26: "Tank fuel temp",
    0x27: "FPCM DR voltage", 0x2F: "Fuel gauge voltage",
}

RECORD_SECONDS = 8
MAX_STREAM_BYTES = 20  # Consult limit per request


# Next to the .exe when packaged, otherwise next to this script.
FROZEN = getattr(sys, "frozen", False)
BASE = Path(sys.executable).parent if FROZEN else Path(__file__).parent


def find_port():
    """The Consult cable's port (an FTDI chip), or ask if there isn't exactly one."""
    ftdi = [p.device for p in list_ports.comports() if p.vid == 0x0403]
    if len(ftdi) == 1:
        print(f"Using the Consult cable on {ftdi[0]}.")
        return ftdi[0]
    if not ftdi:
        print("No Consult cable found. Is it plugged in?")
    return input("Type the cable's port (e.g. COM3) and press Enter: ").strip()


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", help="serial port, e.g. COM3 (default: find the cable)")
    args = ap.parse_args()

    ecu = Consult(args.port or find_port(), timeout=0.25)
    try:
        print(f"S15 Register Scan {__version__}. Handshaking...")
        ecu.handshake()
        info = ecu.ecu_info()
        part = "23710-" + info[-5:].decode("ascii", errors="replace")
        print(f"ECU {part}. Probing registers 0x00-0x7F (about a minute)...")

        supported = []
        for reg in range(0x80):
            if ecu.probe([reg]):
                supported.append(reg)
            print(f"  0x{reg:02X}  found {len(supported)}", end="\r", flush=True)
        print(f"\n{len(supported)} registers answer.")

        stats = {r: [] for r in supported}
        for i in range(0, len(supported), MAX_STREAM_BYTES):
            group = supported[i:i + MAX_STREAM_BYTES]
            print(f"Recording 0x{group[0]:02X}-0x{group[-1]:02X} for {RECORD_SECONDS}s "
                  "(blip the throttle)...")
            end = time.monotonic() + RECORD_SECONDS
            for frame in ecu.stream(group):
                for reg, b in zip(group, frame):
                    stats[reg].append(b)
                if time.monotonic() > end:
                    break
            ecu.stop()

        lines = [f"ECU {part}", f"ECU info raw: {info.hex(' ')}",
                 f"{len(supported)} registers answer", "",
                 "reg   min  max  last  last(bin)  name"]
        for reg in supported:
            v = stats[reg]
            if v:
                lines.append(f"0x{reg:02X}  {min(v):4d} {max(v):4d}  {v[-1]:4d}  {v[-1]:08b}   "
                             f"{KNOWN.get(reg, '?')}")
            else:
                lines.append(f"0x{reg:02X}  (no data)  {KNOWN.get(reg, '?')}")
        report = "\n".join(lines)
        out = BASE / "scan_report.txt"
        out.write_text(report + "\n", encoding="utf-8")
        # Also keep a dated copy with the dashboard's session logs (kept 12 weeks).
        logs = BASE / "logs"
        logs.mkdir(exist_ok=True)
        dated = logs / time.strftime("scan-%Y%m%d-%H%M%S.txt")
        dated.write_text(report + "\n", encoding="utf-8")
        print("\n" + report + f"\n\nSaved to {out} and {dated}")
    except KeyboardInterrupt:
        print("\nStopped.")
    except ConsultError as e:
        print(f"\nError: {e}", file=sys.stderr)
        return 1
    finally:
        ecu.close()
    return 0


if __name__ == "__main__":
    try:
        code = main()
    except Exception as e:  # e.g. the port cannot be opened
        print(f"\nError: {e}", file=sys.stderr)
        code = 1
    if FROZEN:  # double-clicked: keep the window open so the result can be read
        input("\nPress Enter to close.")
    sys.exit(code)
