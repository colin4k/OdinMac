# OdinMac 原生 CDC 实验分支

目标设备为国行 SM-T970。系统提供的 CDC 串口曾返回过一次 `LOKE`，后续另一次测试在握手等待阶段超时。还没有稳定的实机 PIT 导出或完整刷机记录。此分支用于验证传输层，可先进行不写入设备的操作。

## 在 Apple Silicon Mac 上试用

使用分支的 GitHub Actions 构建产物或自行构建。自签名测试版本未经 Apple 公证。建议保留原安装，先在单独目录打开应用。不要同时开启两个 OdinMac、Heimdall 或串口工具。成功编译并不保证设备兼容。

```bash
git clone --branch feature/native-cdc-transport --single-branch https://github.com/colin4k/OdinMac.git OdinMac-CDC
cd OdinMac-CDC
brew install libusb lz4
./build.sh
open OdinMac.app
```

构建需要 Xcode Command Line Tools。脚本从指定的上游版本构建 Heimdall，依次应用四个补丁，链接原生 CDC 和 libusb。新引擎在 `.build/cdc-engine`，打包时检查接口版本。仓库原有的 `vendor/heimdall/heimdall` 和旧安装不含本分支的 CDC 功能。

### macOS 27 构建排错

如果旧版在 `@State` 处提示 `SwiftUIMacros.StateMacro` 缺失，请在功能分支执行 `git pull --ff-only`，然后重新运行 `./build.sh`。当前视图使用 `@OdinViewState` 指定 SwiftUI 的状态属性包装器。脚本通过 `xcrun` 选用同一开发目录下的 macOS SDK 和 Swift 编译器，无需全局切换 Xcode。已成功构建且未过期的 CDC 引擎会复用。

若暂时只想验证设备识别，请退出 OdinMac 和其他串口程序，使用 `./.build/cdc-engine/heimdall cdc detect`。该命令只查询系统设备列表，不打开串口。

## 排查握手超时

运行 `bash scripts/read-pit.sh`。脚本在需要时只编译 Heimdall，不调用 SwiftUI。请确认没有刷写正在进行，退出其他串口工具，按提示断开平板并重新启动到下载模式，看到 Downloading… 后再继续。串口消失只能证明系统当时没有枚举到该端口，无法证明平板已重启。脚本检查可见的端口占用，仅发起一次只读 PIT 请求，日志在 `results/cdc-*/probe.log`。独立握手或 Python Probe 都要另开下载模式会话。

- 看到 `CDC read-only profile v2` 表明启用了分开的 DTR、RTS 操作和收发缓冲区清理。写入路径仍保留旧设置。应用需要重新运行 `./build.sh` 才会打包新引擎。
- `CDC hello TX 4/4` 表示主机串口接受了四字节请求。若 `RX 0/4`，程序未收到握手字节，尚未请求 PIT。超时时的主机队列和控制线状态仅供诊断，-1 表示驱动未提供该信息。TX 队列归零不能证明设备收到了请求。
- `RX 4/4` 且 `hex=4c4f4b45` 表示收到 LOKE。同一进程随即继续会话，不需要再执行握手。仅在 PIT 校验及会话结束都成功后才会保存 `device.pit`。
- 出错后不要连续重试，也不要使用写入来测试。排查时只需提供 `probe.log`，无需上传 PIT 或固件。

## 第一轮只读实测

1. 确保没有进行中的刷写，断开其他三星设备。退出上一次串口会话，重新进入显示 Downloading… 的下载模式。
2. 在应用顶部选择 **Native CDC**，进入 **PIT** 页，直接点击 **Read PIT**。此操作会先握手。单独的 **Test CDC handshake** 用于诊断，测试结束后需重新进入下载模式。
3. 成功后使用 **Export PIT…** 导出文件。最好从两次独立的新会话分别导出，执行 `shasum -a 256 first.pit second.pit` 比较。设备断开时请重新读取。失败时复制 Flash 页日志中的首个异常和之前的会话阶段。
4. 在 **Flash** 页仅选择同一设备版本的原版固件。在 **CDC Dry Run** 中核对文件、目标和总长度。此操作会解压固件到本机临时目录，预留足够磁盘空间。它可以脱离设备使用。**不要用 Start Flash 进行连接测试。**

