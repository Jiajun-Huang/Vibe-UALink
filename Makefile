# vibe_ualink top-level Makefile (free open-source tools only)
# Run first: source env.sh
SIM ?= verilator
PY  ?= python3

.PHONY: help check-env gen gen-check lint formal test regress clean

help:
	@echo "make check-env   print tool versions"
	@echo "make gen         generate the SV package / Python codecs from spec/yaml"
	@echo "make gen-check   check that generated files are up to date"
	@echo "make lint        Verible + Verilator lint"
	@echo "make test        run Python unit tests + cocotb tests (SIM=$(SIM))"
	@echo "make formal      SymbiYosys proofs (flows/oss/formal/*.sby)"
	@echo "make regress     gen-check + lint + formal + test"

check-env:
	@for t in verilator yosys sby verible-verilog-lint python3; do \
	  printf '%-22s' $$t; ($$t --version 2>/dev/null || echo "not installed") | head -1; done
	@printf '%-22s' iverilog; (iverilog -V 2>/dev/null || echo "not installed") | head -1
	@$(PY) -c "import cocotb; print('cocotb               ', cocotb.__version__)" 2>/dev/null || echo "cocotb                not installed"

gen:
	$(PY) spec/scripts/gen_fields.py
	$(PY) spec/scripts/gen_pcs_pkg.py
	$(PY) spec/scripts/gen_sec_pkg.py
	$(PY) spec/scripts/gen_csr.py

gen-check:
	$(PY) spec/scripts/gen_fields.py --check
	$(PY) spec/scripts/gen_pcs_pkg.py --check
	$(PY) spec/scripts/gen_sec_pkg.py --check
	$(PY) spec/scripts/gen_csr.py --check

RTL_SV  := $(shell find rtl -name '*.sv' 2>/dev/null | sort)
RTL_PKG := rtl/common/ualink_pkg.sv rtl/pl/rs_pkg.sv $(filter-out rtl/common/ualink_pkg.sv rtl/pl/rs_pkg.sv,$(shell find rtl -name '*_pkg.sv' | sort))
RTL_MOD := $(filter-out $(RTL_PKG),$(RTL_SV))
SVA_SV  := $(shell find dv/sva -name '*.sv' 2>/dev/null | sort)

# Verilator lints each module file as its own top (with the packages first).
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
