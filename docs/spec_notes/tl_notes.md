# Spec 阅读笔记：疑点与本项目的解读

整理 `spec/yaml/` 时，在 UALink Common Spec Rev 2.0 里发现的不一致或没写清楚的地方，以及本项目采用的解读。
拿到新版本规范或勘误后，要逐条复查。

| # | 位置 | 问题 | 本项目的解读 |
|---|---|---|---|
| 1 | Table 5-27 vs 5-35 / 5-38 | Table 5-27 只列出 FTYPE 0x0~0x5；Table 5-35 表头写 FTYPE=0x6，但描述里写的是 0x4；Table 5-38 表头写 0x7，描述里却是 0x5 的文字 | 以**表头**为准：0x6 = BlockRead 单拍压缩响应，0x7 = BlockWriteFull / BlockRead 多拍压缩响应（否则这两种无法和 0x4/0x5 区分） |
| 2 | 5.9.2 正文 | "An Uncompressed Requests consists of 2 sectors" | 笔误，应为 Uncompressed **Response**，2 sector |
| 3 | Table 5-40 vs UPLI *Pool | TL 流控字段里 `t`：0=pool，1=VC；UPLI 的 ReqPool 等信号和 TL 请求/响应字段里的 POOL：1=pool，0=VC，两者**极性相反** | 按规范原样实现，两处分开处理，在 `tl_fc` 里注释说明 |
| 4 | 5.1.1 / Table 5-2 | 没有明说多 sector 字段的位怎么映射到 sector | 字段 bit[32·i +: 32] 放在 (起始 sector + i)。FTYPE 在字段最高 4 位，也就是字段最高那个 sector 的 [31:28]。Rx 解析时从 sector 7 往下扫，配合 Table 5-2 的对齐约束，解析结果唯一 |
| 5 | Table 2-15 / 2-18 | RdRspTypeInfo / WrRspTypeInfo 的 b'01' 是保留值 | 枚举里不定义 b'01'，收到时按协议错误处理（M7 RAS） |
| 6 | Table 5-29 CLOAD | 写的是 "ReqAddr[56:20] (ADDR[54:18])" | 地址缓存每项 37 位，按 1MB 区域缓存；压缩请求 ADDR 只带 ReqAddr[19:6] |

## 命名

- UPLI 的 `RdRspTypeInfo` / `WrRspTypeInfo` 在生成代码里叫 `rsp_type`，因为 `type_info` 是 C++ 关键字，Verilator 会报 SYMRSVDWORD。
- 其余 UPLI 信号按 CamelCase 转 snake_case，比如 `SrcPhysAccID` 转成 `src_phys_acc_id`。

## TL reference model (M2) interpretations

These notes are in English from here on.

| # | Where | Ambiguity | Interpretation in `dv/model/ualink/tl` |
|---|---|---|---|
| 7 | 5.1.1 swap rule | When is the lower HF a control slot? | It is a control slot whenever 0 or 1 data HFs are pending. With 1 pending, the final data HF goes to the upper HF (swap). Tx and Rx run the same role state machine (`stream.py`). |
| 8 | 5.1.1 Table 5-8 | Atomic data order | Operands are `OP0`/`OP1` (one 64 B beat). They are followed by one byte-enable HF, as for Write. AtomicR/AtomicNR are never compressible. |
| 9 | 5.1.1 | Which writes carry byte enables | Write, WriteMulticast, VDC writes and all atomics do. WriteFull variants and UPLI Write Messages do not. |
| 10 | 5.3 | Poisoned beats | Both HFs of a 64 B beat are replaced by Data-Poisoned messages. The Rx raises an error if only one of them is. Poisoned payload is modelled as 0. Byte enables can never be poisoned. |
| 11 | 5.1.2 | Messages vs swap/AuthTags | A TL message may not take the place of a swapped final data HF or an AuthTags HF. The Tx sequencer defers such a message by one HF. |
| 12 | 5.1.1 auth | AuthTags HF layout | AuthTag *i* (the *i*-th request/response, counted from the low sector) is in bytes [8i+7:8i]. Unused tags must be 0. |
| 13 | 5.4 efficiency | What counts as data | Only data and atomic-operand HFs count as data. Byte enables, AuthTags, control and NOP HFs count as overhead. This reproduces 88.89 / 92.31 / 94.12 / 95.24 %. |
| 14 | 5.7 rate limits | Counter semantics | Outstanding counts decrement by one per flit (floor 0) before the current flit issues. This reproduces the Req Cnt columns of Tables 5-24 and 5-25. |
| 15 | 5.6 | Tx address-cache replacement | The policy is not specified. The model uses round-robin per row. The Rx just follows CLOAD/CWAY. Compressed responses drop SrcAccID. |
