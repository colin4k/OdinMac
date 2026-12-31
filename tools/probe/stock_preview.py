"""Read and measure local archive members only. Never open a device or generate commands."""
from collections import Counter
import hashlib
from pathlib import PurePosixPath
import re
import shutil
import subprocess
import tarfile
from threading import Thread

from odin_probe import ProbeError

CHUNK = 1024 * 1024
MAX_IMAGE = 64 * 1024**3


def archive_md5(path):
    """Compare a conventional appended md5sum line. No signature claim."""
    with path.open("rb") as src:
        size = src.seek(0, 2)
        src.seek(max(0, size-1024))
        tail = src.read()
        trailer = re.search(rb"([0-9a-fA-F]{32})(?: [ *][^\x00\r\n]{1,768})?\r?\n?\Z", tail)
        if not trailer:
            return "unrecognized"
        remaining = size-len(tail)+trailer.start()
        md5 = hashlib.md5(usedforsecurity=False)
        src.seek(0)
        while remaining:
            buf = src.read(min(4*CHUNK, remaining))
            if not buf:
                raise ProbeError("固件包读取中断")
            md5.update(buf)
            remaining -= len(buf)
        return "match" if md5.hexdigest() == trailer[1].decode().lower() else "mismatch"


def measure(src):
    h = hashlib.sha256()
    size = 0
    first = b""
    while True:
        buf = src.read(CHUNK)
        if not buf:
            break
        if not size:
            first = buf[:4]
        size += len(buf)
        if size > MAX_IMAGE:
            raise ProbeError("镜像超过 64 GiB 诊断上限")
        h.update(buf)
    if size < 4 or first in (b"\x04\x22\x4d\x18", b"\x02\x21\x4c\x18"):
        raise ProbeError("镜像过短或仍带有 LZ4 头")
    return dict(image_bytes=size, image_sha256=h.hexdigest(),
                transport_chunks_1mib=(size + CHUNK - 1) // CHUNK,
                android_sparse=first == b"\x3a\xff\x26\xed")


