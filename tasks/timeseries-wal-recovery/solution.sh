#!/usr/bin/env bash
set -euo pipefail

cat << 'EOF' > src/crc32.c
#include "wal.h"

static uint32_t crc_table[256];
static int crc_table_ready = 0;

static void init_table(void) {
    for (uint32_t i = 0; i < 256; i++) {
        uint32_t c = i;
        for (int k = 0; k < 8; k++) {
            if (c & 1U) {
                c = 0xEDB88320U ^ (c >> 1);
            } else {
                c >>= 1;
            }
        }
        crc_table[i] = c;
    }
    crc_table_ready = 1;
}

uint32_t twal_crc32_init(void) {
    if (!crc_table_ready) {
        init_table();
    }
    return 0xFFFFFFFFU;
}

uint32_t twal_crc32_update(uint32_t crc, const void *data, size_t len) {
    if (!crc_table_ready) {
        init_table();
    }
    const uint8_t *bytes = (const uint8_t *)data;
    for (size_t i = 0; i < len; i++) {
        uint32_t idx = (crc ^ (uint32_t)bytes[i]) & 0xFFU;
        crc = crc_table[idx] ^ (crc >> 8);
    }
    return crc;
}

uint32_t twal_crc32_final(uint32_t crc) {
    return crc ^ 0xFFFFFFFFU;
}
EOF

cat << 'EOF' > src/wal_reader.c
#include "wal.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static uint16_t read_le16(const uint8_t *p) {
    return (uint16_t)((uint16_t)p[0] | ((uint16_t)p[1] << 8));
}

static uint32_t read_le32(const uint8_t *p) {
    return (uint32_t)p[0]
        | ((uint32_t)p[1] << 8)
        | ((uint32_t)p[2] << 16)
        | ((uint32_t)p[3] << 24);
}

static uint64_t read_le64(const uint8_t *p) {
    return (uint64_t)p[0]
        | ((uint64_t)p[1] << 8)
        | ((uint64_t)p[2] << 16)
        | ((uint64_t)p[3] << 24)
        | ((uint64_t)p[4] << 32)
        | ((uint64_t)p[5] << 40)
        | ((uint64_t)p[6] << 48)
        | ((uint64_t)p[7] << 56);
}

static double read_f64_le(const uint8_t *p) {
    uint64_t bits = read_le64(p);
    double val = 0.0;
    memcpy(&val, &bits, sizeof(double));
    return val;
}

static int is_all_zero(const uint8_t *buf, size_t pos, size_t size) {
    for (size_t i = pos; i < size; i++) {
        if (buf[i] != 0) {
            return 0;
        }
    }
    return 1;
}

static int try_decode_frame(
    const uint8_t *buf,
    size_t size,
    size_t pos,
    wal_record_t *rec_out,
    size_t *frame_len_out
) {
    if (size - pos < TWAL_FRAME_FIXED_SIZE) {
        return 0;
    }

    const uint8_t *hdr = buf + pos;
    if (read_le32(hdr) != TWAL_FRAME_SYNC) {
        return 0;
    }

    uint8_t op_type = hdr[4];
    uint8_t key_len = hdr[5];
    uint16_t meta_len = read_le16(hdr + 6);
    uint64_t raw_seq = read_le64(hdr + 8);
    int64_t ts_ms = (int64_t)read_le64(hdr + 16);
    double value = read_f64_le(hdr + 24);
    uint32_t expected_crc = read_le32(hdr + 32);

    if ((op_type != TWAL_OP_UPSERT && op_type != TWAL_OP_TOMBSTONE) ||
        key_len == 0 || key_len > TWAL_MAX_KEY_LEN ||
        meta_len > TWAL_MAX_META_LEN ||
        (op_type == TWAL_OP_TOMBSTONE && meta_len != 0) ||
        raw_seq == 0 || raw_seq > ((uint64_t)1 << 62)) {
        return 0;
    }

    size_t payload_len = (size_t)key_len + (size_t)meta_len;
    size_t frame_len = TWAL_FRAME_FIXED_SIZE + payload_len;
    if (size - pos < frame_len) {
        return 0;
    }

    uint32_t crc = twal_crc32_init();
    crc = twal_crc32_update(crc, hdr + 4, 28);
    crc = twal_crc32_update(crc, hdr + TWAL_FRAME_FIXED_SIZE, payload_len);
    crc = twal_crc32_final(crc);
    if (crc != expected_crc) {
        return 0;
    }

    if (rec_out) {
        memset(rec_out, 0, sizeof(*rec_out));
        rec_out->op_type = op_type;
        rec_out->seq = (int64_t)raw_seq;
        rec_out->ts_ms = ts_ms;
        rec_out->value = value;
        memcpy(rec_out->series_key, hdr + TWAL_FRAME_FIXED_SIZE, key_len);
        rec_out->series_key[key_len] = '\0';
        if (meta_len > 0) {
            memcpy(rec_out->meta_json, hdr + TWAL_FRAME_FIXED_SIZE + key_len, meta_len);
        }
        rec_out->meta_json[meta_len] = '\0';
    }
    if (frame_len_out) {
        *frame_len_out = frame_len;
    }
    return 1;
}

