# Environment setup (all free tools)

The same steps work on **WSL Ubuntu 24.04** and on a **Linux server** (Ubuntu/Debian; on RHEL-family systems use dnf instead of apt).

## The flow

| Step | Tool | Make target |
|---|---|---|
| SV front end / lint | **slang** (full IEEE 1800-2023 elaboration of every top), Verible (style), Verilator `--lint-only -Wall` | `make lint` |
| Simulation | **Verilator 5** (FST tracing) driven by **cocotb 2** through pytest | `make test` |
| Waveforms | **Surfer** on FST files | `make test K=... WAVES=1`, then `make waves T=...` |
| Formal | **SymbiYosys** with the **yosys-slang** front end (`read_slang`), Bitwuzla | `make formal` |
| Synthesis | **Yosys + yosys-slang**, generic cells, latch check, one block at a time | `make synth SYNTH_TOP=... [SYNTH_PARAMS="..."]` |

Rough Synopsys equivalents: SpyGlass lint → slang + Verible, VCS → Verilator, Verdi → Surfer,
VC Formal → SBY, DC → Yosys (relative size only: no liberty, no timing).

Two yosys-slang rules for new `.sby` / synthesis scripts:
- `read_slang` defines no macros of its own: pass `-DFORMAL -DSYNTHESIS` for formal (what
  `read_verilog -formal` did implicitly), `-DSYNTHESIS` for synthesis. Without `FORMAL` the
  induction-strengthening asserts in the RTL drop out and k-induction fails.
- Put labelled immediate asserts in `for (genvar ...)` generate loops, not procedural `for` loops:
  every unrolled copy of a procedural loop repeats the label and Yosys aborts on the duplicate name.

## Setup script

```bash
cd vibe_ualink
bash spec/scripts/setup_oss_tools.sh     # installs into tools/ and .venv/ inside the repo
source env.sh                            # run from the repo root in every new terminal
make check-env                           # prints tool versions
```

**All dependencies live inside the repo directory**: EDA tools in `tools/`, Python in `.venv/`, and the pip cache in `tools/.pip-cache`. Nothing is written to your home directory.
These directories are ignored by .gitignore; deleting the repo directory removes the whole environment.

What the script does:
1. Installs base packages with apt: `git make curl xz-utils unzip python3-venv python3-pip`
2. Downloads the latest **OSS CAD Suite** (YosysHQ nightly build, about 1 GB unpacked):
   Verilator, slang, Yosys with the yosys-slang plugin, SymbiYosys, Bitwuzla, Icarus Verilog, GTKWave
3. Downloads **Surfer** (upstream Linux release) into `tools/surfer/`. OSS CAD Suite bundles Surfer as
   well, but its build may need a newer glibc than the host (it does on Ubuntu 24.04), so `env.sh`
   puts the upstream one first.
4. Downloads **Verible** (lint / format)
5. Creates a Python venv (`.venv`) with `cocotb`, `cocotb-bus`, `cocotb-coverage`, `pytest`, `pyyaml`, `jinja2`

To update everything, delete `tools/oss-cad-suite` (and/or `tools/surfer`, `tools/verible`) and run the script again.

## Waveforms

```bash
make test K=test_station WAVES=1       # every selected test writes build/<test>/dump.fst
make waves T=station2                  # opens build/station2/dump.fst in Surfer
```

- Each test builds and runs in its own `build/<name>/` directory, so its `dump.fst` lands there.
- FST with `--trace-structs`: packed structs appear with their fields.
- On WSL, Surfer opens through WSLg. `make waves` clears `WAYLAND_DISPLAY` so it uses X11: its
  Wayland backend panics under WSLg ("Error dispatching event loop"). Run it by hand the same way:
  `WAYLAND_DISPLAY= surfer build/<name>/dump.fst`. The native Windows build of Surfer (https://surfer-project.org)
  can also open the files directly at `\\wsl.localhost\Ubuntu-24.04\...\build\<name>\dump.fst`.
- GTKWave (in OSS CAD Suite) reads the same files: `gtkwave build/<name>/dump.fst`.

## Using a server

- Run regressions on the server (`make regress -j`); develop and view waveforms locally in WSL.
- No GUI is needed on the server: copy waveform files back and open them in Surfer.
