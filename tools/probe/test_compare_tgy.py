"""Offline regression tests. Neither a device nor network is used."""
import hashlib
import json
import subprocess
import sys
import unittest
from unittest.mock import patch

import compare_tgy as cli
import test_stock
import tgy_csc as fus


class Comparison(unittest.TestCase):
    setUp = test_stock.Stock.setUp
    pack = test_stock.Stock.pack

    def csc(self, directory, tag="DWB2", raw=None):
        archive = directory / f"CSC_OXM_T970OXM2{tag}_example.tar.md5"
        self.files["CSC"] = archive
        self.pack("CSC", [("GTS7XLWIFI.pit", self.raw[:12024] if raw is None else raw)])
        body = archive.read_bytes()[:-(32+len(b"  example.tar\n"))]
        archive.write_bytes(body+hashlib.md5(body).hexdigest().encode()+b"  example.tar\n")
        return archive

    def test_exact_history_only(self):
        results = ("Latest Stable Version:\nT970XXS7DXH1/T970OXM7DXH1/OTHER/OTHER\n"
                   "Previous Stable Versions (sorted from new to old):\n"
                   "T970XXU2DWB2/T970OXM2DWB2/CP/AP\nBeta Versions (sorted from new to old):\n"
                   "T970XXU2DVK3/T970OXM2DVK3/BETA/BETA\n")
        with patch("subprocess.run", return_value=subprocess.CompletedProcess([],0,results)):
            self.assertEqual(fus.resolve_version("bin",fus.TGY["DWB2"]),
                             "T970XXU2DWB2/T970OXM2DWB2/CP/AP")
            self.assertEqual(fus.resolve_version("bin",fus.TGY["DVK3"]),
                             "T970XXU2DVK3/T970OXM2DVK3/T970XXU2DVK3/T970XXU2DVK3")

    def test_download_and_cache(self):
        cache = self.folder / "separate cache"
        def mock_cli(args, **kwargs):
            if args[1] == "check-update":
                raise subprocess.TimeoutExpired(args, 35)
            self.assertEqual(args, ["bin","download","--model","SM-T970","--region","TGY",
                "--version","T970XXU2DWB2/T970OXM2DWB2/T970XXU2DWB2/T970XXU2DWB2",
                "--select","csc","--out-dir", cache])
            self.csc(cache)
        with patch("subprocess.run",side_effect=mock_cli) as called:
            for n in range(2):
                self.assertEqual(fus.fetch("bin",fus.TGY["DWB2"],cache)[0],self.raw[:12024])
            self.assertEqual(called.call_count,2)

    def test_reject_wrong_or_corrupt(self):
        path = self.csc(self.folder)
        with self.assertRaises(cli.ProbeError):
            fus.verify_csc(path,fus.TGY["DVK3"])
        home = path.rename(path.with_name("HOME_"+path.name))
        with self.assertRaises(cli.ProbeError):
            fus.verify_csc(home,fus.TGY["DWB2"])
        home.rename(path)
        body = bytearray(path.read_bytes())
        body[512] ^= 1
        path.write_bytes(body)
        with self.assertRaises(cli.ProbeError):
            fus.verify_csc(path,fus.TGY["DWB2"])

    def test_byte_regions_and_changes(self):
        self.assertEqual(cli.compare(self.raw,self.raw)["classification"],"identical")
        self.assertEqual(cli.compare(self.raw,self.raw[:12024])["classification"],"zero_padding_only")
        for offset, region in [(9,"header"),(29+36+10,"after_nul"),(11600,"tail")]:
            raw = bytearray(self.raw)
            raw[offset] ^= 1
            result = cli.compare(self.raw,bytes(raw))
            self.assertEqual(result["classification"],"same_entries_other_bytes")
            self.assertIn(region,result["pit_diff"]["regions"])
        raw = bytearray(self.raw)
        raw[28+40*132+24] ^= 1
        result = cli.compare(self.raw,bytes(raw))
        self.assertEqual(result["classification"],"different")
        self.assertEqual(result["changed_entries"][0]["index"],40)
        self.assertEqual(result["changed_entries"][0]["fields"],["block_count"])

    def test_offline(self):
        csc = self.csc(self.folder)
        with patch.object(sys, "argv", ["check", str(self.pit),"--csc",str(csc),
                                        "--out",str(self.folder)]), patch("compare_tgy.engine") as engine:
            self.assertEqual(cli.main(),0)
            engine.assert_not_called()
        report = json.loads(next(self.folder.glob("tgy-*/comparison.json")).read_text())
        self.assertEqual(report["tgy_count"],87)
        self.assertEqual(report["pit_diff"]["regions"]["tail"]["count"],4360)
        self.assertEqual(report["changed_entries"],[])

    def test_both_continues_after_failure(self):
        with patch.object(sys,"argv",["check",str(self.pit),"--build","both","--out",str(self.folder)]), \
             patch("sys.platform","darwin"), patch("compare_tgy.engine",return_value="bin"), \
             patch("compare_tgy.fetch", side_effect=[cli.ProbeError("unavailable"),
                   (self.raw,self.folder / "demo",None)]) as get:
            self.assertEqual(cli.main(),1)
            self.assertEqual(get.call_count,2)
            self.assertEqual(len(list(self.folder.glob("tgy-DVK3-*/comparison.json"))),1)


if __name__ == "__main__":
    unittest.main()
