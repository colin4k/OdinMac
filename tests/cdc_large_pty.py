"""Optional 4 GiB boundary test using a sparse image and a test-only PTY."""
import subprocess
import unittest
import cdc_pty as harness
from cdc_pty import K, ack, frame


class LargeTransfer(unittest.TestCase):
    def test_cross_4gib(self):
        # Reuse protocol helpers without re-running all short cases.
        peer = harness.Native()
        self.addCleanup(peer.doCleanups)
        peer.setUp()
        length = (1 << 32) + 256
        tail = bytes(range(256))
        with peer.image.open("wb") as f:
            f.seek(length - len(tail))
            f.write(tail)
        peer.start(*peer.flash)
        peer.begin()
        peer.dump()
        peer.step(frame(100, 2, 256, 1), ack(100))
        peer.step(frame(102, 0), ack(102))
        zeroes = bytes(K)
        for offset in range(0, length, 30*K):
            size = min(length-offset, 30*K)
            count = (size+K-1)//K
            peer.step(frame(102, 2, count*K), ack(102))
            for index in range(count):
                block = tail.ljust(K, b"\0") if offset+index*K == 1 << 32 else zeroes
                peer.step(block, ack(0, index))
            peer.step(frame(102, 3, 0, size, 0, 2, 10, int(offset+size == length)), ack(102))
        peer.step(frame(103, 0), ack(103))
        self.assertIn("100%", peer.finish())


if __name__ == "__main__":
    if subprocess.check_output([harness.ENGINE, "cdc", "version"]).strip() != b"odinmac-cdc/1-pty-test":
        raise SystemExit("Refusing to test a production executable.")
    unittest.main(verbosity=2)
