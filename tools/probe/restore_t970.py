"""Experimental full stock restore for one SM-T970 CHN DVK5 layout, offline by default."""
import argparse
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path

import check_stock as stock
import mac_restore as mac
import stock_preview as preview
from odin_probe import ProbeError

# Firmware artifacts, not per-device identifiers. These are consistency checks,
# not proof of authenticity. Use only trusted, unmodified Samsung firmware.
PIT_HASH = "44bfb1f00be490ea8f8a7587ca521b1905480e0e1637778d9bcea4862aa8b962"
VBMETA_HASH = "27b857e3c59a8b5f941540b9c5d947cd7b99efd2ac09cc92da9a3051b48117df"
XBL = {"xbl.elf": [38, 40], "xbl_config.elf": [39, 41]}
SLOTS = ("BL", "AP", "CSC")
MEASURED_BYTES = 9282158771
CONFIRM = "RESTORE SM-T970"


def require(condition, reason):
    if not condition:
        raise ProbeError(reason)


def validate(report, result, projection):
    require(report["csc_sha256"] == PIT_HASH and report["device_entries"] == 87
            and report["csc_entries"] == 87 and not report["changed_entry_indices"]
            and result["pit"] == "device_zero_extension"
            and report["pit_diff"]["device_size"] == 16384
            and report["pit_diff"]["csc_size"] == 12024,
            "设备 PIT 与本版本 CSC 的已知布局不符。")
    require(result["archive_md5"] == dict.fromkeys(SLOTS, "match")
            and not result["problems"] and len(result["images"]) == 41
            and result["measured_unique"] == 38 and result["measured_bytes"] == MEASURED_BYTES,
            "固件完整性、镜像数量或解压后字节数不符。")
    require(result["vbmeta_counted_once"] and len(report["vbmeta"]) == 2
            and all(v.get("image_sha256") == VBMETA_HASH for v in report["vbmeta"]),
            "原版 VBMETA 核对失败。")
    require(len(report["issues"]) == 5 and len(result["unresolved"]) == 2
            and {(c["slot"], c["file"]) for c in result["unresolved"]}
            == {("BL", name + ".lz4") for name in XBL},
            "发现已知 PIT 补零和四个重复候选以外的异常。")
    targets, dup, ambiguous, skipped, pits = projection
    require(pits == ["GTS7XLWIFI_CHN_OPEN.pit"] and len(targets) == 40 and dup == [66]
            and ambiguous == XBL and skipped == ["fota.zip", "fota.zip"],
            "完整 CSC 的 PIT、重复目标或过滤清单发生变化。")
    required = {38:"xbl.elf", 39:"xbl_config.elf", 66:"vbmeta.img",
                26:"vbmeta_samsung.img", 36:"userdata.img"}
    require(all(targets.get(k) == v for k, v in required.items())
            and not {40, 41}.intersection(targets) and "boot.img" in targets.values(),
            "引导、VBMETA 或用户数据目标异常。")


def preflight(pit, files):
    raw, data = stock.device_pit(pit)
    before = preview.fingerprint(files)
    report = stock.inspect(files, raw, data)
    result = preview.preview(files, report, before)
    if result["problems"]:
        raise ProbeError("；".join(result["problems"]))
    projection = mac.project([mac.scan(files[s]) for s in SLOTS], data["entries"])
    validate(report, result, projection)
    require(preview.fingerprint(files) == before, "检查期间固件发生变化。")
    return before


def require_disconnect():
    # A successful dump-pit --no-reboot may still show "Downloading".
    # Observe removal without opening the port or consuming a handshake.
    devices = mac.usb_devices()
    if mac.download_products(devices):
        mac.check_devices(devices)
        answer = input("仍检测到下载模式设备。若有写入任务或状态不明，请勿断线，输入 q 取消。"
                       "仅在确认上次进程已结束且没有写入任务时，拔下平板线后按回车 > ")
        require(not answer.strip(), "已取消，未打开串口。")
        require(not mac.download_products(mac.usb_devices()),
                "仍有下载模式设备连接，未启动 samloader。")
    print("已确认当前没有下载模式设备。请先确认平板已真正退出上一次 Download Mode。")
    print("从关机状态按住两个音量键并接线，警告页短按音量上。不要只拔插线。")


