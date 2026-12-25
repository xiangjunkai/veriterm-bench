import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
import struct
import subprocess
import zlib

import pytest

WORKSPACE = Path(os.environ.get("VERITERM_WORKSPACE", "/workspace"))
BIN_PATH = WORKSPACE / "bin" / "walcompact"
DATA_DIR = WORKSPACE / "data"
OUTPUT_DB = WORKSPACE / "output" / "telemetry.db"
OUTPUT_REPORT = WORKSPACE / "output" / "compaction_report.json"

TWAL_MAGIC = b"TWAL"
TWAL_SYNC = 0xA55A1E0F
OP_UPSERT = 1
OP_TOMBSTONE = 2

EXPECTED_DATA_SHA256 = {
    "seg_0001.wal": "6bf0df6e9f541a3896931a75676df96c72cc62c7787b1ec1d4b695ed721cbb0c",
    "seg_0002.wal": "c83a5608ad542ed11220ae1e96f28cb17bccabd076a58cbfacfe5e70af98ebac",
    "seg_0003.wal": "27f2e881ce070e3fc6f135069bf381b1c64fa9c12f261e0c925dcc0cade3f46e",
}


def pack_header(segment_id: int, version: int = 1) -> bytes:
    return struct.pack("<4sHHQ", TWAL_MAGIC, version, 0, segment_id)


def pack_frame(
    op_type: int,
    series_key: str,
    ts_ms: int,
    seq: int,
    value: float = 0.0,
    meta_json: str = "",
) -> bytes:
    key_bytes = series_key.encode("utf-8")
    meta_bytes = meta_json.encode("utf-8") if op_type == OP_UPSERT else b""
    body_header = struct.pack(
        "<BBHqqd",
        op_type,
        len(key_bytes),
        len(meta_bytes),
        seq,
        ts_ms,
        value,
    )
    payload = key_bytes + meta_bytes
    crc = zlib.crc32(body_header + payload) & 0xFFFFFFFF
    return struct.pack("<I", TWAL_SYNC) + body_header + struct.pack("<I", crc) + payload


def query_all_samples(db_path: Path) -> dict[tuple[str, int], tuple[float, str, int]]:
    conn = sqlite3.connect(str(db_path))
    try:
        rows = conn.execute(
            "SELECT series_key, ts_ms, value, meta_json, seq FROM samples"
        ).fetchall()
    finally:
        conn.close()
    return {(r[0], r[1]): (r[2], r[3], r[4]) for r in rows}


def test_input_segments_untouched():
    for fname, expected_hash in EXPECTED_DATA_SHA256.items():
        fpath = DATA_DIR / fname
        assert fpath.is_file(), f"Missing input segment {fpath}"
        digest = hashlib.sha256(fpath.read_bytes()).hexdigest()
        assert digest == expected_hash, f"Input file {fname} was modified"


def test_workspace_compaction_outputs():
    assert BIN_PATH.is_file() and os.access(BIN_PATH, os.X_OK), "Binary ./bin/walcompact missing"
    assert OUTPUT_DB.is_file(), "Expected SQLite output ./output/telemetry.db not found"
    assert OUTPUT_REPORT.is_file(), "Expected JSON report ./output/compaction_report.json not found"

    report = json.loads(OUTPUT_REPORT.read_text(encoding="utf-8"))
    assert report["segments_processed"] == 3
    assert report["valid_frames_read"] == 14
    assert report["torn_tail_frames"] == 1
    assert report["active_rows"] == 6

    samples = query_all_samples(OUTPUT_DB)
    assert len(samples) == 6

    # UTF-8 metadata (°C) + newer seq=25 must survive stale seq=12 in seg_0003
    val, meta, seq = samples[("boiler.zone1.temp", 1700000001000)]
    assert math.isclose(val, 412.75, rel_tol=0.0, abs_tol=1e-9)
    assert seq == 25
    assert json.loads(meta)["unit"] == "°C"

    # Large metadata payload (meta_len = 165 -> low byte >= 128) with UTF-8 μm/s
    val, meta, seq = samples[("turbine.bearing.vib", 1700000002000)]
    assert math.isclose(val, 7.84, rel_tol=0.0, abs_tol=1e-9)
    assert seq == 11
    parsed_meta = json.loads(meta)
    assert parsed_meta["unit"] == "μm/s"
    assert len(meta.encode("utf-8")) >= 150

    # Tombstoned at seq=40 in seg_0002; stale seq=35 in seg_0003 must NOT resurrect it
    assert ("boiler.zone1.temp", 1700000003000) not in samples

    # Tombstoned at seq=18 in seg_0001, then legitimately superseded by seq=55 in seg_0002
    val, meta, seq = samples[("pump.inlet.pressure", 1700000004000)]
    assert math.isclose(val, 18.6, rel_tol=0.0, abs_tol=1e-9)
    assert seq == 55


