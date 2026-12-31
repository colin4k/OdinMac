"""Mac read-only recovery checks for SM-T970 CHN DVK5. No flash subcommand."""
import argparse
import hashlib
import os
import plistlib
from xml.parsers.expat import ExpatError
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tarfile
import tempfile
import zipfile

from check_stock import PREFIX, device_pit, firmware_dir, stock_files
from odin_probe import ProbeError

URL = ("https://github.com/topjohnwu/samloader-rs/releases/download/3.0.0/"
       "samloader-v3.0.0-macos-universal.zip")
SHA256 = "1a4f165205556ba0ae118801efc94f64dc6372749a0e487e882388683fdf69d2"


def release_zip(folder, cache):
    # Cache only the verified release archive, never run a persistent executable.
    # Copy into this private directory before checking and using the same bytes.
    archive = folder / "samloader.zip"
    if cache is not None:
        try:
            if cache.is_file() and cache.stat().st_size < 128 * 1024**2:
                blob = cache.read_bytes()
                if hashlib.sha256(blob).hexdigest() == SHA256:
                    archive.write_bytes(blob)
                    print("已验证本地 samloader-rs 3.0.0 发行包。")
                    return archive
        except OSError:
            pass
    print("下载 samloader-rs 3.0.0 macOS Universal 并验证 SHA-256…", flush=True)
    subprocess.run(["/usr/bin/curl", "-q", "-fsSL", "--proto", "=https", "--retry", "2",
                    "--max-time", "150", "-o", archive, URL], check=True)
    blob = archive.read_bytes()
    if hashlib.sha256(blob).hexdigest() != SHA256:
        raise ProbeError("发行包 SHA-256 不符，拒绝执行。")
    if cache is not None:
        try:
            cache.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=cache.parent) as tmp:
                part = Path(tmp) / "verified.zip"
                part.write_bytes(blob)
                os.replace(part, cache)
        except OSError:
            print("无法缓存发行包，本次继续使用已验证的临时副本。")
    return archive


def engine(folder, cache=None):
    archive = release_zip(folder, cache)
    binary = folder / "samloader"
    with zipfile.ZipFile(archive) as z:
        binary.write_bytes(z.read("samloader"))
    binary.chmod(0o700)
    subprocess.run(["/usr/bin/codesign", "--verify", binary], check=True)
    return binary


def scan(path):
    images, pits, lists = [], [], []
    with tarfile.open(path, "r:") as tar:
        for entry in tar:
            if entry.isdir():
                continue
            p = PurePosixPath(entry.name)
            if not entry.isfile() or p.is_absolute() or ".." in p.parts or not p.name.isprintable():
                raise ProbeError("异常 TAR 条目")
            name = p.name[:-4] if p.name.lower().endswith(".lz4") else p.name
            if name.lower().endswith(".pit"):
                pits.append(name)
            elif name == "download-list.txt":
                if entry.size > 1024**2:
                    raise ProbeError("清单过大")
                with tar.extractfile(entry) as f:
                    lines = f.read().decode("utf8").splitlines()
                lists.append({s.strip() for s in lines if s.strip()})
            elif name != "super_used_size.txt":
                images.append(name)
    return images, pits, lists


def project(packages, entries):
    # Model only 3.0.0 filename routing, not capacity, signatures or device behavior.
    lists = [m for _, _, manifests in packages for m in manifests]
    if any(m != lists[0] for m in lists):
        raise ProbeError("跨包 download-list.txt 不一致")
    targets, duplicates, ambiguous, skipped, pits = {}, [], {}, [], []
    for images, tables, _ in packages:
        pits.extend(tables)
        for name in images:
            if lists and name not in lists[0]:
                skipped.append(name)
                continue
            hits = [e["identifier"] for e in entries if e["flash_file"].lower() == name.lower()]
            if not hits:
                skipped.append(name)
                continue
            if len(hits) > 1:
                ambiguous[name] = hits
            if hits[0] in targets:
                duplicates.append(hits[0])
            targets[hits[0]] = name
    return targets, duplicates, ambiguous, skipped, pits


def compare(files, entries):
    packages = {k: scan(p) for k, p in files.items()}
    variants = {}
    for slot in ("CSC", "HOME_CSC"):
        targets, dup, ambiguous, skipped, pits = project(
            [packages[k] for k in ("BL", "AP", slot)], entries)
        print(f"BL + AP + {slot}   包内 PIT {pits or '无'}   预计目标 {len(targets)}   重复 ID {dup}")
        if pits:
            print("  注意，3.0.0 默认会尝试写入包内 PIT")
        print("  跳过或未匹配", skipped)
        for name, ids in ambiguous.items():
            print(f"  {name} 候选 {ids}，预计仅提交首项 ID {ids[0]}，实际写入策略未验证")
        variants[slot] = set(targets.items())
    for a, b in (("CSC", "HOME_CSC"), ("HOME_CSC", "CSC")):
        print(f"仅 {a} 组合的目标", sorted(variants[a] - variants[b]))


