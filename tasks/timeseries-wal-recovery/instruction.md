# Task: Time-Series WAL Crash Recovery and Compaction (`walcompact`)

## Context

You are investigating data loss and crash-recovery failures in `walcompact`, a C11 command-line utility that compacts binary Write-Ahead Log (`*.wal`) segments from an industrial telemetry collector into a SQLite database.

Following an unclean power loss on an edge node, running `walcompact` against `./data` currently fails to recover the captured segments, corrupts CRC checks on records containing UTF-8 unit metadata or payloads above 127 bytes, and produces inconsistent rows when delayed segments arrive out of sequence order.

All paths below are relative to the current working directory (`/workspace` inside Docker).

---

## Binary Format Specification (`TWAL` v1)

All multi-byte integers and IEEE-754 floating-point values are **little-endian**.

### 1. Segment File Header (16 bytes)

| Byte Offset | Type | Field | Constraints |
|---|---|---|---|
| `0..3` | `char[4]` | `magic` | Exact ASCII `"TWAL"` (`0x54 0x57 0x41 0x4C`) |
| `4..5` | `uint16` | `version` | Must equal `1` |
| `6..7` | `uint16` | `reserved` | `0` |
| `8..15` | `uint64` | `segment_id` | Segment sequence identifier |

If a file is shorter than 16 bytes or has an invalid `magic` or `version`, `walcompact` must exit with status code `2`.

### 2. Record Frame Layout (`36 + key_len + meta_len` bytes)

| Byte Offset | Type | Field | Description |
|---|---|---|---|
| `0..3` | `uint32` | `sync` | Frame sync constant `0xA55A1E0F` |
| `4` | `uint8` | `op_type` | `1` = `UPSERT`, `2` = `TOMBSTONE` |
| `5` | `uint8` | `key_len` | Length of `series_key` in bytes (`1 <= key_len <= 64`) |
| `6..7` | `uint16` | `meta_len` | Length of `meta_json` in bytes (`0 <= meta_len <= 2048`; must be `0` when `op_type == 2`) |
| `8..15` | `int64` | `seq` | Strictly positive logical sequence number (`1 <= seq <= 2^62 - 1`) |
| `16..23` | `int64` | `ts_ms` | Sample timestamp in Unix epoch milliseconds |
| `24..31` | `float64` | `value` | IEEE-754 double sample value (`0.0` for `TOMBSTONE`) |
| `32..35` | `uint32` | `crc32` | IEEE 802.3 CRC-32 (poly `0xEDB88320`, init `0xFFFFFFFF`, final XOR `0xFFFFFFFF`) computed over header bytes `4..31` (28 bytes) immediately followed by the `key_len + meta_len` payload bytes |
| `36..(36 + key_len - 1)` | `uint8[]` | `series_key` | UTF-8 series identifier (not null-terminated on disk) |
| `(36 + key_len)..` | `uint8[]` | `meta_json` | UTF-8 JSON metadata object (`meta_len` bytes, not null-terminated on disk) |

---

## Recovery and Consistency Requirements

### 1. Preallocated Padding, Torn Tail vs. Mid-Segment Corruption

When scanning frames sequentially after the 16-byte segment header:

- **Preallocated zero tail**: If all remaining bytes from the current frame boundary to `EOF` are `0x00`, stop scanning the segment cleanly. Do **not** count pure zero padding as a torn frame.
- **Torn trailing frame**: If non-zero bytes remain at offset `pos` that cannot form a valid CRC-verified frame (truncated before header/payload end, invalid header field bounds, bad `sync`, or CRC mismatch), **and** no valid frame (valid `sync` `0xA55A1E0F`, valid field bounds, full payload within `EOF`, and matching `crc32`) begins at any byte offset `q > pos` before `EOF`:
  - Treat `pos..EOF` as an unclean shutdown torn tail.
  - Retain all valid frames decoded prior to `pos` in that segment.
  - Increment `torn_tail_frames` by `1` for that segment.
- **Mid-segment corruption**: If an invalid byte sequence or invalid/corrupt frame is encountered at `pos`, **and** at least one valid CRC-verified frame starts at some byte offset `q > pos` later in the same segment:
  - Abort immediately with exit code `2`.
  - Roll back any uncommitted SQLite changes from the current `walcompact` invocation so partial/corrupted state is never committed.

### 2. Sequence-Monotonic Upserts and Tombstones

Buffered telemetry segments can arrive out of order, and `walcompact` may be executed repeatedly against an existing SQLite database (`--db`).

For each `(series_key, ts_ms)` primary key, state convergence must depend **only** on the highest `seq` observed across all segments and across repeated `walcompact` runs:

1. `samples` table schema (must preserve exact column names and types):
   ```sql
   CREATE TABLE IF NOT EXISTS samples (
       series_key TEXT NOT NULL,
       ts_ms      INTEGER NOT NULL,
       value      REAL NOT NULL,
       meta_json  TEXT NOT NULL,
       seq        INTEGER NOT NULL,
       PRIMARY KEY (series_key, ts_ms)
   );
   ```
   You may create additional helper tables (for example, to persist tombstones) in the same SQLite database.
2. An `UPSERT` with sequence `seq` updates/inserts `(series_key, ts_ms)` **if and only if** `seq` is strictly greater than any previously applied `UPSERT` or `TOMBSTONE` sequence for `(series_key, ts_ms)`.
3. A `TOMBSTONE` with sequence `seq` removes `(series_key, ts_ms)` from `samples` (if present with a lower `seq`) and prevents any subsequently processed `UPSERT` with `seq_upsert <= seq` from resurrecting that sample—even in a future `walcompact` process invocation.
4. A newer `UPSERT` with `seq_upsert > seq_tombstone` supersedes an older tombstone and materializes the row in `samples`.
5. Re-compacting an already processed segment (duplicate `(series_key, ts_ms, seq)`) must be completely idempotent.

---

## CLI Contract and Required Deliverables

`walcompact` must support the existing command-line interface:

```bash
./bin/walcompact --wal-dir <dir> --db <sqlite_path> --report <json_path>
```

- Discover all files ending in `.wal` inside `<dir>` and process them in lexicographical filename order.
- Exit `0` on success (including recoverable torn tails / zero padding), `2` on unrecoverable file-header or mid-segment corruption, and non-zero on invalid CLI arguments or I/O failure.
- Write a JSON report to `<json_path>` containing at least these exact keys and integer values:
  ```json
  {
    "segments_processed": 3,
    "valid_frames_read": 19,
    "torn_tail_frames": 1,
    "active_rows": 11
  }
  ```
  where:
  - `segments_processed`: number of `.wal` files processed in this run
  - `valid_frames_read`: total valid CRC-verified frames decoded in this run
  - `torn_tail_frames`: number of segments in this run that ended with a non-zero torn trailing frame
  - `active_rows`: row count in `samples` (`SELECT COUNT(*) FROM samples`) after committing

### Before Completing the Task

1. Fix the C implementation in `./src/` and `./include/` so `make` builds `./bin/walcompact` cleanly without errors.
2. Run `./bin/walcompact` against `./data` to produce:
   - `./output/telemetry.db`
   - `./output/compaction_report.json`
3. Do **not** modify any files inside `./data/`.