static int has_subsequent_valid_frame(const uint8_t *buf, size_t size, size_t start_after) {
    for (size_t q = start_after + 1; q + TWAL_FRAME_FIXED_SIZE <= size; q++) {
        if (buf[q] != (uint8_t)(TWAL_FRAME_SYNC & 0xFFU)) {
            continue;
        }
        if (try_decode_frame(buf, size, q, NULL, NULL)) {
            return 1;
        }
    }
    return 0;
}

int wal_scan_segment(
    const char *path,
    wal_record_cb on_record,
    void *ctx,
    int *frames_read_out,
    int *had_torn_tail_out
) {
    *frames_read_out = 0;
    *had_torn_tail_out = 0;

    FILE *fp = fopen(path, "rb");
    if (!fp) {
        return -1;
    }
    if (fseek(fp, 0, SEEK_END) != 0) {
        fclose(fp);
        return -1;
    }
    long fsize = ftell(fp);
    if (fsize < 0) {
        fclose(fp);
        return -1;
    }
    if (fseek(fp, 0, SEEK_SET) != 0) {
        fclose(fp);
        return -1;
    }

    size_t size = (size_t)fsize;
    uint8_t *buf = (uint8_t *)malloc(size > 0 ? size : 1);
    if (!buf) {
        fclose(fp);
        return -1;
    }
    if (size > 0 && fread(buf, 1, size, fp) != size) {
        free(buf);
        fclose(fp);
        return -1;
    }
    fclose(fp);

    if (size < TWAL_HEADER_SIZE) {
        free(buf);
        return 2;
    }
    if (memcmp(buf, TWAL_MAGIC, 4) != 0 || read_le16(buf + 4) != TWAL_VERSION) {
        free(buf);
        return 2;
    }

    size_t pos = TWAL_HEADER_SIZE;
    while (pos < size) {
        if (is_all_zero(buf, pos, size)) {
            break;
        }

        wal_record_t rec;
        size_t frame_len = 0;
        if (try_decode_frame(buf, size, pos, &rec, &frame_len)) {
            if (on_record(&rec, ctx) != 0) {
                free(buf);
                return -1;
            }
            (*frames_read_out)++;
            pos += frame_len;
            continue;
        }

        if (has_subsequent_valid_frame(buf, size, pos)) {
            free(buf);
            return 2;
        }

        *had_torn_tail_out = 1;
        break;
    }

    free(buf);
    return 0;
}
EOF

cat << 'EOF' > src/store.c
#include "wal.h"

#include <stdio.h>
#include <string.h>

int store_open(const char *db_path, sqlite3 **db_out) {
    if (sqlite3_open(db_path, db_out) != SQLITE_OK) {
        return -1;
    }
    const char *ddl =
        "PRAGMA journal_mode=WAL;"
        "CREATE TABLE IF NOT EXISTS samples ("
        "  series_key TEXT NOT NULL,"
        "  ts_ms      INTEGER NOT NULL,"
        "  value      REAL NOT NULL,"
        "  meta_json  TEXT NOT NULL,"
        "  seq        INTEGER NOT NULL,"
        "  PRIMARY KEY (series_key, ts_ms)"
        ");"
        "CREATE TABLE IF NOT EXISTS tombstones ("
        "  series_key TEXT NOT NULL,"
        "  ts_ms      INTEGER NOT NULL,"
        "  seq        INTEGER NOT NULL,"
        "  PRIMARY KEY (series_key, ts_ms)"
        ");";
    char *errmsg = NULL;
    if (sqlite3_exec(*db_out, ddl, NULL, NULL, &errmsg) != SQLITE_OK) {
        sqlite3_free(errmsg);
        sqlite3_close(*db_out);
        *db_out = NULL;
        return -1;
    }
    return 0;
}

int store_begin(sqlite3 *db) {
    return sqlite3_exec(db, "BEGIN IMMEDIATE;", NULL, NULL, NULL) == SQLITE_OK ? 0 : -1;
}

int store_commit(sqlite3 *db) {
    return sqlite3_exec(db, "COMMIT;", NULL, NULL, NULL) == SQLITE_OK ? 0 : -1;
}

void store_rollback(sqlite3 *db) {
    sqlite3_exec(db, "ROLLBACK;", NULL, NULL, NULL);
}

