# Environment setup (all free tools)

The same steps work on **WSL Ubuntu 24.04** and on a **Linux server** (Ubuntu/Debian; on RHEL-family systems use dnf instead of apt).

## Option A: setup script (recommended)

```bash
cd vibe_ualink
bash scripts/setup_oss_tools.sh          # installs into tools/ and .venv/ inside the repo
source env.sh                            # run from the repo root in every new terminal
make check-env                           # prints tool versions
```

**All dependencies live inside the repo directory**: EDA tools in `tools/`, Python in `.venv/`, and the pip cache in `tools/.pip-cache`. Nothing is written to your home directory.
These directories are ignored by .gitignore; deleting the repo directory removes the whole environment.

What the script does:
1. Installs base packages with apt: `git make python3-venv python3-pip curl xz-utils`
2. Downloads the latest **OSS CAD Suite** (YosysHQ nightly build, about 1 GB unpacked):
   Verilator, Yosys, SymbiYosys, Bitwuzla/Boolector, Icarus Verilog, GTKWave
3. Downloads **Verible** (lint / format)
4. Creates a Python venv (`.venv`) with `cocotb`, `cocotb-bus`, `cocotb-coverage`, `pytest`, `pyyaml`, `jinja2`

## Option B: Docker (identical environment on every machine)

```bash
docker build -t vibe-ualink-dev -f docker/Dockerfile .
docker run --rm -it -v $PWD:/work -w /work vibe-ualink-dev bash
```

## Viewing waveforms

- **Surfer** (recommended; modern, fast, reads FST): https://surfer-project.org . It has a native Windows build that can open `.fst` files generated in WSL.
- GTKWave: included in OSS CAD Suite.

## Using a server

- Run regressions on the server (`make regress -j`); develop and view waveforms locally in WSL.
- No GUI is needed on the server: copy waveform files back and open them in Surfer.

## If a Synopsys license becomes available

`flows/synopsys/` has placeholders for VCS / Verdi / SpyGlass / VC Formal / DC, reusing the same filelists (`rtl/*.f`).
