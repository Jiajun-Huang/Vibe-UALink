# vibe_ualink 实现计划

依据：UALink Common Specification Rev 2.0（以下简称 Spec，章节号均指该文档）。

## 1. 范围

Common Spec 覆盖的是 **Protocol Layer (UPLI) + Transaction Layer (TL)** 及其上的 RAS、集合通信、安全、Switch 要求。
DL（640B DL Flit、CRC、控制消息、UART）和 PHY（基于 IEEE 802.3dj）在单独的 DL/PL 规范里，本项目先用**理想 DL 桩**（64B TL Flit 直连 / 可注错通道）代替。

| 优先级 | 模块 | Spec 章节 | 说明 |
|---|---|---|---|
| P0 | UPLI 接口定义 + 信用流控 | 2.1–2.7, 4 | 4 个通道 Req / OrigData / RdRsp / WrRsp，credit 返还，复位与连接握手 |
| P0 | TL Tx 打包 / Rx 解包 | 5.1–5.4, 5.7, 5.9 | Control/Data/Message 半 Flit、强制 NOP、swap 规则、字段位分配 |
| P1 | TL 流控字段 & Catch Buffer | 5.7–5.8, 5.10 | Pool/VC credit，backoff |
| P1 | TL 压缩 + 地址缓存同步 | 5.5–5.6 | CLOAD/CWAY，Tx/Rx Address Cache |
| P1 | Switch 核心 | 2.4, 9 | 路由表、station/port、bifurcation、无阻塞、无损 |
| P2 | RAS | 3 | 端到端数据保护、Poison、Drop/Isolate 模式、超时 |
| P2 | 安全 | 8 | AES-GCM 认证/加密、AuthTags 半 Flit、KDF、密钥轮换 |
| P3 | In-Network Collectives | 6 | Broadcast/Reduce/All-Reduce、Block Collectives |
| — | Manageability | 7 | 以软件/寄存器模型为主，暂不做 RTL |

## 2. 语言选择

| 用途 | 选择 | 理由 |
|---|---|---|
| RTL | **SystemVerilog-2017 可综合子集** | 业界交付标准，Synopsys/开源工具都支持；用 package + struct 描述 Flit 字段 |
| 字段定义 | **YAML 单一真源 → 代码生成** | Spec 中大量信号表 / 位域表（Table 2-x, 5.9）。写一次 YAML，生成 SV package、Python 编解码、文档，避免三处手抄不一致 |
| 参考模型 | **Python 3.11** | 位精确的 Flit 打包/解包、事务级 UPLI 模型，直接给 cocotb 当 scoreboard |
| 测试平台 | **cocotb 2.x + pytest** | 免费，Python 写约束随机/覆盖率，同一套测试可跑 Verilator，将来也能跑 VCS |
| 断言 | **SVA**（`dv/sva`） | 协议检查器（credit 不超发、tag 唯一、NOP/swap 规则），仿真和形式化共用 |
| 构建 | Makefile + `.f` filelist | 开源/商业流程共用同一份 filelist |

考虑过但不选：Chisel/SpinalHDL（生成代码不好交付评审，对 Synopsys 背景团队不友好）；纯 UVM（Verilator 对 UVM 支持仍有限，免费流程跑不顺——等有 VCS 再补 UVM 环境）。

## 3. 工具链（全部免费）

| 环节 | 开源工具（主） | 对应 Synopsys（有 license 时可选） |
|---|---|---|
| 仿真 | **Verilator 5.x**（多线程、FST 波形） | VCS |
| 测试框架 | **cocotb** + pytest + cocotb-coverage | VCS + UVM / Synopsys UALink VIP |
| 看波形 | **Surfer**（新、快）/ GTKWave | Verdi |
| Lint / 格式 | **Verible**（lint + format）+ Verilator `--lint-only` | VC SpyGlass Lint |
| CDC | 设计上单时钟域为主，异步 FIFO 用成熟结构 + 评审 | VC SpyGlass CDC |
| 形式化 | **SymbiYosys**（Yosys + Bitwuzla/Boolector） | VC Formal |
| 综合估算 | **Yosys**（面积/时序粗估） | Design Compiler / Fusion Compiler |
| 环境 | **OSS CAD Suite**（YosysHQ 打包好的一体化二进制，含 Verilator/Yosys/SBY/iverilog/GTKWave）+ Python venv | — |
| CI | GitHub Actions（可选） | — |

运行环境：**WSL Ubuntu 24.04**（本机 24 核 / 61GB）和你的 **Linux 服务器** 用同一个安装脚本 `scripts/setup_oss_tools.sh`；也可以用 `docker/Dockerfile`，保证两边完全一致。见 `docs/ENV_SETUP.md`。

## 4. 架构（RTL 层次）

