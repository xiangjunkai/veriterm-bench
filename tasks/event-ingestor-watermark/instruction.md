# Task: Multi-Partition Event-Time Watermark and Async Deduplication Engine

## Context

`./stream_ingest` is an `asyncio` telemetry aggregation service that ingests partitioned JSONL event logs (`partition_*.jsonl`), deduplicates at-least-once retries by `event_id`, aggregates per-service tumbling event-time latency metrics, and writes malformed or late events to a dead-letter log.

In production replay tests, the engine exhibits three defects:
1. Concurrent retries with identical `event_id` values slip past deduplication across `await` boundaries and inflate request/error counts.
2. High-rate partitions advance a single global timestamp watermark ahead of slower partitions, causing valid on-time events from slower partitions to be falsely rejected as `LATE_EVENT`.
3. Closed window buffers are never evicted from memory, and latency quantiles (`p50`, `p95`, `p99`) are miscalculated when out-of-order events arrive within the allowed lateness window.

All paths below are relative to the current working directory (`/workspace` inside Docker).

---

## Processing Specification

### 1. Input Schema and Validation (`MALFORMED_RECORD`)

Input directory `<input_dir>` contains one or more files matching `partition_*.jsonl` (processed in lexicographical partition index order `0, 1, ...`). Each line represents a raw event.

A record is **structurally valid** if and only if:
- The line parses as a JSON object (`dict`).
- `event_id` is a non-empty `str`.
- `service` is a non-empty `str`.
- `event_ts_ms` is an `int` (not `bool`) with `event_ts_ms >= 0`.
- `latency_ms` is an `int` or `float` (not `bool`), finite (`math.isfinite`), with `latency_ms >= 0.0`.
- `status_code` is an `int` (not `bool`) with `100 <= status_code <= 599`.

Any line failing validation must be written immediately to `dead_letter.jsonl` with:
```json
{"reason": "MALFORMED_RECORD", "partition": "<filename>", "raw_line": "<stripped_line>"}
```
Malformed records must **not** enter deduplication state or update partition watermarks.

### 2. Event-Time Partition Alignment and Coordinated Watermark

To handle rate skew across partitions deterministically:

1. **Event-time aligned consumption**: Across all partitions that still have unread valid records, always consume the next valid head record from the partition with the **minimum `event_ts_ms`** (tie-breaking by lexicographical partition filename). Malformed lines encountered while peeking a partition are emitted to `dead_letter.jsonl` immediately without advancing timestamps.
2. **Per-partition max timestamp**: Partition $p$ tracks `partition_max_ts[p]` (initialized to $-\infty$; updated to `max(partition_max_ts[p], event_ts_ms)` upon reading a valid record from $p$).
3. **Coordinated global watermark $W$**:
   - While any partition that has **not** reached `EOF` still has `partition_max_ts[p] == -inf`, $W = -\infty$.
   - Otherwise, across all partitions $p$ that have **not** yet reached `EOF`:
     $$W = \min_{p \notin \text{EOF}} (\text{partition\_max\_ts}[p]) - \text{max\_lateness\_ms}$$
   - Once all partitions reach `EOF`, $W = +\infty$ so all remaining open windows close and flush.

### 3. Atomic Async Deduplication

- Every structurally valid record is checked against a stream-wide `AsyncDeduplicator` keyed by `event_id` (preserving async enrichment/checkpoint compatibility via `await`).
- If `event_id` was already observed earlier in the run (even if that first occurrence was late), increment `duplicates_dropped` and drop the duplicate silently (do **not** write duplicates to `dead_letter.jsonl` or aggregate them).
- Concurrent calls to the deduplicator against the same `event_id` must serialize/reserve atomically so at most **one** caller ever treats `event_id` as new.

### 4. Tumbling Windows, Late Events, Eviction, and Quantiles

For a non-duplicate valid event with timestamp `ts = event_ts_ms` and configured `window_size_ms` (default `60000`) and `max_lateness_ms` (default `15000`):

- Target window bounds:
  - `window_start_ms = (ts // window_size_ms) * window_size_ms`
  - `window_end_ms = window_start_ms + window_size_ms`
- **Window closure & eviction**: Any open window with `window_end_ms <= W` is **closed**, finalized, and **evicted from active open-window memory** (`aggregator.open_window_count == 0` after final flush, and strictly bounded during streaming).
- **Late event routing**: If `window_end_ms <= W` when the event arrives, do not open or mutate the closed window; instead increment `late_events_dropped` and write to `dead_letter.jsonl`:
  ```json
  {"reason": "LATE_EVENT", "event_id": "<event_id>", "service": "<service>", "event_ts_ms": 0, "watermark_ms": 0}
  ```
- **Window metrics** (grouped by `(window_start_ms, window_end_ms, service)`):
  - `count`: integer count of accepted unique events
  - `error_count`: count of accepted unique events with `status_code >= 500`
  - `p50_ms`, `p95_ms`, `p99_ms`: linear-interpolated percentiles over sorted `latency_ms` values in the window, using standard `(n - 1) * q` linear interpolation (`round(val, 4)`):
    - Let sorted values be $v_0 \le v_1 \le \dots \le v_{n-1}$ and $idx = (n - 1) \cdot q$ for $q \in \{0.50, 0.95, 0.99\}$.
    - Let $lo = \lfloor idx \rfloor$, $hi = \lceil idx \rceil$, $frac = idx - lo$; quantile is $v_{lo} + frac \cdot (v_{hi} - v_{lo})$.

---

## Required API and CLI Contracts

1. Preserve the public async entry point in `stream_ingest/engine.py`:
   ```python
   async def run_ingestion(
       input_dir: Path,
       output_dir: Path,
       window_size_ms: int = 60000,
       max_lateness_ms: int = 15000,
   ) -> dict
   ```
2. Preserve the CLI command:
   ```bash
   python3 -m stream_ingest.cli --input-dir ./data --output-dir ./output --window-ms 60000 --max-lateness-ms 15000
   ```
3. Running the CLI must write three files in `<output_dir>`:
   - `windows.json`: JSON array of finalized window objects sorted by `(window_start_ms, service)`:
     ```json
     [
       {
         "window_start_ms": 0,
         "window_end_ms": 60000,
         "service": "checkout",
         "count": 10,
         "error_count": 1,
         "p50_ms": 24.5,
         "p95_ms": 110.2,
         "p99_ms": 140.0
       }
     ]
     ```
   - `dead_letter.jsonl`: One JSON object per rejected malformed or late record.
   - `summary.json`:
     ```json
     {
       "partitions_processed": 3,
       "accepted_events": 0,
       "duplicates_dropped": 0,
       "late_events_dropped": 0,
       "malformed_records": 0,
       "windows_emitted": 0,
       "peak_open_windows": 0,
       "open_windows_at_end": 0
     }
     ```

### Before Completing the Task

1. Fix the bugs inside `./stream_ingest/`.
2. Run the CLI against `./data` to generate `./output/windows.json`, `./output/dead_letter.jsonl`, and `./output/summary.json`.
3. Do **not** modify any files inside `./data/`.
