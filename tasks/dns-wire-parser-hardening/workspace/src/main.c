#include "dnsaudit.h"

#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>

static uint16_t read_le16(const uint8_t *p) {
    return (uint16_t)((uint16_t)p[0] | ((uint16_t)p[1] << 8));
}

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

static void write_json_escaped(FILE *fp, const char *s) {
    fputc('"', fp);
    for (const char *p = s; *p; p++) {
        if (*p == '"' || *p == '\\') {
            fputc('\\', fp);
        }
        fputc(*p, fp);
    }
    fputc('"', fp);
}

static int write_audit_json(
    const char *out_path,
    const audit_summary_t *sum,
    const rr_list_t *records
) {
    if (ensure_parent_dir(out_path) != 0) {
        return -1;
    }
    FILE *fp = fopen(out_path, "wb");
    if (!fp) {
        return -1;
    }

    fprintf(
        fp,
        "{\n"
        "  \"summary\": {\n"
        "    \"total_frames\": %d,\n"
        "    \"valid_packets\": %d,\n"
        "    \"malformed_packets\": %d,\n"
        "    \"accepted_records\": %d,\n"
        "    \"poison_attempts_blocked\": %d\n"
        "  },\n"
        "  \"records\": [",
        sum->total_frames,
        sum->valid_packets,
        sum->malformed_packets,
        sum->accepted_records,
        sum->poison_attempts_blocked
    );

    for (size_t i = 0; i < records->count; i++) {
        const dns_extracted_rr_t *r = &records->items[i];
        fprintf(fp, "%s\n    {\n      \"qname\": ", i == 0 ? "" : ",");
        write_json_escaped(fp, r->qname);
        fprintf(fp, ",\n      \"owner\": ");
        write_json_escaped(fp, r->owner);
        fprintf(fp, ",\n      \"type\": ");
        write_json_escaped(fp, r->type_str);
        fprintf(fp, ",\n      \"ttl\": %u,\n      \"value\": ", r->ttl);
        write_json_escaped(fp, r->value);
        fprintf(fp, "\n    }");
    }

    if (records->count > 0) {
        fprintf(fp, "\n  ]\n}\n");
    } else {
        fprintf(fp, "]\n}\n");
    }
    fclose(fp);
    return 0;
}

int main(int argc, char **argv) {
    const char *in_path = NULL;
    const char *out_path = NULL;

    for (int i = 1; i < argc; i++) {
        if (strcmp(argv[i], "--input") == 0 && i + 1 < argc) {
            in_path = argv[++i];
        } else if (strcmp(argv[i], "--output") == 0 && i + 1 < argc) {
            out_path = argv[++i];
        } else {
            fprintf(stderr, "Usage: %s --input <capture.dnscap> --output <report.json>\n", argv[0]);
            return 1;
        }
    }
    if (!in_path || !out_path) {
        fprintf(stderr, "Missing --input or --output.\n");
        return 1;
    }

    FILE *fp = fopen(in_path, "rb");
    if (!fp) {
        perror("fopen");
        return 1;
    }
    if (fseek(fp, 0, SEEK_END) != 0) {
        fclose(fp);
        return 1;
    }
    long fsize = ftell(fp);
    if (fsize < 0 || fseek(fp, 0, SEEK_SET) != 0) {
        fclose(fp);
        return 1;
    }

    size_t size = (size_t)fsize;
    uint8_t *buf = (uint8_t *)malloc(size > 0 ? size : 1);
    if (!buf) {
        fclose(fp);
        return 1;
    }
    if (size > 0 && fread(buf, 1, size, fp) != size) {
        free(buf);
        fclose(fp);
        return 1;
    }
    fclose(fp);

    if (size < 8 || memcmp(buf, DNSCAP_MAGIC, 8) != 0) {
        free(buf);
        return 2;
    }

    audit_summary_t summary;
    memset(&summary, 0, sizeof(summary));

    rr_list_t all_records;
    rr_list_init(&all_records);

    size_t pos = 8;
    while (pos < size) {
        if (size - pos < 6) {
            rr_list_free(&all_records);
            free(buf);
            return 2;
        }
        uint16_t pkt_len = read_le16(buf + pos + 4);
        pos += 6;
        if (pkt_len == 0 || pkt_len > 4096 || size - pos < pkt_len) {
            rr_list_free(&all_records);
            free(buf);
            return 2;
        }

        summary.total_frames++;
        uint8_t *pkt_copy = (uint8_t *)malloc(pkt_len);
        if (!pkt_copy) {
            rr_list_free(&all_records);
            free(buf);
            return 1;
        }
        memcpy(pkt_copy, buf + pos, pkt_len);

        int blocked = 0;
        if (parse_dns_packet(pkt_copy, pkt_len, &all_records, &blocked) == 0) {
            summary.valid_packets++;
            summary.poison_attempts_blocked += blocked;
        } else {
            summary.malformed_packets++;
        }
        free(pkt_copy);
        pos += pkt_len;
    }

    free(buf);
    summary.accepted_records = (int)all_records.count;

    int rc = write_audit_json(out_path, &summary, &all_records);
    rr_list_free(&all_records);
    return (rc == 0) ? 0 : 1;
}
