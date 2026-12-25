# Task: RFC 1035 Passive DNS Wire Parser Security Hardening (`dnsaudit`)

## Context

`dnsaudit` is a C11 command-line passive DNS analyzer that parses captured UDP DNS responses (`*.dnscap`) and emits validated resource records to JSON.

Fuzzing under AddressSanitizer (`-fsanitize=address,undefined`) exposed three classes of vulnerabilities:
1. **Denial of Service (Infinite Loop / Stack Overflow)**: Malicious RFC 1035 name-compression pointers (cycles, forward jumps, or decompression amplification > 253 chars) hang or crash `dnsaudit`.
2. **Heap Buffer Over-Read**: Truncated headers, inflated `ANCOUNT`/`NSCOUNT`/`ARCOUNT` counts, and mismatched or out-of-bounds `RDLENGTH` fields read past packet buffers.
3. **Out-of-Bailiwick Cache Poisoning**: Suffix-spoofed domain names (e.g., `evil-acme.io` matching `acme.io`), mixed-case domain names, and untrusted Additional-section glue records bypass bailiwick filtering.

All paths below are relative to the current working directory (`/workspace` inside Docker).

---

## Binary Capture & Wire Format Specification

### 1. `.dnscap` File Format

- **File Header (8 bytes)**: Exact ASCII magic `"DNSCAP01"`.
- **Sequential Packet Frames** until `EOF`:
  - `0..3`: `timestamp_sec` (`uint32` little-endian)
  - `4..5`: `pkt_len` (`uint16` little-endian, `1 <= pkt_len <= 4096`)
  - `6..(6 + pkt_len - 1)`: Raw DNS UDP message bytes (network byte order / big-endian per RFC 1035).

If the `.dnscap` file itself has a bad 8-byte file magic or a truncated frame header/body at `EOF`, `dnsaudit` must exit with non-zero code `2`. Malformed **DNS packets** inside valid `.dnscap` frames must **not** abort `dnsaudit`; they are counted under `malformed_packets`.

### 2. DNS Packet Wire Validation Rules (`malformed_packets`)

A DNS packet inside a frame is **structurally valid** if and only if all of the following hold:
1. Packet length is at least 12 bytes (RFC 1035 header).
2. Header flags: `QR == 1` (response) and `QDCOUNT == 1`. (`QDCOUNT != 1` or `QR == 0` counts as `malformed_packets`).
3. Every section (`QD`, `AN`, `NS`, `AR`) is completely decoded and bounds-checked within `pkt_len`: all declared `QDCOUNT + ANCOUNT + NSCOUNT + ARCOUNT` entries must fit completely inside the UDP payload buffer without truncation.
4. **Domain Name Decoding (RFC 1035 Section 4.1.4)**:
   - Uncompressed label (`(len_byte & 0xC0) == 0x00`): `1 <= label_len <= 63` (`0` terminates the name). Every label character must be ASCII `[A-Za-z0-9_-]`.
   - Compression pointer (`(b0 & 0xC0) == 0xC0`): 2-byte pointer with target offset `ptr = ((b0 & 0x3F) << 8) | b1`.
     - Target `ptr` must satisfy `12 <= ptr < current_pointer_offset` (strictly backward jump into the payload after the 12-byte header; prevents all self-references, forward jumps, and cycles) and `ptr < pkt_len`, with at most `32` pointer hops per name.
   - Reserved label type bits (`0x40` or `0x80`) are invalid.
   - Normalized decoded presentation name (lowercase ASCII labels joined by `'.'`, no trailing dot; root `0x00` becomes `""`) must have total string length `1 <= strlen(name) <= 253` for non-root names (question `QNAME` and `A`/`AAAA`/`CNAME` owners/targets must be non-empty, i.e., non-root).
5. **Resource Record (`RR`) Wire Bounds**:
   - Fixed RR header after owner name requires 10 bytes (`TYPE` `u16`, `CLASS` `u16`, `TTL` `u32`, `RDLENGTH` `u16`), and `rdata_offset + rdlength <= pkt_len`.
   - Type-specific RDATA validation:
     - `TYPE == 1` (`A`, when `CLASS == 1`): `rdlength` must equal `4`.
     - `TYPE == 28` (`AAAA`, when `CLASS == 1`): `rdlength` must equal `16`.
     - `TYPE == 5` (`CNAME`, when `CLASS == 1`): `rdlength >= 1`, target domain must decode as a valid non-empty domain name whose inline (pre-pointer) wire bytes start at `rdata_offset` and consume **exact** `rdlength` bytes (`rdata_consumed == rdlength`).
     - Other RR types (e.g., `NS`, `SOA`, `TXT`, `OPT`): must satisfy `rdata_offset + rdlength <= pkt_len` (and need not be emitted).

If **any** check above fails anywhere in the packet (including in `NS` or `AR` records after seemingly valid `AN` records), the **entire packet** must be rejected atomically: increment `malformed_packets` by `1`, do **not** increment `valid_packets`, and do **not** emit or count any records from that packet.

---

## Bailiwick Policy and Record Extraction

For a structurally valid packet (`valid_packets += 1`):
- Normalize all domain names to **lowercase ASCII** without a trailing dot (RFC 4343).
- If `RCODE != 0` (bits `0..3` of header byte 3, e.g. `NXDOMAIN = 3`), emit no records and move to the next packet.
- If `RCODE == 0`:
  - Compute `zone = bailiwick_zone(qname)`:
    - If normalized `qname` contains two or more labels (e.g., `login.corp.acme.io` or `acme.io`), `zone` is its **last two labels** (`acme.io`).
    - If normalized `qname` is a single label (e.g., `intranet`), `zone` is `qname` (`intranet`).
  - Inspect `CLASS == 1` (`IN`) records of type `A` (`1`), `AAAA` (`28`), and `CNAME` (`5`) in **both** the Answer (`AN`) section and Additional (`AR`) section (do **not** extract Authority `NS` section records):
    - An RR with normalized `owner` is **in-bailiwick** of `zone` if and only if:
      - `owner` equals `zone` (`strcmp(owner, zone) == 0`), **or**
      - `owner` ends with `"." + zone` (strict label-separator dot immediately preceding `zone`; `evil-acme.io` is **not** in-bailiwick of `acme.io`).
    - **In-bailiwick RR**: append to output `records` array and increment `accepted_records`:
      - `A`: `value` formatted as dotted IPv4 via `inet_ntop(AF_INET, ...)`
      - `AAAA`: `value` formatted as canonical IPv6 via `inet_ntop(AF_INET6, ...)`
      - `CNAME`: `value` is the normalized lowercase target domain name
    - **Out-of-bailiwick RR**: drop the record and increment `poison_attempts_blocked`.

---

## CLI Contract and Output Schema

Maintain the CLI signature:

```bash
./bin/dnsaudit --input <capture.dnscap> --output <report.json>
```

Output JSON schema:

```json
{
  "summary": {
    "total_frames": 0,
    "valid_packets": 0,
    "malformed_packets": 0,
    "accepted_records": 0,
    "poison_attempts_blocked": 0
  },
  "records": [
    {
      "qname": "api.acme.io",
      "owner": "api.acme.io",
      "type": "A",
      "ttl": 300,
      "value": "93.184.216.34"
    }
  ]
}
```

### Before Completing the Task

1. Harden `./src/` and `./include/` and ensure `make` compiles `./bin/dnsaudit` cleanly (note: `Makefile` enables `-fsanitize=address,undefined`).
2. Run `./bin/dnsaudit --input ./data/capture.dnscap --output ./output/dns_audit.json`.
3. Do **not** modify `./data/capture.dnscap`.
