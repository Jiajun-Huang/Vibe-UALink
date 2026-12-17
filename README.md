# vibe_ualink

A SystemVerilog implementation of the UALink Common Specification Rev 2.0: UPLI + Transaction Layer + switch, extended step by step to RAS, security and collectives.

- Implementation plan, language and tool choices: [docs/PLAN.md](docs/PLAN.md)
- Environment setup (all free tools): [docs/ENV_SETUP.md](docs/ENV_SETUP.md)

## Layout

```
rtl/        synthesizable SystemVerilog (common / upli / tl / switch / ras / sec / inc)
spec/yaml/  signal tables and field layouts extracted from the spec (single source of truth for code generation)
dv/         verification: model (Python reference model) / cocotb / sva / uvm (reserved for VCS)
flows/      oss (verilator / lint / formal / yosys) and synopsys (vcs / verdi / spyglass / vcformal / dc)
scripts/    environment setup, code generation
docker/     reproducible development image
docs/       plan, design notes and spec notes
```

## Quick start

```bash
bash scripts/setup_oss_tools.sh     # installs tools into tools/ and .venv/ inside the repo
source env.sh                       # once per new terminal
make regress                        # generated-file check + lint + formal + all tests
```

## Changing a field definition

1. Edit `spec/yaml/*.yaml` (the single source of truth).
2. `make gen` regenerates `rtl/common/ualink_pkg.sv`, `dv/model/ualink/_gen.py` and `dv/cocotb/gen/ualink_pkg_probe.sv`.
3. `make regress`: its cocotb cross-check verifies that the SV structs and the Python codecs agree bit for bit.

> The spec PDF is copyrighted and is not committed. Keep a local copy in `spec/pdf/` (ignored by .gitignore).
