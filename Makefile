# vibe_ualink top-level Makefile (free open-source tools only)
# Run first: source env.sh
SIM ?= verilator
PY  ?= python3

# make test K=<pytest -k expr> WAVES=1   records build/<test>/dump.fst; make waves T=<test> opens it
K      ?=
WAVES  ?= 0
SURFER ?= surfer
export WAVES

.PHONY: help check-env gen gen-check lint formal test cov synth waves regress clean

help:
	@echo "make check-env   print tool versions"
	@echo "make gen         generate the SV package / Python codecs from spec/yaml"
	@echo "make gen-check   check that generated files are up to date"
	@echo "make lint        slang (full elaboration) + Verible + Verilator lint"
	@echo "make test        run model unit tests + VIP tests (pyuvm on cocotb) (SIM=$(SIM)); K=<pytest -k>, WAVES=1 for FST"
	@echo "make cov         run full-stack coverage regression -> build/cov/html/index.html (CODE_COV=1 for RTL code cov)"
	@echo "make waves T=x   open build/x/dump.fst in Surfer (after make test WAVES=1)"
	@echo "make formal      SymbiYosys proofs (flows/oss/formal/*.sby)"
	@echo "make synth SYNTH_TOP=x   Yosys + yosys-slang generic synthesis of one block"
	@echo "make regress     gen-check + lint + formal + test"

check-env:
	@for t in verilator slang yosys sby verible-verilog-lint $(SURFER) python3; do \
	  printf '%-22s' $$t; ($$t --version 2>/dev/null || echo "not installed") | head -1; done
	@printf '%-22s' yosys-slang; (yosys -m slang -p 'help read_slang' >/dev/null 2>&1 && echo "ok" || echo "not installed")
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
TB_SV   := $(filter-out %/ualink_pkg_probe.sv,$(shell find dv/vip/tests/tb -name '*.sv' 2>/dev/null | sort))
GEN_SV  := dv/vip/tests/tb/ualink_pkg_probe.sv

# slang elaborates every top (design, checkers, then each testbench); any warning fails.
# Verilator lints each module file as its own top (with the packages first).
lint:
	slang -q -Werror $(RTL_PKG) $(RTL_MOD) $(SVA_SV)
	@for f in $(TB_SV); do \
	  echo "slang -q -Werror --top $$(basename $$f .sv)"; \
	  slang -q -Werror --top $$(basename $$f .sv) $(RTL_PKG) $(RTL_MOD) $(SVA_SV) $(GEN_SV) $$f || exit 1; \
	done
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
	$(PY) -m pytest -q dv $(if $(K),-k '$(K)')

cov:
	bash dv/vip/cov_regress.sh 1 $(if $(filter 1,$(CODE_COV)),--rtl,)

waves:
	@test -n "$(T)" || { echo "usage: make waves T=<test build dir, e.g. station2>"; ls build/*/dump.fst 2>/dev/null; exit 1; }
	@# X11 rather than Wayland: Surfer's Wayland backend panics under WSLg (works fine through XWayland)
	WAYLAND_DISPLAY= $(SURFER) build/$(T)/dump.fst

# Generic (technology independent) synthesis of one block: relative size, and proof that it synthesizes
# without latches. SYNTH_PARAMS overrides top parameters, e.g. SYNTH_PARAMS="NUM_PORTS=2 SEC=1".
# Block level on purpose: yosys-slang flattens the hierarchy, and the RS-FEC decoder alone (pcs_rx_lane)
# takes over 10 minutes; tl_tx ~4 min, dl_tx / sec_aes256 under a minute.
SYNTH_TOP    ?=
SYNTH_PARAMS ?=
synth:
	@test -n "$(SYNTH_TOP)" || { echo "usage: make synth SYNTH_TOP=<module> [SYNTH_PARAMS=\"P=V ...\"]  (e.g. dl_tx, sec_aes256, tl_tx)"; exit 1; }
	@mkdir -p build/synth/$(SYNTH_TOP)
	SYNTH_TOP=$(SYNTH_TOP) SYNTH_PARAMS="$(SYNTH_PARAMS)" SYNTH_OUT=build/synth/$(SYNTH_TOP) \
	SYNTH_FILES="$(RTL_PKG) $(RTL_MOD)" \
	  yosys -q -l build/synth/$(SYNTH_TOP)/yosys.log -c flows/oss/yosys/synth.tcl
	@sed -n '/Chip area\|Number of cells/p' build/synth/$(SYNTH_TOP)/stat.txt | tail -3

regress: gen-check lint formal test

clean:
	rm -rf build sim_build obj_dir results.xml
