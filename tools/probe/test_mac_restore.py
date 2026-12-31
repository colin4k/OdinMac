"""Synthetic offline fixtures. No network, USB or firmware needed."""
import hashlib
import os
import sys
import plistlib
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

    @patch("mac_restore.subprocess.check_output")
    def test_ioreg(self, output):
        child = {"idVendor":1256, "idProduct":26717}
        hub = {"idVendor":0x043e, "idProduct":0x9a39, "IORegistryEntryChildren":[child]}
        output.return_value = plistlib.dumps([{"IORegistryEntryChildren":[hub]}])
        self.assertEqual(mac.usb_devices(), [(0x043e,0x9a39), (0x04e8,0x685d)])
        output.assert_called_once_with(["/usr/sbin/ioreg", "-a", "-p", "IOUSB", "-l", "-w", "0"])
        for bad in (b"bad", plistlib.dumps({}), plistlib.dumps([{"IORegistryEntryChildren":"bad"}])):
            output.return_value = bad
            with self.assertRaises(mac.ProbeError):
                mac.usb_devices()

    @patch("builtins.input", return_value="")
    @patch("mac_restore.subprocess.check_output")
    @patch("mac_restore.subprocess.run")
    def test_ioreg_dictionary_root_to_pit(self, run, output, _):
        tablet = {"idVendor": 1256, "idProduct": 26717}
        monitor = {"idVendor": 1105, "idProduct": 39481}
        root = {"IORegistryEntryName": "Root", "IORegistryEntryChildren": [
            {"IORegistryEntryChildren": [monitor]},
            {"IORegistryEntryChildren": [tablet]},
        ]}
        output.return_value = plistlib.dumps(root)
        dest = self.folder / "vcom.pit"
        def dump(args, check):
            self.assertTrue(check)
            self.assertEqual(args, ["samloader", "--usb-backend", "vcom", "dump-pit",
                                    "--no-reboot", "--output", dest])
            dest.write_bytes(self.raw)
        run.side_effect = dump
        mac.live("samloader", self.folder, self.raw)
        run.assert_called_once()
        root["IORegistryEntryChildren"].append(dict(tablet))
        output.return_value = plistlib.dumps(root)
        with self.assertRaises(mac.ProbeError):
            mac.live("samloader", self.folder, self.raw)
        run.assert_called_once()

    @patch("mac_restore.subprocess.check_output")
    def test_ioreg_bad_root_and_nested_nodes(self, output):
        for bad in ("unexpected", 42, {"IORegistryEntryChildren": {}},
                    {"IORegistryEntryChildren": [False]}):
            with self.subTest(root=bad):
                output.return_value = plistlib.dumps(bad)
                with self.assertRaises(mac.ProbeError):
                    mac.usb_devices()

    @unittest.skipUnless(sys.platform == "darwin", "macOS ioreg only")
    def test_real_ioreg_without_opening_ports(self):
        self.assertIsInstance(mac.usb_devices(), list)

    def test_device_guard(self):
        good = (0x04e8, 0x685d)
        other = (0x04e8, 0x6601)
        mac.check_devices([good, (0x043e, 0x9a39)])
        for devices in ([], [good,good], [other], [good,other], [good,(0x04e8,0x68c3)]):
            with self.assertRaises(mac.ProbeError):
                mac.check_devices(devices)

    @patch("builtins.input", return_value="")
    @patch("mac_restore.usb_devices", return_value=[])
    @patch("mac_restore.subprocess.run")
    def test_no_usb_no_dump(self, run, devices, _):
        with self.assertRaises(mac.ProbeError):
            mac.live("samloader", self.folder, self.raw)
        run.assert_not_called()

    @patch("sys.platform", "darwin")
    @patch("mac_restore.live")
    @patch("mac_restore.engine", return_value="samloader")
    @patch("mac_restore.recovery_files")
    @patch("mac_restore.offline")
    def test_vcom_only(self, offline, files, engine, live):
        with patch.object(sys, "argv", ["mac_restore.py", "--vcom-only", str(self.pit)]):
            mac.main()
        files.assert_not_called()
        offline.assert_not_called()
        engine.assert_called_once()
        live.assert_called_once()
        self.assertEqual(live.call_args.args[2], self.raw)

    @patch("mac_restore.subprocess.run")
    def test_cache_verified_before_reuse(self, run):
        cache = self.folder / "cache" / "engine.zip"
        blob = b"test archive"
        def download(args, check):
            self.assertTrue(check)
            args[args.index("-o")+1].write_bytes(blob)
        run.side_effect = download
        with patch.object(mac, "SHA256", hashlib.sha256(blob).hexdigest()):
            mac.release_zip(self.folder, cache)
            self.assertEqual(cache.read_bytes(), blob)
            self.assertEqual(mac.release_zip(self.folder, cache).read_bytes(), blob)
            self.assertEqual(run.call_count, 1)
            cache.write_bytes(b"damaged")
            self.assertEqual(mac.release_zip(self.folder, cache).read_bytes(), blob)
            self.assertEqual(run.call_count, 2)
            self.assertEqual(cache.read_bytes(), blob)

    @patch("builtins.input", return_value="")
    @patch("mac_restore.usb_devices", return_value=[(0x04e8, 0x685d)])
    @patch("mac_restore.subprocess.run")
    def test_live_only_dumps_no_reboot(self, run, devices, _):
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
