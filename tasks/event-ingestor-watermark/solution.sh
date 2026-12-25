#!/usr/bin/env bash
set -euo pipefail

cat << 'EOF' > stream_ingest/dedup.py
import asyncio


class AsyncDeduplicator:
    """Concurrency-safe async event_id deduplicator."""

    def __init__(self, io_delay_sec: float = 0.0005) -> None:
        self._committed: set[str] = set()
        self._in_flight: dict[str, asyncio.Event] = {}
        self._io_delay_sec = io_delay_sec

    async def check_and_mark(self, event_id: str) -> bool:
        if event_id in self._committed:
            return False

        pending = self._in_flight.get(event_id)
        if pending is not None:
            await pending.wait()
            return False

        gate = asyncio.Event()
        self._in_flight[event_id] = gate
        try:
            await asyncio.sleep(self._io_delay_sec)
            self._committed.add(event_id)
            return True
        finally:
            gate.set()
            self._in_flight.pop(event_id, None)
EOF

cat << 'EOF' > stream_ingest/aggregator.py
from dataclasses import dataclass, field
import math


def linear_percentile(sorted_vals: list[float], q: float) -> float:
    n = len(sorted_vals)
    if n == 1:
        return sorted_vals[0]
    idx = (n - 1) * q
    lo = int(math.floor(idx))
    hi = int(math.ceil(idx))
    frac = idx - lo
    return sorted_vals[lo] + frac * (sorted_vals[hi] - sorted_vals[lo])


@dataclass
class WindowBucket:
    window_start_ms: int
    window_end_ms: int
    service: str
    latencies: list[float] = field(default_factory=list)
    error_count: int = 0


