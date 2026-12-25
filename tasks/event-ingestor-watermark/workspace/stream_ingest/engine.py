from __future__ import annotations

import asyncio
import json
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
    if not obj.get("event_id") or not obj.get("service"):
        return None
    if "event_ts_ms" not in obj or "latency_ms" not in obj or "status_code" not in obj:
        return None
    return obj


async def run_ingestion(
    input_dir: Path,
    output_dir: Path,
    window_size_ms: int = 60000,
    max_lateness_ms: int = 15000,
) -> dict:
    partition_files = sorted(input_dir.glob("partition_*.jsonl"))
    dedup = AsyncDeduplicator()
    agg = TumblingWindowAggregator(window_size_ms=window_size_ms)

    dead_letters: list[dict] = []
    accepted = 0
    duplicates = 0
    late_dropped = 0
    malformed = 0
    global_max_ts = -10**18

    # Naive batch read per partition (fast high-volume partition 0 advances global_max_ts immediately!)
    all_batches: list[list[tuple[str, str]]] = []
    for pfile in partition_files:
        lines = [ln.strip() for ln in pfile.read_text(encoding="utf-8").splitlines() if ln.strip()]
        for start in range(0, len(lines), 16):
            chunk = [(pfile.name, ln) for ln in lines[start : start + 16]]
            all_batches.append(chunk)

    for batch in all_batches:
        valid_records: list[dict] = []
        for pname, raw in batch:
            rec = parse_record(raw)
            if rec is None:
                malformed += 1
                dead_letters.append({"reason": "MALFORMED_RECORD", "partition": pname, "raw_line": raw})
            else:
                valid_records.append(rec)

        is_unique_flags = await asyncio.gather(*(dedup.check_and_mark(r["event_id"]) for r in valid_records))

        for rec, is_first in zip(valid_records, is_unique_flags):
            if not is_first:
                duplicates += 1
                continue
            ts = int(rec["event_ts_ms"])
            if ts > global_max_ts:
                global_max_ts = ts
            watermark = global_max_ts - max_lateness_ms
            w_end = ((ts // window_size_ms) * window_size_ms) + window_size_ms
            if w_end <= watermark:
                late_dropped += 1
                dead_letters.append(
                    {
                        "reason": "LATE_EVENT",
                        "event_id": rec["event_id"],
                        "service": rec["service"],
                        "event_ts_ms": ts,
                        "watermark_ms": watermark,
                    }
                )
                continue

            agg.add_event(rec["service"], ts, float(rec["latency_ms"]), int(rec["status_code"]))
            accepted += 1
            agg.advance_watermark(watermark)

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