也可以退出 GUI 后直接运行以下命令。目标文件必须尚不存在。

```bash
H="./OdinMac.app/Contents/Resources/heimdall"
"$H" cdc version
"$H" cdc detect
"$H" cdc download-pit "$HOME/Desktop/SM-T970-$(date +%Y%m%d-%H%M%S).pit"
```

只测试握手或会话可分别使用 `cdc handshake` 和 `cdc session`。每次测试之前重新进入下载模式。无需 sudo 或修改 SIP。独立的 Python 工具见 [tools/probe](../tools/probe/README.md)，无需编译应用，可用于离线比较已导出 PIT 与 CSC 中的 PIT。

## 通信路径和限制

| 选项 | 行为 |
|---|---|
| Auto | 检测到唯一匹配的串口时使用 CDC。没有匹配串口时，可通过 Legacy USB 读取 PIT。写入不会静默切换到 Legacy USB |
| Native CDC | 通过 IOKit 匹配串口的 USB 父节点 04E8:685D。打开本机 callout 设备，配置 115200 8N1 和 DTR/RTS。多台匹配时停止 |
| Legacy USB | 保留原 libusb 流程和原有选项。不会自动接管 CDC 失败或超时的会话 |

- 整个 CDC 事务使用同一个文件描述符。沿用 Heimdall 的握手、Session、PIT 和文件分段逻辑。读写支持字节流分片和总超时，不把 USB 空包转换成字节。原生 PIT 采用上游的 500 字节块，最后一块按实际剩余长度读取。异常帧、错序 ACK 或断线会停止本次操作，无法自动回滚。
- 固件检查需要一个本地 PIT，映射只接受唯一的分区名、ID 和精确的解压后文件名。当前原生路径仅处理 AP 类型的 PIT 条目。无法识别的文件或重复目标可能使原版固件的预检失败。请保留报错，切勿为通过检查而删减必需的镜像。不要使用来源不明的固件。
- CDC 实验性写入会再次要求确认，重新从设备读取 PIT，要求与固件 PIT 的所有字节一致。仅在协议响应符合预期时继续，不允许 CDC 重分区、NAND 擦除、自动重启或恢复旧会话。更换固件或目标设备后不能沿用此前的测试结果。
- 预检不验证厂商签名、防回滚版本、真实分区容量和固件完整性。不要把原始块数直接乘以固定的扇区长度判断容量。CDC 不提供写后回读，确认包只能证明协议响应。实际写入可能导致数据清除、系统无法启动，不能保证修复激活错误 -45。
- 32 位文件位置和总长度已改为宽整数。Linux 伪终端测试已完整传输 4 GiB 加 256 字节的合成镜像，验证分段、尾部内容和结束确认。物理设备尚未验证。CDC 对单文件设置 64 GiB 边界。请在实机重复成功读 PIT、复核完整计划和具备独立恢复手段之前保持只读。

## 复现测试

```bash
bash scripts/build-heimdall.sh --pty-test
# 可选的大文件测试。需要先完成上一步，使用同一测试版引擎。
python3 -B tests/cdc_large_pty.py .build/Heimdall/heimdall_bin
python3 -m venv .build/test-env
.build/test-env/bin/python -m pip install --require-hashes -r tools/probe/requirements.txt
.build/test-env/bin/python -B tools/probe/test_probe.py
```

原生模拟测试构建使用专有编译开关，测试脚本拒绝生产二进制。测试设备为本机伪终端，固件为合成字节。生产二进制不读取测试串口环境变量。独立 Python 测试不接触平板。模拟测试无法覆盖 Apple USB 驱动、平板端响应时序和真实闪存。
