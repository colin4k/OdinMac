"""Read-only FUS component access for the SM-T970 B2 comparison."""
from pathlib import Path
import re
import subprocess

from odin_probe import ProbeError, local_pit, parse_pit
from stock_preview import archive_md5

MODEL = "SM-T970"
TGY = {"DWB2": ("TGY", "T970XXU2DWB2", "T970OXM2DWB2"),
       "DVK3": ("TGY", "T970XXU2DVK3", "T970OXM2DVK3")}
CHN = ("CHN", "T970ZCU2DVK5", "T970CHN2DVK5")
CHN_HASH = "44bfb1f00be490ea8f8a7587ca521b1905480e0e1637778d9bcea4862aa8b962"


def resolve_version(binary, build):
    region, pda, csc = build
    try:
        history = subprocess.run(
            [binary, "check-update", "--model", MODEL, "--region", region, "--all"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=35)
        if history.returncode == 0:
            for line in history.stdout.splitlines():
                line = line.strip()
                if line.startswith("Beta Versions"):
                    break
                parts = line.split("/")
                if (parts[:2] == [pda, csc] and 3 <= len(parts) <= 4
                        and re.fullmatch(r"[A-Z0-9/]+", line)):
                    print("版本来自 FUS 历史记录", line, flush=True)
                    return line
    except subprocess.TimeoutExpired:
        pass
    # Same format as 3.0.0 normalize_version on a Wi-Fi firmware with no CP.
    print("历史列表未返回精确记录，直接请求指定版本，绝不改取最新版。", flush=True)
    return "/".join((pda, csc, pda, pda))


def verify_csc(path, build):
    if (path.is_symlink() or not path.is_file()
            or not re.fullmatch(r"CSC_[A-Za-z0-9_]+_" + re.escape(build[2])
                                + r"_[A-Za-z0-9_]+\.tar\.md5", path.name)):
        raise ProbeError(f"需要 {build[2]} 对应的普通 CSC_*.tar.md5。拒绝其他版本和 HOME_CSC。")
    if archive_md5(path) != "match":
        raise ProbeError("普通 CSC 包尾 MD5 未通过，停止。")
    raw = local_pit(path)
    pit = parse_pit(raw)
    if build == CHN and pit["sha256"] != CHN_HASH:
        raise ProbeError("国行参考 PIT 与已核对的 DVK5 样本不同。")
    return raw


def fetch(binary, build, directory):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    if directory.is_symlink() or any(p.is_symlink() for p in directory.rglob("*")):
        raise ProbeError("下载目录内含符号链接，停止。")
    existing = list(directory.rglob("*.tar.md5"))
    version = None
    if not existing:
        if binary is None:
            raise ProbeError("CSC 缓存已改变，请重新运行。")
        version = resolve_version(binary, build)
        print(f"仅请求 {MODEL} {build[0]} {version} 普通 CSC", flush=True)
        subprocess.run([binary, "download", "--model", MODEL, "--region", build[0],
                        "--version", version, "--select", "csc", "--out-dir", directory],
                       check=True)
        existing = list(directory.rglob("*.tar.md5"))
    if len(existing) != 1:
        raise ProbeError("未获得唯一的普通 CSC 文件。")
    path = existing[0]
    raw = verify_csc(path, build)
    print(f"包尾 MD5 通过 {path.name}", flush=True)
    return raw, path, version
