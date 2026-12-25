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

int store_apply_record(sqlite3 *db, const wal_record_t *rec) {
    sqlite3_stmt *stmt = NULL;
    if (rec->op_type == TWAL_OP_UPSERT) {
        const char *sql =
            "INSERT OR REPLACE INTO samples (series_key, ts_ms, value, meta_json, seq) "
            "VALUES (?1, ?2, ?3, ?4, ?5);";
        if (sqlite3_prepare_v2(db, sql, -1, &stmt, NULL) != SQLITE_OK) {
            return -1;
        }
        sqlite3_bind_text(stmt, 1, rec->series_key, -1, SQLITE_STATIC);
        sqlite3_bind_int64(stmt, 2, rec->ts_ms);
        sqlite3_bind_double(stmt, 3, rec->value);
        sqlite3_bind_text(stmt, 4, rec->meta_json, -1, SQLITE_STATIC);
        sqlite3_bind_int64(stmt, 5, rec->seq);
    } else if (rec->op_type == TWAL_OP_TOMBSTONE) {
        const char *sql =
            "DELETE FROM samples WHERE series_key = ?1 AND ts_ms = ?2 AND seq < ?3;";
        if (sqlite3_prepare_v2(db, sql, -1, &stmt, NULL) != SQLITE_OK) {
            return -1;
        }
        sqlite3_bind_text(stmt, 1, rec->series_key, -1, SQLITE_STATIC);
        sqlite3_bind_int64(stmt, 2, rec->ts_ms);
        sqlite3_bind_int64(stmt, 3, rec->seq);
    } else {
        return -1;
    }

    int rc = sqlite3_step(stmt);
    sqlite3_finalize(stmt);
    return (rc == SQLITE_DONE) ? 0 : -1;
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