static int lookup_max_seq(sqlite3 *db, const char *key, int64_t ts_ms, int64_t *max_seq_out) {
    const char *sql =
        "SELECT COALESCE(MAX(seq), 0) FROM ("
        "  SELECT seq FROM samples WHERE series_key = ?1 AND ts_ms = ?2"
        "  UNION ALL "
        "  SELECT seq FROM tombstones WHERE series_key = ?1 AND ts_ms = ?2"
        ");";
    sqlite3_stmt *stmt = NULL;
    if (sqlite3_prepare_v2(db, sql, -1, &stmt, NULL) != SQLITE_OK) {
        return -1;
    }
    sqlite3_bind_text(stmt, 1, key, -1, SQLITE_STATIC);
    sqlite3_bind_int64(stmt, 2, ts_ms);

    int rc = sqlite3_step(stmt);
    if (rc != SQLITE_ROW) {
        sqlite3_finalize(stmt);
        return -1;
    }
    *max_seq_out = sqlite3_column_int64(stmt, 0);
    sqlite3_finalize(stmt);
    return 0;
}

static int exec_key_ts_delete(sqlite3 *db, const char *table_sql, const char *key, int64_t ts_ms) {
    sqlite3_stmt *stmt = NULL;
    if (sqlite3_prepare_v2(db, table_sql, -1, &stmt, NULL) != SQLITE_OK) {
        return -1;
    }
    sqlite3_bind_text(stmt, 1, key, -1, SQLITE_STATIC);
    sqlite3_bind_int64(stmt, 2, ts_ms);
    int rc = sqlite3_step(stmt);
    sqlite3_finalize(stmt);
    return (rc == SQLITE_DONE) ? 0 : -1;
}

int store_apply_record(sqlite3 *db, const wal_record_t *rec) {
    int64_t current_seq = 0;
    if (lookup_max_seq(db, rec->series_key, rec->ts_ms, &current_seq) != 0) {
        return -1;
    }
    if (rec->seq <= current_seq) {
        return 0;
    }

    if (rec->op_type == TWAL_OP_UPSERT) {
        if (exec_key_ts_delete(
                db,
                "DELETE FROM tombstones WHERE series_key = ?1 AND ts_ms = ?2;",
                rec->series_key,
                rec->ts_ms) != 0) {
            return -1;
        }
        const char *upsert_sql =
            "INSERT INTO samples (series_key, ts_ms, value, meta_json, seq) "
            "VALUES (?1, ?2, ?3, ?4, ?5) "
            "ON CONFLICT(series_key, ts_ms) DO UPDATE SET "
            "  value = excluded.value, "
            "  meta_json = excluded.meta_json, "
            "  seq = excluded.seq "
            "WHERE excluded.seq > samples.seq;";
        sqlite3_stmt *stmt = NULL;
        if (sqlite3_prepare_v2(db, upsert_sql, -1, &stmt, NULL) != SQLITE_OK) {
            return -1;
        }
        sqlite3_bind_text(stmt, 1, rec->series_key, -1, SQLITE_STATIC);
        sqlite3_bind_int64(stmt, 2, rec->ts_ms);
        sqlite3_bind_double(stmt, 3, rec->value);
        sqlite3_bind_text(stmt, 4, rec->meta_json, -1, SQLITE_STATIC);
        sqlite3_bind_int64(stmt, 5, rec->seq);
        int rc = sqlite3_step(stmt);
        sqlite3_finalize(stmt);
        return (rc == SQLITE_DONE) ? 0 : -1;
    }

    if (rec->op_type == TWAL_OP_TOMBSTONE) {
        if (exec_key_ts_delete(
                db,
                "DELETE FROM samples WHERE series_key = ?1 AND ts_ms = ?2;",
                rec->series_key,
                rec->ts_ms) != 0) {
            return -1;
        }
        const char *tomb_sql =
            "INSERT INTO tombstones (series_key, ts_ms, seq) "
            "VALUES (?1, ?2, ?3) "
            "ON CONFLICT(series_key, ts_ms) DO UPDATE SET "
            "  seq = excluded.seq "
            "WHERE excluded.seq > tombstones.seq;";
        sqlite3_stmt *stmt = NULL;
        if (sqlite3_prepare_v2(db, tomb_sql, -1, &stmt, NULL) != SQLITE_OK) {
            return -1;
        }
        sqlite3_bind_text(stmt, 1, rec->series_key, -1, SQLITE_STATIC);
        sqlite3_bind_int64(stmt, 2, rec->ts_ms);
        sqlite3_bind_int64(stmt, 3, rec->seq);
        int rc = sqlite3_step(stmt);
        sqlite3_finalize(stmt);
        return (rc == SQLITE_DONE) ? 0 : -1;
    }

    return -1;
}

int store_count_active_rows(sqlite3 *db, int *count_out) {
    sqlite3_stmt *stmt = NULL;
    if (sqlite3_prepare_v2(db, "SELECT COUNT(*) FROM samples;", -1, &stmt, NULL) != SQLITE_OK) {
        return -1;
    }
    int rc = sqlite3_step(stmt);
    if (rc != SQLITE_ROW) {
        sqlite3_finalize(stmt);
        return -1;
    }
    *count_out = sqlite3_column_int(stmt, 0);
    sqlite3_finalize(stmt);
    return 0;
}
EOF

make clean && make
./bin/walcompact --wal-dir ./data --db ./output/telemetry.db --report ./output/compaction_report.json
