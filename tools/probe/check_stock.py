"""Offline SM-T970 DVK5 archive inventory and PIT comparison. No serial I/O."""
import argparse
import json
from pathlib import Path, PurePosixPath
import re
import shlex
import sys
import tarfile
import tempfile

from odin_probe import MAX_PIT, ProbeError, parse_pit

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


def inspect(files, raw, data):
    issues, inventory, mapped, ignored = [], [], [], []
    ref = None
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
    if ref is None:
        raise ProbeError("普通 CSC 中缺少未压缩的 PIT。")
    other = parse_pit(ref)
    if raw != ref:
        issues.append("设备与 CSC 的 PIT 原始字节不同，停止写入评估")
    entries = data["entries"]
    differences = [i for i in range(max(len(entries), other["count"]))
                   if entries[i:i+1] != other["entries"][i:i+1]]
    names, ids = set(), set()
    for slot, name, image, size in inventory:
        hits = [e for e in entries if e["flash_file"] == image]
        if not hits and image in METADATA:
            ignored.append([slot, name])
            continue
        if len(hits) != 1 or not size:
            issues.append(f"{slot} {name} 空文件或映射数量异常 ({len(hits)})")
            continue
        item = hits[0]
        part, pid = item["partition"], item["identifier"]
        if (not part or part.upper() in {"PIT","EFS","RPMB"} or item["binary_type"] != 0
                or sum(e["partition"] == part for e in entries) != 1
                or part in names or pid in ids):
            issues.append(f"{slot} {name} 目标 {part} ({pid}) 重复、受保护或不支持")
            continue
        names.add(part)
        ids.add(pid)
        mapped.append(dict(slot=slot, file=name, partition=part, id=pid, archive_bytes=size))
    for slot in files:
        if not any(item["slot"] == slot for item in mapped):
            issues.append(f"{slot} 没有可映射的镜像")
    if "BOOT" not in names:
        issues.append("未找到可映射到 BOOT 的镜像")
    return dict(archives={k:p.name for k,p in files.items()},
                device_sha256=data["sha256"], csc_sha256=other["sha256"],
                device_entries=len(entries), csc_entries=other["count"],
                identical_bytes=raw == ref, changed_entry_indices=differences,
                mapped=mapped, ignored=ignored, issues=issues)


def main(argv=None):
    parser = argparse.ArgumentParser(description="SM-T970 国行 DVK5 离线分区核对")
    parser.add_argument("pit", type=Path, help="已导出的 device.pit")
    parser.add_argument("folder", nargs="?", help="AP、BL、普通 CSC 所在目录")
    args = parser.parse_args(argv)
    try:
        raw, data = device_pit(args.pit)
        print("设备 PIT", data["count"], "项", data["size"], "字节", data["sha256"])
        files = stock_files(firmware_dir(args.folder))
        report = inspect(files, raw, data)
        output = Path(tempfile.mkdtemp(prefix="stock-", dir=str(args.pit.parent))) / "stock-check.json"
        output.write_text(json.dumps(report, indent=2, ensure_ascii=False)+"\n", encoding="utf-8")
        print("CSC PIT", report["csc_entries"], "项", report["csc_sha256"])
        print("PIT 逐字节一致" if report["identical_bytes"] else "PIT 不一致",
              "条目差异", len(report["changed_entry_indices"]))
        print("已映射", len(report["mapped"]), "项，问题", len(report["issues"]), "项")
        for line in report["issues"]:
            print(" -", line)
        print("报告", output)
        print("仅核对 PIT 与文件名。未校验镜像内容、签名、防回滚版本或分区容量，不能据此开始刷写。")
        return 3 if report["issues"] else 0
    except (OSError, ProbeError, tarfile.TarError, ValueError, EOFError) as exc:
        print("停止核对 ·", exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
