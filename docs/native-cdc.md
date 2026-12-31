# OdinMac 原生 CDC 实验分支

国行 SM-T970 已有一次原生 CDC v2 实机只读成功记录。会话响应为 `0x00028000`，PIT 有 87 条记录，共 16,384 字节，会话正常结束。此前有过握手超时。一次成功尚不能确定握手稳定性、固件匹配情况或写入兼容性。写入路径仍使用不同的串口初始化设置。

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

## 离线核对国行 SM-T970 DVK5

请保留成功读取生成的 `device.pit` 和同目录的 `probe.log`。下面的命令在项目根目录执行，把示例中的路径替换为实际文件。无需连接设备、编译应用或安装 pySerial。

```bash
python3 -B tools/probe/check_stock.py "results/cdc-示例/device.pit"
```

按提示把固件目录拖进终端并回车。也可将目录作为第二个位置参数。目录中需要各有一份 `AP_T970ZCU2DVK5_*.tar.md5`、`BL_T970ZCU2DVK5_*.tar.md5`、`CSC_CHN_T970CHN2DVK5_*.tar.md5`。工具跳过 HOME_CSC 和 Magisk 补丁包。它读取 TAR 目录、CSC 中的 PIT 和名为 vbmeta.img 或 vbmeta.img.lz4 的小镜像，无需展开整套固件。若压缩包中含有 vbmeta.img.lz4，需要命令行工具 lz4，可用 `brew install lz4` 安装。

若同目录日志包含原始 PIT 的校验值，工具会先比对该值。之后逐字节比较两份 PIT，并检查镜像名、分区名及重复目标。结果保存在设备 PIT 旁新建的 `stock-*/stock-check.json`。报告不包含 PIT 原始内容和本机绝对路径。

### 读懂第二版报告

- `pit_diff` 将逐字节差异分成文件头、条目字段、字符串终止符之后、条目数量不同的区域、条目表之后。每区给出差异字节总数、首末偏移和前 12 个连续区间。偏移从 0 起，区间含首尾。只在一侧多出零字节仍会报告差异。不能由条目一致推断其余字节无关紧要。
- `conflicts` 保留问题来源和每个匹配的 PIT 条目，包括分区名、ID、设备类型、原始块字段和属性。一个文件名命中多个目标时不会猜测主备关系。多份镜像指向同一目标时，全部移出 `mapped`，所以唯一映射数可能下降。
- `vbmeta` 记录各来源的存储字节数、存储 SHA-256、解压后的字节数和 SHA-256。单项输入和输出各限制 16 MiB。只有至少两份镜像都解码成功才会给出 `vbmeta_identical` 的真假值，否则为 null。内容相同也不会自动合并。此比较无法证明任何镜像经过厂商签名验证。
- 实际写入保护未修改。疑难映射可分享新报告或终端摘要，不需要上传完整固件。

退出码 0 表示上述检查未发现问题，3 表示有差异或映射问题，1 表示文件或解析异常。即使条目数一样也要核对原始字节。脚本不验证固件来源、签名、整包 MD5、防回滚版本或分区容量。请勿根据其输出直接写入或重分区。

### 离线预演全部镜像

```bash
python3 -B tools/probe/check_stock.py --dry-run "results/cdc-示例/device.pit" "/包含固件的目录"
```

此选项仅用于 Python 工具，保留原有严格核对结果，并在新版报告中增加 `preview`。它不会调用 Heimdall、打开串口、写入设备或输出刷写命令。需要 Python 3.9+ 和命令行 lz4。解压数据以流方式读取，可能耗时数分钟。脚本不保存整套解压镜像。

1. 检查每个 TAR 末尾的常规 MD5 文本。结果为 match、mismatch 或 unrecognized。MD5 仅用于识别传输损坏。任何结果都不能证明固件来源或厂商签名。
2. 逐个核对镜像的可读性、解压字节数和 SHA-256，包括存在映射冲突的镜像。单项上限 64 GiB。稀疏镜像的文件长度不能用作写入分区所需的容量。
3. 仅当设备 PIT 完整包含 CSC PIT 的所有字节，且额外尾部全为零时，预演标记为 `device_zero_extension`。不会删除 CSC 的尾部，也不改动两份 PIT。
4. 仅针对 AP 与 BL 各一份、目标同为唯一 VBMETA ID 66、大小和解压哈希复核一致的情况，预演合计时计一次。两份来源仍可查。总量不包括未决目标，也不是刷写总量。
5. XBL 和 XBL_CONFIG 同名多 ID 时，保留所有候选及其属性。只凭名称、块值或出现顺序，无法确定应使用哪个 ID 或是否需要多个目标。不会自动选第一个，也不会把两个 ID 当成等价分区。

