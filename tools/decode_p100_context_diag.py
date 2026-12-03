#!/usr/bin/env python3
"""Decode bounded GP100 first-PBENTRY notes from an existing dmesg log.

This program reads a file or stdin only. It does not open GPU devices, sample
registers, invoke subprocesses, or infer that a captured fault has been fixed.
The note schema is emitted by src/nvidia/src/gpu/p100_context_diag.rs.

Example: python3 tools/decode_p100_context_diag.py dmesg.log
Exit 0 means at least one complete capture and no framing/input errors. A
complete capture can still contain unavailable reads or mismatching anchors.
Exit 2 means missing, malformed, incomplete, or bounded/truncated input.
"""
import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import re
import sys


NOTE_BASE = 0x50310000
WORD_NOTE_BASE = NOTE_BASE + 0x20
PBENTRY = 0x00040000
MAX_PBDMAS = 14
FIELDS = (
    ("intr0_before", 0x108), ("channel_before", 0x120), ("intr1", 0x148),
    ("gp_put", 0x000), ("gp_get", 0x014), ("gp_base_lo", 0x048),
    ("gp_base_hi", 0x04C), ("gp_fetch", 0x050), ("get_lo", 0x018),
    ("get_hi", 0x01C), ("pb_fetch_lo", 0x054), ("pb_fetch_hi", 0x058),
    ("pb_header", 0x084), ("pb_count", 0x088), ("hdr_shadow", 0x118),
    ("subdevice", 0x094), ("target", 0x0AC), ("status", 0x100),
    ("intr_enable0", 0x10C), ("pfifo_intr0", 0x2100),
    ("pbdma_pending", 0x25A0), ("mmu_fault_id", 0x259C),
    ("hub_mmu_fault_status", 0x100E60), ("channel_after", 0x120),
    ("intr0_after", 0x108),
)
ABSOLUTE_INDICES = frozenset(range(19, 23))
EXPECTED_CODES = tuple(range(NOTE_BASE, NOTE_BASE + 5)) + tuple(
    range(WORD_NOTE_BASE, WORD_NOTE_BASE + len(FIELDS))
)
WORD_MASK = (1 << len(FIELDS)) - 1
ANCHOR_MASK = (1 << 0) | (1 << 1) | (1 << 23) | (1 << 24)
MARKER = "bringup note"
BDF_RE = re.compile(r"(?<![0-9a-fA-F:])([0-9a-fA-F]{4}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-7]):\s*$")
NOTE_RE = re.compile(r"\s+([0-9a-fA-F]{8})\s+([0-9a-fA-F]{8})\s*$")


@dataclass(frozen=True)
class Limits:
    max_bytes: int = 32 * 1024 * 1024
    max_line_bytes: int = 4096
    max_captures: int = 128
    max_errors: int = 128

    def __post_init__(self):
        if min(self.max_bytes, self.max_line_bytes, self.max_captures, self.max_errors) < 1:
            raise ValueError("all input limits must be positive")


def readable(value):
    return value != 0xFFFFFFFF and value >> 20 != 0xBAD


