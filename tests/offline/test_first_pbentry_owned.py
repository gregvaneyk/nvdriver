"""Offline first-entry capture checks; all addresses and bytes are synthetic.

The first-slot counters and 32/684-byte lengths reproduce the capture contract
in docs/pascal-validation-2026-12-03/p100-pbdma-first-entry.md. These tests do
not establish which bytes a GPU fetched or whether it completed any work.
"""
import copy
import io
import json
import struct
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
from first_pbentry_owned import PBENTRY, snapshot_unit, watch


GP = 0x201200000
PB = 0x204200000
PUSH = struct.pack("<8I", *range(8))
FIRST = {
    "0x108": PBENTRY,
    "0x48": GP & 0xffffffff,
    "0x4c": (GP >> 32) | (10 << 16),
    "pbentry": {
        "intr0_after": PBENTRY,
        "gp_put": 1, "gp_get": 1, "gp_fetch": 1,
        "get": PB & 0xffffffff, "get_hi": PB >> 32,
        "pb_fetch": (PB + 32) & 0xffffffff, "pb_fetch_hi": PB >> 32,
    },
}


def entry(size=32, base=PB):
    return struct.pack("<II", base & 0xffffffff,
                       (base >> 32) | ((size // 4) << 10))


def reader(slot=None, push=PUSH):
    return Mock(side_effect=lambda addr, size: {
        (GP, 8): entry() if slot is None else slot,
        (PB, 32): push,
    }[addr, size])


class FirstEntryTests(unittest.TestCase):
    def test_valid_first_entry_reads_only_bounded_prefix_then_rechecks_slot(self):
        for size in (32, 684):
            with self.subTest(size=size):
                sample = copy.deepcopy(FIRST)
                sample["pbentry"]["pb_fetch"] = (PB + size) & 0xffffffff
                read = reader(entry(size))
                result = snapshot_unit(0, sample, read)
                self.assertNotIn("unavailable", result)
                self.assertEqual(result["push_bytes"], size)
                self.assertEqual(result["push_words"], [hex(n) for n in range(8)])
                self.assertEqual(read.call_args_list,
                                 [call(GP, 8), call(PB, 32), call(GP, 8)])

    def test_changed_slot_does_not_publish_push_words(self):
        read = Mock(side_effect=[entry(), PUSH, entry(base=PB + 4096)])
        result = snapshot_unit(1, copy.deepcopy(FIRST), read)
        self.assertIn("GPFIFO slot changed", result.get("unavailable", ""))
        self.assertNotIn("push_words", result)
        self.assertEqual(read.call_count, 3)

    def test_short_slot_and_short_push_are_unavailable_not_partial_evidence(self):
        for responses in ([entry()[:7]], [entry(), PUSH[:16]],
                          [entry(), PUSH[:31]], [entry(), PUSH, entry()[:7]]):
            with self.subTest(responses=responses):
                result = snapshot_unit(0, copy.deepcopy(FIRST), Mock(side_effect=responses))
                self.assertIn("unavailable", result)
                self.assertNotIn("push_words", result)

    def test_invalid_register_words_are_rejected_before_memory_reads(self):
        fields = ((None, "0x108"), (None, "0x48"), (None, "0x4c"),
                  ("pbentry", "intr0_after"), ("pbentry", "get"),
                  ("pbentry", "get_hi"), ("pbentry", "pb_fetch"),
                  ("pbentry", "pb_fetch_hi"))
        for parent, field in fields:
            for value in (-1, 1 << 32, True, 1.0, "2", None, 0xffffffff, 0xbadf5040):
                with self.subTest(field=field, value=value):
                    sample = copy.deepcopy(FIRST)
                    (sample if parent is None else sample[parent])[field] = value
                    read = reader()
                    result = snapshot_unit(0, sample, read)
                    self.assertIn("unavailable", result)
                    self.assertNotIn("push_words", result)
                    read.assert_not_called()

    def test_bad_register_marker_cannot_be_masked_into_a_plausible_pointer(self):
        # The old code masks this unreadable high word to 0x40, then accepts a
        # fake same-VA mapping as evidence. The reader must not be called at all.
        sample = copy.deepcopy(FIRST)
        sample["0x4c"] = 0xbadf5040
        fake_gp = 0x4001200000
        read = Mock(side_effect=lambda addr, size: entry() if addr == fake_gp else PUSH)
        result = snapshot_unit(0, sample, read)
        self.assertIn("unavailable", result)
        self.assertNotIn("push_words", result)
        read.assert_not_called()

    def test_ring_size_uses_the_existing_stock_capture_bounds(self):
        for log_entries in (0, 17, 31):
            with self.subTest(log_entries=log_entries):
                sample = copy.deepcopy(FIRST)
                sample["0x4c"] = (GP >> 32) | (log_entries << 16)
                read = reader()
                result = snapshot_unit(0, sample, read)
                self.assertIn("ring size", result.get("unavailable", ""))
                read.assert_not_called()

    def test_first_slot_counters_must_be_integer_one(self):
        for field in ("gp_get", "gp_put", "gp_fetch"):
            for value in (0, 2, -1, 1 << 32, True, 1.0, None):
                with self.subTest(field=field, value=value):
                    sample = copy.deepcopy(FIRST)
                    sample["pbentry"][field] = value
                    read = reader()
                    result = snapshot_unit(0, sample, read)
                    self.assertIn("unavailable", result)
                    read.assert_not_called()

    def test_pbentry_must_stay_asserted_on_both_samples(self):
        for before, after in ((0, PBENTRY), (PBENTRY, 0), (0, 0)):
            with self.subTest(before=before, after=after):
                sample = copy.deepcopy(FIRST)
                sample["0x108"] = before
                sample["pbentry"]["intr0_after"] = after
                read = reader()
                result = snapshot_unit(0, sample, read)
                self.assertIn("unavailable", result)
                read.assert_not_called()

    def test_invalid_push_ranges_are_rejected_before_push_read(self):
        for size, get, fetch in ((0, PB, PB), (32, PB - 4, PB),
                                 (32, PB + 32, PB + 32), (32, PB, PB + 36)):
            with self.subTest(size=size, get=get, fetch=fetch):
                sample = copy.deepcopy(FIRST)
                sample["pbentry"]["get"] = get & 0xffffffff
                sample["pbentry"]["pb_fetch"] = fetch & 0xffffffff
                read = reader(entry(size))
                result = snapshot_unit(0, sample, read)
                self.assertIn("unavailable", result)
                read.assert_called_once_with(GP, 8)

    def test_push_range_cannot_cross_the_decoded_40_bit_address_space(self):
        base = (1 << 40) - 4
        sample = copy.deepcopy(FIRST)
        sample["pbentry"].update(get=base & 0xffffffff, get_hi=base >> 32,
                                  pb_fetch=base & 0xffffffff, pb_fetch_hi=base >> 32)
        read = Mock(side_effect=[entry(base=base), PUSH, entry(base=base)])
        result = snapshot_unit(0, sample, read)
        self.assertIn("unavailable", result)
        self.assertNotIn("push_words", result)
        read.assert_called_once_with(GP, 8)

    def test_malformed_unit_shape_and_read_errors_remain_explicit(self):
        for sample in ([], None, {"pbentry": []}, dict(FIRST, pbentry=None)):
            with self.subTest(sample=sample):
                read = reader()
                result = snapshot_unit(0, sample, read)
                self.assertIn("unavailable", result)
                read.assert_not_called()
        for error in (OSError("mapping disappeared"), struct.error("short read")):
            with self.subTest(error=error):
                result = snapshot_unit(0, copy.deepcopy(FIRST), Mock(side_effect=error))
                self.assertIn("unavailable", result)
                self.assertNotIn("push_words", result)


class WatchTests(unittest.TestCase):
    def run_watch(self, text):
        output = io.StringIO()
        stop = threading.Event()
        stop.set()
        watch(io.StringIO(text), output, stop)
        rows = output.getvalue().splitlines()
        self.assertEqual(len(rows), 1)
        return json.loads(rows[0])

    def test_malformed_json_and_shapes_produce_a_result(self):
        for text in ('{\n', '[]\n', 'null\n', 'true\n',
                     '{"pbdma": []}\n', '{"pbdma": {"0": []}}\n',
                     '{"pbdma": {"0": {"pbentry": true, "0x108": 262144}}}\n',
                     json.dumps({"pbdma": {"00": FIRST}}) + '\n',
                     json.dumps({"pbdma": {"-1": FIRST}}) + '\n'):
            with self.subTest(text=text):
                with patch("first_pbentry_owned.snapshot_unit",
                           return_value={"unavailable": "fixture"}):
                    result = self.run_watch(text)
                self.assertEqual(result["status"], "malformed MMIO record")

    def test_truncated_and_oversized_records_produce_a_result(self):
        self.assertEqual(self.run_watch('{"pbdma":')["status"], "truncated MMIO record")
        self.assertEqual(self.run_watch('x' * 65537)["status"], "MMIO record exceeds limit")

    def test_empty_stream_remains_no_fresh_event(self):
        self.assertEqual(self.run_watch('')["status"], "no fresh PBENTRY")

    def test_first_two_units_only_and_no_hardware_reads(self):
        sample = {"elapsed": 0.25, "0x2100": 0x20000000, "0x25a0": 0xf,
                  "pbdma": {str(n): copy.deepcopy(FIRST) for n in (3, 1, 0)}}
        with patch("first_pbentry_owned.snapshot_unit",
                   side_effect=lambda unit, pending: {"unit": unit, "unavailable": "fixture"}) as capture:
            result = self.run_watch(json.dumps(sample) + '\n')
        self.assertEqual(result["status"], "first observed PBENTRY")
        self.assertEqual([unit["unit"] for unit in result["units"]], [0, 1])
        self.assertEqual(capture.call_count, 2)

    def test_source_failure_is_written_before_worker_returns(self):
        output = io.StringIO()
        source = Mock()
        source.tell.side_effect = OSError("sampler stream failed")
        watch(source, output, threading.Event())
        result = json.loads(output.getvalue())
        self.assertEqual(result["status"], "capture failed")
        self.assertIn("sampler stream failed", result["error"])

    def test_unexpected_capture_failure_is_not_a_silent_worker_exit(self):
        with patch("first_pbentry_owned.snapshot_unit", side_effect=RuntimeError("fixture failure")):
            result = self.run_watch(json.dumps({"pbdma": {"0": FIRST}}) + '\n')
        self.assertEqual(result["status"], "capture failed")
        self.assertIn("fixture failure", result["error"])


if __name__ == "__main__":
    unittest.main()
