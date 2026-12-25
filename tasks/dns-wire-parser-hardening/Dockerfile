FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive
ENV ASAN_OPTIONS=detect_leaks=0

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    clang \
    llvm \
    python3 \
    python3-pytest \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /workspace
COPY workspace/ /workspace/

RUN make clean && make
