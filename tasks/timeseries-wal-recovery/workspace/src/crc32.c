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
    const int8_t *bytes = (const int8_t *)data;
    for (size_t i = 0; i < len; i++) {
        int idx = ((uint8_t)(crc & 0xFFU)) ^ bytes[i];
        crc = crc_table[idx] ^ (crc >> 8);
    }
    return crc;
}

uint32_t twal_crc32_final(uint32_t crc) {
    return crc ^ 0xFFFFFFFFU;
}
