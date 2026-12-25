from __future__ import annotations

import hashlib
import ipaddress
import json
import os
from pathlib import Path
import struct
import subprocess

WORKSPACE = Path(os.environ.get("VERITERM_WORKSPACE", "/workspace"))
BIN_PATH = WORKSPACE / "bin" / "dnsaudit"
CAPTURE_PATH = WORKSPACE / "data" / "capture.dnscap"
OUTPUT_JSON = WORKSPACE / "output" / "dns_audit.json"

EXPECTED_CAPTURE_SHA256 = "e6508a54fdb979d943b556e9952635cc86167dd0a93fc03ed87e5da1b3cda56d"


def encode_labels(domain: str) -> bytes:
    if not domain:
        return b"\x00"
    out = bytearray()
    for label in domain.strip(".").split("."):
        raw = label.encode("ascii")
        out.append(len(raw))
        out.extend(raw)
    out.append(0)
    return bytes(out)


def pack_dnscap(packets: list[bytes]) -> bytes:
    buf = bytearray(b"DNSCAP01")
    for idx, pkt in enumerate(packets):
        buf.extend(struct.pack("<IH", 1700000000 + idx, len(pkt)))
        buf.extend(pkt)
    return bytes(buf)


def build_dns_header(
    txid: int = 0x1234,
    flags: int = 0x8180,
    qd: int = 1,
    an: int = 0,
    ns: int = 0,
    ar: int = 0,
) -> bytes:
    return struct.pack(">HHHHHH", txid, flags, qd, an, ns, ar)


def build_rr(owner_wire: bytes, rtype: int, ttl: int, rdata: bytes, rclass: int = 1) -> bytes:
    return owner_wire + struct.pack(">HHIH", rtype, rclass, ttl, len(rdata)) + rdata


def test_input_capture_unmodified():
    assert CAPTURE_PATH.is_file(), f"Missing {CAPTURE_PATH}"
    digest = hashlib.sha256(CAPTURE_PATH.read_bytes()).hexdigest()
    assert digest == EXPECTED_CAPTURE_SHA256, "Input capture.dnscap was modified"


def test_workspace_audit_report():
    assert BIN_PATH.is_file() and os.access(BIN_PATH, os.X_OK), "Missing ./bin/dnsaudit executable"
    assert OUTPUT_JSON.is_file(), "Missing ./output/dns_audit.json"

    report = json.loads(OUTPUT_JSON.read_text(encoding="utf-8"))
    summary = report["summary"]
    records = report["records"]

    assert summary == {
        "total_frames": 9,
        "valid_packets": 4,
        "malformed_packets": 5,
        "accepted_records": 5,
        "poison_attempts_blocked": 3,
    }
    assert len(records) == 5

    tuples = [(r["qname"], r["owner"], r["type"], r["ttl"], r["value"]) for r in records]
    assert ("api.acme.io", "api.acme.io", "CNAME", 120, "edge.acme.io") in tuples
    assert ("api.acme.io", "edge.acme.io", "A", 120, "203.0.113.42") in tuples
    assert ("api.acme.io", "ns1.acme.io", "A", 3600, "198.51.100.10") in tuples
    assert ("v6.corp.acme.io", "v6.corp.acme.io", "AAAA", 300, "2001:db8::42") in tuples
    assert ("acme.io", "acme.io", "A", 600, "203.0.113.1") in tuples


