"""Compare SM-T970 TGY CSC layouts with a saved CHN PIT. No USB or flash path."""
import argparse
import json
from itertools import zip_longest
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import zipfile

from check_stock import device_pit, pit_diff
from mac_restore import URL, engine
from odin_probe import ProbeError, parse_pit
from tgy_csc import TGY, fetch, verify_csc


def compare(raw, other):
    a, b = parse_pit(raw), parse_pit(other)
    diff = pit_diff(raw, other, a, b)
    changes = []
    for i, (x, y) in enumerate(zip_longest(a["entries"], b["entries"])):
        if x != y:
            fields = [k for k in (x or y) if (x or {}).get(k) != (y or {}).get(k)]
            changes.append(dict(index=i, fields=fields, device=x, tgy=y))
    kind = "different"
    if raw == other:
        kind = "identical"
    elif not changes and set(diff["regions"]) == {"tail"} and diff["regions"]["tail"]["only_extra_zero_bytes"]:
        kind = "zero_padding_only"
    elif not changes:
        kind = "same_entries_other_bytes"
    return dict(offline_comparison=True, classification=kind,
                device_sha256=a["sha256"], tgy_sha256=b["sha256"],
                device_count=a["count"], tgy_count=b["count"],
                changed_entries=changes, pit_diff=diff)


def save_result(raw, other, tag, path, version, out):
    result = compare(raw, other)
    result.update(model="SM-T970", target_region="TGY", target_ap=TGY[tag][1],
                  target_csc=TGY[tag][2], request_version=version, archive=path.name,
                  archive_md5="match")
    folder = Path(tempfile.mkdtemp(prefix=f"tgy-{tag}-", dir=out))
    (folder / "tgy.pit").write_bytes(other)
    report = folder / "comparison.json"
    report.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"{tag} 国行设备 / 港版 CSC 条目 {result['device_count']} / {result['tgy_count']}，"
          f"条目差异 {len(result['changed_entries'])}")
    print("国行 PIT", result["device_sha256"])
    print("港版 PIT", result["tgy_sha256"])
    print({"identical": "逐字节一致", "zero_padding_only": "只有末尾补零长度不同",
           "same_entries_other_bytes": "条目字段相同，但其他字节存在差异",
           "different": "分区条目存在差异"}[result["classification"]])
    for change in result["changed_entries"][:12]:
        x, y = change["device"] or {}, change["tgy"] or {}
        print(f"  #{change['index']} {x.get('partition')} → {y.get('partition')}",
              ", ".join(f"{k}={x.get(k)}→{y.get(k)}" for k in change["fields"]))
    for area, info in result["pit_diff"]["regions"].items():
        print(f"  {area} 差异 {info['count']} 字节，首末偏移 {info['first']}..{info['last']}")
    print("普通 CSC", path)
    print("报告", report)
    return result["classification"]


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("pit", type=Path, help="已保存的国行 device.pit")
    parser.add_argument("--build", choices=["DWB2", "DVK3", "both"], default="DWB2")
    parser.add_argument("--csc", type=Path, help="已有普通 CSC_*.tar.md5，离线比较")
    parser.add_argument("--out", type=Path, default=Path("results"))
    args = parser.parse_args()
    if args.csc and args.build == "both":
        parser.error("--csc 只能使用一个明确版本")
    raw, _ = device_pit(args.pit.expanduser().resolve())
    out = args.out.expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)
    failures = []
    different = False
    with tempfile.TemporaryDirectory(prefix="tgy-engine-") as tmp:
        binary = None
        for tag in (list(TGY) if args.build == "both" else [args.build]):
            build = TGY[tag]
            folder = out / "csc-cache" / build[1]
            try:
                version = None
                if args.csc:
                    path = args.csc.expanduser()
                    other = verify_csc(path, build)
                else:
                    if binary is None and not any(folder.rglob("*.tar.md5")):
                        if sys.platform != "darwin":
                            raise ProbeError("自动下载使用 macOS 版 samloader；其他平台可指定 --csc。")
                        cache = Path(__file__).resolve().parents[2] / ".build" / URL.split("/")[-1]
                        binary = engine(Path(tmp), cache)
                    other, path, version = fetch(binary, build, folder)
                kind = save_result(raw, other, tag, path, version, out)
                different |= kind not in ("identical", "zero_padding_only")
            except (OSError, ProbeError, ValueError, tarfile.TarError,
                    subprocess.SubprocessError, zipfile.BadZipFile) as e:
                failures.append(tag)
                print(f"{tag} 未完成：{e}", file=sys.stderr)
                if not args.csc:
                    print(f"可用 --build {tag} --csc 指定本地 {build[2]} 普通 CSC 包。", file=sys.stderr)
    print("仅比较 PIT。未连接平板，未验证跨区刷写、Root 或激活兼容性。")
    return 1 if failures else 3 if different else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ProbeError, ValueError) as exc:
        sys.exit(f"检查停止：{exc}")
