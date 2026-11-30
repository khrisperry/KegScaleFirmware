# Linux/GCC environment for the host regression suites that only build on
# Linux (ld --wrap, GCC warning set). Matches GitHub Actions ubuntu-latest.
# Used by tools/run_all_tests.py on macOS; build happens automatically.
FROM ubuntu:24.04
RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      build-essential cmake python3 git ca-certificates \
      libmbedtls-dev libcjson-dev nodejs \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /src
