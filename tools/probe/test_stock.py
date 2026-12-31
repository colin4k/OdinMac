"""Offline TAR fixtures for the T970 stock inventory."""
import hashlib
from io import BytesIO
from pathlib import Path
import struct
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import check_stock as stock


class Stock(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name) / "原版 固件"
        self.folder.mkdir()
        names = ["BOOT", "ABL", "CACHE"] + [f"TEST{i}" for i in range(84)]
        self.raw = (struct.pack("<II20x", 0x12349876, 87) + b"".join(
            struct.pack("<9I32s32s32s",0,2,i+5,1,0,2048,8192,0,0,
                        name.encode(),(name.lower()+".img").encode(),b"")
            for i,name in enumerate(names))).ljust(16384,b"\0")
        self.pit = self.folder / "device.pit"
        self.pit.write_bytes(self.raw)
        self.files = {k:self.folder/(v+"foo.tar.md5") for k,v in stock.PREFIX.items()}
        self.pack("AP", [("boot.img.lz4",b"stub")])
        self.pack("BL", [("abl.img",b"stub")])
        self.pack("CSC", [("t970.pit",self.raw), ("cache.img.lz4",b"stub")])

    def pack(self, slot, entries):
        with tarfile.open(self.files[slot],"w:") as tf:
            for name, payload in entries:
                info = tarfile.TarInfo(name)
                info.size = len(payload)
                tf.addfile(info, BytesIO(payload))
        with self.files[slot].open("ab") as f:
            f.write(b"0123456789abcdef"*2+b"  example.tar\n")

    def check(self):
        return stock.inspect(stock.stock_files(self.folder), *stock.device_pit(self.pit))

    def test_match(self):
        (self.folder/"HOME_CSC_CHN_T970CHN2DVK5_foo.tar.md5").touch()
        (self.folder/"magisk_patched-31100_1B2tg.tar").touch()
        log = hashlib.sha256(self.raw).hexdigest()+"  results/cdc-test/device.pit\n"
        (self.folder/"probe.log").write_text(log)
        report = self.check()
        self.assertTrue(report["identical_bytes"])
        self.assertEqual(report["issues"], [])
        self.assertEqual(len(report["mapped"]),3)
        with patch("builtins.input", return_value=str(self.folder).replace(" ", "\\ ")+" "):
            self.assertEqual(stock.main([str(self.pit)]),0)
        self.assertEqual(len(list(self.folder.glob("stock-*/stock-check.json"))),1)

    def test_modified_capture(self):
        (self.folder/"probe.log").write_text("0"*64+"  device.pit\n")
        with self.assertRaises(stock.ProbeError):
            self.check()

    def test_padding(self):
        self.pit.write_bytes(self.raw[:-1]+b"x")
        report = self.check()
        self.assertFalse(report["identical_bytes"])
        self.assertEqual(report["changed_entry_indices"], [])
        self.assertTrue(report["issues"])

    def test_changed_entry(self):
        self.pit.write_bytes(self.raw.replace(b"BOOT", b"ROOT"))
        self.assertEqual(self.check()["changed_entry_indices"],[0])

    def test_missing_pit(self):
        self.pack("CSC",[("cache.img",b"stub")])
        with self.assertRaises(stock.ProbeError):
            self.check()

    def test_multi_pit(self):
        self.pack("CSC",[("a.pit",self.raw),("b.pit",self.raw)])
        with self.assertRaises(stock.ProbeError):
            self.check()

    def test_duplicate_archive(self):
        (self.folder/"AP_T970ZCU2DVK5_second.tar.md5").touch()
        with self.assertRaises(stock.ProbeError):
            self.check()

    def test_duplicate_target(self):
        self.pack("BL",[("abl.img",b"stub"),("boot.img",b"stub")])
        self.assertTrue(self.check()["issues"])

    def test_zero_extension(self):
        self.pack("CSC",[("t970.pit",self.raw[:11512]),("cache.img",b"stub")])
        report = self.check()
        tail = report["pit_diff"]["regions"]["tail"]
        self.assertEqual(tail["ranges"], [[11512, 16383]])
        self.assertTrue(tail["only_extra_zero_bytes"])
        self.assertEqual(tail["count"], 4872)
        self.assertFalse(report["identical_bytes"])
        self.assertTrue(report["issues"])

    def test_hidden_bytes(self):
        raw = bytearray(self.raw)
        for i in (8, 9, 28+36+8, 28+68+18, 28+100+7, 16383):
            raw[i] = 7
        self.pit.write_bytes(raw)
        report = self.check()
        self.assertEqual(report["changed_entry_indices"], [])
        regions = report["pit_diff"]["regions"]
        self.assertEqual(regions["header"]["ranges"], [[8,9]])
        self.assertEqual(regions["after_nul"]["count"],3)
        self.assertEqual(regions["tail"]["count"],1)
        self.assertFalse(regions["tail"]["only_extra_zero_bytes"])

    def test_layout_change(self):
        raw = bytearray(self.raw)
        raw[4] = 86
        raw[28+86*132:28+87*132] = bytes(132)
        raw[28+36] = ord("Z")
        self.pit.write_bytes(raw)
        report = self.check()
        self.assertEqual(report["changed_entry_indices"], [0,86])
        self.assertEqual(set(report["pit_diff"]["regions"]), {"header","entry","layout"})

    def conflict_fixture(self, image, name="vbmeta.img"):
        # Fabricated candidate names, IDs and data. Do not use for a real device.
        raw = bytearray(self.raw)
        for i, part, file in [(3,"XBL_1","xbl.elf"), (4,"XBL_2","xbl.elf"),
                              (5,"CFG_1","xbl_config.elf"), (6,"CFG_2","xbl_config.elf"),
                              (61,"VBMETA","vbmeta.img")]:
            struct.pack_into("<32s32s",raw,28+i*132+36,part.encode(),file.encode())
        self.pit.write_bytes(raw)
        self.pack("CSC",[("t970.pit",raw[:11512]),("cache.img",b"stub")])
        self.pack("AP",[("boot.img",b"stub"),("vbmeta.img",b"test-vbmeta")])
        self.pack("BL",[("abl.img",b"stub"),("xbl.elf.lz4",b"stub"),
                        ("xbl_config.elf.lz4",b"stub"),(name,image)])
        return self.check()

    def test_multi_target_and_multi_source(self):
        report = self.conflict_fixture(b"test-vbmeta")
        self.assertTrue(report["vbmeta_identical"])
        self.assertEqual({i["partition"] for i in report["mapped"]},{"BOOT","ABL","CACHE"})
        conflicts = report["conflicts"]
        self.assertEqual(len(conflicts),4)
        self.assertEqual([i["slot"] for i in conflicts if i["file"]=="vbmeta.img"],["AP","BL"])
        self.assertEqual([e["identifier"] for e in conflicts[1]["candidates"]],[8,9])
        self.assertEqual(len(conflicts[2]["candidates"]),2)
        self.assertEqual(conflicts[-1]["candidates"][0]["identifier"],66)
        self.assertEqual(report["changed_entry_indices"],[])
        self.assertFalse(report["identical_bytes"])
        with patch("builtins.print"):
            self.assertEqual(stock.main([str(self.pit),str(self.folder)]),3)

    def test_different_vbmeta(self):
        report = self.conflict_fixture(b"other-vbmeta")
        self.assertFalse(report["vbmeta_identical"])
        self.assertTrue(report["issues"])

    def test_missing_decoder(self):
        with patch("check_stock.shutil.which",return_value=None):
            report = self.conflict_fixture(b"stub","vbmeta.img.lz4")
        self.assertIsNone(report["vbmeta_identical"])
        self.assertIn("error",report["vbmeta"][-1])

    @unittest.skipUnless(stock.shutil.which("lz4"), "requires lz4")
    def test_lz4_vbmeta(self):
        frame = bytes.fromhex("04224d1868400b00000000000000580b000080746573742d76626d65746100000000")
        report = self.conflict_fixture(frame,"vbmeta.img.lz4")
        self.assertTrue(report["vbmeta_identical"])
        v = report["vbmeta"][-1]
        self.assertNotEqual(v["stored_sha256"],v["image_sha256"])
        self.assertTrue(report["issues"])
        with patch("check_stock.MAX_VBMETA", 8):
            with self.assertRaises(stock.ProbeError):
                stock.decode_lz4(frame)

    def test_unknown_image(self):
        self.pack("AP",[("boot.img",b"stub"), ("other.img",b"stub")])
        self.assertIn("other.img",self.check()["issues"][0])


if __name__ == "__main__":
    unittest.main(verbosity=2)