class Decoder:
    def __init__(self, limits):
        self.limits = limits
        self.pending = {}
        self.quarantined = set()
        self.captures = []
        self.errors = []
        self.started = 0
        self.bytes_read = 0
        self.lines_read = 0
        self.diagnostic_notes = 0
        self.discarded_notes = 0
        self.input_truncated = False
        self.stop = False

    def error(self, line, reason, bdf=None):
        if len(self.errors) >= self.limits.max_errors:
            self.input_truncated = True
            self.stop = True
            return
        item = {"line": line, "reason": reason}
        if bdf is not None:
            item["bdf"] = bdf
        self.errors.append(item)

    def abandon(self, bdf, line, reason, status="invalid"):
        frame = self.pending.pop(bdf, None)
        if frame is not None:
            self.captures.append({
                "bdf": bdf, "status": status,
                "first_line": frame["first_line"], "last_line": line,
                "received_notes": len(frame["values"]),
                "missing_codes": [f"0x{code:08x}" for code in EXPECTED_CODES[len(frame["values"]):]],
                "reason": reason,
            })
        self.quarantined.add(bdf)

    def malformed(self, line, reason, bdf=None):
        self.error(line, reason, bdf)
        if bdf is not None:
            self.abandon(bdf, line, reason)
        else:
            # A diagnostic line without an attributable BDF could belong to any
            # in-progress capture. Never stitch those frames across the gap.
            for device in list(self.pending):
                self.abandon(device, line, reason)

    def finish_frame(self, bdf, frame, line):
        values = frame["values"]
        gpu_id, unit, passes, unavailable, reported_match = values[:5]
        words = values[5:]
        reason = None
        observed_unavailable = sum(1 << i for i, value in enumerate(words) if not readable(value))
        match = (
            unavailable & ANCHOR_MASK == 0
            and words[0] == words[24]
            and words[1] == words[23]
        )
        if unit >= MAX_PBDMAS:
            reason = "PBDMA unit exceeds the producer's capture bound"
        elif unavailable & ~WORD_MASK:
            reason = "unavailable mask contains undefined bits"
        elif unavailable != observed_unavailable:
            reason = "unavailable mask disagrees with the retained raw values"
        elif not readable(words[0]) or words[0] & PBENTRY == 0:
            reason = "initial interrupt is not a readable PBENTRY event"
        elif reported_match not in (0, 1) or reported_match != int(match):
            reason = "reported anchor match disagrees with the raw anchors"
        if reason is not None:
            self.pending[bdf] = frame
            self.abandon(bdf, line, reason)
            self.error(line, reason, bdf)
            return
        warnings = []
        if unavailable:
            warnings.append("one or more register reads were unavailable")
        if not match:
            warnings.append("channel or interrupt anchors were unavailable or changed; capture coherence is unproven")
        base = 0x40000 + unit * 0x2000
        self.captures.append({
            "bdf": bdf, "status": "complete", "gpu_id": gpu_id, "unit": unit,
            "service_passes": passes, "first_line": frame["first_line"], "last_line": line,
            "unavailable_mask": f"0x{unavailable:08x}", "anchors_match": match,
            "warnings": warnings,
            "registers": {
                name: {"bar0_offset": f"0x{offset if index in ABSOLUTE_INDICES else base + offset:08x}",
                       "value": f"0x{words[index]:08x}",
                       "unavailable": bool(unavailable & (1 << index))}
                for index, (name, offset) in enumerate(FIELDS)
            },
        })

    def note(self, bdf, code, value, line):
        self.diagnostic_notes += 1
        if code == NOTE_BASE:
            if bdf in self.pending:
                reason = "unexpected capture header before the preceding capture finished"
                self.abandon(bdf, line, reason)
                self.error(line, reason, bdf)
                # The second header could be a duplicated line. Reject it too;
                # only a later explicit header can restart this device's frame.
                self.discarded_notes += 1
                return
            if self.started >= self.limits.max_captures:
                self.error(line, "capture limit exceeded", bdf)
                self.input_truncated = True
                self.stop = True
                return
            self.quarantined.discard(bdf)
            self.started += 1
            self.pending[bdf] = {"first_line": line, "values": [value]}
            return
        if bdf in self.quarantined:
            self.discarded_notes += 1
            return
        frame = self.pending.get(bdf)
        if frame is None:
            self.malformed(line, "diagnostic field without a preceding capture header", bdf)
            self.discarded_notes += 1
            return
        expected = EXPECTED_CODES[len(frame["values"])]
        if code != expected:
            self.malformed(line, f"expected note 0x{expected:08x}, received 0x{code:08x}", bdf)
            self.discarded_notes += 1
            return
        frame["values"].append(value)
        if len(frame["values"]) == len(EXPECTED_CODES):
            self.pending.pop(bdf)
            self.finish_frame(bdf, frame, line)

    def line(self, data, number):
        text = data.decode("utf-8", errors="replace").rstrip("\r\n")
        prefix, marker, tail = text.partition(MARKER)
        if not marker or not tail.lstrip().lower().startswith("5031"):
            return
        found = BDF_RE.search(prefix)
        bdf = found.group(1).lower() if found is not None else None
        if bdf is None or int(bdf.split(":")[2].split(".")[0], 16) > 31:
            self.malformed(number, "diagnostic note has no valid attributable PCI BDF")
            return
        fields = NOTE_RE.fullmatch(tail)
        if fields is None:
            self.malformed(number, "malformed diagnostic code/value or trailing data", bdf)
            return
        code, value = (int(item, 16) for item in fields.groups())
        if code not in EXPECTED_CODES:
            self.malformed(number, f"unknown diagnostic note 0x{code:08x}", bdf)
            return
        self.note(bdf, code, value, number)

    def finish(self):
        for bdf in list(self.pending):
            reason = "input ended before the capture finished"
            self.abandon(bdf, self.lines_read, reason, status="incomplete")
            self.error(self.lines_read, reason, bdf)
        complete = sum(item["status"] == "complete" for item in self.captures)
        return {
            "schema": "nvdriver.p100_context_diag.v1",
            "source": "existing kernel log; no hardware accessed by decoder",
            "interpretation": "raw observations only; matching anchors do not prove atomicity or a working CUDA context",
            "input_truncated": self.input_truncated,
            "bytes_read": self.bytes_read, "lines_read": self.lines_read,
            "diagnostic_notes": self.diagnostic_notes, "discarded_notes": self.discarded_notes,
            "complete_captures": complete,
            "ok": complete > 0 and not self.errors and not self.input_truncated,
            "captures": self.captures, "errors": self.errors,
        }


def decode(stream, limits=Limits()):
    """Consume a binary stream with bounded line, input, capture and error storage."""
    decoder = Decoder(limits)
    while not decoder.stop:
        remaining = limits.max_bytes - decoder.bytes_read
        data = stream.readline(min(limits.max_line_bytes + 1, remaining + 1))
        if not data:
            break
        decoder.lines_read += 1
        decoder.bytes_read += len(data)
        if len(data) > limits.max_line_bytes:
            decoder.error(decoder.lines_read, "line byte limit exceeded")
            decoder.input_truncated = True
            break
        if decoder.bytes_read > limits.max_bytes:
            decoder.error(decoder.lines_read, "input byte limit exceeded")
            decoder.input_truncated = True
            break
        decoder.line(data, decoder.lines_read)
    return decoder.finish()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", help="existing dmesg/journal text file, or - for stdin")
    parser.add_argument("-o", "--output", type=Path, help="new JSON file (existing files are never replaced)")
    args = parser.parse_args(argv)
    try:
        if args.log == "-":
            result = decode(sys.stdin.buffer)
        else:
            with open(args.log, "rb") as stream:
                result = decode(stream)
        encoded = json.dumps(result, indent=2) + "\n"
        if args.output is None:
            sys.stdout.write(encoded)
        else:
            with args.output.open("x", encoding="utf-8") as output:
                output.write(encoded)
    except (OSError, ValueError) as error:
        print(f"decode_p100_context_diag: {error}", file=sys.stderr)
        return 2
    return 0 if result["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