def measure_member(src, compressed, consume=measure):
    if not compressed:
        return consume(src)
    tool = shutil.which("lz4")
    if not tool:
        raise ProbeError("未找到 lz4")
    # Pass only this member to the decoder, draining stdout concurrently.
    errors = []
    with subprocess.Popen([tool, "-d", "-q", "-c"], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        def supply():
            try:
                with proc.stdin:
                    shutil.copyfileobj(src, proc.stdin, CHUNK)
            except Exception as exc:
                errors.append(exc)

        writer = Thread(target=supply)
        writer.start()
        try:
            info = consume(proc.stdout)
            if proc.wait(timeout=10):
                raise ProbeError("LZ4 解压失败")
        finally:
            if proc.poll() is None:
                proc.kill()
            writer.join()
        if errors:
            raise ProbeError("镜像读取或解压中断") from errors[0]
    return info


def fingerprint(files):
    result = {}
    for slot, path in files.items():
        st = path.stat()
        result[slot] = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
    return result


def pit_class(report):
    if report["identical_bytes"]:
        return "exact"
    diff = report["pit_diff"]
    tail = diff["regions"].get("tail", {})
    if (not report["changed_entry_indices"] and set(diff["regions"]) == {"tail"}
            and diff["device_size"] > diff["csc_size"] and tail["only_extra_zero_bytes"]
            and tail["first"] == diff["csc_size"] and tail["last"] == diff["device_size"]-1
            and tail["count"] == diff["device_size"]-diff["csc_size"]):
        return "device_zero_extension"
    return "different"


def key(item):
    return item["slot"], item["file"]


def vbmeta_pair(report, measured):
    # Only count a verified AP/BL pair once in the offline total.
    vb = report["vbmeta"]
    group = [c for c in report["conflicts"] if c["file"] in ("vbmeta.img", "vbmeta.img.lz4")]
    if (report["vbmeta_identical"] is not True or len(vb) != 2 or len(group) != 2
            or {v["slot"] for v in vb} != {"AP", "BL"}
            or {key(v) for v in vb} != {key(c) for c in group}
            or not all(c["only_source_collision"] for c in group)
            or group[0]["candidates"] != group[1]["candidates"]):
        return []
    target = group[0]["candidates"][0]
    if (target["partition"], target["identifier"], target["binary_type"]) != ("VBMETA", 66, 0):
        return []
    for v in vb:
        m = measured.get(key(v), {})
        if v["image_sha256"] != m.get("image_sha256") or v["image_bytes"] != m.get("image_bytes"):
            return []
    for c in report["conflicts"]:
        if c not in group and any(e["identifier"] == 66 or e["partition"] == "VBMETA"
                                  for e in c["candidates"]):
            return []
    return group


def preview(files, report, before):
    # Keep all original strict checks intact. This is an independent summary.
    pit = pit_class(report)
    problems, images, checks = [], [], {}
    if pit == "different":
        problems.append("PIT 差异超出设备尾部补零")
    ignored = {tuple(pair) for pair in report["ignored"]}
    for slot, path in files.items():
        print(f"核对 {slot} 包尾 MD5 和镜像内容…", flush=True)
        checks[slot] = archive_md5(path)
        if checks[slot] != "match":
            problems.append(f"{slot} 包尾 MD5 " + ("不符" if checks[slot] == "mismatch" else "格式未识别"))
        with tarfile.open(path, "r:") as archive:
            for entry in archive:
                member = PurePosixPath(entry.name)
                name = member.name
                if entry.isdir():
                    continue
                if (not entry.isfile() or member.is_absolute() or ".." in member.parts
                        or not name.isprintable()):
                    problems.append(f"{slot} 含异常成员")
                    continue
                if member.suffix.lower() == ".pit" or (slot, name) in ignored:
                    continue
                item = dict(slot=slot, file=name)
                images.append(item)
                try:
                    with archive.extractfile(entry) as src:
                        item.update(measure_member(src, name.lower().endswith(".lz4")))
                except (ProbeError, OSError, subprocess.SubprocessError) as exc:
                    item["error"] = str(exc) if isinstance(exc, ProbeError) else "本地解压或读取错误"
                    problems.append(f"{slot} {name} " + item["error"])
    if before != fingerprint(files):
        raise ProbeError("预演期间固件包发生变化，请重新核对")
    counts = Counter(map(key, images))
    if counts != Counter(map(key, report["mapped"] + report["conflicts"])):
        raise ProbeError("预演与归档清单不一致")
    measured = {key(i): i for i in images if counts[key(i)] == 1 and "image_bytes" in i}
    unique = [measured[key(m)] for m in report["mapped"] if key(m) in measured]
    if len(unique) != len(report["mapped"]):
        problems.append("部分唯一映射的镜像未能完成内容核对")
    group = vbmeta_pair(report, measured)
    if group:
        unique.append(measured[key(group[0])])
    unresolved = [c for c in report["conflicts"] if c not in group]
    for slot in files:
        if not any(m["slot"] == slot for m in report["mapped"]):
            problems.append(f"{slot} 缺少唯一目标")
    if not any(m["partition"] == "BOOT" for m in report["mapped"]):
        problems.append("缺少唯一的 BOOT 目标")
    return dict(offline_only=True, pit=pit, archive_md5=checks, images=images,
                vbmeta_counted_once=bool(group), measured_unique=len(unique),
                measured_bytes=sum(i["image_bytes"] for i in unique),
                unresolved=unresolved, problems=problems)


def show_preview(result):
    print("\n离线预演结果（不连接设备，不生成刷写命令）")
    print("PIT", {"exact":"逐字节一致", "device_zero_extension":"仅设备尾部补零",
                  "different":"存在其他差异"}[result["pit"]])
    print("包尾 MD5", result["archive_md5"])
    print("已读取镜像", sum("image_bytes" in i for i in result["images"]), "/", len(result["images"]))
    if result["vbmeta_counted_once"]:
        print("AP 和 BL 的 VBMETA 内容相同，预演统计一次")
    print("可单独统计的镜像", result["measured_unique"], "项，解压后合计",
          result["measured_bytes"], "字节（不含未决目标）")
    for c in result["unresolved"]:
        print("未决", c["slot"], c["file"], "候选 ID", [e["identifier"] for e in c["candidates"]])
        for e in c["candidates"]:
            print("  #{index} {partition} ID={identifier} attr={attributes} "
                  "update={update_attributes} file_offset={file_offset} file_size={file_size} "
                  "fota={fota_file}".format(**e))
    for issue in result["problems"]:
        print("异常", issue)
    print("未决镜像",len(result["unresolved"]),"项，其他预演问题",len(result["problems"]),"项")
