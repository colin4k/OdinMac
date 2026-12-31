"""Offline regression suite. No physical serial port is opened."""
import contextlib
import io
import json
import os
from pathlib import Path
import pty
import select
import struct
import tarfile
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import odin_probe as probe

def fake_pit(count=5, padded=0):
    raw = b"\x76\x98\x34\x12" + count.to_bytes(4, "little") + bytes(20)
    names = ["BOOT", "DTBO", "VBMETA", "RECOVERY", "SUPER"]
    for i in range(count):
        name = names[i % len(names)].encode()
        raw += struct.pack("<9I", 0, 2, i+10, 1, 0, 256+i*64, 64, 0, 0)
        raw += name.ljust(32, b"\0") + (name.lower()+b".img").ljust(32, b"\0") + bytes(32)
    return raw.ljust(padded, b"\0")


def ack(kind, value=0):
    return struct.pack("<II", kind, value)


def expected(a, b, c=0):
    return (bytes([a, 0, 0, 0, b, 0, 0, 0]) + c.to_bytes(4, "little") + bytes(1012))


def transcript(raw, chunk=500, metadata=0x20000):
    steps = [(b"ODIN", b"LOKE"), (expected(100, 0), ack(100, metadata))]
    if metadata:
        steps.append((expected(100, 5, 1<<20), ack(100)))
    steps.append((expected(101, 1), ack(101, len(raw))))
    steps.extend((expected(101, 2, i//chunk), raw[i:i+chunk])
                 for i in range(0, len(raw), chunk))
    steps += [(expected(101, 3), ack(101)), (expected(103, 0), ack(103))]
    return steps


class ScriptPort:
    def __init__(self, script):
        self.steps = list(script)
        self.buffer = b""
        self.sent = []

    @property
    def in_waiting(self):
        return len(self.buffer)

    def write(self, packet):
        self.sent.append(packet)
        want, self.buffer = self.steps.pop(0)
        if packet != want:
            raise AssertionError("Unexpected request " + packet[:12].hex())
        return len(packet)

    def read(self, n):
        # Aim to exercise partial returns in a byte stream.
        k = min(n, 3 if n <= 8 else 41)
        data, self.buffer = self.buffer[:k], self.buffer[k:]
        if not data:
            time.sleep(0.002)
        return data


class Quiet:
    def note(self, *_): pass
    def wire(self, *_): pass


class Tests(unittest.TestCase):
    def run_script(self, steps, mode="read"):
        port = ScriptPort(steps)
        session = probe.Session(port, Quiet(), timeout=.12)
        session.run(mode, pause=0)
        self.assertFalse(port.steps)
        self.assertFalse(port.buffer)
        return session

    def test_fragmented_and_padded(self):
        raw = fake_pit(100, 16384)
        self.assertEqual(self.run_script(transcript(raw)).data, raw)

    def test_alternative_block(self):
        raw = fake_pit(60, 8192)
        self.assertEqual(self.run_script(transcript(raw, 512)).data, raw)

    def test_last_partial_and_legacy(self):
        raw = fake_pit()
        self.assertEqual(self.run_script(transcript(raw, metadata=0)).data, raw)

    def test_short_pit(self):
        raw = fake_pit(1)
        self.assertEqual(self.run_script(transcript(raw)).data, raw)

    def test_handshake_single_use(self):
        s = self.run_script([(b"ODIN", b"LOKE")], "handshake")
        with self.assertRaises(probe.ProbeError):
            s.run("handshake")

    def test_session_only(self):
        steps = transcript(fake_pit())
        s = self.run_script(steps[:3] + steps[-1:], "session")
        self.assertEqual(s.data, b"")

    def test_fail_closed(self):
        for index, response in [(0, b"BAD!"), (1, ack(255, 1)), (2, ack(100, 4)),
                                (3, ack(101, 0)), (3, ack(101, 2**31)),
                                (3, ack(102, 4096)), (4, b"x"*500),
                                (4, fake_pit()[:500]+b"y"), (6, ack(101, 1)),
                                (7, ack(103, 1)), (0, b"LOKEx")]:
            with self.subTest(index=index, response=response[:8]):
                steps = transcript(fake_pit())
                steps[index] = (steps[index][0], response)
                port = ScriptPort(steps)
                with self.assertRaises(probe.ProbeError):
                    probe.Session(port, Quiet(), .1).run(pause=0)
                self.assertEqual(len(port.sent), index+1)

    def test_short_write(self):
        port = ScriptPort([])
        port.write = lambda data: 2
        with self.assertRaisesRegex(probe.ProbeError, "短写"):
            probe.Session(port, Quiet()).run()

    def test_timeout(self):
        with self.assertRaisesRegex(probe.ProbeError, "2/4"):
            self.run_script([(b"ODIN", b"LO")])

    def test_denied_requests(self):
        for key, val in [("flash", None), ("reboot", None), ("pit-part", -1),
                         ("pit-part", 3000), ("begin", 3), ("pit-part", None)]:
            with self.assertRaises(probe.ProbeError):
                probe.request(key, val)

    def test_parse_and_mapping(self):
        raw = fake_pit(7, 4096)
        parsed = probe.parse_pit(raw)
        self.assertEqual(parsed["count"], 7)
        r = parsed["entries"][1]
        self.assertEqual((r["partition"], r["flash_file"], r["identifier"]),
                         ("DTBO", "dtbo.img", 11))
        self.assertEqual(r["block_size_or_offset"], 320)
        self.assertEqual(parsed["trailing_bytes"], 4096-28-132*7)

    def test_bad_pit(self):
        raw = fake_pit(1)
        for data in (b"", raw[:-1], b"BAD!"+raw[4:], raw[:4]+bytes(4)+raw[8:],
                     raw[:64]+bytes(32)+raw[96:], raw[:64]+b"\x1b"+raw[65:],
                     raw.ljust(probe.MAX_PIT+1, b"\0")):
            with self.assertRaises(probe.ProbeError):
                probe.parse_pit(data)

    def test_filter(self):
        monitor = SimpleNamespace(vid=0x043e, pid=0x9a39, device="/dev/cu.other")
        samsung = SimpleNamespace(vid=0x04e8, pid=0x685d, device="/dev/cu.usbmodem4101")
        self.assertIs(probe.choose([monitor, samsung]), samsung)
        for ports, requested in (([], None), ([monitor, samsung], monitor.device),
                                 ([samsung, samsung], None), ([monitor], None)):
            with self.assertRaises(probe.ProbeError):
                probe.choose(ports, requested)

    def test_offline_compare(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            base = Path(tmp)
            entry = base / "a.pit"
            entry.write_bytes(fake_pit())
            csc = base / "CSC_CHN.tar.md5"
            with tarfile.open(csc, "w") as archive:
                archive.add(entry, arcname="../never-extract.pit")
            args = ["parse", str(entry), "--out", tmp, "--compare", str(csc)]
            self.assertEqual(probe.main(args), 0)
            entry.write_bytes(fake_pit(2))
            self.assertEqual(probe.main(args), 3)
            self.assertEqual(len(list(base.glob("*/comparison.json"))), 2)
            self.assertEqual(len(list(base.glob("*/partitions.csv"))), 2)

    def test_ambiguous_csc(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "a.pit"
            file.write_bytes(fake_pit())
            archive = Path(tmp) / "CSC.tar.md5"
            with tarfile.open(archive, "w") as z:
                z.add(file, arcname="one.pit")
                z.add(file, arcname="two.pit")
            with self.assertRaises(probe.ProbeError):
                probe.local_pit(archive)

    def check_partial(self, fault, length):
        serial, listing = probe.serial_modules()
        fake = SimpleNamespace(vid=1256, pid=26717, device="/dev/fake")
        raw = fake_pit()
        class BrokenPort(ScriptPort):
            closed = False
            def open(self): pass
            def reset_output_buffer(self): pass
            def reset_input_buffer(self): pass
            def close(self):
                self.closed = True
            def write(self, packet):
                if fault == "disconnect" and packet == expected(101, 2, 1):
                    raise serial.SerialException("USB disconnected")
                return super().write(packet)
        script = transcript(raw)
        if fault == "end":
            script[-1] = (expected(103, 0), ack(255, 1))
        port = BrokenPort(script)
        with tempfile.TemporaryDirectory() as tmp, patch.object(
                listing, "comports", return_value=[fake]), patch.object(
                serial, "Serial", return_value=port), patch.object(
                time, "sleep"), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(probe.main(["read", "--out", tmp]), 1)
            self.assertTrue(port.closed)
            folder, = Path(tmp).iterdir()
            self.assertFalse((folder/"device.pit").exists())
            self.assertFalse((folder/"partitions.json").exists())
            self.assertEqual((folder/"capture.partial").read_bytes(), raw[:length])

    def test_disconnect(self):
        self.check_partial("disconnect", 500)

    def test_unconfirmed_session(self):
        self.check_partial("end", len(fake_pit()))

    def test_serial_pty(self):
        # Real pySerial over an OS pseudo-terminal. Mock USB enumeration only.
        serial, listing = probe.serial_modules()
        master, slave = pty.openpty()
        match = SimpleNamespace(vid=1256, pid=26717, device=os.ttyname(slave))
        raw = fake_pit(64, 16384)
        failures = []

        def emulate():
            try:
                for req, reply in transcript(raw):
                    received = b""
                    while len(received) < len(req):
                        if not select.select([master], [], [], 7)[0]:
                            raise AssertionError("PTY timeout")
                        received += os.read(master, len(req)-len(received))
                    if received != req:
                        raise AssertionError(received[:16].hex())
                    os.write(master, reply[:2])
                    time.sleep(.003)
                    os.write(master, reply[2:])
            except Exception as exc:
                failures.append(exc)

        worker = threading.Thread(target=emulate, daemon=True)
        worker.start()
        try:
            with tempfile.TemporaryDirectory() as tmp, patch.object(
                    listing, "comports", return_value=[match]), contextlib.redirect_stdout(io.StringIO()) as output:
                rc = probe.main(["read", "--out", tmp, "--timeout", "2"])
                worker.join(8)
                self.assertFalse(worker.is_alive())
                self.assertFalse(failures, failures)
                self.assertEqual(rc, 0, output.getvalue())
                folder, = Path(tmp).iterdir()
                self.assertEqual((folder/"device.pit").read_bytes(), raw)
                records = [json.loads(line) for line in (folder/"wire.jsonl").read_text().splitlines()]
                for direction, pos in (("TX", 0), ("RX", 1)):
                    trace = b"".join(bytes.fromhex(x["hex"]) for x in records
                                     if x["direction"] == direction)
                    self.assertEqual(trace, b"".join(pair[pos] for pair in transcript(raw)))
        finally:
            os.close(master)
            os.close(slave)


if __name__ == "__main__":
    unittest.main(verbosity=2)
