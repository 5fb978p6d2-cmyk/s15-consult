#!/usr/bin/env python3
"""Connect to a Nissan Consult I ECU (e.g. S15 200SX SR20DET), handshake, and
stream live data: RPM, coolant temperature and battery voltage.

Hardware: a Consult-to-USB cable (FTDI based) on the 14-pin Consult plug under
the dash. An ELM327 OBD-II adapter will NOT work; this ECU only speaks Consult.

Protocol summary (Consult I, 9600 baud, 8N1):
  init        -> FF FF EF          ECU replies 10 (inverse of EF)
  read ECU id -> D0 F0             ECU replies 2F, then frame FF <len> <data>
  register    -> 5A <reg>          ECU replies A5 <reg> per register
  start       -> F0                ECU streams frames FF <len> <data...>
  stop        -> 30                ECU replies CF

Usage:
  python consult_stream.py --port /dev/ttyUSB0      (Linux)
  python consult_stream.py --port COM3              (Windows)
"""

import argparse
import sys
import time

import serial  # pip install pyserial

__version__ = "1.0.0"  # the app, scanner and installer all use this

INIT = bytes([0xFF, 0xFF, 0xEF])
INIT_OK = 0x10
CMD_READ_REG = 0x5A
CMD_ECU_INFO = 0xD0
CMD_START = 0xF0
CMD_STOP = 0x30
FRAME_START = 0xFF


# name -> (register addresses, decoder taking the raw bytes, unit)
PARAMS = {
    "rpm": ([0x00, 0x01], lambda b: ((b[0] << 8) | b[1]) * 12.5, "rpm"),
    "coolant": ([0x08], lambda b: b[0] - 50, "°C"),
    "battery": ([0x0C], lambda b: b[0] * 0.08, "V"),
}


class ConsultError(Exception):
    pass


class Consult:
    def __init__(self, port, timeout=0.5, log_path=None):
        self.ser = serial.Serial(port, 9600, bytesize=8, parity="N",
                                 stopbits=1, timeout=timeout)
        # Optional raw byte log for diagnosing connection problems.
        self.log = open(log_path, "a", encoding="utf-8") if log_path else None

    def _write(self, data):
        if self.log:
            self.log.write(f"{time.time():.3f} W {data.hex(' ')}\n")
        self.ser.write(data)

    def _read(self, n):
        data = self.ser.read(n)
        if self.log and data:
            self.log.write(f"{time.time():.3f} R {data.hex(' ')}\n")
        return data

    def close(self):
        try:
            self.stop()
        except (ConsultError, serial.SerialException):
            pass  # port already gone, e.g. cable unplugged or USB reset
        finally:
            self.ser.close()
            if self.log:
                self.log.close()

    def _read_exact(self, n):
        data = self._read(n)
        if len(data) != n:
            raise ConsultError(f"timeout: wanted {n} bytes, got {data.hex(' ') or 'nothing'}")
        return data

    def stop(self):
        """Stop any running stream. Safe to call when nothing is streaming."""
        self._write(bytes([CMD_STOP]))
        deadline = time.monotonic() + 1.0
        # A stream may still be draining, so read until the CF ack shows up.
        while time.monotonic() < deadline:
            b = self._read(1)
            if not b or b[0] == 0xCF:
                break
        self.ser.reset_input_buffer()

    def handshake(self, attempts=5):
        """Send FF FF EF until the ECU answers.

        A fresh ECU answers 10. One that is already initialised from an earlier
        session may answer something else instead, so any reply counts as alive;
        the next command (ECU info) then confirms the ECU is really talking.
        """
        self.stop()  # ECU may still be streaming from a previous session
        for attempt in range(1, attempts + 1):
            self.ser.reset_input_buffer()
            self._write(INIT)
            reply = self._read(8)  # wait up to one timeout for whatever comes back
            if reply:
                if INIT_OK not in reply:
                    print(f"  handshake: got {reply.hex(' ')} (ECU already initialised)",
                          file=sys.stderr)
                self.stop()
                return
            print(f"  handshake attempt {attempt}: no reply", file=sys.stderr)
            time.sleep(0.3)
        raise ConsultError("ECU did not answer the handshake (check ignition ON and cable)")

    def _read_frame(self):
        """Read one FF <len> <data> frame, resyncing on the FF marker."""
        while True:
            b = self._read_exact(1)
            if b[0] == FRAME_START:
                break
        length = self._read_exact(1)[0]
        return self._read_exact(length)

    def ecu_info(self):
        """Return the raw ECU identification frame (contains the part number)."""
        self._write(bytes([CMD_ECU_INFO]))
        ack = self._read_exact(1)[0]
        if ack != (~CMD_ECU_INFO & 0xFF):
            raise ConsultError(f"ECU info: unexpected ack {ack:02x}")
        self._write(bytes([CMD_START]))
        frame = self._read_frame()
        self.stop()
        return frame

    def _register(self, registers):
        for reg in registers:
            self._write(bytes([CMD_READ_REG, reg]))
            ack = self._read_exact(2)
            if ack[0] != (~CMD_READ_REG & 0xFF) or ack[1] != reg:
                raise ConsultError(f"register {reg:02x}: unexpected ack {ack.hex(' ')} "
                                   "(register may be unsupported on this ECU)")

    def probe(self, registers):
        """Return True if the ECU accepts these registers and streams one frame of them."""
        try:
            self._register(registers)
            self._write(bytes([CMD_START]))
            ok = len(self._read_frame()) == len(registers)
        except ConsultError:
            ok = False
        self.stop()
        return ok

    def stream(self, registers):
        """Register addresses, start streaming, and yield one data frame at a time."""
        self._register(registers)
        self._write(bytes([CMD_START]))
        while True:
            frame = self._read_frame()
            if len(frame) != len(registers):
                print(f"  skipping frame of length {len(frame)}", file=sys.stderr)
                continue
            yield frame


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", required=True, help="serial port, e.g. /dev/ttyUSB0 or COM3")
    args = ap.parse_args()

    ecu = Consult(args.port)
    try:
        print("Handshaking...")
        ecu.handshake()
        print("ECU connected.")

        try:
            info = ecu.ecu_info()
            # The last 5 bytes are the ASCII suffix of the Nissan part number.
            suffix = info[-5:].decode("ascii", errors="replace")
            print(f"ECU part number: 23710-{suffix}  (raw: {info.hex(' ')})")
        except ConsultError as e:
            print(f"ECU info unavailable: {e}", file=sys.stderr)

        # Flatten all registers into one stream request, remembering where each
        # parameter's bytes land in the frame.
        registers, layout = [], []
        for name, (regs, decode, unit) in PARAMS.items():
            layout.append((name, len(registers), len(regs), decode, unit))
            registers.extend(regs)

        print("Streaming (Ctrl+C to stop)...")
        for frame in ecu.stream(registers):
            parts = []
            for name, offset, size, decode, unit in layout:
                value = decode(frame[offset:offset + size])
                parts.append(f"{name}: {value:7.1f} {unit}")
            print("  ".join(parts), end="\r", flush=True)
    except KeyboardInterrupt:
        print()
    except (ConsultError, serial.SerialException) as e:
        print(f"\nError: {e}", file=sys.stderr)
        return 1
    finally:
        ecu.close()
        print("Stream stopped, port closed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
