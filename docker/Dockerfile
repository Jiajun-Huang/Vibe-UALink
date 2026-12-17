# Usage (from the repo root):
#   docker build -t vibe-ualink-dev -f docker/Dockerfile .
#   docker run --rm -it -v $PWD:/work -w /work vibe-ualink-dev bash
# Tools are installed in the image under /opt/vibe_ualink/{tools,.venv}, separate from the mounted sources.
FROM ubuntu:24.04
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y sudo git make curl xz-utils python3 python3-venv python3-pip \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /opt/vibe_ualink
COPY requirements.txt ./
COPY scripts/setup_oss_tools.sh scripts/
RUN bash scripts/setup_oss_tools.sh /opt/vibe_ualink/tools && rm -rf /opt/vibe_ualink/tools/.pip-cache
ENV PATH="/opt/vibe_ualink/tools/verible/bin:/opt/vibe_ualink/tools/oss-cad-suite/bin:/opt/vibe_ualink/.venv/bin:${PATH}" \
    PYTHONPATH="/work/dv/model"
WORKDIR /work
