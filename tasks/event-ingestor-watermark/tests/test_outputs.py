import asyncio
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import sys

WORKSPACE = Path(os.environ.get("VERITERM_WORKSPACE", "/workspace"))
DATA_DIR = WORKSPACE / "data"
OUTPUT_DIR = WORKSPACE / "output"

EXPECTED_DATA_SHA256 = {
    "partition_0.jsonl": "7fa82dc0ab0deabb336662c74a213bf8a3101ea5cdf9ebe393ace47c897cb634",
    "partition_1.jsonl": "1f9b6d348126527d2fbeeefc834d39b8c270791b436d1e84101a679e19a51063",
    "partition_2.jsonl": "6a45eb730133d13988a7c3b9d47dc1f41f6a08798bd89f8454aed1c6a20daca0",
}


def _import_workspace_pkg():
    if str(WORKSPACE) not in sys.path:
        sys.path.insert(0, str(WORKSPACE))
    for mod_name in list(sys.modules):
        if mod_name == "stream_ingest" or mod_name.startswith("stream_ingest."):
            del sys.modules[mod_name]
    import stream_ingest.dedup as dedup_mod
    import stream_ingest.engine as engine_mod

    return dedup_mod, engine_mod


def test_input_partitions_unmodified():
    for fname, expected in EXPECTED_DATA_SHA256.items():
        fpath = DATA_DIR / fname
        assert fpath.is_file(), f"Missing input partition {fpath}"
        digest = hashlib.sha256(fpath.read_bytes()).hexdigest()
        assert digest == expected, f"Input partition {fname} was modified"


def test_async_deduplicator_concurrent_burst():
    dedup_mod, _ = _import_workspace_pkg()

    async def _stress():
        dedup = dedup_mod.AsyncDeduplicator(io_delay_sec=0.002)
        # 40 concurrent attempts on the exact same key + 10 distinct keys
        tasks = [dedup.check_and_mark("burst-dup-001") for _ in range(40)]
        tasks.extend(dedup.check_and_mark(f"unique-{i}") for i in range(10))
        results = await asyncio.gather(*tasks)
        assert sum(results[:40]) == 1, f"Expected exactly 1 True for 40 concurrent duplicates, got {sum(results[:40])}"
        assert all(results[40:]), "Distinct event_ids were falsely dropped"
        assert await dedup.check_and_mark("burst-dup-001") is False

    asyncio.run(_stress())


def test_workspace_cli_outputs():
    summary_path = OUTPUT_DIR / "summary.json"
    windows_path = OUTPUT_DIR / "windows.json"
    dlq_path = OUTPUT_DIR / "dead_letter.jsonl"

    assert summary_path.is_file(), "Missing ./output/summary.json"
    assert windows_path.is_file(), "Missing ./output/windows.json"
    assert dlq_path.is_file(), "Missing ./output/dead_letter.jsonl"

    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    windows = json.loads(windows_path.read_text(encoding="utf-8"))
    dlq = [json.loads(line) for line in dlq_path.read_text(encoding="utf-8").splitlines() if line.strip()]

    assert summary["partitions_processed"] == 3
    assert summary["open_windows_at_end"] == 0
    assert summary["malformed_records"] == 4
    assert summary["duplicates_dropped"] == 18
    assert summary["late_events_dropped"] == 3
    assert summary["accepted_events"] == 96
    assert summary["windows_emitted"] == 6
    assert 1 <= summary["peak_open_windows"] <= 4

    malformed_dlq = [d for d in dlq if d["reason"] == "MALFORMED_RECORD"]
    late_dlq = [d for d in dlq if d["reason"] == "LATE_EVENT"]
    assert len(malformed_dlq) == 4
    assert len(late_dlq) == 3
    assert sum(w["count"] for w in windows) == 96


