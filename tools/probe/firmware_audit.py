"""Stream verified AP, BL and CSC members, never open USB or unpack paths."""
import hashlib
import struct
import tarfile
from pathlib import PurePosixPath

from odin_probe import ProbeError, parse_pit
from stock_preview import archive_md5, measure_member, MAX_IMAGE
from tgy_csc import verify_csc

LIMIT = 2**20


def check(ok, reason):
    if not ok:
        raise ProbeError(reason)


class Reader:
    def __init__(self, src):
        self.src = src
        self.h = hashlib.sha256()
        self.n = 0

    def read(self, size):
        data = self.src.read(size)
        self.n += len(data)
        check(self.n <= MAX_IMAGE, "image too large")
        self.h.update(data)
        return data

    def exact(self, size):
        data = self.read(size)
        check(len(data) == size, "truncated sparse record")
        return data


def android_sparse(r, header):
    _, major, _, fh, ch, bs, blocks, chunks, _ = struct.unpack("<I4H4I", header)
    check(major == 1 and fh >= 28 and ch >= 12 and bs and bs % 4 == 0
          and 0 < bs*blocks <= MAX_IMAGE and 0 < chunks <= 4_000_000, "invalid sparse header")
    r.exact(fh-28)
    prefix = bytearray()
    cursor = raw = fill = holes = high = 0
    for _ in range(chunks):
        kind, _, count, size = struct.unpack("<2H2I", r.exact(ch)[:12])
        length = count * bs
        expected = {0xcac1:length, 0xcac2:4, 0xcac3:0, 0xcac4:4}
        check(kind in expected and size-ch == expected[kind] and cursor+length <= bs*blocks,
              "invalid sparse chunk")
        take = min(length, LIMIT-len(prefix))
        if kind == 0xcac1:
            raw += length
            left = length
            while left:
                buf = r.exact(min(left,LIMIT))
                prefix.extend(buf[:LIMIT-len(prefix)])
                left -= len(buf)
        elif kind == 0xcac2:
            fill += length
            prefix.extend(r.exact(4)*(take//4))
        elif kind == 0xcac3:
            holes += length
            prefix.extend(bytes(take))
        else:
            check(not count, "invalid CRC chunk length")
            r.exact(4)
        cursor += length
        if kind in (0xcac1, 0xcac2) and length:
            high = cursor
    check(cursor == blocks*bs, "sparse total mismatch")
    return prefix, dict(logical=cursor, raw=raw, fill=fill, holes=holes, high=high,
                        chunks=chunks, block_size=bs, sparse_stream=r.n)


def metadata(prefix):
    info = {}
    if prefix[:4] == b"AVB0" and len(prefix) >= 256:
        index, flags, location = struct.unpack_from(">QII",prefix,112)
        info["avb"] = dict(rollback_index=index, location=location, flags=flags)
    if prefix[:8] == b"ANDROID!" and len(prefix) >= 48:
        info["boot_header"] = struct.unpack_from("<I",prefix,40)[0]
    if prefix[4096:4100] != b"gDla":
        return info
    lp = dict(ddp_sectors=struct.unpack_from("<I", prefix, 1024)[0])
    info["lp"] = lp
    # First primary liblp metadata slot and first block device.
    base = 3*4096
    if len(prefix) < base+128 or prefix[base:base+4] != b"0PLA":
        return info
    hsize = struct.unpack_from("<I",prefix,base+8)[0]
    offset, n, stride = struct.unpack_from("<III",prefix,base+116)
    dev = base+hsize+offset
    if n == 1 and stride >= 64 and dev+64 <= len(prefix):
        lp["device_bytes"] = struct.unpack_from("<Q",prefix,dev+16)[0]
    return info


def measure_image(src):
    r = Reader(src)
    first = r.read(28)
    check(len(first) >= 4 and first[:4] not in (b"\x04\x22\x4d\x18", b"\x02\x21\x4c\x18"),
          "short image or undecoded LZ4")
    sparse = first[:4] == b"\x3a\xff\x26\xed"
    data = dict(sparse=sparse)
    prefix = bytearray(first)
    if sparse:
        try:
            prefix, detail = android_sparse(r, first)
            data.update(detail)
        except (ProbeError,struct.error) as exc:
            data.update(error=str(exc),logical=None)
    while True:
        b = r.read(LIMIT)
        if not b:
            break
        if not sparse:
            prefix.extend(b[:LIMIT-len(prefix)])
    if not sparse:
        data["logical"] = r.n
    elif "sparse_stream" in data:
        data["trailing"] = r.n-data["sparse_stream"]
    data.update(decoded=r.n, sha256=r.h.hexdigest(), **metadata(prefix))
    return data


def inventory(path, build, slot):
    version = build[2] if slot == "CSC" else build[1]
    prefix = "CSC_" if slot == "CSC" else slot+"_"+version+"_"
    check(not path.is_symlink() and path.is_file() and path.name.startswith(prefix)
          and path.name.endswith(".tar.md5") and "magisk" not in path.name.lower(), "wrong package")
    if slot == "CSC":
        pit = parse_pit(verify_csc(path,build))
    else:
        check(archive_md5(path) == "match", "MD5 mismatch")
        pit = None
    images = []
    extras = []
    with tarfile.open(path, "r:") as tar:
        for item in tar:
            if item.isdir():
                continue
            p = PurePosixPath(item.name)
            check(item.isfile() and not p.is_absolute() and ".." not in p.parts and
                  p.name.isprintable(), "unexpected tar path")
            name = p.name
            if name.endswith((".pit", ".txt")) or name == "fota.zip":
                extras.append(name)
                continue
            compressed = name.lower().endswith(".lz4")
            row = dict(slot=slot, name=name[:-4] if compressed else name, stored=item.size)
            with tar.extractfile(item) as src:
                try:
                    row.update(measure_member(src, compressed, measure_image))
                except (ProbeError,OSError) as exc:
                    row["error"] = str(exc)
            images.append(row)
    return dict(package=path.name, bytes=path.stat().st_size, md5="match", images=images,
                extras=extras, pit=pit)
