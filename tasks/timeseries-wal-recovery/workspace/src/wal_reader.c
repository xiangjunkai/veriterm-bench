#include "wal.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static uint16_t read_le16(const uint8_t *p) {
    int8_t lo = (int8_t)p[0];
    uint16_t hi = (uint16_t)p[1];
    return (uint16_t)((uint16_t)lo | (hi << 8));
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
        if (size - pos < TWAL_FRAME_FIXED_SIZE) {
            free(buf);
            return 2;
        }

        const uint8_t *hdr = buf + pos;
        uint32_t sync = read_le32(hdr);
        if (sync != TWAL_FRAME_SYNC) {
            free(buf);
            return 2;
        }

        uint8_t op_type = hdr[4];
        uint8_t key_len = hdr[5];
        uint16_t meta_len = read_le16(hdr + 6);
        int64_t seq = (int64_t)read_le64(hdr + 8);
        int64_t ts_ms = (int64_t)read_le64(hdr + 16);
        double value = read_f64_le(hdr + 24);
        uint32_t expected_crc = read_le32(hdr + 32);

        if ((op_type != TWAL_OP_UPSERT && op_type != TWAL_OP_TOMBSTONE) ||
            key_len == 0 || key_len > TWAL_MAX_KEY_LEN ||
            meta_len > TWAL_MAX_META_LEN ||
            (op_type == TWAL_OP_TOMBSTONE && meta_len != 0) ||
            seq <= 0) {
            free(buf);
            return 2;
        }

        size_t payload_len = (size_t)key_len + (size_t)meta_len;
        size_t frame_len = TWAL_FRAME_FIXED_SIZE + payload_len;
        if (size - pos < frame_len) {
            free(buf);
            return 2;
        }

        uint32_t crc = twal_crc32_init();
        crc = twal_crc32_update(crc, hdr + 4, 28);
        crc = twal_crc32_update(crc, hdr + TWAL_FRAME_FIXED_SIZE, payload_len);
        crc = twal_crc32_final(crc);

        if (crc != expected_crc) {
            free(buf);
            return 2;
        }

        wal_record_t rec;
        memset(&rec, 0, sizeof(rec));
        rec.op_type = op_type;
        rec.seq = seq;
        rec.ts_ms = ts_ms;
        rec.value = value;
        memcpy(rec.series_key, hdr + TWAL_FRAME_FIXED_SIZE, key_len);
        rec.series_key[key_len] = '\0';
        if (meta_len > 0) {
            memcpy(rec.meta_json, hdr + TWAL_FRAME_FIXED_SIZE + key_len, meta_len);
        }
        rec.meta_json[meta_len] = '\0';

        if (on_record(&rec, ctx) != 0) {
            free(buf);
            return -1;
        }

        (*frames_read_out)++;
        pos += frame_len;
    }

    free(buf);
    return 0;
}
