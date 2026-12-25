#include "wal.h"

#include <dirent.h>
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>

static int ensure_parent_dir(const char *filepath) {
    char tmp[1024];
    snprintf(tmp, sizeof(tmp), "%s", filepath);
    char *slash = strrchr(tmp, '/');
    if (!slash || slash == tmp) {
        return 0;
    }
    *slash = '\0';
    for (char *p = tmp + 1; *p; p++) {
        if (*p == '/') {
            *p = '\0';
            if (mkdir(tmp, 0755) != 0 && errno != EEXIST) {
                return -1;
            }
            *p = '/';
        }
    }
    if (mkdir(tmp, 0755) != 0 && errno != EEXIST) {
        return -1;
    }
    return 0;
}

static int has_wal_suffix(const char *name) {
    size_t len = strlen(name);
    return len > 4 && strcmp(name + len - 4, ".wal") == 0;
}

static int cmp_str_ptr(const void *a, const void *b) {
    const char * const *sa = (const char * const *)a;
    const char * const *sb = (const char * const *)b;
    return strcmp(*sa, *sb);
}

static int apply_cb(const wal_record_t *rec, void *ctx) {
    sqlite3 *db = (sqlite3 *)ctx;
    return store_apply_record(db, rec);
}

static int write_report(const char *report_path, const compaction_stats_t *st) {
    if (ensure_parent_dir(report_path) != 0) {
        return -1;
    }
    FILE *fp = fopen(report_path, "wb");
    if (!fp) {
        return -1;
    }
    fprintf(
        fp,
        "{\n"
        "  \"segments_processed\": %d,\n"
        "  \"valid_frames_read\": %d,\n"
        "  \"torn_tail_frames\": %d,\n"
        "  \"active_rows\": %d\n"
        "}\n",
        st->segments_processed,
        st->valid_frames_read,
        st->torn_tail_frames,
        st->active_rows
    );
    fclose(fp);
    return 0;
}

int main(int argc, char **argv) {
    const char *wal_dir = NULL;
    const char *db_path = NULL;
    const char *report_path = NULL;

    for (int i = 1; i < argc; i++) {
        if (strcmp(argv[i], "--wal-dir") == 0 && i + 1 < argc) {
            wal_dir = argv[++i];
        } else if (strcmp(argv[i], "--db") == 0 && i + 1 < argc) {
            db_path = argv[++i];
        } else if (strcmp(argv[i], "--report") == 0 && i + 1 < argc) {
            report_path = argv[++i];
        } else {
            fprintf(stderr, "Usage: %s --wal-dir <dir> --db <db_path> --report <json_path>\n", argv[0]);
            return 1;
        }
    }

    if (!wal_dir || !db_path || !report_path) {
        fprintf(stderr, "Missing required arguments.\n");
        return 1;
    }

    DIR *dir = opendir(wal_dir);
    if (!dir) {
        perror("opendir");
        return 1;
    }

    char **files = NULL;
    size_t nfiles = 0;
    size_t cap = 0;
    struct dirent *ent;
    while ((ent = readdir(dir)) != NULL) {
        if (!has_wal_suffix(ent->d_name)) {
            continue;
        }
        if (nfiles == cap) {
            size_t new_cap = cap == 0 ? 16 : cap * 2;
            char ** grown = (char **)realloc(files, new_cap * sizeof(char *));
            if (!grown) {
                closedir(dir);
                return 1;
            }
            files = grown;
            cap = new_cap;
        }
        size_t plen = strlen(wal_dir) + strlen(ent->d_name) + 2;
        files[nfiles] = (char *)malloc(plen);
        if (!files[nfiles]) {
            closedir(dir);
            return 1;
        }
        snprintf(files[nfiles], plen, "%s/%s", wal_dir, ent->d_name);
        nfiles++;
    }
    closedir(dir);

    if (nfiles > 1) {
        qsort(files, nfiles, sizeof(char *), cmp_str_ptr);
    }

    if (ensure_parent_dir(db_path) != 0) {
        fprintf(stderr, "Failed to create output directory for db\n");
        return 1;
    }

    sqlite3 *db = NULL;
    if (store_open(db_path, &db) != 0) {
        fprintf(stderr, "Failed to open SQLite store: %s\n", db_path);
        return 1;
    }

    if (store_begin(db) != 0) {
        sqlite3_close(db);
        return 1;
    }

    compaction_stats_t stats;
    memset(&stats, 0, sizeof(stats));

    int exit_code = 0;
    for (size_t i = 0; i < nfiles; i++) {
        int frames_read = 0;
        int had_torn = 0;
        int rc = wal_scan_segment(files[i], apply_cb, db, &frames_read, &had_torn);
        if (rc != 0) {
            store_rollback(db);
            exit_code = (rc == 2) ? 2 : 1;
            break;
        }
        stats.segments_processed++;
        stats.valid_frames_read += frames_read;
        stats.torn_tail_frames += had_torn;
    }

    for (size_t i = 0; i < nfiles; i++) {
        free(files[i]);
    }
    free(files);

    if (exit_code != 0) {
        sqlite3_close(db);
        return exit_code;
    }

    if (store_commit(db) != 0) {
        store_rollback(db);
        sqlite3_close(db);
        return 1;
    }

    if (store_count_active_rows(db, &stats.active_rows) != 0) {
        sqlite3_close(db);
        return 1;
    }

    sqlite3_close(db);

    if (write_report(report_path, &stats) != 0) {
        return 1;
    }
    return 0;
}
