#!/bin/bash
# A single read-only transaction. Detection uses the registry, never a handshake.
set -euo pipefail
cd "$(dirname "$0")/.."
H=.build/cdc-engine/heimdall
if [[ ! -x "$H" ]] || [[ -n "$(find native patches scripts/build-heimdall.sh -newer "$H" -print)" ]]; then
  bash scripts/build-heimdall.sh
fi
[[ "$("$H" cdc version)" == odinmac-cdc/1 ]] || { echo "CDC 引擎版本不匹配。"; exit 1; }

umask 077
mkdir -p results
dir="$(mktemp -d "results/cdc-$(date +%Y%m%d-%H%M%S)-XXXXXX")"
echo "日志位于 $PWD/$dir/probe.log"
{
  echo "请退出 OdinMac、Python Probe 和其他串口程序。正在刷写时不要断线或重启。"
  if "$H" cdc detect >/dev/null 2>&1; then
    echo "检测到已连接的设备。请先断开平板数据线，再按回车。"
    read -r _ || exit 1
  fi
  if status="$("$H" cdc detect 2>&1)" || [[ "$status" != *"No Samsung 04e8:685d"* ]]; then
    echo "$status"
    echo "未确认目标串口已消失，停止。"
    exit 1
  fi
  echo "已确认没有匹配的串口。请让平板真正退出下载模式，再用数据线直连 Mac 重新进入下载模式。"
  echo "看到 Downloading… 后等 3 秒再按回车。请勿先运行单独握手。"
  read -r _ || exit 1
  result="$("$H" cdc detect 2>&1)" || { echo "$result"; exit 1; }
  echo "$result"
  port="$(printf '%s\n' "$result" | awk '$1=="CDC" && $2 ~ /^\/dev\/cu\./ {print $2}')"
  [[ "$port" == /dev/cu.* ]] || { echo "无法确认串口。"; exit 1; }
  if command -v lsof >/dev/null; then
    busy="$(lsof -nP -t "$port" "/dev/tty.${port#/dev/cu.}" 2>/dev/null || true)"
    if [[ -n "$busy" ]]; then
      echo "串口可能被占用，停止。进程 PID 为 $busy"
      exit 1
    fi
  fi
  "$H" cdc download-pit "$dir/device.pit" || exit 1
  test -s "$dir/device.pit" || exit 1
  shasum -a 256 "$dir/device.pit"
} 2>&1 | tee "$dir/probe.log"
