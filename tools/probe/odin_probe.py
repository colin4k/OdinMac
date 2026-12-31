#!/usr/bin/env python3
"""Odin CDC Probe — read-only Samsung PIT inspection over a local USB serial port."""
import argparse
import csv
import hashlib
import json
import os
import struct
import sys
import tarfile
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

VERSION = "0.1.1"
VID_PID = (0x04E8, 0x685D)
MAX_PIT = 1024 * 1024
HEADER = struct.Struct("<II20s")
ENTRY = struct.Struct("<9I32s32s32s")
FIELDS = ("binary_type", "device_type", "identifier", "attributes",
          "update_attributes", "block_size_or_offset", "block_count",
          "file_offset", "file_size", "partition", "flash_file", "fota_file")


class ProbeError(Exception):
    pass


def serial_modules():
    try:
        import serial
        from serial.tools import list_ports
    except ImportError as exc:
        raise ProbeError("请在 Python 虚拟环境中安装 pyserial==3.5") from exc
    return serial, list_ports


def choose(ports, requested=None):
    matches = [p for p in ports if (p.vid, p.pid) == VID_PID]
    if requested is not None:
        matches = [p for p in matches if p.device == requested]
    if not matches:
        raise ProbeError("没有匹配 04E8:685D 的串口。检查 Download Mode、数据线和 --port。")
    if len(matches) != 1:
        raise ProbeError("检测到多台三星设备，请指定 --port。候选 " +
                         ", ".join(p.device for p in matches))
    return matches[0]


def check_header(data, size):
    if len(data) < HEADER.size or not HEADER.size + ENTRY.size <= size <= MAX_PIT:
        raise ProbeError(f"PIT 长度异常，声明 {size} 字节，已收到 {len(data)} 字节。")
    magic, count, reserved = HEADER.unpack_from(data)
    if magic != 0x12349876:
        raise ProbeError(f"PIT 文件标识异常 0x{magic:08x}。")
    if not 1 <= count <= (size - HEADER.size) // ENTRY.size:
        raise ProbeError(f"PIT 条目数 {count} 超出文件边界。")
    return count, reserved


def decode_name(field):
    # Never use device-controlled strings as paths or terminal control sequences.
    raw = field.split(b"\0", 1)[0]
    if any(ch < 32 or ch > 126 for ch in raw):
        raise ProbeError("分区名或文件名存在非 ASCII 可打印字符，请检查原始 PIT。")
    return raw.decode("ascii")


def parse_pit(raw):
    count, reserved = check_header(raw, len(raw))
    rows = []
    for i in range(count):
        fields = ENTRY.unpack_from(raw, HEADER.size + i * ENTRY.size)
        values = fields[:9] + tuple(decode_name(v) for v in fields[9:])
        rows.append(dict(zip(FIELDS, values)))
    if not any(r["partition"].strip() for r in rows):
        raise ProbeError("没有可识别的分区名称。")
    return {"size": len(raw), "sha256": hashlib.sha256(raw).hexdigest(),
            "count": count, "header_extra_hex": reserved.hex(),
            "trailing_bytes": len(raw) - HEADER.size - count * ENTRY.size,
            "entries": rows}


