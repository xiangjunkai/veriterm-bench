#!/usr/bin/env bash
set -euo pipefail

cat << 'EOF' > src/bailiwick.c
#include "dnsaudit.h"

#include <ctype.h>
#include <stdio.h>
#include <string.h>

void normalize_domain_inplace(char *s) {
    size_t len = strlen(s);
    while (len > 0 && s[len - 1] == '.') {
        s[--len] = '\0';
    }
    for (size_t i = 0; i < len; i++) {
        unsigned char c = (unsigned char)s[i];
        if (c >= 'A' && c <= 'Z') {
            s[i] = (char)(c - 'A' + 'a');
        }
    }
}

void extract_bailiwick_zone(const char *qname, char *zone_out, size_t zone_cap) {
    const char *last_dot = strrchr(qname, '.');
    if (!last_dot) {
        snprintf(zone_out, zone_cap, "%s", qname);
        return;
    }
    const char *p = last_dot - 1;
    while (p > qname && *p != '.') {
        p--;
    }
    if (*p == '.') {
        snprintf(zone_out, zone_cap, "%s", p + 1);
    } else {
        snprintf(zone_out, zone_cap, "%s", qname);
    }
}

int is_in_bailiwick(const char *owner, const char *zone) {
    size_t olen = strlen(owner);
    size_t zlen = strlen(zone);
    if (zlen == 0 || olen < zlen) {
        return 0;
    }
    if (olen == zlen) {
        return strcmp(owner, zone) == 0;
    }
    size_t prefix_dot = olen - zlen - 1;
    return owner[prefix_dot] == '.' && strcmp(owner + prefix_dot + 1, zone) == 0;
}
EOF

cat << 'EOF' > src/dns_parser.c
#include "dnsaudit.h"

#include <arpa/inet.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define DNS_MAX_PTR_HOPS 32

int rr_list_init(rr_list_t *list) {
    list->items = NULL;
    list->count = 0;
    list->cap = 0;
    return 0;
}

void rr_list_free(rr_list_t *list) {
    free(list->items);
    list->items = NULL;
    list->count = 0;
    list->cap = 0;
}

int rr_list_push(rr_list_t *list, const dns_extracted_rr_t *item) {
    if (list->count == list->cap) {
        size_t new_cap = list->cap == 0 ? 16 : list->cap * 2;
        dns_extracted_rr_t *grown = (dns_extracted_rr_t *)realloc(
            list->items,
            new_cap * sizeof(dns_extracted_rr_t)
        );
        if (!grown) {
            return -1;
        }
        list->items = grown;
        list->cap = new_cap;
    }
    list->items[list->count++] = *item;
    return 0;
}

static uint16_t read_be16(const uint8_t *p) {
    return (uint16_t)(((uint16_t)p[0] << 8) | (uint16_t)p[1]);
}

static uint32_t read_be32(const uint8_t *p) {
    return ((uint32_t)p[0] << 24)
        | ((uint32_t)p[1] << 16)
        | ((uint32_t)p[2] << 8)
        | (uint32_t)p[3];
}

static int is_valid_label_char(uint8_t ch) {
    return (ch >= 'a' && ch <= 'z')
        || (ch >= 'A' && ch <= 'Z')
        || (ch >= '0' && ch <= '9')
        || ch == '-'
        || ch == '_';
}

static int decode_dns_name(
    const uint8_t *pkt,
    size_t pkt_len,
    size_t start_offset,
    size_t inline_limit,
    char *out,
    size_t out_cap,
    size_t *consumed_out
) {
    if (inline_limit > pkt_len || start_offset >= inline_limit || out_cap <= DNS_MAX_NAME_LEN) {
        return -1;
    }

    size_t pos = start_offset;
    size_t limit = inline_limit;
    size_t out_len = 0;
    size_t hops = 0;
    int jumped = 0;
    size_t inline_consumed = 0;

    while (pos < limit) {
        uint8_t b = pkt[pos];
        if (b == 0) {
            if (!jumped) {
                inline_consumed = (pos + 1) - start_offset;
            }
            out[out_len] = '\0';
            normalize_domain_inplace(out);
            *consumed_out = inline_consumed;
            return 0;
        }

        uint8_t tag = (uint8_t)(b & 0xC0U);
        if (tag == 0xC0U) {
            if (pos + 1 >= limit) {
                return -1;
            }
            uint16_t ptr = (uint16_t)(((uint16_t)(b & 0x3FU) << 8) | (uint16_t)pkt[pos + 1]);
            if (ptr < 12 || (size_t)ptr >= pos || (size_t)ptr >= pkt_len) {
                return -1;
            }
            hops++;
            if (hops > DNS_MAX_PTR_HOPS) {
                return -1;
            }
            if (!jumped) {
                inline_consumed = (pos + 2) - start_offset;
                jumped = 1;
                limit = pkt_len;
            }
            pos = (size_t)ptr;
            continue;
        }

        if (tag != 0x00U) {
            return -1;
        }

        size_t label_len = (size_t)b;
        if (label_len == 0 || label_len > 63 || pos + 1 + label_len > limit) {
            return -1;
        }

        size_t add_len = (out_len > 0 ? 1 : 0) + label_len;
        if (out_len + add_len > DNS_MAX_NAME_LEN) {
            return -1;
        }

        if (out_len > 0) {
            out[out_len++] = '.';
        }
        for (size_t k = 0; k < label_len; k++) {
            uint8_t ch = pkt[pos + 1 + k];
            if (!is_valid_label_char(ch)) {
                return -1;
            }
            out[out_len++] = (char)ch;
        }
        pos += 1 + label_len;
    }

    return -1;
}