def offline(binary, pit, files, entries):
    output = subprocess.check_output([binary, "print-pit", "--file", pit], text=True)
    for label, field in (("Partition ID", "identifier"), ("Partition Name", "partition"),
                         ("Flash Filename", "flash_file")):
        values = re.findall(rf"^{label}: (.*)$", output, re.M)
        if values != [str(e[field]) for e in entries]:
            raise ProbeError(f"samloader 解析结果与本地 PIT 不同，字段 {label}")
    print(f"PIT 两种解析一致，共 {len(entries)} 项。正在核对四个原版包的 MD5…", flush=True)
    subprocess.run([binary, "verify-md5", *files.values()], check=True)
    compare(files, entries)


def usb_devices():
    # IOUSB is a physical device tree. Do not count a device repeatedly via
    # recursive IOService class matches or count both its tty and cu nodes.
    raw = subprocess.check_output(["/usr/sbin/ioreg", "-a", "-p", "IOUSB", "-l", "-w", "0"])
    try:
        nodes = plistlib.loads(raw)
    except (plistlib.InvalidFileException, ValueError, ExpatError) as exc:
        raise ProbeError("无法读取 macOS USB 设备树，未连接串口。") from exc
    # ioreg can return one registry root dictionary or an array of roots.
    # Keep the root itself so a device at the top level is counted too.
    if isinstance(nodes, dict) and nodes:
        nodes = [nodes]
    elif not isinstance(nodes, list):
        raise ProbeError(f"无法识别 macOS USB 设备树根节点 ({type(nodes).__name__})，未打开串口。")
    result = []
    while nodes:
        node = nodes.pop()
        if not isinstance(node, dict) or not isinstance(node.get("IORegistryEntryChildren", []), list):
            raise ProbeError("macOS USB 节点结构异常。")
        if "idVendor" in node and "idProduct" in node:
            result.append((node["idVendor"], node["idProduct"]))
        nodes.extend(node.get("IORegistryEntryChildren", []))
    return result


def download_products(devices):
    return [pid for vid, pid in devices if vid == 0x04e8 and pid in (0x6601, 0x685d, 0x68c3)]


def check_devices(devices):
    matches = download_products(devices)
    if matches != [0x685d]:
        raise ProbeError(f"发现 {len(matches)} 台兼容下载设备。请仅连接一台处于 Download Mode 的 04E8:685D 平板。")


def live(binary, folder, expected):
    input("退出其他串口程序。在没有写入任务时，确认平板直连 Mac 且已进入全新的 Download Mode。"
          "看到 Downloading 等 3 秒再回车。不要预先握手。")
    check_devices(usb_devices())
    dest = folder / "vcom.pit"
    print("已确认唯一的 04E8:685D 设备。正在通过 samloader VCOM 读取 PIT…", flush=True)
    subprocess.run([binary, "--usb-backend", "vcom", "dump-pit", "--no-reboot",
                    "--output", dest], check=True)
    raw, data = device_pit(dest)
    if raw != expected:
        raise ProbeError("VCOM 与保存的 PIT 字节不同，停止。SHA-256 " + data["sha256"])
    print("VCOM 读取与原生 CDC 完全一致，SHA-256", data["sha256"])


def recovery_files(path):
    directory = firmware_dir(path)
    files = stock_files(directory)
    homes = [p for p in directory.glob("HOME_" + PREFIX["CSC"] + "*.tar.md5")
             if p.is_file() and not p.is_symlink() and "magisk" not in p.name.lower()]
    if len(homes) != 1:
        raise ProbeError("需要唯一的原版 HOME_CSC_CHN_T970CHN2DVK5_*.tar.md5")
    files["HOME_CSC"] = homes[0]
    return files


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pit", type=Path)
    parser.add_argument("firmware", nargs="?")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--vcom", action="store_true", help="固件检查后另开只读会话比对真机 PIT")
    mode.add_argument("--vcom-only", action="store_true", help="只比对真机 PIT，不读取固件包")
    args = parser.parse_args()
    if args.vcom_only and args.firmware is not None:
        parser.error("--vcom-only 只需设备 PIT，不接受固件目录。")
    if not args.vcom_only and args.firmware is None:
        parser.error("请指定固件目录，或使用 --vcom-only 仅比对设备 PIT。")
    if sys.platform != "darwin":
        raise ProbeError("此入口只使用 macOS 发行包。")
    raw, data = device_pit(args.pit.resolve())
    files = None if args.vcom_only else recovery_files(args.firmware)
    cache = Path(__file__).resolve().parents[2] / ".build" / URL.split("/")[-1]
    with tempfile.TemporaryDirectory(prefix="odinmac-") as tmp:
        folder = Path(tmp)
        binary = engine(folder, cache)
        if files is not None:
            offline(binary, args.pit.resolve(), files, data["entries"])
        else:
            print("仅比对 VCOM 与已保存的设备 PIT。本次不检查固件。")
        if args.vcom or args.vcom_only:
            live(binary, folder, raw)
    print("只读检查结束。没有刷写，未验证签名、防回滚、容量或 XBL 副本。")


if __name__ == "__main__":
    try:
        main()
    except (ProbeError, OSError, EOFError, subprocess.CalledProcessError,
            ValueError, tarfile.TarError, zipfile.BadZipFile) as exc:
        sys.exit(f"停止检查：{exc}")
