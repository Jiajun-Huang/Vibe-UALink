# vibe_ualink 顶层 Makefile（开源流程为默认，SIM=vcs 预留给 Synopsys）
# 先执行: source env.sh
SIM ?= verilator
PY  ?= python3

.PHONY: help check-env gen gen-check lint formal test regress clean

help:
	@echo "make check-env   打印工具版本"
	@echo "make gen         由 spec/yaml 生成 SV package / Python 编解码"
	@echo "make gen-check   检查生成物是否最新"
	@echo "make lint        Verible + Verilator lint"
	@echo "make test        跑 Python 单元测试 + cocotb 测试 (SIM=$(SIM))"
	@echo "make formal      SymbiYosys proofs (flows/oss/formal/*.sby)"
	@echo "make regress     gen-check + lint + formal + test"

check-env:
	@for t in verilator yosys sby verible-verilog-lint python3; do \
	  printf '%-22s' $$t; ($$t --version 2>/dev/null || echo "未安装") | head -1; done
	@printf '%-22s' iverilog; (iverilog -V 2>/dev/null || echo "未安装") | head -1
	@$(PY) -c "import cocotb; print('cocotb               ', cocotb.__version__)" 2>/dev/null || echo "cocotb                未安装"

gen:
	$(PY) scripts/gen_fields.py

gen-check:
	$(PY) scripts/gen_fields.py --check

RTL_SV  := $(shell find rtl -name '*.sv' 2>/dev/null | sort)
RTL_PKG := rtl/common/ualink_pkg.sv
RTL_MOD := $(filter-out $(RTL_PKG),$(RTL_SV))
SVA_SV  := $(shell find dv/sva -name '*.sv' 2>/dev/null | sort)

# Verilator lints each module file as its own top (with the package first).
lint:
	verible-verilog-lint --rules_config=flows/oss/lint/verible.rules $(RTL_SV) $(SVA_SV)
	verilator --lint-only -Wall $(RTL_PKG)
	@for f in $(RTL_MOD) $(SVA_SV); do \
	  echo "verilator --lint-only -Wall --top-module $$(basename $$f .sv)"; \
	  out=$$(verilator --lint-only -Wall --top-module $$(basename $$f .sv) \
	         $(RTL_PKG) $(sort $(RTL_MOD) $(SVA_SV)) 2>&1) || { echo "$$out"; exit 1; }; \
	done

formal:
	@mkdir -p build/formal
	@set -e; for f in flows/oss/formal/*.sby; do \
	  echo "sby $$f"; sby -f --prefix build/formal/$$(basename $$f .sby) $$f; done

test:
	$(PY) -m pytest -q dv

regress: gen-check lint formal test

clean:
	rm -rf build sim_build obj_dir results.xml dv/cocotb/sim_build