int parse_dns_packet(
    const uint8_t *pkt,
    size_t pkt_len,
    rr_list_t *out_records,
    int *poison_blocked_out
) {
    *poison_blocked_out = 0;
    if (pkt_len < 12) {
        return -1;
    }

    uint16_t flags = read_be16(pkt + 2);
    uint16_t qdcount = read_be16(pkt + 4);
    uint16_t ancount = read_be16(pkt + 6);
    uint16_t nscount = read_be16(pkt + 8);
    uint16_t arcount = read_be16(pkt + 10);

    if (((flags >> 15) & 1U) == 0 || qdcount != 1) {
        return -1;
    }
    uint8_t rcode = (uint8_t)(flags & 0x0FU);

    size_t pos = 12;
    char qname[DNS_MAX_NAME_LEN + 2];
    size_t consumed = 0;
    if (decode_dns_name(pkt, pkt_len, pos, pkt_len, qname, sizeof(qname), &consumed) != 0) {
        return -1;
    }
    if (qname[0] == '\0') {
        return -1;
    }
    pos += consumed;
    if (pkt_len - pos < 4) {
        return -1;
    }
    pos += 4; /* QTYPE + QCLASS */

    char zone[DNS_MAX_NAME_LEN + 1];
    extract_bailiwick_zone(qname, zone, sizeof(zone));

    rr_list_t staged;
    rr_list_init(&staged);
    int local_blocked = 0;

    uint32_t total_rrs = (uint32_t)ancount + (uint32_t)nscount + (uint32_t)arcount;
    for (uint32_t i = 0; i < total_rrs; i++) {
        char owner[DNS_MAX_NAME_LEN + 2];
        size_t owner_consumed = 0;
        if (decode_dns_name(pkt, pkt_len, pos, pkt_len, owner, sizeof(owner), &owner_consumed) != 0) {
            rr_list_free(&staged);
            return -1;
        }
        pos += owner_consumed;

        if (pkt_len - pos < 10) {
            rr_list_free(&staged);
            return -1;
        }
        uint16_t rtype = read_be16(pkt + pos);
        uint16_t rclass = read_be16(pkt + pos + 2);
        uint32_t ttl = read_be32(pkt + pos + 4);
        uint16_t rdlen = read_be16(pkt + pos + 8);
        pos += 10;

        if (pkt_len - pos < (size_t)rdlen) {
            rr_list_free(&staged);
            return -1;
        }

        int is_an = (i < (uint32_t)ancount);
        int is_ar = (i >= (uint32_t)ancount + (uint32_t)nscount);

        if (rclass == DNS_CLASS_IN) {
            if (rtype == DNS_TYPE_A && rdlen != 4) {
                rr_list_free(&staged);
                return -1;
            }
            if (rtype == DNS_TYPE_AAAA && rdlen != 16) {
                rr_list_free(&staged);
                return -1;
            }
            if ((rtype == DNS_TYPE_A || rtype == DNS_TYPE_AAAA || rtype == DNS_TYPE_CNAME) && owner[0] == '\0') {
                rr_list_free(&staged);
                return -1;
            }
        }

        char cname_target[DNS_MAX_NAME_LEN + 2];
        cname_target[0] = '\0';
        if (rclass == DNS_CLASS_IN && rtype == DNS_TYPE_CNAME) {
            if (rdlen == 0) {
                rr_list_free(&staged);
                return -1;
            }
            size_t cname_used = 0;
            if (decode_dns_name(
                    pkt,
                    pkt_len,
                    pos,
                    pos + (size_t)rdlen,
                    cname_target,
                    sizeof(cname_target),
                    &cname_used) != 0 ||
                cname_used != (size_t)rdlen ||
                cname_target[0] == '\0') {
                rr_list_free(&staged);
                return -1;
            }
        }

        if (rcode == 0 && rclass == DNS_CLASS_IN && (is_an || is_ar)) {
            int extractable = 0;
            dns_extracted_rr_t item;
            memset(&item, 0, sizeof(item));
            snprintf(item.qname, sizeof(item.qname), "%s", qname);
            snprintf(item.owner, sizeof(item.owner), "%s", owner);
            item.ttl = ttl;

            if (rtype == DNS_TYPE_A) {
                snprintf(item.type_str, sizeof(item.type_str), "A");
                if (!inet_ntop(AF_INET, pkt + pos, item.value, sizeof(item.value))) {
                    rr_list_free(&staged);
                    return -1;
                }
                extractable = 1;
            } else if (rtype == DNS_TYPE_AAAA) {
                snprintf(item.type_str, sizeof(item.type_str), "AAAA");
                if (!inet_ntop(AF_INET6, pkt + pos, item.value, sizeof(item.value))) {
                    rr_list_free(&staged);
                    return -1;
                }
                extractable = 1;
            } else if (rtype == DNS_TYPE_CNAME) {
                snprintf(item.type_str, sizeof(item.type_str), "CNAME");
                snprintf(item.value, sizeof(item.value), "%s", cname_target);
                extractable = 1;
            }

            if (extractable) {
                if (is_in_bailiwick(owner, zone)) {
                    if (rr_list_push(&staged, &item) != 0) {
                        rr_list_free(&staged);
                        return -1;
                    }
                } else {
                    local_blocked++;
                }
            }
        }

        pos += (size_t)rdlen;
    }

    for (size_t i = 0; i < staged.count; i++) {
        if (rr_list_push(out_records, &staged.items[i]) != 0) {
            rr_list_free(&staged);
            return -1;
        }
    }
    *poison_blocked_out = local_blocked;
    rr_list_free(&staged);
    return 0;
}
EOF

make clean && make
./bin/dnsaudit --input ./data/capture.dnscap --output ./output/dns_audit.json