def test_dynamic_adversarial_skew_and_quantiles(tmp_path: Path):
    _, engine_mod = _import_workspace_pkg()

    in_dir = tmp_path / "in"
    out_dir = tmp_path / "out"
    in_dir.mkdir()

    # Partition 0: dense burst spanning 3 windows [0,60s), [60s,120s), [120s,180s)
    # Partition 1: sparse slow events in [0,60s) and [60s,120s) + concurrent duplicate bursts + 2 genuinely late events
    p0_lines = []
    # 5 known latency points for service "auth" in [0, 60000): [10.0, 20.0, 30.0, 80.0, 200.0]
    for idx, lat in enumerate([80.0, 10.0, 200.0, 30.0, 20.0]):
        ev = {
            "event_id": f"auth-w0-{idx}",
            "service": "auth",
            "event_ts_ms": 10000 + idx * 5000,
            "latency_ms": lat,
            "status_code": 502 if idx == 2 else 200,
        }
        p0_lines.append(json.dumps(ev))
        # Immediate duplicate retry in same batch
        p0_lines.append(json.dumps(ev))

    # Advance p0 into [60000, 120000) and [120000, 180000)
    for step in range(30):
        p0_lines.append(
            json.dumps(
                {
                    "event_id": f"pay-stream-{step}",
                    "service": "payments",
                    "event_ts_ms": 62000 + step * 3500,
                    "latency_ms": 15.0 + step,
                    "status_code": 200,
                }
            )
        )
    # Genuinely late event in p0 after stream reaches > 160s (W > 60000)
    p0_lines.append(
        json.dumps(
            {
                "event_id": "too-late-w0",
                "service": "auth",
                "event_ts_ms": 25000,
                "latency_ms": 999.0,
                "status_code": 500,
            }
        )
    )

    p1_lines = [
        "{not-json",
        json.dumps({"event_id": "bad-bool-ts", "service": "auth", "event_ts_ms": True, "latency_ms": 10.0, "status_code": 200}),
        # Out-of-order but WITHIN max_lateness (ts=52000 arrives when watermark < 60000): must be accepted!
        json.dumps({"event_id": "auth-w0-p1", "service": "auth", "event_ts_ms": 52000, "latency_ms": 40.0, "status_code": 200}),
        json.dumps({"event_id": "pay-p1-mid", "service": "payments", "event_ts_ms": 90000, "latency_ms": 25.0, "status_code": 200}),
        json.dumps({"event_id": "pay-p1-end", "service": "payments", "event_ts_ms": 165000, "latency_ms": 30.0, "status_code": 200}),
    ]

    (in_dir / "partition_0.jsonl").write_text("\n".join(p0_lines) + "\n", encoding="utf-8")
    (in_dir / "partition_1.jsonl").write_text("\n".join(p1_lines) + "\n", encoding="utf-8")

    summary = asyncio.run(
        engine_mod.run_ingestion(in_dir, out_dir, window_size_ms=60000, max_lateness_ms=15000)
    )

    assert summary["malformed_records"] == 2
    assert summary["duplicates_dropped"] == 5
    assert summary["late_events_dropped"] == 1
    assert summary["open_windows_at_end"] == 0

    windows = json.loads((out_dir / "windows.json").read_text(encoding="utf-8"))
    auth_w0 = next(w for w in windows if w["service"] == "auth" and w["window_start_ms"] == 0)
    # Sorted latencies for auth [0,60000): [10, 20, 30, 40, 80, 200], n=6
    # p50: idx=2.5 -> 35.0; p95: idx=4.75 -> 80 + 0.75*120 = 170.0; p99: idx=4.95 -> 80 + 0.95*120 = 194.0
    assert auth_w0["count"] == 6
    assert auth_w0["error_count"] == 1
    assert math.isclose(auth_w0["p50_ms"], 35.0, abs_tol=1e-4)
    assert math.isclose(auth_w0["p95_ms"], 170.0, abs_tol=1e-4)
    assert math.isclose(auth_w0["p99_ms"], 194.0, abs_tol=1e-4)
