"""Synthetic stock TARs and mocked launch only. Never run a real flash."""
import hashlib
from io import BytesIO
import shutil
import struct
import subprocess
import sys
import unittest
from unittest.mock import patch

import restore_t970 as r
import test_stock


class Restore(unittest.TestCase):
    setUp = test_stock.Stock.setUp
    pack = test_stock.Stock.pack

    @unittest.skipUnless(shutil.which("lz4"), "needs lz4")
    def test_preflight_layout(self):
        raw = bytearray(self.raw)
        for i in range(87):
            struct.pack_into("<I", raw, 28+i*132+8, 200+i)
        for i, pid, name, file in [
            (40,38,"XBL","xbl.elf"), (44,40,"XBL","xbl.elf"),
            (41,39,"XBL_CONFIG","xbl_config.elf"), (45,41,"XBL_CONFIG","xbl_config.elf"),
            (72,66,"VBMETA","vbmeta.img"), (3,26,"VBMETA_SAMSUNG","vbmeta_samsung.img"),
            (4,36,"USERDATA","userdata.img")]:
            struct.pack_into("<9I32s32s32s", raw, 28+i*132,0,8,pid,5,1,6,64,
                             0,0,name.encode(),file.encode(),b"")
        raw[11512:12024] = b"S"*512
        self.pit.write_bytes(raw)
        ref = bytes(raw[:12024])
        enc = subprocess.check_output(["lz4","-q","-c"],input=b"TEST")
        self.pack("BL", [("xbl.elf.lz4",enc), ("xbl_config.elf.lz4",enc),
                         ("abl.img",b"TEST"), ("vbmeta.img.lz4",enc), ("fota.zip",b"stub")])
        self.pack("AP", [("boot.img",b"TEST"), ("vbmeta.img.lz4",enc),
                         ("vbmeta_samsung.img",b"TEST"), ("userdata.img",b"TEST"),
                         ("fota.zip",b"stub")]+[(f"test{i}.img",b"TEST") for i in range(2,34)])
        self.pack("CSC", [("GTS7XLWIFI_CHN_OPEN.pit",ref), ("cache.img",b"TEST")])
        for file in self.files.values():
            body = file.read_bytes()[:-(32+len(b"  example.tar\n"))]
            file.write_bytes(body+hashlib.md5(body).hexdigest().encode()+b"  example.tar\n")
        with self.assertRaises(r.ProbeError):
            r.preflight(self.pit, self.files)
        with patch.multiple(r, PIT_HASH=hashlib.sha256(ref).hexdigest(),
                           VBMETA_HASH=hashlib.sha256(b"TEST").hexdigest(), MEASURED_BYTES=38*4):
            self.assertEqual(r.preflight(self.pit, self.files), r.preview.fingerprint(self.files))
            raw[-1] = 1
            self.pit.write_bytes(raw)
            with self.assertRaises(r.ProbeError):
                r.preflight(self.pit, self.files)

    @patch("restore_t970.mac.engine")
    @patch("restore_t970.preflight")
    @patch("restore_t970.launch")
    def test_offline_default(self, launch, preflight, engine):
        with patch.object(sys,"argv", ["restore",str(self.pit),str(self.folder)]):
            r.main()
        preflight.assert_called_once()
        launch.assert_not_called()
        engine.assert_not_called()

    @patch("restore_t970.run_engine")
    def test_non_tty(self, run):
        with patch.object(sys.stdin, "isatty", return_value=False):
            with self.assertRaises(r.ProbeError):
                r.launch("samloader",self.files, None)
        run.assert_not_called()

    @patch("sys.stdout.isatty", return_value=True)
    @patch("sys.stdin.isatty", return_value=True)
    @patch("builtins.input")
    @patch("restore_t970.mac.usb_devices")
    @patch("restore_t970.run_engine")
    def test_guards_and_launch(self, run, devices, answer, *_):
        before = r.preview.fingerprint(self.files)
        good = (0x04e8,0x685d)
        for value, ports in [("yes",[good]), ("",[good]), (r.CONFIRM,[]),
                             (r.CONFIRM,[good,good]),(r.CONFIRM,[(0x04e8,0x6601)])]:
            answer.return_value = value
            devices.side_effect = [[], ports]
            with self.assertRaises(r.ProbeError):
                r.launch("samloader", self.files, before)
            run.assert_not_called()
        devices.side_effect = [[good], [], [good]]
        answer.side_effect = ["", r.CONFIRM]
        run.side_effect = r.ProbeError("failed")
        with self.assertRaises(r.ProbeError):
            r.launch("samloader", self.files, before)
        run.assert_called_once_with(["samloader","--usb-backend","vcom","flash",
                                     "--BL",self.files["BL"],"--AP",self.files["AP"],
                                     "--CSC",self.files["CSC"]])
        run.reset_mock()
        devices.side_effect = [[], [good]]
        answer.side_effect = [r.CONFIRM]
        self.files["AP"].write_bytes(b"changed")
        with self.assertRaises(r.ProbeError):
            r.launch("samloader",self.files,before)
        run.assert_not_called()


    @patch("restore_t970.mac.usb_devices")
    @patch("builtins.input")
    def test_stale_connection(self, answer, devices):
        connected = [(0x04e8,0x685d)]
        devices.return_value = connected
        answer.return_value = ""
        with self.assertRaisesRegex(r.ProbeError, "仍有下载模式"):
            r.require_disconnect()
        answer.return_value = "q"
        with self.assertRaisesRegex(r.ProbeError, "已取消"):
            r.require_disconnect()
        devices.return_value = connected * 2
        with self.assertRaises(r.ProbeError):
            r.require_disconnect()

    @patch("restore_t970.subprocess.Popen")
    @patch("restore_t970.sys.stdout")
    def test_stage_messages(self, out, popen):
        prompt = (b"\n\n\nFlash list contains userdata. This will wipe the device's data. "
                  b"Continue? [y/n] ")
        hello = prompt + b"Initializing protocol...\n"
        session = hello + b"Protocol initialization successful.\n\nBeginning session...\n"
        for log, code, message in [
                (hello, 1, "握手失败"),
                (session, 1, "无法确认"),
                (session + b"Session begun.\nFlashing PIT\n", 1, "已进入 PIT"),
                (b"Flashing PIT\n" + hello, 1, "已进入 PIT"),
                (b"", 1, "无法确认"),
                (hello, -9, "无法确认")]:
            with self.subTest(log=log, code=code):
                popen.reset_mock()
                proc = popen.return_value.__enter__.return_value
                proc.stdout.read1.side_effect = [log[:10], log[10:], b""]
                proc.wait.return_value = code
                with self.assertRaisesRegex(r.ProbeError, message):
                    r.run_engine(["mock"])
                popen.assert_called_once_with(["mock"], stdout=subprocess.PIPE)
        proc.stdout.read1.side_effect = [prompt, b"done", b""]
        proc.wait.return_value = 0
        r.run_engine(["mock"])
        out.buffer.write.assert_any_call(prompt)

    @patch("restore_t970.sys.stdout")
    def test_real_subprocess_stdout(self, out):
        # No firmware, serial port, or actual CLI is invoked here.
        buf = BytesIO()
        out.buffer = buf
        r.run_engine([sys.executable, "-c", "print('Continue? [y/n] ', end='', flush=True)"])
        self.assertEqual(buf.getvalue(), b"Continue? [y/n] ")


if __name__ == "__main__":
    unittest.main()
