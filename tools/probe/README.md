# Odin CDC Probe 0.1.1 · Mac 只读版

用于验证 Samsung Galaxy Tab S7+ Wi-Fi（SM-T970，国行 T970ZCU2DVK5）能否在 macOS 原生 CDC 串口上建立 Odin 会话并导出 PIT 分区表。实机已知条件为串口 `04E8:685D` 能响应 `ODIN` 握手并返回 `LOKE`。本工具的会话建立、PIT 下载和结束确认仍待实机验证。

**只读范围**　程序向串口发送握手、会话控制、传输块大小协商和读取分区表所需的命令。它没有刷入镜像、写入 PIT、重分区、擦除、重启或锁定 Bootloader 的入口。运行会改变平板的临时协议状态。它不会解决 Android 激活错误 `-45`，也不保证后续写入兼容。无需启动 OdinMac、ADB 或 Heimdall，无需 sudo 或关闭 SIP。

## 1. Mac 上运行独立探针

退出 OdinMac，确认设备已经重新进入 Download Mode。切勿让多个程序同时打开同一串口。使用已有虚拟环境即可，无需 sudo。探针与 App 分开运行。

```bash
cd tools/probe
source ~/t970-odin-test/bin/activate
python -m pip install -r requirements.txt
python odin_probe.py read
```

若尚无虚拟环境，先执行 `python3 -m venv ~/t970-odin-test`。已经安装 pySerial 3.5 时可略过安装依赖。握手时采用之前单独验证过的串口设置，使用固定的 5 秒超时，显式参数可缩短。握手后的分块超时独立计算。若只想测试握手，使用 `python odin_probe.py handshake`，随后请重新进入下载模式再运行 read。

## 2. 结果判定

每次探测使用独立的 `results/<UTC时间>-<操作>-<随机后缀>/` 目录。正常读取需先看到 `握手成功 ODIN → LOKE`，随后收到会话、PIT 长度和分块数据，再看到 `会话已正常结束` 和 `PIT 解析通过`。只有收到两个结束确认并通过内容校验，才会生成 `device.pit`。

| 文件 | 用途 |
|---|---|
| device.pit | 设备返回的原始 PIT，保留尾部填充。仅在线 read 成功时生成 |
| partitions.txt | 快速查看分区 ID、分区名、镜像文件名 |
| partitions.json | 所有原始数值字段、文件名、条目数和 SHA-256 |
| partitions.csv | 供 Excel 查看，文本值做了公式防护 |
| probe.log | 每个阶段及错误摘要。排查时优先提供此文件 |
| wire.jsonl | 应用层每次发送和接收的十六进制字节、方向、阶段和相对时间。含 PIT 内容，仅本地保存 |
| capture.partial | 中断时已获得的完整块，可能缺少后续字节或结束确认。不可用于恢复 |
| local.pit | 离线 parse 得到的 PIT 副本 |
| comparison.json | 指定 --compare 后产生，按条目顺序报告差异 |

输出中的 block_size_or_offset 为原始值，含义取决于设备存储类型。工具不推断物理扇区大小。PIT 反映分区布局，无法判断 AP 是否已还原、Root 状态或设备认证结果。不同镜像也可以拥有相同的 PIT。

## 3. 离线核对现有国行 CSC

只需本地文件，不需要连接平板。将 `PIT` 改为本次输出的实际路径。如有需要，可直接将文件拖入终端。下例假定普通 CSC 在下载目录中。

```bash
CSC="$HOME/Downloads/CSC_CHN_T970CHN2DVK5_MQB59338507_REV00_user_low_ship_MULTI_CERT.tar.md5"
PIT="/替换为实际结果目录/device.pit"
python3 -I odin_probe.py parse "$PIT" --compare "$CSC"
```

也可单独运行 `python3 -I odin_probe.py parse "$CSC"`。仅支持原始 PIT、含唯一未压缩 .pit 的 .tar 或 .tar.md5。不会解包其他文件，不校验整个固件包的签名或 MD5。若包内没有 .pit 或有多份，停止比较，不影响已保存的设备结果。出现差异请检查版本及头部、条目顺序和尾部填充。不要据此执行重新分区。

