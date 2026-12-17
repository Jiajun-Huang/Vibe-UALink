# 环境安装（全部免费）

同一套步骤同时适用于 **WSL Ubuntu 24.04** 和 **Linux 服务器**（Ubuntu/Debian；RHEL 系把 apt 换成 dnf）。

## 方案 A：脚本安装（推荐，最省事）

```bash
cd vibe_ualink
bash scripts/setup_oss_tools.sh          # 装到仓库内的 tools/ 和 .venv/
source env.sh                            # 之后每次开终端在仓库根目录执行
make check-env                           # 打印各工具版本
```

**所有依赖都在仓库目录里**（`tools/` 放 EDA 工具，`.venv/` 放 Python，pip 缓存放在 `tools/.pip-cache`），不会往 home 里写东西。
这些目录已被 .gitignore 忽略；删掉整个仓库目录，就把环境一起删干净了。

脚本做的事：
1. apt 装基础依赖：`git make python3-venv python3-pip curl xz-utils`
2. 下载 **OSS CAD Suite** 最新版（YosysHQ 每日构建，约 1 GB 解压后）：
   Verilator、Yosys、SymbiYosys、Bitwuzla/Boolector、Icarus Verilog、GTKWave
3. 下载 **Verible**（lint / format）
4. 建 Python venv（`.venv`），装 `cocotb`、`cocotb-bus`、`cocotb-coverage`、`pytest`、`pyyaml`、`jinja2`

## 方案 B：Docker（两台机器环境严格一致）

```bash
docker build -t vibe-ualink-dev -f docker/Dockerfile .
docker run --rm -it -v $PWD:/work -w /work vibe-ualink-dev bash
```

## 看波形

- **Surfer**（推荐，现代、快，支持 FST）：https://surfer-project.org ，Windows 有原生版本，可直接打开 WSL 里生成的 `.fst`
- GTKWave：OSS CAD Suite 自带

## 服务器上的建议

- 服务器跑回归（`make regress -j`），本机 WSL 开发 + 看波形
- 没有图形界面也没关系：波形文件拷回本机用 Surfer 打开即可

## 以后若有 Synopsys license

`flows/synopsys/` 下按 VCS / Verdi / SpyGlass / VC Formal / DC 预留了位置，复用同一份 filelist（`rtl/*.f`）。
