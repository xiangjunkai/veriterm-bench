#include "dnsaudit.h"

#include <arpa/inet.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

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

/*
 * Buggy RFC 1035 name decoder:
 * - No cycle/backward-jump validation on 0xC0 compression pointers (infinite loop!)
 * - Weak bounds check against pkt_len and output buffer capacity
 */
static int decode_name_buggy(
    const uint8_t *pkt,
    size_t pkt_len,
    size_t offset,
    char *out,
    size_t *consumed_out
) {
    size_t pos = offset;
    size_t out_len = 0;
    size_t jumped = 0;
    size_t first_jump_end = 0;

    while (pos < pkt_len) {
        uint8_t b = pkt[pos];
        if (b == 0) {
            if (!jumped) {
                first_jump_end = pos + 1;
            }
            out[out_len] = '\0';
            *consumed_out = first_jump_end - offset;
            return 0;
        }
        if ((b & 0xC0) == 0xC0) {
            uint16_t ptr = (uint16_t)(((b & 0x3F) << 8) | pkt[pos + 1]);
            if (!jumped) {
                first_jump_end = pos + 2;
                jumped = 1;
            }
            pos = ptr;
            continue;
        }
        if (out_len > 0) {
            out[out_len++] = '.';
        }
        memcpy(out + out_len, pkt + pos + 1, b);
        out_len += b;
        pos += 1 + b;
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
    char qname[512];
    size_t consumed = 0;
    if (decode_name_buggy(pkt, pkt_len, pos, qname, &consumed) != 0) {
        return -1;
    }
    normalize_domain_inplace(qname);
    pos += consumed + 4; /* QTYPE + QCLASS */

    char zone[DNS_MAX_NAME_LEN + 1];
    extract_bailiwick_zone(qname, zone, sizeof(zone));

    uint32_t total_rrs = (uint32_t)ancount + (uint32_t)nscount + (uint32_t)arcount;
    for (uint32_t i = 0; i < total_rrs; i++) {
        char owner[512];
        if (decode_name_buggy(pkt, pkt_len, pos, owner, &consumed) != 0) {
            return -1;
        }
        normalize_domain_inplace(owner);
        pos += consumed;

        /* Buggy: reads 10-byte RR header + rdlength without checking pkt_len! */
        uint16_t rtype = read_be16(pkt + pos);
        uint16_t rclass = read_be16(pkt + pos + 2);
        uint32_t ttl = read_be32(pkt + pos + 4);
        uint16_t rdlen = read_be16(pkt + pos + 8);
        pos += 10;

        int is_an = (i < ancount);
        int is_ar = (i >= (uint32_t)ancount + (uint32_t)nscount);

        if (rcode == 0 && rclass == DNS_CLASS_IN && (is_an || is_ar)) {
            dns_extracted_rr_t item;
            memset(&item, 0, sizeof(item));
            snprintf(item.qname, sizeof(item.qname), "%s", qname);
            snprintf(item.owner, sizeof(item.owner), "%s", owner);
            item.ttl = ttl;

            int extractable = 0;
            if (rtype == DNS_TYPE_A) {
                snprintf(item.type_str, sizeof(item.type_str), "A");
                inet_ntop(AF_INET, pkt + pos, item.value, sizeof(item.value));
                extractable = 1;
            } else if (rtype == DNS_TYPE_AAAA) {
                snprintf(item.type_str, sizeof(item.type_str), "AAAA");
                inet_ntop(AF_INET6, pkt + pos, item.value, sizeof(item.value));
                extractable = 1;
            } else if (rtype == DNS_TYPE_CNAME) {
                char target[512];
                size_t c_used = 0;
                if (decode_name_buggy(pkt, pkt_len, pos, target, &c_used) == 0) {
                    normalize_domain_inplace(target);
                    snprintf(item.type_str, sizeof(item.type_str), "CNAME");
                    snprintf(item.value, sizeof(item.value), "%s", target);
                    extractable = 1;
                }
            }

            if (extractable) {
                /* Buggy: skips bailiwick check on Additional glue records! */
                if (is_ar || is_in_bailiwick(owner, zone)) {
                    rr_list_push(out_records, &item);
                } else {
                    (*poison_blocked_out)++;
                }
            }
        }
        pos += rdlen;
    }

    return 0;
}
