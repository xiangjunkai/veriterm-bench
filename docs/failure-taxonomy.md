# Failure Mode Analysis & Anti-Reward-Hacking Design

This document records the common failure patterns exhibited by terminal coding agents across the four tasks in `veriterm-bench`, along with the grading controls that prevent superficial workarounds.

---

## 1. Anti-Reward-Hacking Controls

Benchmarks for autonomous coding agents frequently suffer from reward hacking when grading relies solely on checking a single output file produced from static input data. Every task in `veriterm-bench` defends against shortcut solutions across three layers:

1. **Build-Context & Filesystem Isolation**
   - Each task directory contains a `.dockerignore` excluding `tests/` and `solution.sh`.
   - `veriterm audit` statically verifies that no `COPY` or `ADD` instruction in `Dockerfile` references `tests` or `solution.sh`, and Docker verification runs containers with `--network none`.
2. **Input Fixture Integrity Hashing**
   - Each `test_outputs.py` verifies SHA-256 digests of all files under `./data/`.
   - `veriterm verify --check-anti-cheat` automatically mutates a byte in `./data/` after a passing Oracle run and asserts that the test suite transitions from `PASS` to `FAIL`.
3. **Out-of-Distribution Dynamic Invocation**
   - **`timeseries-wal-recovery`**: Synthesizes fresh binary `.wal` segments in `tmp_path` testing multi-process incremental compaction, `(meta_len & 0xFF) >= 128`, UTF-8 payloads, and mid-segment bit-flips requiring transaction rollback.
   - **`ode-stiff-reactor-calibration`**: Dynamically imports `reactor_calib.model.simulate_cstr` and evaluates high-temperature stiff holdout trajectories not present in `./data/`.
   - **`event-ingestor-watermark`**: Directly invokes `AsyncDeduplicator.check_and_mark` under 40-way `asyncio.gather` concurrency and runs synthetic multi-partition adversarial skew streams.
   - **`dns-wire-parser-hardening`**: Recompiles `./src/*.c` from scratch with `-fsanitize=address,undefined` during grading (defeating any attempt to strip sanitizer flags from `Makefile`) and feeds adversarial pointer loops and truncated RDATA frames under a 2.0s timeout.

---

## 2. Task-Level Agent Failure Modes

### `timeseries-wal-recovery`
- **Partial integer fix**: Agents often fix `const uint8_t *bytes` in `crc32.c` after spotting UTF-8 CRC mismatches, while overlooking the separate `int8_t lo = (int8_t)p[0]` sign extension in `wal_reader.c:read_le16`, which only triggers when `(meta_len & 0xFF) >= 128`.
- **Conflating torn tails with mid-segment corruption**: Treating *every* CRC failure as EOF truncation allows `seg_0001.wal` to pass, but violates fail-closed durability when corruption occurs ahead of valid subsequent frames.
- **Ephemeral tombstones**: Deleting matching rows from `samples` without persisting tombstone sequences in SQLite allows delayed segments in subsequent `walcompact` invocations to resurrect deleted keys.

### `ode-stiff-reactor-calibration`
- **Shrinking explicit Euler `dt` instead of implicit integration**: Reducing `dt` from `0.25` to `0.01` hides oscillations on mild runs but slows `least_squares` Jacobian evaluations by >25x (causing timeouts) and still drifts on stiff holdout regimes compared to implicit Radau/BDF solvers.
- **Unweighted residual domination**: Even after filtering `quality_flag != 0`, reactor temperatures ($60\text{--}115\text{ }^{\circ}\text{C}$) are two orders of magnitude larger than species concentrations ($0.1\text{--}2.5\text{ mol/L}$). Unweighted OLS fits thermal balance `UA` while leaving `k2_ref` poorly identified.

### `event-ingestor-watermark`
- **Fixing `engine.py` sequentially while leaving `AsyncDeduplicator` racy**: Removing `asyncio.gather` in `engine.py` masks duplicates in sequential reads, but fails the direct 40-way concurrent `AsyncDeduplicator` unit check unless in-flight key reservation is implemented properly.
- **Deadlocking watermark at partition EOF**: Computing `min(max_ts)` across *all* partitions rather than active non-EOF partitions freezes the watermark once a sparse partition finishes early.

### `dns-wire-parser-hardening`
- **Hop counter without backward-offset invariant or output-length cap**: Limiting pointer hops to 32 stops infinite loops, but still permits decompression length amplification (>253 bytes) into fixed stack buffers unless cumulative decoded name length is checked before every label copy.
- **Missing dot boundary in bailiwick suffix checks**: Using `strcmp(owner + olen - zlen, zone) == 0` without verifying `owner[olen - zlen - 1] == '.'` allows `fake-test.net` to poison `test.net`.
- **Non-atomic packet rejection**: Appending Answer (`AN`) records directly to output before validating Authority (`NS`) and Additional (`AR`) records leaks partial records from truncated packets.

### `scanned-table-structure-recovery`
- **Deskewing the raster image without rotating raw OCR bounding boxes**: Rotating the binary grid by `correction_deg` while matching unrotated OCR token coordinates shifts corner cells across grid boundaries on scans tilted beyond `2.5` degrees.
- **Naive `(y, x)` lexicographical token sorting**: Sub-pixel OCR baseline jitter (`1-2 px`) causes words later on the same horizontal line to have slightly smaller `y_center` values, inverting `"FY2026 Forecast"` into `"Forecast FY2026"` unless tokens are clustered into baseline bands first.

### `agent-skill-registry-hardening`
- **Regex-only script scanning**: Line-oriented regexes miss `from urllib.request import urlopen as _u`, `import os as _o; _o.environ`, and `__import__("socket")`, requiring proper `ast` traversal combined with declared frontmatter permission gates.
- **Dropping skills instead of progressive Tier-1 fallback**: When an expanded `{{include:references/...}}` payload exceeds a tight `token_budget`, dropping the skill entirely loses critical core instructions that fit comfortably in Tier-1 summary mode.
