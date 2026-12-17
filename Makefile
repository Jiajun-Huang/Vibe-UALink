# vibe_ualink 顶层 Makefile（开源流程为默认，SIM=vcs 预留给 Synopsys）
SIM ?= verilator

.PHONY: help check-env lint gen test regress clean

help:
	@echo "make check-env   打印工具版本"
	@echo "make gen         由 spec/yaml 生成 SV package / Python 编解码 (M1)"
	@echo "make lint        Verible + Verilator lint"
	@echo "make test        跑 cocotb 单元测试 (SIM=$(SIM))"
	@echo "make regress     全量回归"

check-env:
	@for t in verilator yosys sby verible-verilog-lint python3; do \
	  printf '%-22s' $$t; ($$t --version 2>/dev/null || echo "未安装") | head -1; done
	@printf '%-22s' iverilog; (iverilog -V 2>/dev/null || echo "未安装") | head -1
	@python3 -c "import cocotb; print('cocotb               ', cocotb.__version__)" 2>/dev/null || echo "cocotb                未安装"

gen:
	@echo "TODO(M1): python3 scripts/gen_fields.py"

lint:
	@echo "TODO(M3): verible-verilog-lint + verilator --lint-only -f rtl/ualink.f"

test:
	@echo "TODO(M2+): pytest dv/"

regress: lint test

clean:
	rm -rf build sim_build obj_dir results.xml
