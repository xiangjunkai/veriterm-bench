#ifndef TWAL_H
#define TWAL_H

#include <stddef.h>
#include <stdint.h>
#include <sqlite3.h>

#define TWAL_MAGIC "TWAL"
#define TWAL_VERSION 1
#define TWAL_FRAME_SYNC 0xA55A1E0FU

#define TWAL_OP_UPSERT 1
#define TWAL_OP_TOMBSTONE 2

#define TWAL_MAX_KEY_LEN 64
#define TWAL_MAX_META_LEN 2048
#define TWAL_HEADER_SIZE 16
#define TWAL_FRAME_FIXED_SIZE 36

typedef struct {
    uint8_t op_type;
    int64_t seq;
    int64_t ts_ms;
    double value;
    char series_key[TWAL_MAX_KEY_LEN + 1];
    char meta_json[TWAL_MAX_META_LEN + 1];
} wal_record_t;

typedef struct {
    int segments_processed;
    int valid_frames_read;
    int torn_tail_frames;
    int active_rows;
} compaction_stats_t;

uint32_t twal_crc32_init(void);
uint32_t twal_crc32_update(uint32_t crc, const void *data, size_t len);
uint32_t twal_crc32_final(uint32_t crc);

typedef int (*wal_record_cb)(const wal_record_t *rec, void *ctx);

/*
 * Scan a single .wal segment file.
 * Returns:
 *   0 on success (including recoverable torn tail or trailing zero padding)
 *   2 on invalid segment header or mid-segment corruption
 *  -1 on I/O or allocation failure
 */
int wal_scan_segment(
    const char *path,
    wal_record_cb on_record,
    void *ctx,
    int *frames_read_out,
    int *had_torn_tail_out
);

int store_open(const char *db_path, sqlite3 **db_out);
int store_begin(sqlite3 *db);
int store_commit(sqlite3 *db);
void store_rollback(sqlite3 *db);
int store_apply_record(sqlite3 *db, const wal_record_t *rec);
int store_count_active_rows(sqlite3 *db, int *count_out);

#endif