```
ualink_acc_top                 加速器侧 UALink 端口
 ├─ upli_if (SV interface)     Req / OrigData / RdRsp / WrRsp + credit
 ├─ ualink_tl
 │   ├─ tl_tx_arb             两个 UPLI 口的通道仲裁
 │   ├─ tl_tx_pack            Control 半 Flit 字段拼装 + Data 半 Flit 排序 + NOP/swap
 │   ├─ tl_tx_addr_cache      压缩地址缓存（P1）
 │   ├─ tl_rx_unpack          半 Flit 类型推断 + 字段拆解
 │   ├─ tl_rx_catch_buf       Catch Buffer（5.7）
 │   └─ tl_fc                 流控字段生成/解析、Pool/VC credit
 └─ dl_stub                    理想 DL：64B Flit 直通，可注入延迟/错误
ualink_switch_top              N 端口 Switch：每口一个 ualink_tl + 交换核心 + 路由表
```

## 5. 验证策略

1. **Python 参考模型先行**：按 Spec 5.2/5.4 的示例表（Table 5-5 ~ 5-22）写成单元测试，模型通过所有表格示例后再写 RTL。
2. **RTL 对模型逐 Flit 比对**：cocotb 驱动 UPLI，抓 Tx Flit 与模型输出逐比特比较。
3. **回环测试**：Acc TL → dl_stub → Switch/Acc TL，端到端检查读写数据、tag、顺序规则（2.7.9）。
4. **SVA 协议检查器** 常驻仿真，并用 SymbiYosys 证明 credit 计数器和打包规则。
5. **功能覆盖率**：命令类型 × 大小 × 压缩/非压缩 × Flit 位置（lower/upper/swap）。

## 6. 里程碑

| 里程碑 | 内容 | 完成标准 |
|---|---|---|
| M0 | 仓库、目录、环境脚本、计划 | ✅ |
| M1 | Spec 摘录：UPLI 信号表、TL 字段位分配写成 YAML + 生成器 | ✅ SV package / Python 编解码，cocotb 逐位交叉验证一致 |
| M2 | Python TL reference model | ✅ Replays spec Tables 5-5..5-25 (5.2, 5.3, 5.4, 5.6, 5.7) plus randomized packer -> Rx round trips |
| M3 | UPLI connection, TDM and credit flow-control RTL + SVA | ✅ Random single-channel cocotb tests against a Python credit model (3 configs). k-induction proof (SymbiYosys) of no buffer overflow and credit conservation. See `docs/design/upli_credit.md` |
| M4 | TL Tx/Rx（非压缩、无认证） | 与模型逐 Flit 一致；Acc↔Acc 回环读写通过 |
| M5 | TL 流控字段、Catch Buffer、压缩与地址缓存 | 达到 Table 5-17~5-22 的效率示例 |
| M6 | Switch 核心 + 多加速器系统仿真 | 4 Acc + 1 Switch 随机流量无丢包、无死锁 |
| M7 | RAS + 接口复位/连接 | 注错场景按第 3 章行为处理 |
| M8 | 安全（AES-GCM）/ INC 集合通信 | 视需要 |

## 7. 从代码到实物（落地路线）

RTL 本身与工艺无关，落地分三级，难度和成本逐级上升：

| 阶段 | 做法 | 能证明什么 | 大致成本 |
|---|---|---|---|
| A. 小 FPGA 功能验证 | 开源全流程（Yosys + nextpnr）上 Lattice ECP5 等小板，低速并行/普通串口互连两块板 | UPLI/TL 逻辑在真硬件上跑通 | 板卡约几百元到一千多元，工具免费 |
| B. 高速 FPGA 原型 | 两块带 QSFP28/QSFP-DD 的 FPGA 卡（AMD Alveo / VCU118 / Intel Agilex 开发板，可买二手）。用厂商免费的 100G/25G Ethernet MAC/PCS IP 做物理层，自己的 DL 适配 + TL + UPLI 跑在上面。Spec 1.3.4 本来就允许 100G-serial 速率档 | 真实链路上做端到端读写 / Switch 转发 / 性能测试，可以拿去给客户和投资人演示 | 板卡几千到几万元；大器件的 Vivado/Quartus 可能需要付费 license，部分板卡自带 |
| C. ASIC | 开源 PDK（IHP SG13G2 / SkyWater 130 / GF180）+ OpenROAD 做数字部分 MPW 流片 | 只能证明数字逻辑可流片；这些工艺做不了 200G SerDes | 学术/开源 shuttle 价格较低 |

**真正的 200G/lane 产品** 需要先进工艺（5nm/3nm 级）加上第三方 224G SerDes IP，一次流片动辄上千万美元，不适合个人起步。比较现实的商业化方式是：

1. **做成软 IP（Controller IP）卖或授权**：交付 UPLI + TL (+DL) 的 RTL、验证环境和 FPGA 参考设计，客户是做 AI 加速器或 Switch 的芯片公司。这也是 Synopsys、Cadence 等厂商做 UALink IP 的模式。
2. **FPGA 产品**：比如 UALink 协议分析仪/桥接卡、互操作测试平台，在 FPGA 上就能出货。
3. 无论走哪条，正式商用前都建议**加入 UALink 联盟**（拿到实现授权、IP 保护，以及合规/互操作测试资格）。

## 8. 注意事项

- 当前 Spec 为 **Evaluation Copy**。按其 Legal Notice，非会员只有阅读/引用权，实现不享受联盟 IP 保护。仓库建议保持**私有**，PDF 不入库（已在 `.gitignore` 排除），代码里只引用章节号和表号，不大段复制原文。
