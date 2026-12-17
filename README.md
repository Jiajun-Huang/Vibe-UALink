# vibe_ualink

基于 UALink Common Specification Rev 2.0 的 SystemVerilog 实现（UPLI + Transaction Layer + Switch，逐步扩展到 RAS / 安全 / 集合通信）。

- 实现计划、语言与工具选型：[docs/PLAN.md](docs/PLAN.md)
- 环境安装（全部免费）：[docs/ENV_SETUP.md](docs/ENV_SETUP.md)

## 目录

```
rtl/        可综合 SystemVerilog（common / upli / tl / switch / ras / sec / inc）
spec/yaml/  从 Spec 摘录的信号表、字段位分配（单一真源，用于代码生成）
dv/         验证：model(Python 参考模型) / cocotb / sva / uvm(预留给 VCS)
flows/      oss(verilator/lint/formal/yosys) 与 synopsys(vcs/verdi/spyglass/vcformal/dc)
scripts/    环境安装、代码生成
docker/     可复现的开发镜像
docs/       计划与 Spec 笔记
```

## 快速开始

```bash
bash scripts/setup_oss_tools.sh     # 工具装进仓库内 tools/ 和 .venv/
source env.sh                       # 每个新终端执行一次
make regress                        # 生成物检查 + lint + 全部测试
```

## 改字段定义的流程

1. 改 `spec/yaml/*.yaml`（单一真源）
2. `make gen` 重新生成 `rtl/common/ualink_pkg.sv`、`dv/model/ualink/_gen.py`、`dv/cocotb/gen/ualink_pkg_probe.sv`
3. `make regress`：其中 cocotb 交叉验证会检查 SV struct 和 Python 编解码的位序逐位一致

> Spec PDF 受版权保护，不入库；本地放在 `spec/pdf/` 即可（已被 .gitignore 忽略）。