def report(folder, data):
    (folder / "partitions.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    with (folder / "partitions.csv").open("x", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(FIELDS)
        for row in data["entries"]:
            cells = [row[key] for key in FIELDS]
            writer.writerow(["'" + s if isinstance(s, str) and
                             s.lstrip().startswith(("=", "+", "-", "@")) else s
                             for s in cells])
    lines = [" ID    Partition                         Flash file"]
    for row in data["entries"]:
        lines.append("{identifier:>4}   {partition:<32}  {flash_file}".format(**row))
    (folder / "partitions.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


class Log:
    def __init__(self, folder):
        self.start = time.monotonic()
        self.summary = (folder / "probe.log").open("x", encoding="utf-8")
        self.trace = (folder / "wire.jsonl").open("x", encoding="utf-8")

    def note(self, message):
        print(message, flush=True)
        print(f"{time.monotonic() - self.start:.3f} {message}", file=self.summary, flush=True)

    def wire(self, stage, direction, data):
        event = dict(t=round(time.monotonic() - self.start, 6), stage=stage,
                     direction=direction, size=len(data), hex=data.hex())
        print(json.dumps(event), file=self.trace, flush=True)

    def close(self):
        self.summary.close()
        self.trace.close()


# Fixed request set. No flash, repartition, raw input, reboot or session resume.
# PIT part 0x02 is valid ONLY after a successful 0x65/0x01 dump request.
def request(stage, index=None):
    allowed = {"begin": (0x64, 0, 0), "part-size": (0x64, 5, 1048576),
               "pit-size": (0x65, 1, 0), "pit-end": (0x65, 3, 0),
               "end": (0x67, 0, 0)}
    if stage == "pit-part" and type(index) is int and 0 <= index < (MAX_PIT+499)//500:
        words = (0x65, 2, index)
    elif stage in allowed and index is None:
        words = allowed[stage]
    else:
        raise ProbeError("请求不在允许列表内。")
    return struct.pack("<III", *words).ljust(1024, b"\0")


class Session:
    """One transaction, on a freshly opened port, with no ambiguous retries."""
    def __init__(self, port, log, timeout=10):
        self.port = port
        self.log = log
        self.timeout = timeout
        self.stage = "open"
        self.data = bytearray()
        self.used = False

    def _send(self, stage, raw):
        self.stage = stage
        if stage != "hello" and self.port.in_waiting:
            self._unexpected()
        n = self.port.write(raw)
        self.log.wire(stage, "TX", raw[:n])
        if n != len(raw):
            raise ProbeError(f"{stage} 串口短写 {n}/{len(raw)}，停止。")

    def _unexpected(self):
        extra = self.port.read(min(1024, self.port.in_waiting))
        self.log.wire(self.stage, "EXTRA", extra)
        raise ProbeError(f"{self.stage} 前后出现额外字节 {len(extra)}，无法确定帧边界。")

    def _read(self, length, timeout=None):
        deadline = time.monotonic() + (timeout or self.timeout)
        out = bytearray()
        while len(out) < length:
            left = deadline - time.monotonic()
            if left <= 0:
                break
            # Match the successful manual handshake: a single fixed-timeout read.
            if self.stage != "hello":
                self.port.timeout = min(0.5, left)
            part = self.port.read(length - len(out))
            if part:
                self.log.wire(self.stage, "RX", part)
                out.extend(part)
        if len(out) != length:
            raise ProbeError(f"{self.stage} 超时，收到 {len(out)}/{length} 字节，"
                             f"前 16 字节 {out[:16].hex() or '空'}。")
        return bytes(out)

    def _command(self, stage):
        msg = request(stage)
        self._send(stage, msg)
        kind, value = struct.unpack("<II", self._read(8))
        self.log.note(f"{stage}  响应 0x{kind:02x}  值 0x{value:08x}")
        if kind != msg[0]:
            raise ProbeError(f"{stage} 响应类型异常 0x{kind:08x}，返回值 0x{value:08x}。")
        if stage not in ("begin", "pit-size") and value:
            raise ProbeError(f"{stage} 设备返回非零状态 0x{value:08x}。")
        return value

    def _dump(self):
        size = self._command("pit-size")
        if not HEADER.size + ENTRY.size <= size <= MAX_PIT:
            raise ProbeError(f"设备报告 PIT 长度 {size}，超出限制。")
        self.log.note(f"PIT 声明长度 {size} 字节")
        index = 0
        chunk = 500
        while len(self.data) < size:
            n = min(chunk, size - len(self.data))
            self._send(f"pit-part-{index}", request("pit-part", index))
            block = self._read(n)
            if index == 0:
                check_header(block, size)
                # Some transports deliver 512-byte blocks. Only accept a full
                # 12-byte extension before the second request, never guess padding.
                if size >= 512:
                    self.port.timeout = 0.25
                    more = self.port.read(12)
                    if more:
                        self.log.wire(self.stage, "RX", more)
                        if len(more) != 12:
                            raise ProbeError("首块额外数据不足 12 字节，停止。")
                        block += more
                        chunk = 512
                self.log.note(f"首块 {len(block)} 字节，PIT 标识和条目数有效")
            self.data.extend(block)
            index += 1
            if index % 16 == 0 or len(self.data) == size:
                self.log.note(f"PIT 已接收 {len(self.data)}/{size} 字节，{index} 块")
        self._command("pit-end")

    def run(self, mode="read", pause=3.0):
        if self.used or mode not in ("read", "session", "handshake"):
            raise ProbeError("仅允许在新连接中执行一次探测。")
        self.used = True
        self._send("hello", b"ODIN")
        self.log.note("已向串口提交 ODIN (4 字节)，等待 LOKE")
        reply = self._read(4, min(self.timeout, 5))
        if reply != b"LOKE":
            raise ProbeError(f"握手响应不匹配 {reply.hex()}。")
        self.log.note("握手成功 ODIN → LOKE")
        if mode == "handshake":
            return
        info = self._command("begin")
        time.sleep(pause)
        if info:
            self._command("part-size")
        if mode == "read":
            self._dump()
        self._command("end")
        if self.port.in_waiting:
            self._unexpected()
        self.log.note("会话已正常结束，未请求重启。")


def local_pit(path):
    """Accept a raw PIT or exactly one uncompressed PIT in a Samsung CSC TAR."""
    if path.name.lower().endswith((".tar.md5", ".tar")):
        pits = []
        with tarfile.open(path, "r:") as archive:
            for entry in archive:
                if not entry.name.lower().endswith(".pit"):
                    continue
                if not entry.isfile() or not 0 < entry.size <= MAX_PIT:
                    raise ProbeError("CSC 内的 PIT 文件类型或长度异常。")
                if pits:
                    raise ProbeError("CSC 内有多个 PIT，请自行选定正确的 .pit 文件后再比较。")
                with archive.extractfile(entry) as handle:
                    pits.append(handle.read(MAX_PIT + 1))
        if not pits:
            raise ProbeError("CSC 内没有找到未压缩的 .pit 文件，可改用本地原始 PIT。")
        return pits[0]
    with path.open("rb") as handle:
        return handle.read(MAX_PIT + 1)


def compare(data, path, folder, log):
    other = parse_pit(local_pit(path))
    a, b = data["entries"], other["entries"]
    differences = []
    for i in range(max(len(a), len(b))):
        x, y = a[i] if i < len(a) else None, b[i] if i < len(b) else None
        if x != y:
            differences.append({"index": i, "current": x, "reference": y})
    result = dict(current_sha256=data["sha256"], reference_sha256=other["sha256"],
                  identical_bytes=data["sha256"] == other["sha256"],
                  identical_entries=not differences, differences=differences)
    (folder / "comparison.json").write_text(json.dumps(result, indent=2) + "\n",
                                             encoding="utf-8")
    if differences:
        log.note(f"对比发现 {len(differences)} 个条目位置存在差异，请查看 comparison.json。")
    elif result["identical_bytes"]:
        log.note("两份 PIT 的 SHA-256 相同。")
    else:
        log.note("分区条目字段一致，原始文件哈希不同，请检查头部、字符串填充或尾部。")
    return 0 if result["identical_bytes"] else 3


def probe(args, folder, log):
    if args.action == "parse":
        raw = local_pit(args.file)
        log.note("本地解析，未打开设备。")
    else:
        serial, ports = serial_modules()
        chosen = choose(ports.comports(), args.port)
        log.note(f"串口 {chosen.device}  04E8:685D  115200 8N1  DTR/RTS 开")
        device = serial.Serial(port=None, baudrate=115200, timeout=min(5, args.timeout),
                               write_timeout=5,
                               xonxoff=False, rtscts=False, dsrdtr=False)
        device.port = chosen.device
        device.dtr = device.rts = True
        session = Session(device, log, args.timeout)
        try:
            device.open()
            time.sleep(1)
            device.reset_input_buffer()
            device.reset_output_buffer()
            session.run(args.action)
        except (Exception, KeyboardInterrupt):
            log.note(f"中止于 {session.stage}，已接收完整 PIT 块合计 {len(session.data)} 字节。")
            if session.data:
                (folder / "capture.partial").write_bytes(session.data)
            raise
        finally:
            device.close()
        if args.action != "read":
            return 0
        raw = bytes(session.data)
    try:
        parsed = parse_pit(raw)
    except ProbeError:
        if args.action == "read":
            (folder / "capture.partial").write_bytes(raw)
        raise
    (folder / ("device.pit" if args.action == "read" else "local.pit")).write_bytes(raw)
    report(folder, parsed)
    log.note("PIT 解析通过，共 {count} 个条目，{size} 字节。".format(**parsed))
    log.note("SHA-256 " + parsed["sha256"])
    if args.compare:
        log.note("开始离线比较，设备读取结果已独立保存。" if args.action == "read" else "开始离线比较。")
        return compare(parsed, args.compare, folder, log)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="Odin CDC Probe · 仅支持只读诊断")
    parser.add_argument("--version", action="version", version=VERSION)
    subs = parser.add_subparsers(required=True, dest="action")
    subs.add_parser("detect", help="只枚举匹配的设备，不打开串口")
    for action, desc in (("read", "握手、建立会话、读取并解析 PIT、结束会话"),
                         ("session", "握手、建立和结束会话，不读取 PIT"),
                         ("handshake", "只验证 ODIN/LOKE"),
                         ("parse", "离线解析 PIT 或 CSC 包")):
        sub = subs.add_parser(action, help=desc)
        sub.add_argument("--out", type=Path, default=Path("results"), help="输出根目录")
        if action == "parse":
            sub.add_argument("file", type=Path, help=".pit 或 CSC_*.tar.md5")
        else:
            sub.add_argument("--port", help="需与枚举出的三星串口完整路径一致")
            sub.add_argument("--timeout", type=int, default=10, metavar="SECONDS",
                             help="每个响应的总超时，1–120 秒，默认 10 秒")
        if action in ("read", "parse"):
            sub.add_argument("--compare", type=Path, help="对照本地 PIT 或 CSC_*.tar.md5")
    args = parser.parse_args(argv)
    if not 1 <= getattr(args, "timeout", 10) <= 120:
        parser.error("超时必须在 1–120 秒之间。")
    log = None
    try:
        if args.action == "detect":
            _, ports = serial_modules()
            matches = [p for p in ports.comports() if (p.vid, p.pid) == VID_PID]
            for item in matches:
                print(item.device, "04E8:685D", repr(item.product), repr(item.location))
            if not matches:
                raise ProbeError("未找到三星 04E8:685D 设备。")
            return 0
        args.out.mkdir(parents=True, exist_ok=True)
        now = datetime.now(timezone.utc)
        folder = Path(tempfile.mkdtemp(prefix=now.strftime("%Y%m%d-%H%M%SZ-") +
                                      args.action + "-", dir=str(args.out.resolve())))
        print("结果目录", folder, flush=True)
        log = Log(folder)
        log.note(f"Odin CDC Probe {VERSION}  {now.isoformat()}  {args.action}")
        return probe(args, folder, log)
    except (Exception, KeyboardInterrupt) as exc:
        message = f"停止 · {type(exc).__name__} {exc}"
        if log:
            log.note(message)
        else:
            print(message, file=sys.stderr)
        return 130 if isinstance(exc, KeyboardInterrupt) else 1
    finally:
        if log:
            log.close()


if __name__ == "__main__":
    sys.exit(main())