class TumblingWindowAggregator:
    def __init__(self, window_size_ms: int = 60000) -> None:
        self.window_size_ms = window_size_ms
        self._open_windows: dict[tuple[int, str], WindowBucket] = {}
        self._emitted: list[dict] = []
        self.peak_open_windows: int = 0

    @property
    def open_window_count(self) -> int:
        return len(self._open_windows)

    def add_event(self, service: str, event_ts_ms: int, latency_ms: float, status_code: int) -> None:
        w_start = (event_ts_ms // self.window_size_ms) * self.window_size_ms
        w_end = w_start + self.window_size_ms
        key = (w_start, service)
        bucket = self._open_windows.get(key)
        if bucket is None:
            bucket = WindowBucket(window_start_ms=w_start, window_end_ms=w_end, service=service)
            self._open_windows[key] = bucket
            if len(self._open_windows) > self.peak_open_windows:
                self.peak_open_windows = len(self._open_windows)

        bucket.latencies.append(float(latency_ms))
        if status_code >= 500:
            bucket.error_count += 1

    def advance_watermark(self, watermark_ms: float) -> None:
        to_close = [
            key
            for key, bucket in self._open_windows.items()
            if bucket.window_end_ms <= watermark_ms
        ]
        for key in sorted(to_close):
            bucket = self._open_windows.pop(key)
            vals = sorted(bucket.latencies)
            n = len(vals)
            self._emitted.append(
                {
                    "window_start_ms": bucket.window_start_ms,
                    "window_end_ms": bucket.window_end_ms,
                    "service": bucket.service,
                    "count": n,
                    "error_count": bucket.error_count,
                    "p50_ms": round(linear_percentile(vals, 0.50), 4),
                    "p95_ms": round(linear_percentile(vals, 0.95), 4),
                    "p99_ms": round(linear_percentile(vals, 0.99), 4),
                }
            )

    def finalized_windows(self) -> list[dict]:
        return sorted(self._emitted, key=lambda x: (x["window_start_ms"], x["service"]))
EOF

cat << 'EOF' > stream_ingest/engine.py
from __future__ import annotations

import asyncio
import heapq
import json
import math
from pathlib import Path

from stream_ingest.aggregator import TumblingWindowAggregator
from stream_ingest.dedup import AsyncDeduplicator


def parse_record(raw_line: str) -> dict | None:
    try:
        obj = json.loads(raw_line)
    except json.JSONDecodeError:
        return None
    if not isinstance(obj, dict):
        return None

    event_id = obj.get("event_id")
    service = obj.get("service")
    event_ts = obj.get("event_ts_ms")
    latency = obj.get("latency_ms")
    status = obj.get("status_code")

    if not isinstance(event_id, str) or not event_id:
        return None
    if not isinstance(service, str) or not service:
        return None
    if isinstance(event_ts, bool) or not isinstance(event_ts, int) or event_ts < 0:
        return None
    if isinstance(latency, bool) or not isinstance(latency, (int, float)):
        return None
    if not math.isfinite(float(latency)) or float(latency) < 0.0:
        return None
    if isinstance(status, bool) or not isinstance(status, int) or not (100 <= status <= 599):
        return None

    return {
        "event_id": event_id,
        "service": service,
        "event_ts_ms": event_ts,
        "latency_ms": float(latency),
        "status_code": status,
    }


class _PartitionStream:
    def __init__(self, index: int, path: Path) -> None:
        self.index = index
        self.name = path.name
        self._lines = [ln.strip() for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
        self._cursor = 0
        self.eof = False
        self.max_ts: float = float("-inf")

    def next_valid(self, dead_letters: list[dict]) -> tuple[dict | None, int]:
        malformed_count = 0
        while self._cursor < len(self._lines):
            raw = self._lines[self._cursor]
            self._cursor += 1
            rec = parse_record(raw)
            if rec is None:
                malformed_count += 1
                dead_letters.append(
                    {"reason": "MALFORMED_RECORD", "partition": self.name, "raw_line": raw}
                )
                continue
            return rec, malformed_count
        self.eof = True
        return None, malformed_count


def _compute_watermark(streams: list[_PartitionStream], max_lateness_ms: int) -> float:
    active = [s for s in streams if not s.eof]
    if not active:
        return float("inf")
    if any(s.max_ts == float("-inf") for s in active):
        return float("-inf")
    return min(s.max_ts for s in active) - float(max_lateness_ms)


async def run_ingestion(
    input_dir: Path,
    output_dir: Path,
    window_size_ms: int = 60000,
    max_lateness_ms: int = 15000,
) -> dict:
    partition_files = sorted(input_dir.glob("partition_*.jsonl"))
    streams = [_PartitionStream(idx, pf) for idx, pf in enumerate(partition_files)]

    dedup = AsyncDeduplicator()
    agg = TumblingWindowAggregator(window_size_ms=window_size_ms)

    dead_letters: list[dict] = []
    accepted = 0
    duplicates = 0
    late_dropped = 0
    malformed = 0

    heap: list[tuple[int, int, int, dict]] = []
    tie_seq = 0
    for st in streams:
        rec, bad = st.next_valid(dead_letters)
        malformed += bad
        if rec is not None:
            heapq.heappush(heap, (rec["event_ts_ms"], st.index, tie_seq, rec))
            tie_seq += 1

    staged_batch: list[tuple[dict, float]] = []

    async def flush_batch(batch: list[tuple[dict, float]]) -> None:
        nonlocal accepted, duplicates, late_dropped
        if not batch:
            return
        unique_flags = await asyncio.gather(
            *(dedup.check_and_mark(item[0]["event_id"]) for item in batch)
        )
        for (rec, wm), is_first in zip(batch, unique_flags):
            if math.isfinite(wm):
                agg.advance_watermark(wm)
            if not is_first:
                duplicates += 1
                continue
            ts = rec["event_ts_ms"]
            w_end = ((ts // window_size_ms) * window_size_ms) + window_size_ms
            if w_end <= wm:
                late_dropped += 1
                dead_letters.append(
                    {
                        "reason": "LATE_EVENT",
                        "event_id": rec["event_id"],
                        "service": rec["service"],
                        "event_ts_ms": ts,
                        "watermark_ms": int(wm),
                    }
                )
                continue
            agg.add_event(rec["service"], ts, rec["latency_ms"], rec["status_code"])
            accepted += 1

    while heap:
        ts, p_idx, _, rec = heapq.heappop(heap)
        st = streams[p_idx]
        if ts > st.max_ts:
            st.max_ts = float(ts)

        wm = _compute_watermark(streams, max_lateness_ms)
        staged_batch.append((rec, wm))

        next_rec, bad = st.next_valid(dead_letters)
        malformed += bad
        if next_rec is not None:
            heapq.heappush(heap, (next_rec["event_ts_ms"], st.index, tie_seq, next_rec))
            tie_seq += 1

        if len(staged_batch) >= 16:
            await flush_batch(staged_batch)
            staged_batch = []

    if staged_batch:
        await flush_batch(staged_batch)

    agg.advance_watermark(float("inf"))

    output_dir.mkdir(parents=True, exist_ok=True)
    windows = agg.finalized_windows()
    (output_dir / "windows.json").write_text(json.dumps(windows, indent=2) + "\n", encoding="utf-8")
    with (output_dir / "dead_letter.jsonl").open("w", encoding="utf-8") as fp:
        for item in dead_letters:
            fp.write(json.dumps(item) + "\n")

    summary = {
        "partitions_processed": len(partition_files),
        "accepted_events": accepted,
        "duplicates_dropped": duplicates,
        "late_events_dropped": late_dropped,
        "malformed_records": malformed,
        "windows_emitted": len(windows),
        "peak_open_windows": agg.peak_open_windows,
        "open_windows_at_end": agg.open_window_count,
    }
    (output_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary
EOF

PY_BIN="${VERITERM_PYTHON:-python3}"
"$PY_BIN" -m stream_ingest.cli --input-dir ./data --output-dir ./output --window-ms 60000 --max-lateness-ms 15000
