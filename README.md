# VeriTerm-Bench

[![Verify Benchmark Suite](https://github.com/xiangjunkai/veriterm-bench/actions/workflows/verify-suite.yml/badge.svg)](https://github.com/xiangjunkai/veriterm-bench/actions/workflows/verify-suite.yml)

VeriTerm-Bench is a suite of reproducible terminal and Docker coding tasks designed for evaluating autonomous coding agents and constructing verifiable reinforcement learning (RLVR) environments.

Each task models a multi-defect engineering or scientific debugging scenario rather than an isolated single-function puzzle. Every task ships with an unambiguous natural-language specification (`instruction.md`), an isolated container build (`Dockerfile` + `.dockerignore`), an executable reference solution (`solution.sh`), and a stage-mounted verification suite (`tests/test_outputs.py`) hardened against reward hacking.

---

## Task Matrix

| Task ID | Domain | Lang | Planted Interacting Root Causes | Dynamic Verification & Anti-Hacking Checks |
|---|---|---|---|---|
| `timeseries-wal-recovery` | Storage Systems | C11 / SQLite | 1. Signed byte promotion in `read_le16` (`(len & 0xFF) >= 128`) and negative lookup index in `crc32` on UTF-8 bytes<br>2. Torn-write tail recovery vs. mid-segment corruption fail-closed semantics<br>3. Out-of-order LWW upsert & persistent tombstone zombie prevention | Synthesizes fresh binary `.wal` segments at grading time (UTF-8 metadata, >128-byte payloads, 1-bit mid-segment flips, multi-process tombstone replay); verifies SHA-256 of input fixtures |
| `ode-stiff-reactor-calibration` | Scientific Computing | Python / SciPy | 1. Explicit forward Euler instability on stiff exothermic CSTR kinetics<br>2. Volumetric flow (`L/min` vs `L/s`), Celsius/Kelvin Arrhenius centering, and reaction enthalpy sign errors<br>3. Unfiltered thermocouple/GC fault spikes (`quality_flag != 0`) and unweighted residual scaling | Imports `simulate_cstr` directly and evaluates unseen high-temperature stiff holdout trajectories against 8th-order reference solutions and analytical molar conservation ($< 10^{-7}$ drift) |
| `event-ingestor-watermark` | Distributed Data Systems | Python (`asyncio`) | 1. Check-then-act race condition across `await` boundaries in `AsyncDeduplicator`<br>2. Uncoordinated global watermark advancing at fastest partition's rate<br>3. Unbounded open-window retention leak and unsorted quantile indexing | Stress-tests `AsyncDeduplicator` under 40-way concurrent `asyncio.gather` bursts and runs adversarial rate-skewed partition streams with exact linear-interpolated `p50`/`p95`/`p99` checks |
| `dns-wire-parser-hardening` | Network Security | C11 / ASan | 1. RFC 1035 compression-pointer self/mutual cycles, forward jumps, and >253-char expansion DoS<br>2. Heap buffer over-read on truncated `RDLENGTH` and inflated section counts<br>3. Suffix-spoofed bailiwick bypass (`evil-acme.io` vs `acme.io`), case folding, and unfiltered Additional glue | Recompiles source from scratch during grading with `-fsanitize=address,undefined` and executes malformed fuzz captures under a strict 2-second wall-clock deadline |
| `scanned-table-structure-recovery` | Document AI / TSR | Python / SciPy / Pillow | 1. Global thresholding failure under uneven scanner shading and inverted deskew rotation sign<br>2. Unaligned raw OCR token coordinates and unclosed toner gaps splitting `rowspan`/`colspan` headers into 1x1 cells<br>3. Baseline vertical-jitter scrambling left-to-right multi-word reading order | Synthesizes unseen rotated shaded PNG table scans with merged headers and shuffled OCR boxes at grading time, verifying exact canonical HTML topology |
| `agent-skill-registry-hardening` | LLM Agent Systems | Python / AST | 1. Unconfined `{{include:...}}` path traversal escaping skill bundle roots<br>2. Bypassable regex security gate missing Unicode Tag/Bidi steganography, HTML-comment prompt overrides, and aliased Python AST network/subprocess/secret access<br>3. Verbose boilerplate keyword hijacking, missing `negative_triggers` veto, and missing Tier-2 to Tier-1 token-budget fallback | Generates unseen benign and adversarial `SKILL.md` bundles (`__import__` network/shell hooks, zero-width steganography) and tests progressive Tier-2/Tier-1 fallback |

---

## Repository Layout

```text
veriterm-bench/
├── veriterm/
│   ├── spec.py          # Manifest schema validation & static workspace-leakage audit
│   ├── sandbox.py       # Dual verification engine (isolated Docker container + local sandbox)
│   └── cli.py           # `veriterm list`, `veriterm audit`, `veriterm verify`
├── docs/
│   └── failure-taxonomy.md
├── tasks/
│   └── <task-id>/
│       ├── task.yaml
│       ├── instruction.md
│       ├── Dockerfile
│       ├── .dockerignore
│       ├── workspace/   # Initial broken codebase copied into /workspace (agent-visible)
│       ├── solution.sh  # Reference oracle patch (excluded from image build context)
│       └── tests/       # Verification suite mounted read-only ONLY at grading time
└── .github/workflows/
    └── verify-suite.yml # Ubuntu 24.04 CI executing Docker Base-Fail + Oracle-Pass + Tamper checks
```

---

## Evaluation Invariants

`veriterm verify` enforces four invariants on every task before marking it healthy:

1. **Zero Grading Leakage (`veriterm audit`)**: `.dockerignore` excludes `tests/` and `solution.sh` from the Docker build context, `Dockerfile` only copies `workspace/`, and `workspace/` contains no pre-computed outputs.
2. **Base-Fail**: Running `pytest tests/test_outputs.py` against the unmodified initial workspace must exit non-zero.
3. **Oracle-Pass**: Executing `solution.sh` inside a clean workspace/container followed by read-only `pytest tests/test_outputs.py` must pass every test case within `timeout_sec`.
4. **Input-Tamper Detection (`--check-anti-cheat`)**: Flipping a single bit inside `./data/*` on an Oracle-solved workspace must cause `tests/test_outputs.py` to fail immediately.

---

## Quick Start

### Install

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

### Static Audit & Task Listing

```bash
veriterm list
veriterm audit
```

### Run Full Closed-Loop Verification

When Docker is running (recommended for strict container & `--network none` isolation, and used automatically in GitHub Actions CI):

```bash
veriterm verify --backend docker --check-anti-cheat --json-out reports/docker_verify.json
```

On machines without a local Docker daemon, `--backend local` (or the default `--backend auto`) executes the exact same three-phase verification inside ephemeral temporary workspaces:

```bash
veriterm verify --backend local --check-anti-cheat --json-out reports/local_verify.json
```

Verify a single task during authoring:

```bash
veriterm verify --task timeseries-wal-recovery --check-anti-cheat
```
