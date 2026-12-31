"""Offline SM-T970 DVK5 archive inventory and PIT comparison. No serial I/O."""
import argparse
from collections import Counter, defaultdict
import hashlib
from itertools import zip_longest
import shutil
import subprocess
import json
from pathlib import Path, PurePosixPath
import re
import shlex
import sys
import tarfile
import tempfile

from odin_probe import ENTRY, HEADER, MAX_PIT, ProbeError, parse_pit

# Deliberately limited to this stock build. Names alone do not authenticate files.
PREFIX = {"AP": "AP_T970ZCU2DVK5_", "BL": "BL_T970ZCU2DVK5_",
          "CSC": "CSC_CHN_T970CHN2DVK5_"}
METADATA = {"fota.zip", "meta-data", "metadata.json"}


def firmware_dir(text):
    if text is None:
        text = input("把包含 AP、BL、CSC 的固件目录拖入终端，按回车 > ").strip()
        if not Path(text).expanduser().exists():
            items = shlex.split(text)
            if len(items) != 1:
                raise ProbeError("请只拖入一个固件目录。")
            text = items[0]
    if not text:
        raise ProbeError("没有指定固件目录。")
    path = Path(text).expanduser()
    if not path.is_dir():
        raise ProbeError("请选择解压固件 ZIP 后包含 .tar.md5 的目录。")
    return path


def stock_files(directory):
    selected = {}
    for slot, prefix in PREFIX.items():
        files = [p for p in directory.glob(prefix + "*.tar.md5")
                 if p.is_file() and not p.is_symlink() and "magisk" not in p.name.lower()]
        if len(files) != 1:
            raise ProbeError(f"需要唯一的 {prefix}*.tar.md5，找到 {len(files)} 个。")
        selected[slot] = files[0]
    return selected


def device_pit(path):
    if not path.is_file() or path.stat().st_size > MAX_PIT:
        raise ProbeError("请指定有效的设备 PIT 文件。")
    raw = path.read_bytes()
    data = parse_pit(raw)
    log = path.with_name("probe.log")
    if log.is_file() and log.stat().st_size < 1024*1024:
        match = re.search(r"^([a-f0-9]{64}) [ *].*device\.pit\s*$",
                          log.read_text(encoding="utf-8", errors="replace"), re.M)
        if match and match[1] != data["sha256"]:
            raise ProbeError("设备 PIT 与同目录 probe.log 中的校验值不一致。")
    return raw, data


# Offsets are zero-based. Do not export raw header or trailing data.
REGIONS = {"header": "头部", "entry": "条目字段", "after_nul": "字符串终止符之后",
           "tail": "条目表之后", "layout": "条目数量不同的区域"}


def pit_diff(raw, ref, device, csc):
    ends = [HEADER.size + p["count"] * ENTRY.size for p in (device, csc)]
    regions = {}
    for pos, (a, b) in enumerate(zip_longest(raw, ref)):
        if a == b:
            continue
        if pos < HEADER.size:
            key = "header"
        elif pos >= max(ends):
            key = "tail"
        elif pos >= min(ends):
            key = "layout"
        else:
            offset = (pos - HEADER.size) % ENTRY.size
            key = "entry"
            if offset >= 36:
                start = pos - (offset - 36) % 32
                if 0 in raw[start:pos] and 0 in ref[start:pos]:
                    key = "after_nul"
        stats = regions.setdefault(key, dict(first=pos, count=0, ranges=[],
                                            only_extra_zero_bytes=True))
        stats["count"] += 1
        stats["last"] = pos
        if (a, b) not in ((None, 0), (0, None)):
            stats["only_extra_zero_bytes"] = False
        spans = stats["ranges"]
        if spans and spans[-1][1] + 1 == pos:
            spans[-1][1] = pos
        elif len(spans) < 12:
            spans.append([pos, pos])
    return dict(device_size=len(raw), csc_size=len(ref), device_table_end=ends[0],
                csc_table_end=ends[1], device_tail=len(raw)-ends[0], csc_tail=len(ref)-ends[1],
                regions=regions)


MAX_VBMETA = 16 * 1024 * 1024