先查看终端末尾的“离线预演结果”。退出码 3 表示原始严格检查仍有冲突，或离线预演发现异常。实际刷写仍要求 PIT 逐字节一致和唯一映射。这些诊断不会放宽 GUI 或 CDC 引擎的写入条件。

## 同名 XBL 的处理

在 **PIT → Open PIT…** 中选取已保存的 `device.pit`。离线文件只用于显示，不参与写入计划。若存在多个相同的镜像名，视图默认仅显示这些条目，可关闭筛选查看全表。此操作不需要平板。列 `#` 是从零开始的表内序号，`ID` 是分区标识。两者不可互换。

本次 SM-T970 国行 DVK5 的记录如下。

| FileOffset 原值 | XBL 的 ID | XBL_CONFIG 的 ID |
|---|---:|---:|
| 1 | 38 | 39 |
| 2 | 40 | 41 |

两组都有设备类型 8、属性 5 和更新属性 1。两组中相同名称的起始块和块数相同。它们可能属于不同的 UFS 逻辑单元。上述字段不能确定设备从哪一组启动，也不能证明下载模式会替另一组同步写入。

### 实现对照与证据范围

- [一份三星平台的 PIT 结构定义](https://github.com/exynos990-mainline/lk3rd/blob/b460741e3adeb1353e2d9597c39badc23467b4fe/lib/gpt/include/pit_format.h#L44-L52) 将条目内偏移 28 的字段标为 LUN。该实现来自另一个平台，没有给出 SM-T970 的写入规则。因此界面显示原始 FileOffset。
- [samloader-rs 3.0.0 的查找函数](https://github.com/topjohnwu/samloader-rs/blob/f7cc0e4020e0f1cab00f89e5a4375eebf6c57ed2/pit/src/lib.rs#L313-L318) 采用文件名首个匹配。[其固件映射代码](https://github.com/topjohnwu/samloader-rs/blob/f7cc0e4020e0f1cab00f89e5a4375eebf6c57ed2/odin/src/flash.rs#L590-L630) 按分区 ID 去重。对这份 PIT 进行静态推演时，普通按文件名匹配会命中 38、39。这不能证明三星原厂工具会选择相同目标，更不能证明第二组应被忽略。
- OdinMac 界面在 Native CDC 和 Legacy USB 路径均检查固件 PIT 的同名多目标。检测到冲突时列出候选，不发起固件传输。缺少固件 PIT 时，Legacy USB 也不会将上述两个 XBL 文件交由自动匹配。此限制在应用层实施，不改变独立 Heimdall 的命令行行为。
- 若继续研究，需要同型号同固件的一次已有成功的原厂恢复记录，能明确关联镜像名和实际发送的目标 ID，或者可靠的设备端映射文档。仅有文件名的刷机日志无法区分两组。不要通过试写获取证据。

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

## SM-T970 CHN DVK5 在 Mac 上的恢复检查

港版 DWB2、DVK3 的 CSC 下载和分区对比见 [SM-T970 国行与港版 PIT 对比](t970-tgy-pit.md)。

第二套引擎先通过仓库内的命令行入口接入。无需重编 SwiftUI 或 Heimdall。原生 CDC、Legacy USB 和独立 Python Probe 保持不变。此入口不会调用刷写或擦除命令。

```bash
python3 -B tools/probe/mac_restore.py /path/to/device.pit /path/to/t970-firmware
```

- 固件目录需保留完整的 AP、BL、CSC、HOME_CSC 四个原版 tar.md5。两个 CSC 分开分析。不会修改或解压到固件目录。
- 脚本下载 [samloader-rs 3.0.0](https://github.com/topjohnwu/samloader-rs/releases/tag/3.0.0) 的 macOS Universal ZIP，按固定 SHA-256 校验，再检查可执行文件签名完整性。在临时目录执行，退出后清理。只在仓库 .build 下缓存已核验的发行包 ZIP，每次使用前重新检查 SHA-256。首次下载需要联网，固件检查在本机完成。发行包使用临时签名，不代表三星认证。
- 通过实际 CLI 的 `print-pit --file` 对照所有条目的 ID、分区名和文件名，调用 `verify-md5` 检查全部原版包。随后由 Python 根据上游文件名规则估算候选 ID，比较两种组合可能提交的目标。比较不涵盖同名镜像内容、容量、厂商签名、设备防回滚或引导副本状态。
- 如需测试第二引擎的串口连接，在完整检查命令后追加 `--vcom`。出现提示后，在没有写入任务时重新进入下载模式，只连接一台平板。脚本只运行一次 `dump-pit --no-reboot` 并逐字节核对已存的设备 PIT。VCOM 使用上游自己的串口初始化，不能从原生 CDC 的成功推断 VCOM 也能成功。超时后停止，不自动重试或切换。再次通信前重新进入下载模式。

如果已经完成固件检查，可独立运行以下命令。它只比较设备 PIT，不读取固件，也不授权写入。旧版没有缓存，升级后需重新下载一次工具。两个 VCOM 入口均由 macOS 自带的 ioreg 确认只有一台匹配的 USB 设备，再由 samloader 自行打开串口，无需安装 pyserial。独立 Python Probe 的依赖保持不变。

```bash
python3 -B tools/probe/mac_restore.py --vcom-only /path/to/device.pit
```

### 为什么不能直接使用普通 CSC 试刷

- 3.0.0 [索引 TAR 时](https://github.com/topjohnwu/samloader-rs/blob/f7cc0e4020e0f1cab00f89e5a4375eebf6c57ed2/odin/src/firmware/package.rs#L190-L240)收集首个 PIT。[准备阶段](https://github.com/topjohnwu/samloader-rs/blob/f7cc0e4020e0f1cab00f89e5a4375eebf6c57ed2/odin/src/flash.rs#L262-L266)会采用它，[执行阶段](https://github.com/topjohnwu/samloader-rs/blob/f7cc0e4020e0f1cab00f89e5a4375eebf6c57ed2/odin/src/flash.rs#L542-L567)先下发再读回。因此省略 `--pit` 仍可能写入 PIT。不能凭 HOME_CSC 的名称推断里面没有 PIT，也不能把它当作清除数据的 CSC。
- 普通完整包按[文件名首项](https://github.com/topjohnwu/samloader-rs/blob/f7cc0e4020e0f1cab00f89e5a4375eebf6c57ed2/pit/src/lib.rs#L314-L318)匹配，再按[目标 ID 保留最后来源](https://github.com/topjohnwu/samloader-rs/blob/f7cc0e4020e0f1cab00f89e5a4375eebf6c57ed2/odin/src/flash.rs#L590-L627)。若清单允许这两个文件且设备 PIT 顺序不变，T970 样本的 XBL 和 XBL_CONFIG 预计会选择 38、39。条目调序后可能变成 40、41。[传输命令](https://github.com/topjohnwu/samloader-rs/blob/f7cc0e4020e0f1cab00f89e5a4375eebf6c57ed2/odin/src/protocol.rs#L196-L220)包含分区 ID，没有额外发送 file_offset。未知三星设备端是否同步另一副本。不要手选一组或强制双写。
- 本地测试使用合成文件。运行 `python3 -B tools/probe/test_mac_restore.py`。macOS 下设置 `ODINMAC_ENGINE_SMOKE=1` 额外下载固定发行包并在合成数据上运行真实 CLI，测试不会连接平板。

## 实验性 SM-T970 CHN DVK5 完整恢复

**此操作会清空数据、写入分区表和引导镜像。失败可能导致设备无法开机或无法再进下载模式。** 仅适用于已在同一台设备上通过原生 CDC 和 VCOM 独立读回一致 PIT、已确认国行 SM-T970 和 B:2、持有可信原厂 T970ZCU2DVK5 完整包并接受风险的情况。需要保留数据或不能接受风险时，停止并联系三星授权服务。请先备份，准备好原账号。刷回原版不保证解决激活错误。

独立命令 `restore_t970.py` 默认只离线核对。它不改变 GUI、Heimdall、原生 CDC、Python Probe 或 `mac_restore.py` 的限制。先设置本机实际路径。

```bash
PIT=/path/to/device.pit
FW=/path/to/t970-firmware
python3 -B tools/probe/restore_t970.py "$PIT" "$FW"
```

如已决定清空数据，下面的命令也会完整执行同一预检，无需先跑离线版。需要交互终端、Python 3、lz4 和 macOS。Mac 接电，平板电量充足，关闭其他串口或换机软件。使用可靠的数据线直连，断开其他三星设备。

```bash
caffeinate -i python3 -B tools/probe/restore_t970.py --write "$PIT" "$FW"
```

1. 脚本检查 AP、BL、普通 CSC 的包尾 MD5、41 个镜像、PIT 前缀和尾部补零、两份 VBMETA 摘要及预期映射。固件的 MD5 和文件名不能证明来源或替代签名校验。
2. 仅在上一进程已退出且确认没有写入任务时，断开数据线，完整退出下载模式，关机。脚本会在预检结束后确认没有下载设备，再提示重新接入。这个检查只能观测 USB 断开，不能证明设备重启。看到提示后从关机状态按住音量上下键并直连接线，警告页短按音量上。核对当前设备和 B:2。确认平板停留在 Downloading，等待 3 秒。不要再运行握手。机型、版本、来源或恢复条件有疑问，直接回车取消。
3. 输入 `RESTORE SM-T970` 才会启动引擎。确认原版 BL、AP、CSC 路径。samloader 复核 MD5 后询问是否清空数据，输入 n 取消或 y 开始。不要在此期间更换设备、拔线、合盖或中断进程。
4. 此路径沿用上游原包逻辑，包含 CSC 自动下发的 PIT。没有传入本地设备 PIT、强制双写、跳过文件、额外 NAND 擦除、关闭验证或自动重试。上游在发送包内 PIT 后才读取真机 PIT。脚本检查保存的布局和唯一匹配的 USB 下载设备，无法在同一会话内提前核实物理设备身份、各分区容量、防回滚状态或厂商签名。
5. 引擎报告完成后等待设备启动。若明确提示恢复出厂设置，在确认无重要数据后按屏幕提示操作。不要重新锁定引导加载程序。若失败，保留首次错误和下载模式信息，勿盲目重试或覆盖单个引导分区。

### 区分握手与写入失败

固定版 3.0.0 [握手代码](https://github.com/topjohnwu/samloader-rs/blob/f7cc0e4020e0f1cab00f89e5a4375eebf6c57ed2/odin/src/session.rs#L111-L153)分别给 ODIN 发送和 LOKE 接收 1 秒。清空数据的确认发生在握手之前。[刷写入口](https://github.com/topjohnwu/samloader-rs/blob/f7cc0e4020e0f1cab00f89e5a4375eebf6c57ed2/samloader/src/commands/flash.rs#L121-L146)只有会话创建成功后才执行写入。

- 如果此次唯一的协议输出是 `Initializing protocol...`，随后超时退出，这次没有进入写入阶段。先核实进程已退出、没有其他写入任务，退出并重新进入下载模式，切勿预先单独握手或读 PIT。
- 出现 `Flashing PIT` 后失败可能已部分写入。状态不清楚时保留完整输出和屏幕信息，不要自行断线、重启或重复执行。脚本保留交互确认，状态判断只用于提示，绝不自动重试。

### XBL 协议回归

`bash scripts/test-samloader-xbl.sh` 使用 Rust stable，在临时目录获取固定版本的上游代码，仅接入其单元测试用模拟设备。使用 87 行合成 PIT 和协议 v2，四个 XBL 候选按样本排列，其他镜像、标记和过滤清单为合成数据。检查模拟端收到的分区 ID、VBMETA 来源和 PIT 先后顺序。不会接入实机。对应 [GitHub Actions 测试](https://github.com/colin4k/OdinMac/actions/runs/52979076537/job/164033513746)。

| 合成场景 | XBL 和 XBL_CONFIG 收到的目标 ID | PIT 操作 |
|---|---|---|
| 普通 CSC | 38、39 | 写后再读 |
| 普通 CSC，调换两个候选组的顺序 | 40、41 | 写后再读 |
| 不含 PIT 的 HOME_CSC 清单 | 38、39 | 仅读 |
| 显式跳过两个名称，普通 CSC | 无 | 写后再读 |
| 显式跳过两个名称，HOME_CSC | 无 | 仅读 |

测试只证明主机端发送行为。无法推断设备端是否自动镜像引导副本。实际恢复使用未经修改的原版发行包，不使用显式跳过选项。Mac 实机已验证的范围为读取 PIT，尚未验证写入和开机。