def run_engine(cmd):
    # Only observe stdout. stdin stays on the user's terminal for the original
    # confirmation, stderr stays on the terminal for errors and progress bars.
    # Do not wait for a newline: the y/n prompt is flushed without one.
    tail = b""
    with subprocess.Popen(cmd, stdout=subprocess.PIPE) as proc:
        while True:
            chunk = proc.stdout.read1(8192)
            if not chunk:
                break
            tail = (tail + chunk)[-8192:]
            try:
                sys.stdout.buffer.write(chunk)
                sys.stdout.buffer.flush()
            except OSError:
                # Keep draining the child even if the local display fails.
                pass
        status = proc.wait()
    if status == 0:
        return
    # Only diagnose the exact pinned CLI's initial handshake. An incomplete
    # or unknown transcript must never authorize a retry or a disconnect.
    lines = tail.replace(b"\r", b"").strip().split(b"\n")
    if (status == 1 and len(lines) == 1
            and lines[0].endswith(b"Continue? [y/n] Initializing protocol...")):
        raise ProbeError("初始 ODIN/LOKE 握手失败。未进入刷写会话，未下发 PIT 或镜像。"
                         "不要在本次下载模式重复握手。")
    if b"Flashing PIT" in tail or b"PIT flash successful" in tail:
        raise ProbeError(f"samloader 退出码 {status}。已进入 PIT 写入阶段，可能已部分写入。"
                         "保留首个错误，请勿自行断线、重启或重刷。")
    raise ProbeError(f"samloader 退出码 {status}。无法确认最终写入状态。"
                     "保留首个错误，请勿自行断线、重启或重刷。")


def launch(binary, files, before):
    require(sys.stdin.isatty() and sys.stdout.isatty(), "请使用交互终端，不要管道输入或重定向。")
    print("请确认平板确为 SM-T970 国行 CHN、下载模式 B:2，固件来源可信，允许清空数据。")
    print("关闭其他串口程序，只连接目标平板。")
    require_disconnect()
    print("确认屏幕显示 Downloading，等待 3 秒，不要提前握手或读取 PIT。")
    print("会下发 CSC 内的 PIT。引擎先写 PIT 再读回，无法在同一会话写前核对真机。")
    print("本工具无法自动确认当前机型、防回滚、签名或引导副本。失败可能无法开机。")
    if input(f"确认上述条件并开始刷写请输入 {CONFIRM}，其他输入取消 > ").strip() != CONFIRM:
        raise ProbeError("已取消，未调用刷写。")
    mac.check_devices(mac.usb_devices())
    require(not any(p.is_symlink() for p in files.values()) and preview.fingerprint(files) == before,
            "确认前后固件发生变化。")
    cmd = [binary, "--usb-backend", "vcom", "flash", "--BL", files["BL"],
           "--AP", files["AP"], "--CSC", files["CSC"]]
    print("即将交给 samloader 复核 MD5。最终清空数据提示输入 y 继续，n 取消。")
    print("开始传输后不要拔线、合盖、重启或中断。", flush=True)
    # No shell, fallback engine, force, erase, explicit PIT, skip, or AVB overrides.
    run_engine(cmd)
    print("引擎报告会话完成。请检查平板启动及激活结果，保持引导加载程序解锁。")


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("pit", type=Path, help="已在这台平板上通过 VCOM 比对的设备 PIT")
    parser.add_argument("firmware", type=Path)
    parser.add_argument("--write", action="store_true", help="预检通过后交互确认，清空数据并写入原版固件")
    args = parser.parse_args()
    if args.write:
        require(sys.platform == "darwin", "仅支持 macOS。")
        require(sys.stdin.isatty() and sys.stdout.isatty(), "只能从交互终端启动。")
    files = stock.stock_files(args.firmware.expanduser().resolve())
    for slot in SLOTS:
        print(slot, files[slot].name)
    before = preflight(args.pit.expanduser().resolve(), files)
    print("预检符合已知 DVK5 样本。预计 40 个目标，XBL 38、XBL_CONFIG 39、VBMETA 66。")
    print("普通 CSC 会写入 PIT 和 USERDATA，清空本机数据。未验证设备端副本同步。")
    if not args.write:
        print("只完成离线检查。没有连接或写入平板。")
        return
    cache = Path(__file__).resolve().parents[2] / ".build" / mac.URL.split("/")[-1]
    with tempfile.TemporaryDirectory(prefix="odinmac-stock-") as tmp:
        binary = mac.engine(Path(tmp), cache)
        launch(binary, files, before)


if __name__ == "__main__":
    try:
        main()
    except (OSError, EOFError, ProbeError, subprocess.CalledProcessError,
            ValueError, tarfile.TarError, zipfile.BadZipFile) as exc:
        sys.exit(f"停止：{exc}")
