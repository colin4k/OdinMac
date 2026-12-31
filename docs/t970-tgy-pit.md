# SM-T970 国行与港版 PIT 对比

两款港版固件的 87 个 PIT 条目字段相同，完整 PIT 的哈希不同。相对国行 DVK5，它们都改变了 9 个条目。选择发布时间更接近的 DVK3 不能消除这些差异。此检查只读，不能证明跨区兼容，也不能预测 Root 后激活是否返回 -45。

## 在 Mac 上复现

在 OdinMac 仓库根目录执行以下命令，把最后的路径换成已经保存的国行设备 PIT。无需连接设备。默认只请求 DWB2。

```bash
python3 -B tools/probe/compare_tgy.py /path/to/device.pit
```

对照两款港版可使用以下命令。

```bash
python3 -B tools/probe/compare_tgy.py --build both /path/to/device.pit
```

也可使用 `--build DVK3` 单独指定同期港版。已有普通 CSC 包时可以离线运行。

```bash
python3 -B tools/probe/compare_tgy.py --build DWB2 /path/to/device.pit --csc /path/to/CSC_OXM_T970OXM2DWB2_example.tar.md5
```

- 使用已验证的 samloader-rs 3.0.0 macOS 发行包，优先复用仓库 .build 内的缓存。通过 `check-update --all` 查找目标 AP 与 CSC 的稳定版本，未列出时仍请求指定版本。只用 `download --select csc` 获取普通 CSC 和必要的归档元数据。不会自动改用最新版本、HOME_CSC 或整个固件。历史版本的可用性取决于三星服务。
- 成功下载的普通 CSC 默认保留在 `results/csc-cache/<AP 版本>/`，重复运行会检查文件名、MD5 和 PIT 后复用。检测到错误或多个包时会停止。MD5 不代表厂商签名验证。
- 每个版本单独写入 `results/tgy-<版本>-<随机后缀>/comparison.json` 和 `tgy.pit`。报告包含原始差异范围和逐项变化，条目按原顺序对齐，避免忽略重复的 XBL 条目。未上传设备文件。
- 退出码 0 表示原始文件相同或仅末尾多出零字节。3 表示完成比较且有其他差异，本次样本应返回 3。1 表示下载或核对未完成。使用 both 时某一版本失败，仍会继续检查另一版本。

## 实测依据

[GitHub Actions 下载及比较记录](https://github.com/colin4k/OdinMac/actions/runs/52984385977/job/164051124866) 使用 samloader-rs 3.0.0 Linux x86_64 发行包，在临时目录请求三星 FUS 的三份普通 CSC。包尾 MD5 全部匹配。下表是 PIT 的 SHA-256，不是固件 ZIP 的校验值。

| 地区 | AP | CSC | PIT SHA-256 |
|---|---|---|---|
| 国行 CHN | T970ZCU2DVK5 | T970CHN2DVK5 | `44bfb1f00be490ea8f8a7587ca521b1905480e0e1637778d9bcea4862aa8b962` |
| 港版 TGY | T970XXU2DVK3 | T970OXM2DVK3 | `c70408e38a411069592083465771da4e0b756a5986f13aade068cc99d64d9e2c` |
| 港版 TGY | T970XXU2DWB2 | T970OXM2DWB2 | `75f4c957f4b70cdb0b699e57d1a123f4282bc0f0c7c9c6f86e84040ca02f8a58` |

两份港版 PIT 均为 12,024 字节。测试从国行普通 CSC 提取参考 PIT，校验后在内存末尾补零至 16,384 字节。此参考的 SHA-256 与此前实机导出值一致。以下以 PIT 原始块为单位，起点对应 block_size_or_offset，块数对应 block_count。

| ID | 分区 | 国行起点 | 两款港版起点 | 国行块数 | 两款港版块数 |
|---|---|---:|---:|---:|---:|
| 28 | SUPER | 159744 | 159744 | 2432000 | 2483200 |
| 29 | PRISM | 2591744 | 2642944 | 230400 | 345600 |
| 30 | OPTICS | 2822144 | 2988544 | 5120 | 5120 |
| 31 | CACHE | 2827264 | 2993664 | 102400 | 102400 |
| 32 | HIDDEN | 2929664 | 3096064 | 10240 | 10240 |
| 33 | OMR | 2939904 | 3106304 | 12800 | 12800 |
| 34 | SPU | 2952704 | 3119104 | 12800 | 12800 |
| 35 | logdump | 2965504 | 3131904 | 4096 | 4096 |
| 36 | USERDATA | 2969600 | 3136000 | 0 | 0 |

按 [samloader 对 UFS 分区容量使用的 4096 字节块](https://github.com/topjohnwu/samloader-rs/blob/f7cc0e4020e0f1cab00f89e5a4375eebf6c57ed2/pit/src/lib.rs#L216-L229)换算，SUPER 多 200 MiB，PRISM 多 450 MiB，后续七项起点后移 650 MiB。USERDATA 的块数为 0 且 fota_file 为 remained，不代表实际容量为零。XBL、XBL_CONFIG、VBMETA 和 VBMETA_SAMSUNG 的 PIT 字段无变化，这不能验证镜像内容或引导兼容性。

**不要直接用国行恢复脚本刷港版或单独写入港版 PIT。** 原版 CSC 会改变布局。仅省略 PIT 也不能保证港版镜像适合原来的分区。比较过程不发送任何刷写指令。
