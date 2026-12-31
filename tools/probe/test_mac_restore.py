"""Synthetic offline fixtures. No network, USB or firmware needed."""
import hashlib
import os
import sys
from types import SimpleNamespace
from unittest.mock import patch
import unittest

import mac_restore as mac
import test_stock


class Recovery(unittest.TestCase):
    setUp = test_stock.Stock.setUp
    pack = test_stock.Stock.pack

    @unittest.skipUnless(sys.platform == "darwin" and os.getenv("ODINMAC_ENGINE_SMOKE") == "1",
                         "opt-in pinned macOS engine smoke test")
    def test_release_offline(self):
        self.files["HOME_CSC"] = self.folder / "HOME_CSC_CHN_T970CHN2DVK5_foo.tar.md5"
        self.pack("HOME_CSC", [("cache.img.lz4", b"data")])
        for path in self.files.values():
            body = path.read_bytes()[:-len(b"0123456789abcdef"*2+b"  example.tar\n")]
            path.write_bytes(body+hashlib.md5(body).hexdigest().encode()+b"  example.tar\n")
        with patch.object(sys, "argv", ["mac_restore.py", str(self.pit), str(self.folder)]):
            mac.main()

    def test_real_layout_and_reversed_order(self):
        names = ["xbl.elf", "xbl_config.elf"] * 2 + ["vbmeta.img"]
        rows = [dict(identifier=i, flash_file=n) for i, n in zip([38,39,40,41,66], names)]
        self.pack("BL", [(n + ".lz4", b"data") for n in names[:2]+names[4:]])
        self.pack("AP", [("vbmeta.img.lz4", b"data")])
        packages = [mac.scan(self.files[k]) for k in ("BL", "AP", "CSC")]
        targets, duplicates, ambiguous, _, pits = mac.project(packages, rows)
        self.assertEqual(set(targets), {38, 39, 66})
        self.assertEqual(duplicates, [66])
        self.assertEqual(ambiguous, {"xbl.elf":[38,40], "xbl_config.elf":[39,41]})
        self.assertEqual(pits, ["t970.pit"])
        self.assertEqual(set(mac.project(packages, rows[::-1])[0]), {40, 41, 66})

    def test_home_can_also_contain_pit_and_manifest(self):
        self.pack("CSC", [("sub/HOME.pit", b"pit"), ("meta-data/download-list.txt", b"boot.img\n")])
        packages = [mac.scan(self.files[k]) for k in ("BL", "AP", "CSC")]
        targets, _, _, skipped, pits = mac.project(packages, mac.device_pit(self.pit)[1]["entries"])
        self.assertEqual(targets, {5:"boot.img"})
        self.assertEqual(pits, ["HOME.pit"])
        self.assertEqual(skipped, ["abl.img"])
        with self.assertRaises(mac.ProbeError):
            mac.project(packages + [([], [], [{"other"}])], [])

    def test_port_guard(self):
        good = SimpleNamespace(vid=0x04e8, pid=0x685d)
        other = SimpleNamespace(vid=0x04e8, pid=0x6601)
        mac.check_ports([good])
        for ports in ([], [good,good], [other], [good,other]):
            with self.assertRaises(mac.ProbeError):
                mac.check_ports(ports)

    @patch("builtins.input", return_value="")
    @patch("mac_restore.serial_modules")
    @patch("mac_restore.subprocess.run")
    def test_live_only_dumps_no_reboot(self, run, modules, _):
        ports = SimpleNamespace(comports=lambda: [SimpleNamespace(vid=0x04e8, pid=0x685d)])
        modules.return_value = None, ports
        dest = self.folder/"vcom.pit"
        def invoke(args, check):
            self.assertTrue(check)
            self.assertEqual(args, ["samloader","--usb-backend","vcom","dump-pit",
                                    "--no-reboot","--output",dest])
            dest.write_bytes(self.raw)
        run.side_effect = invoke
        mac.live("samloader", self.folder, self.raw)
        with self.assertRaises(mac.ProbeError):
            mac.live("samloader", self.folder, self.raw+b"\0")

    @patch("mac_restore.subprocess.run")
    def test_bad_download_never_executes(self, run):
        (self.folder/"samloader.zip").write_bytes(b"bad download")
        with self.assertRaises(mac.ProbeError):
            mac.engine(self.folder)
        self.assertEqual(run.call_count, 1)

    @patch("mac_restore.subprocess.check_output")
    @patch("mac_restore.subprocess.run")
    def test_offline_requires_file_and_agreement(self, run, output):
        entries = mac.device_pit(self.pit)[1]["entries"]
        output.return_value = "".join(
            "Partition ID: {identifier}\nPartition Name: {partition}\nFlash Filename: {flash_file}\n"
            .format(**e) for e in entries)
        self.files["HOME_CSC"] = self.files["CSC"]
        mac.offline("samloader", self.pit, self.files, entries)
        output.assert_called_once_with(["samloader","print-pit","--file",self.pit],text=True)
        run.assert_called_once_with(["samloader","verify-md5",*self.files.values()],check=True)
        output.return_value = ""
        with self.assertRaises(mac.ProbeError):
            mac.offline("samloader", self.pit, self.files, entries)
        self.assertEqual(run.call_count, 1)


if __name__ == "__main__":
    unittest.main()
