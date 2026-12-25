#ifndef DNSAUDIT_H
#define DNSAUDIT_H

#include <stddef.h>
#include <stdint.h>

#define DNS_MAX_NAME_LEN 253
#define DNSCAP_MAGIC "DNSCAP01"

#define DNS_TYPE_A 1
#define DNS_TYPE_CNAME 5
#define DNS_TYPE_AAAA 28
#define DNS_CLASS_IN 1

typedef struct {
    char qname[DNS_MAX_NAME_LEN + 1];
    char owner[DNS_MAX_NAME_LEN + 1];
    char type_str[8];
    uint32_t ttl;
    char value[DNS_MAX_NAME_LEN + 1];
} dns_extracted_rr_t;

typedef struct {
    dns_extracted_rr_t *items;
    size_t count;
    size_t cap;
} rr_list_t;

typedef struct {
    int total_frames;
    int valid_packets;
    int malformed_packets;
    int accepted_records;
    int poison_attempts_blocked;
} audit_summary_t;

void normalize_domain_inplace(char *s);
void extract_bailiwick_zone(const char *qname, char *zone_out, size_t zone_cap);
int is_in_bailiwick(const char *owner, const char *zone);

int rr_list_init(rr_list_t *list);
void rr_list_free(rr_list_t *list);
int rr_list_push(rr_list_t *list, const dns_extracted_rr_t *item);

/*
 * Parse a single UDP DNS packet.
 * Returns:
 *   0 if structurally valid (appends accepted RRs to out_records and adds blocked count)
 *  -1 if packet is structurally malformed (out_records must remain unchanged)
 */
int parse_dns_packet(
    const uint8_t *pkt,
    size_t pkt_len,
    rr_list_t *out_records,
    int *poison_blocked_out
);

#endif
