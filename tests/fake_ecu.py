"""A fake Consult I ECU on a pseudo-terminal, answering like the S15's 23710-93F00.

Values are the last readings from a real scan of that ECU. Linux/macOS only (pty).
"""

import os
import pty
import select
import threading
import time
import tty

PART_FRAME = bytes.fromhex("00 20 46 82 00 00 00 3f 80 00 e3 00 00 00 00 83 42 39 33 46 30 30")
REGISTERS = {
    0x00: 0, 0x01: 78, 0x02: 14, 0x03: 242, 0x04: 1, 0x05: 2, 0x08: 110, 0x09: 33,
    0x0B: 0, 0x0C: 177, 0x0D: 24, 0x13: 5, 0x14: 0, 0x15: 218, 0x16: 90, 0x17: 112,
    0x1A: 100, 0x1C: 128, 0x1E: 64, 0x1F: 0, 0x21: 48, 0x25: 0, 0x2B: 0, 0x2C: 0,
}


class FakeEcu:
    def __init__(self):
        self.master, slave = pty.openpty()
        tty.setraw(slave)
        self.port = os.ttyname(slave)
        self._slave = slave
        self.initialised = False
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        self._thread.join(timeout=2)
        os.close(self.master)
        os.close(self._slave)

    def _send(self, data):
        os.write(self.master, bytes(data))

    def _run(self):
        buf, regs, streaming, info = b"", [], False, False
        while not self._stop.is_set():
            if select.select([self.master], [], [], 0.02)[0]:
                buf += os.read(self.master, 64)
            while buf:
                if buf[0] == 0x30:  # stop
                    streaming, info, regs, buf = False, False, [], buf[1:]
                    self._send([0xCF])
                elif buf[:3] == b"\xff\xff\xef":  # init; a repeat init gets 00, not 10
                    self._send([0x00] if self.initialised else [0x10])
                    self.initialised, buf = True, buf[3:]
                elif buf[0] == 0xFF and len(buf) < 3:
                    break
                elif buf[0] == 0x5A:  # read register
                    if len(buf) < 2:
                        break
                    if buf[1] in REGISTERS:
                        regs.append(buf[1])
                        self._send([0xA5, buf[1]])
                    else:
                        self._send([0xA5, 0xFE])  # unsupported, as real ECUs answer
                    buf = buf[2:]
                elif buf[0] == 0xD0:  # ECU info
                    info, buf = True, buf[1:]
                    self._send([0x2F])
                elif buf[0] == 0xF0:
                    streaming, buf = True, buf[1:]
                else:
                    buf = buf[1:]
            if streaming:
                data = PART_FRAME if info else bytes(REGISTERS[r] for r in regs)
                self._send([0xFF, len(data)] + list(data))
                time.sleep(0.02)