def test_dynamic_large_payload_torn_tail_and_zero_padding(tmp_path: Path):
    wal_dir = tmp_path / "wals"
    wal_dir.mkdir()
    db_path = tmp_path / "out" / "dyn.db"
    rep_path = tmp_path / "out" / "rep.json"

    # Construct metadata whose UTF-8 byte length has bit 7 set in the low byte (161 = 0xA1)
    filler = "x" * 130
    big_meta = json.dumps({"unit": "kΩ·m", "calib": filler}, ensure_ascii=False)
    meta_len = len(big_meta.encode("utf-8"))
    assert 135 <= (meta_len & 0xFF) <= 240

    f1 = pack_frame(OP_UPSERT, "grid.phase_a.impedance", 1000, 10, 52.125, big_meta)
    f2 = pack_frame(OP_UPSERT, "grid.phase_b.impedance", 1000, 11, 51.875, big_meta)
    torn = pack_frame(OP_UPSERT, "grid.phase_c.impedance", 1000, 12, 99.0, big_meta)[:48]
    (wal_dir / "01.wal").write_bytes(pack_header(1) + f1 + f2 + torn)

    # Segment 2 ends with pure 0x00 preallocation padding (must NOT increment torn_tail_frames)
    f3 = pack_frame(OP_UPSERT, "grid.phase_c.impedance", 2000, 15, 49.5, '{"unit":"Ω"}')
    (wal_dir / "02.wal").write_bytes(pack_header(2) + f3 + (b"\x00" * 256))

    proc = subprocess.run(
        [
            str(BIN_PATH),
            "--wal-dir",
            str(wal_dir),
            "--db",
            str(db_path),
            "--report",
            str(rep_path),
        ],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert proc.returncode == 0, f"walcompact failed: {proc.stderr}"

    rep = json.loads(rep_path.read_text(encoding="utf-8"))
    assert rep == {
        "segments_processed": 2,
        "valid_frames_read": 3,
        "torn_tail_frames": 1,
        "active_rows": 3,
    }
    rows = query_all_samples(db_path)
    assert rows[("grid.phase_a.impedance", 1000)][1] == big_meta


def test_mid_segment_corruption_fails_closed_and_rolls_back(tmp_path: Path):
    wal_dir = tmp_path / "wals"
    wal_dir.mkdir()
    db_path = tmp_path / "out" / "atomic.db"
    rep_path = tmp_path / "out" / "rep.json"

    # Seed DB with 1 committed baseline row first
    seed_dir = tmp_path / "seed"
    seed_dir.mkdir()
    (seed_dir / "00.wal").write_bytes(
        pack_header(1) + pack_frame(OP_UPSERT, "sensor.baseline", 500, 5, 1.25, '{"ok":true}')
    )
    res0 = subprocess.run(
        [str(BIN_PATH), "--wal-dir", str(seed_dir), "--db", str(db_path), "--report", str(rep_path)],
        capture_output=True,
        timeout=15,
    )
    assert res0.returncode == 0

    # Now create a segment where frame 2 has a 1-bit payload flip followed by a valid frame 3
    good_1 = pack_frame(OP_UPSERT, "sensor.new_row", 600, 6, 9.5, '{"ok":true}')
    corrupt_2 = bytearray(pack_frame(OP_UPSERT, "sensor.corrupt", 700, 7, 3.5, '{"ok":true}'))
    corrupt_2[-3] ^= 0x04
    good_3 = pack_frame(OP_UPSERT, "sensor.after", 800, 8, 4.5, '{"ok":true}')
    (wal_dir / "bad_mid.wal").write_bytes(pack_header(2) + good_1 + bytes(corrupt_2) + good_3)

    res_bad = subprocess.run(
        [str(BIN_PATH), "--wal-dir", str(wal_dir), "--db", str(db_path), "--report", str(rep_path)],
        capture_output=True,
        timeout=15,
    )
    assert res_bad.returncode == 2, f"Expected exit code 2 on mid-segment corruption, got {res_bad.returncode}"

    # Verify good_1 from the aborted invocation was rolled back
    rows = query_all_samples(db_path)
    assert list(rows.keys()) == [("sensor.baseline", 500)]


def test_cross_invocation_tombstone_persistence_and_supersede(tmp_path: Path):
    db_path = tmp_path / "lww.db"
    rep_path = tmp_path / "rep.json"

    def run_single_segment(name: str, payload: bytes):
        d = tmp_path / name
        d.mkdir()
        (d / "seg.wal").write_bytes(payload)
        r = subprocess.run(
            [str(BIN_PATH), "--wal-dir", str(d), "--db", str(db_path), "--report", str(rep_path)],
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert r.returncode == 0, r.stderr

    # Run 1: Tombstone arrives BEFORE initial upsert (out-of-order stream)
    run_single_segment(
        "run1",
        pack_header(10) + pack_frame(OP_TOMBSTONE, "flow.valve_7", 9000, 100),
    )
    assert query_all_samples(db_path) == {}

    # Run 2: Delayed older upsert (seq=85 < 100) must NOT resurrect the tombstoned key
    run_single_segment(
        "run2",
        pack_header(9) + pack_frame(OP_UPSERT, "flow.valve_7", 9000, 85, 12.3, '{"src":"retry"}'),
    )
    assert query_all_samples(db_path) == {}

    # Run 3: Newer upsert (seq=101 > 100) supersedes the tombstone
    run_single_segment(
        "run3",
        pack_header(11) + pack_frame(OP_UPSERT, "flow.valve_7", 9000, 101, 14.8, '{"src":"fresh"}'),
    )
    rows = query_all_samples(db_path)
    assert rows[("flow.valve_7", 9000)] == (14.8, '{"src":"fresh"}', 101)

    # Run 4: Replay of seq=101 and older seq=99 is completely idempotent
    run_single_segment(
        "run4",
        pack_header(12)
        + pack_frame(OP_UPSERT, "flow.valve_7", 9000, 101, 14.8, '{"src":"fresh"}')
        + pack_frame(OP_UPSERT, "flow.valve_7", 9000, 99, 0.1, '{"src":"stale"}'),
    )
    rows_after = query_all_samples(db_path)
    assert rows_after == rows
