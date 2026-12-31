"""Live test with no user files, no hardware and no firmware uploads."""
import hashlib
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools" / "probe"))
from tgy_csc import CHN, TGY, CHN_HASH, fetch
from odin_probe import parse_pit
from check_stock import pit_diff


def main(binary):
    with tempfile.TemporaryDirectory() as tmp:
        samples = {}
        for tag, build in TGY.items():
            try:
                raw, _, _ = fetch(binary, build, Path(tmp) / tag)
            except Exception as exc:
                print(f"{tag} download unavailable: {exc}", flush=True)
                continue
            pit = parse_pit(raw)
            samples[tag] = raw
            print(tag, "PIT", len(raw), pit["count"], pit["sha256"])
            if pit["sha256"] == CHN_HASH:
                print(tag, "identical to DVK5 CSC PIT; padded SHA-256",
                      hashlib.sha256(raw.ljust(16384, bytes(1))).hexdigest())
        if not samples:
            sys.exit("Neither pinned TGY build was obtained from FUS.")
        if any(parse_pit(raw)["sha256"] != CHN_HASH for raw in samples.values()):
            ref, _, _ = fetch(binary, CHN, Path(tmp) / "DVK5")
            device = ref.ljust(16384, bytes(1))
            a = parse_pit(device)
            print("DVK5 zero-extended reference SHA-256", a["sha256"])
            for tag, raw in samples.items():
                b = parse_pit(raw)
                print(tag, "regions", list(pit_diff(device, raw, a, b)["regions"]))
                for i in range(max(a["count"], b["count"])):
                    x, y = a["entries"][i:i+1], b["entries"][i:i+1]
                    if x != y:
                        print(tag, "changed row", i, x, y)
        if len(samples) != len(TGY):
            sys.exit("Incomplete historical TGY coverage.")


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
