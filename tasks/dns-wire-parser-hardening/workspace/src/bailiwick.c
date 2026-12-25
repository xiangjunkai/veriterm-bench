#include "dnsaudit.h"

#include <stdio.h>
#include <string.h>

void normalize_domain_inplace(char *s) {
    /* Buggy: leaves uppercase letters untouched */
    size_t len = strlen(s);
    if (len > 0 && s[len - 1] == '.') {
        s[len - 1] = '\0';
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
    /* Buggy: suffix match without checking preceding '.' label boundary! */
    size_t olen = strlen(owner);
    size_t zlen = strlen(zone);
    if (olen < zlen) {
        return 0;
    }
    return strcmp(owner + (olen - zlen), zone) == 0;
}
