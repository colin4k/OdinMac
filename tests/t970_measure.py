"""FUS integration: fetch stock components, emit metadata only, discard archives."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools" / "probe"))
from tgy_csc import TGY, CHN, MODEL, resolve_version
from firmware_audit import inventory


def main(binary, tag, group, out):
    build = {"DWB2":TGY["DWB2"],"DVK5":CHN}[tag]
    slots = {"ap":["AP"],"small":["BL","CSC"]}[group]
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        version = resolve_version(binary, build)
        cmd = [binary, "download", "--model", MODEL, "--region", build[0], "--version",
               version, "--select", ",".join(slots).lower(), "--threads", "12",
               "--out-dir", directory]
        if subprocess.run(cmd).returncode:
            print("Retrying the same pinned download with four connections")
            cmd[cmd.index("--threads")+1] = "4"
            subprocess.run(cmd,check=True)
        out.mkdir(exist_ok=True)
        for slot in slots:
            path, = directory.rglob(slot+"_*.tar.md5")
            print("Checking",path.name,path.stat().st_size)
            data = inventory(path,build,slot)
            dest = out/f"{tag}-{slot}.json"
            dest.write_text(json.dumps(data)+"\n")
            for row in data["images"]:
                print("IMAGE",tag,json.dumps(row))
            if data["pit"]:
                print("PIT",tag,data["pit"]["sha256"])
                for row in data["pit"]["entries"]:
                    print("ROW",tag,json.dumps(row))
            print("ARCHIVE",tag,slot,json.dumps({k:v for k,v in data.items() if k not in ("pit","images")}))


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve(), sys.argv[2], sys.argv[3], Path(sys.argv[4]))
