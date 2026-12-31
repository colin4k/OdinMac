"""Integration test of the patched Heimdall binary. Only accepts a PTY-test build."""
import os, pty, select, struct, subprocess, sys, tempfile, time, unittest
from pathlib import Path

ENGINE = os.path.abspath(sys.argv.pop(1))
K = 1024 * 1024
def frame(*args):
    return struct.pack("<"+"I"*len(args), *args).ljust(1024, b"\0")
def ack(code, val=0):
    return struct.pack("<II",code,val)
def table(count=7, size=4096):
    entries = b""
    for i in range(count):
        entries += struct.pack("<9I32s32s32s",0,2,10+i,1,0,2048,8192,0,0,
                               ("TEST%d"%i).encode(), ("test%d.img"%i).encode(),b"")
    return (ack(0x12349876,count)+bytes(20)+entries).ljust(size,b"\0")

class Native(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.pit = self.dir / "ref.pit"
        self.pit.write_bytes(table())
        self.image = self.dir / "test0.img"
        self.payload = bytes(range(256))*4097
        self.image.write_bytes(self.payload)
        self.files = [self.pit,"TEST0",self.image]
        self.flash = ["flash","--confirm-experimental-write",*self.files]
        master, slave = pty.openpty()
        self.master = master
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        self.env = dict(os.environ,ODIN_TEST_PTY=os.ttyname(slave))
        self.out = self.dir / "device.pit"
        self.p = None

    def start(self,*args):
        self.p = subprocess.Popen([ENGINE,"cdc",*args],env=self.env,
            stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
        self.addCleanup(self.cleanup)

    def cleanup(self):
        if self.p.poll() is None: self.p.kill()
        self.p.communicate()

    def finish(self,success=True,timeout=5):
        out = self.p.communicate(timeout=timeout)[0].decode()
        self.assertEqual(self.p.returncode==0,success,out)
        if success: self.assertIn("CDC OK",out)
        self.assertFalse(select.select([self.master],[],[],.02)[0],out)
        return out

    def step(self,request,response):
        buf = bytearray()
        while len(buf) < len(request):
            if not select.select([self.master],[],[],4)[0]:
                self.fail("Timeout at "+request[:24].hex()+"; received "+str(len(buf)))
            buf += os.read(self.master, min(65536,len(request)-len(buf)))
        if buf != request: self.fail(f"Bad request {buf[:40].hex()} expected {request[:40].hex()}")
        os.write(self.master,response[:2])
        time.sleep(.002)
        os.write(self.master,response[2:])

    def begin(self, response=0x20000):
        self.step(b"ODIN",b"LOKE")
        self.step(frame(100,0),ack(100,response))
        self.step(frame(100,5,K),ack(100))

    def dump(self,raw=None):
        raw = raw or table()
        self.step(frame(101,1),ack(101,len(raw)))
        for i in range(0,len(raw),500):
            self.step(frame(101,2,i//500),raw[i:i+500])
        self.step(frame(101,3),ack(101))

    def test_handshake(self):
        self.start("handshake")
        self.step(b"ODIN",b"LOKE")
        self.finish()

    def test_no_loke(self):
        self.start("download-pit",self.out)
        self.step(b"ODIN", b"")
        out = self.finish(False, timeout=8)
        self.assertIn("CDC hello TX 4/4", out)
        self.assertIn("CDC hello RX 0/4", out)
        self.assertIn("CDC host queues RX=", out)
        self.assertFalse(self.out.exists())

    def test_partial_loke(self):
        self.start("download-pit",self.out)
        self.step(b"ODIN", b"LO")
        out = self.finish(False, timeout=8)
        self.assertIn("CDC hello RX 2/4", out)
        self.assertIn("hex=4c4f", out)
        self.assertFalse(self.out.exists())

    def test_four_byte_pit_tail(self):
        self.start("download-pit",self.out)
        self.begin()
        raw = table()[:4004]
        self.dump(raw)
        self.step(frame(103,0),ack(103))
        out = self.finish()
        self.assertEqual(out.count("CDC hello RX"), 1)
        self.assertIn("hex=4c4f4b45", out)
        self.assertEqual(self.out.read_bytes(),raw)

    def test_wrong_hello(self):
        self.start("download-pit",self.out)
        self.step(b"ODIN",b"FAIL")
        self.finish(False)
        self.assertFalse(self.out.exists())

    def test_read(self):
        self.start("download-pit",self.out)
        self.begin()
        self.dump()
        self.step(frame(103,0),ack(103))
        self.finish()
        self.assertEqual(self.out.read_bytes(),table())

    def test_t970_read_profile(self):
        # Match observed session and PIT dimensions. Entries are synthetic.
        raw = table(87, 16384)
        self.start("download-pit", self.out)
        self.begin(0x00028000)
        self.dump(raw)
        self.step(frame(103,0),ack(103))
        out = self.finish()
        self.assertIn("CDC session response 0x00028000", out)
        self.assertIn("CDC PIT validated: 87 entries, 16384 bytes", out)
        self.assertEqual(self.out.read_bytes(), raw)

    def test_failed_end(self):
        self.start("download-pit",self.out)
        self.begin()
        self.dump()
        self.step(frame(103,0),ack(103,1))
        self.finish(False)
        self.assertFalse(self.out.exists())

    def test_oversize_pit(self):
        self.start("download-pit",self.out)
        self.begin()
        self.step(frame(101,1),ack(101,0xffffffff))
        self.finish(False)

    def test_preflight(self):
        self.start("check",*self.files)
        self.finish()

    def test_reject_duplicate(self):
        self.start(*self.flash,"TEST0",self.image)
        self.finish(False)

    def test_no_implicit_write(self):
        self.start("flash",*self.files)
        self.finish(False)

    def test_mismatch(self):
        self.start(*self.flash)
        self.begin()
        self.dump(table()[:-1]+b"x")
        self.step(frame(103,0),ack(103))
        self.finish(False)

    def test_size_64(self):
        with self.image.open("r+b") as f: f.truncate((1<<32)+256)
        self.start(*self.flash)
        self.begin()
        self.dump()
        self.step(frame(100,2,256,1),ack(100,1))
        self.finish(False)

    def file_start(self):
        self.start(*self.flash)
        self.begin()
        self.dump()
        self.step(frame(100,2,len(self.payload)),ack(100))
        self.step(frame(102,0),ack(102))
        self.step(frame(102,2,2*K),ack(102))

    def test_device_error_no_retry(self):
        self.file_start()
        self.step(self.payload[:K],ack(255,1))
        self.finish(False)

    def test_invalid_magic(self):
        self.start("download-pit",self.out)
        self.begin()
        self.dump(bytes(4)+table()[4:])
        self.finish(False)
        self.assertFalse(self.out.exists())

    def test_reject_unknown_mapping(self):
        self.start("check",self.pit,"TEST1",self.image)
        self.finish(False)

    def test_ack_mismatch_no_retry(self):
        self.file_start()
        self.step(self.payload[:K],ack(0,1))
        self.finish(False)

    def test_transfer(self):
        self.file_start()
        self.step(self.payload[:K],ack(0,0))
        self.step(self.payload[K:].ljust(K,b"\0"),ack(0,1))
        self.step(frame(102,3,0,len(self.payload),0,2,10,1),ack(102))
        self.step(frame(103,0),ack(103))
        self.finish()

if __name__ == "__main__":
    if subprocess.check_output([ENGINE,"cdc","version"]).strip() != b"odinmac-cdc/1-pty-test":
        sys.exit("Refusing to test a production executable.")
    unittest.main(verbosity=2)
