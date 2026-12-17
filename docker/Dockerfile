FROM ubuntu:24.04
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y sudo git make curl xz-utils python3 python3-venv python3-pip \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /opt/vibe_ualink
COPY requirements.txt scripts/setup_oss_tools.sh ./
RUN mkdir scripts && mv setup_oss_tools.sh scripts/ && bash scripts/setup_oss_tools.sh /opt/eda \
    && echo 'source /opt/eda/env.sh' >> /etc/bash.bashrc
WORKDIR /work