def decode_lz4(blob):
    # Use the same local decoder as the GUI. No archive name becomes a path.
    tool = shutil.which("lz4")
    if not tool:
        raise ProbeError("未找到 lz4")
    with tempfile.TemporaryFile() as src:
        src.write(blob)
        src.seek(0)
        with subprocess.Popen([tool, "-d", "-q", "-c"], stdin=src,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
            try:
                result = proc.stdout.read(MAX_VBMETA + 1)
                if len(result) > MAX_VBMETA:
                    raise ProbeError("解压结果超出诊断上限")
                if proc.wait(timeout=5) or not result:
                    raise ProbeError("LZ4 解压失败或输出为空")
                return result
            finally:
                if proc.poll() is None:
                    proc.kill()


def vbmeta_info(archive, entry, slot, name):
    item = dict(slot=slot, file=name, stored_bytes=entry.size)
    if not 0 < entry.size <= MAX_VBMETA:
        item["error"] = "空文件或超出诊断上限"
        return item
    with archive.extractfile(entry) as handle:
        blob = handle.read(MAX_VBMETA + 1)
    item["stored_sha256"] = hashlib.sha256(blob).hexdigest()
    try:
        image = decode_lz4(blob) if name.lower().endswith(".lz4") else blob
    except (ProbeError, OSError, subprocess.SubprocessError) as exc:
        item["error"] = str(exc) if isinstance(exc, ProbeError) else "本地解压工具运行失败"
        return item
    item.update(image_sha256=hashlib.sha256(image).hexdigest(), image_bytes=len(image))
    return item


def candidate(index, entry):
    return dict(index=index, **{k:entry[k] for k in (
        "partition", "identifier", "binary_type", "device_type", "attributes",
        "update_attributes", "block_size_or_offset", "block_count", "flash_file",
        "file_offset", "file_size", "fota_file")})


def inspect(files, raw, data):
    issues, inventory, mapped, ignored = [], [], [], []
    ref = None
    vbmeta = []
    for slot, path in files.items():
        with tarfile.open(path, "r:") as archive:
            for entry in archive:
                if entry.isdir():
                    continue
                member = PurePosixPath(entry.name)
                if (not entry.isfile() or member.is_absolute() or ".." in member.parts
                        or not member.name.isprintable()):
                    issues.append(f"{slot} 含非常规文件或异常路径")
                    continue
                if member.suffix.lower() == ".pit":
                    if slot != "CSC" or ref is not None or not 0 < entry.size <= MAX_PIT:
                        raise ProbeError("只允许普通 CSC 中包含唯一的未压缩 PIT。")
                    with archive.extractfile(entry) as f:
                        ref = f.read(MAX_PIT+1)
                    continue
                name = member.name
                image = name[:-4] if name.lower().endswith(".lz4") else name
                inventory.append((slot, name, image, entry.size))
                if image.lower() == "vbmeta.img":
                    vbmeta.append(vbmeta_info(archive, entry, slot, name))
    if ref is None:
        raise ProbeError("普通 CSC 中缺少未压缩的 PIT。")
    other = parse_pit(ref)
    if raw != ref:
        issues.append("设备与 CSC 的 PIT 原始字节不同，停止写入评估")
    entries = data["entries"]
    differences = [i for i in range(max(len(entries), other["count"]))
                   if entries[i:i+1] != other["entries"][i:i+1]]
    # Resolve all sources together. A collision must not leave the first
    # archive in the list of uniquely mapped images.
    index = defaultdict(list)
    for i, entry in enumerate(entries):
        index[entry["flash_file"]].append(candidate(i, entry))
    part_counts = Counter(e["partition"] for e in entries)
    name_sources, id_sources = Counter(), Counter()
    candidates, conflicts = [], []
    for slot, name, image, size in inventory:
        hits = index.get(image, [])
        if not hits and image in METADATA:
            ignored.append([slot, name])
            continue
        source = dict(slot=slot, file=name, archive_bytes=size)
        reasons = []
        if not size:
            reasons.append("空文件")
        if len(hits) != 1:
            reasons.append(f"匹配到 {len(hits)} 个 PIT 条目")
        else:
            entry = hits[0]
            part, pid = entry["partition"], entry["identifier"]
            name_sources[part] += 1
            id_sources[pid] += 1
            if not part or part_counts[part] != 1:
                reasons.append("分区名为空或不唯一")
            if part.upper() in {"PIT","EFS","RPMB"}:
                reasons.append("工具保护的分区")
            if entry["binary_type"] != 0:
                reasons.append(f"不支持的 binary_type={entry['binary_type']}")
        candidates.append((source, hits, reasons))

    for source, hits, reasons in candidates:
        valid_single_target = len(hits) == 1 and not reasons
        if len(hits) == 1:
            part, pid = hits[0]["partition"], hits[0]["identifier"]
            if name_sources[part] > 1:
                reasons.append(f"多个镜像指向 {part}")
            if id_sources[pid] > 1:
                reasons.append(f"多个镜像使用 ID {pid}")
        if reasons:
            conflicts.append(dict(**source, reasons=reasons, candidates=hits,
                                  only_source_collision=valid_single_target))
            issues.append(f"{source['slot']} {source['file']} " + "，".join(reasons))
        else:
            mapped.append(dict(**source, partition=part, id=pid))
    for slot in files:
        if not any(item["slot"] == slot for item in mapped):
            issues.append(f"{slot} 没有可唯一映射的镜像")
    if not any(item["partition"] == "BOOT" for item in mapped):
        issues.append("未找到可唯一映射到 BOOT 的镜像")
    identical = None
    if len(vbmeta) > 1 and all("image_sha256" in v for v in vbmeta):
        identical = len({v["image_sha256"] for v in vbmeta}) == 1
    if any("error" in v for v in vbmeta):
        issues.append("VBMETA 内容未能完整核对")
    return dict(report_version=2, pit_diff=pit_diff(raw, ref, data, other),
                conflicts=conflicts, vbmeta=vbmeta, vbmeta_identical=identical,
                archives={k:p.name for k,p in files.items()},
                device_sha256=data["sha256"], csc_sha256=other["sha256"],
                device_entries=len(entries), csc_entries=other["count"],
                identical_bytes=raw == ref, changed_entry_indices=differences,
                mapped=mapped, ignored=ignored, issues=issues)


def main(argv=None):
    parser = argparse.ArgumentParser(description="SM-T970 国行 DVK5 离线分区核对")
    parser.add_argument("pit", type=Path, help="已导出的 device.pit")
    parser.add_argument("folder", nargs="?", help="AP、BL、普通 CSC 所在目录")
    parser.add_argument("--dry-run", action="store_true", help="离线读取所有镜像，核对包尾 MD5 并汇总未决目标")
    args = parser.parse_args(argv)
    try:
        raw, data = device_pit(args.pit)
        print("设备 PIT", data["count"], "项", data["size"], "字节", data["sha256"])
        files = stock_files(firmware_dir(args.folder))
        if args.dry_run:
            from stock_preview import fingerprint, preview, show_preview
            before = fingerprint(files)
        report = inspect(files, raw, data)
        if args.dry_run:
            report["preview"] = preview(files, report, before)
            report["report_version"] = 3
        output = Path(tempfile.mkdtemp(prefix="stock-", dir=str(args.pit.parent))) / "stock-check.json"
        output.write_text(json.dumps(report, indent=2, ensure_ascii=False)+"\n", encoding="utf-8")
        print("CSC PIT", report["csc_entries"], "项", report["csc_sha256"])
        print("PIT 逐字节一致" if report["identical_bytes"] else "PIT 不一致",
              "条目差异", len(report["changed_entry_indices"]))
        diff = report["pit_diff"]
        print(f"设备/CSC 大小 {diff['device_size']}/{diff['csc_size']}，"
              f"条目表后 {diff['device_tail']}/{diff['csc_tail']} 字节")
        for key, region in diff["regions"].items():
            note = "，仅单侧多出的零字节" if region["only_extra_zero_bytes"] else ""
            print(f"  {REGIONS[key]}相差 {region['count']} 字节，"
                  f"首末偏移 {region['first']}..{region['last']}{note}")
        for conflict in report["conflicts"]:
            print(f"{conflict['slot']} {conflict['file']} 候选")
            for target in conflict["candidates"]:
                print("  #{index} {partition} ID={identifier} binary={binary_type} "
                      "device={device_type} block_or_offset={block_size_or_offset} "
                      "count={block_count}".format(**target))
        for item in report["vbmeta"]:
            print(item["slot"], item["file"], "镜像 SHA-256",
                  item.get("image_sha256") or item["error"])
        if len(report["vbmeta"]) > 1:
            print("VBMETA 解压后内容", {True:"相同", False:"不同", None:"未确定"}[report["vbmeta_identical"]])
        print("唯一映射", len(report["mapped"]), "项，问题", len(report["issues"]), "项")
        for line in report["issues"]:
            print(" -", line)
        if args.dry_run:
            show_preview(report["preview"])
        print("报告", output)
        print("离线检查不验证固件签名、防回滚版本和分区容量，请勿据此刷写。")
        return 3 if report["issues"] or (args.dry_run and report["preview"]["problems"]) else 0
    except (OSError, ProbeError, tarfile.TarError, ValueError, EOFError) as exc:
        print("停止核对 ·", exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