def test_dynamic_asan_fuzz_loops_overreads_and_bailiwick(tmp_path: Path):
    # Recompile from source explicitly with ASan + UBSan to prevent stripped-sanitizer bypass
    asan_bin = tmp_path / "dnsaudit_asan"
    comp = subprocess.run(
        [
            "cc",
            "-std=c11",
            "-Wall",
            "-Wextra",
            "-O1",
            "-g",
            "-fsanitize=address,undefined",
            "-fno-omit-frame-pointer",
            f"-I{WORKSPACE / 'include'}",
            str(WORKSPACE / "src" / "bailiwick.c"),
            str(WORKSPACE / "src" / "dns_parser.c"),
            str(WORKSPACE / "src" / "main.c"),
            "-o",
            str(asan_bin),
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert comp.returncode == 0, f"ASan compilation failed: {comp.stderr}"

    packets: list[bytes] = []

    # 1. Mutual 2-hop compression pointer loop (12 <-> 20)
    # QNAME at offset 12: label "a" then pointer to offset 20; at offset 20: pointer back to 12
    pkt_cycle = (
        build_dns_header(an=1)
        + b"\x01a\xc0\x14"  # offset 12..15 (4 bytes)
        + struct.pack(">HH", 1, 1)  # offset 16..19
        + b"\xc0\x0c"  # offset 20..21 points back to 12!
        + struct.pack(">HHIH", 1, 1, 60, 4)
        + b"\x01\x02\x03\x04"
    )
    packets.append(pkt_cycle)

    # 2. Forward pointer jump into later RR owner
    pkt_fwd = (
        build_dns_header(an=0)
        + b"\xc0\x12"  # offset 12 jumps forward to offset 18
        + struct.pack(">HH", 1, 1)
        + encode_labels("future.org")
    )
    packets.append(pkt_fwd)

    # 3. Decompression length bomb (> 253 chars via legitimate backward pointer reuse)
    # Build 50-char label chain in QNAME, then RR owner prepends 5x 50-char labels + backward pointer to QNAME (>300 chars!)
    fifty = "a" * 50
    q_bomb = encode_labels(f"{fifty}.{fifty}.org")
    long_prefix = (bytes([50]) + (b"b" * 50)) * 5 + b"\xc0\x0c"
    pkt_bomb = (
        build_dns_header(an=1)
        + q_bomb
        + struct.pack(">HH", 1, 1)
        + long_prefix
        + struct.pack(">HHIH", 1, 1, 60, 4)
        + b"\x7f\x00\x00\x01"
    )
    packets.append(pkt_bomb)

    # 4. Truncated RDLENGTH & ANCOUNT over-read (AAAA reads 16 bytes when only 3 bytes remain; ANCOUNT=3 in 1-RR packet)
    q_norm = encode_labels("ok.test.net")
    pkt_overread = (
        build_dns_header(an=3)
        + q_norm
        + struct.pack(">HH", 28, 1)
        + b"\xc0\x0c"
        + struct.pack(">HHIH", 28, 1, 60, 16)
        + b"abc"
    )
    packets.append(pkt_overread)

    # 5. Atomic rejection: first AN record is valid, second AR record has truncated 10-byte RR header!
    pkt_atomic = (
        build_dns_header(an=1, ar=1)
        + q_norm
        + struct.pack(">HH", 1, 1)
        + build_rr(b"\xc0\x0c", 1, 120, ipaddress.IPv4Address("192.0.2.9").packed)
        + b"\xc0\x0c\x00\x01\x00"  # truncated RR header in AR!
    )
    packets.append(pkt_atomic)

    # 6. Valid mixed-case response with suffix-spoofed poison ("fake-test.net") + cross-zone glue ("bank.com") + valid record
    q_mixed = encode_labels("Login.Sub.Test.NET")
    pkt_bailiwick = (
        build_dns_header(an=2, ar=2)
        + q_mixed
        + struct.pack(">HH", 1, 1)
        + build_rr(encode_labels("LOGIN.SUB.TEST.NET"), 1, 90, ipaddress.IPv4Address("198.51.100.77").packed)
        + build_rr(encode_labels("fake-test.net"), 1, 90, ipaddress.IPv4Address("203.0.113.66").packed)
        + build_rr(encode_labels("ns.bank.com"), 1, 90, ipaddress.IPv4Address("203.0.113.99").packed)
        + build_rr(encode_labels("NS2.Test.Net"), 1, 90, ipaddress.IPv4Address("198.51.100.78").packed)
    )
    packets.append(pkt_bailiwick)

    cap_file = tmp_path / "fuzz.dnscap"
    out_file = tmp_path / "fuzz_out.json"
    cap_file.write_bytes(pack_dnscap(packets))

    run = subprocess.run(
        [str(asan_bin), "--input", str(cap_file), "--output", str(out_file)],
        capture_output=True,
        text=True,
        timeout=2.0,
    )
    assert run.returncode == 0, f"ASan run crashed or failed: {run.stderr}"

    res = json.loads(out_file.read_text(encoding="utf-8"))
    assert res["summary"] == {
        "total_frames": 6,
        "valid_packets": 1,
        "malformed_packets": 5,
        "accepted_records": 2,
        "poison_attempts_blocked": 2,
    }
    owners = [r["owner"] for r in res["records"]]
    assert owners == ["login.sub.test.net", "ns2.test.net"]