## 4. 故障排查

| 停止位置 | 如何处理 |
|---|---|
| detect 找不到目标 | 确认 Downloading…、USB 连接和系统的配件访问授权。端口会改变，优先自动检测 |
| 匹配多台设备 | 只留目标设备，或使用 `python3 -I odin_probe.py read --port /dev/cu.usbmodem4101`，指定端口仍需匹配 VID/PID |
| hello 未收到 LOKE | 退出其他串口程序，重新进入 Download Mode。不要先运行单独握手 |
| begin / part-size 超时 | 保留日志。若怀疑设备响应慢，可在重新进入下载模式后运行 `python3 -I odin_probe.py read --timeout 30`。参数作用于每个响应，单位秒，范围 1–120，默认 10 |
| pit-size / pit-part-N | 查看声明长度、块号及已收字节，保留日志。工具未提供手动跳块、重放、补零或强制继续 |
| pit-end / end | 数据可能已接收完毕，但未确认正常收尾，保留 capture.partial 和日志 |
| 设备返回 0xff、异常字节或校验失败 | 停止尝试，提供 probe.log。若有必要，可补充 wire.jsonl 中失败处的几行。不要发送设备账号或凭据 |

中途按 Ctrl+C 会关闭串口。发生错误后不盲发结束命令，避免在失去帧同步时发送新请求。重新测试前让平板重新进入 Download Mode。本工具不会要求设备自动重启。若需要定位某阶段，可独立执行 `handshake` 或 `session` 子命令，每次都从新的下载模式会话开始。退出码 0 表示当前操作成功，1 表示失败，2 表示参数错误，3 表示对照文件哈希不同，130 表示用户中止。

## 5. 实现与测试

- 串口采用 115200、8N1、DTR/RTS 开启，禁用硬件及软件流控。pySerial 设置有限的读写超时，短读按剩余字节重组，短写立即停止。
- 固定小端 1024 字节控制帧与 8 字节控制响应。沿用 Heimdall 的会话版本请求 0。开始响应非零时进行 1 MiB 会话传输尺寸协商，PIT 仍按独立小块读取。先请求 PIT dump，确认长度在 160 字节到 1 MiB 内，再从索引 0 顺序请求。默认块长 500，若首块 500 字节后在 250 ms 内紧跟完整 12 字节，则按 512 字节处理。这是针对串口字节流的兼容性判断，尚待实机确认。程序不把 USB 零长度传输替代成一个零字节。异常边界可能导致中止。
- 校验 0x12349876 文件标识、28 字节头、132 字节条目、条目边界和可打印 ASCII 字段。无固件写入代码。不会把分区名、压缩包内路径用作本地文件名。
- 在项目目录执行 `python3 -B test_probe.py` 运行离线测试。测试不会访问实体串口。可查阅 TEST-RESULTS.txt。Linux / Python 3.12 模拟覆盖含拆分响应的系统伪串口、错误码、异常长度、串口中断、结束确认失败、离线 CSC 比较等。伪串口无法模拟三星固件、macOS 驱动、USB 包边界或零长度包。
- 依赖为独立安装的 [pySerial 3.5](https://pypi.org/project/pyserial/3.5/)，授权说明见 LICENSE-pyserial.txt。协议字段参考 [Heimdall BridgeManager](https://github.com/Benjamin-Dobell/Heimdall/blob/master/heimdall/source/BridgeManager.cpp)、[libpit](https://github.com/Benjamin-Dobell/Heimdall/blob/master/libpit/source/libpit.cpp)、[Session](https://github.com/Samsung-Loki/samsung-docs/blob/main/docs/Odin/Session.md) 与 [PIT](https://github.com/Samsung-Loki/samsung-docs/blob/main/docs/Odin/PIT.md) 社区资料。这是独立实现的实验工具。
