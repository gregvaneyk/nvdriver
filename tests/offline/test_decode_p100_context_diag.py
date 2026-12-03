"""Offline framing and evidence-quality regressions; no GPU devices are used."""
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

TOOLS = Path(__file__).resolve().parents[2] / "tools"
sys.path.insert(0, str(TOOLS))
import decode_p100_context_diag as diag


def capture(bdf="0000:01:00.0", gpu=0, changes=None, unavailable=0, anchors=1):
    # Literal wire schema, independent of the decoder's EXPECTED_CODES.
    words = [0] * 25
    words[0] = words[24] = 0x00040000
    words[1] = words[23] = 7
    words[3] = words[4] = words[7] = 1
    words[5], words[6] = 0x00200000, 0x000A0002
    words[12], words[13], words[14] = 0x20140240, 3, 0x20038090
    if changes:
        for index, value in changes.items():
            words[index] = value
    values = [gpu, 0, 119, unavailable, anchors] + words
    codes = [0x50310000, 0x50310001, 0x50310002, 0x50310003, 0x50310004]
    codes += list(range(0x50310020, 0x50310039))
    return [
        f"[ 12.345678] nvidia_rs {bdf}: bringup note {code:08x} {value:08x}\n"
        for code, value in zip(codes, values)
    ]


def decode(lines, **limits):
    data = "".join(lines).encode()
    return diag.decode(io.BytesIO(data), diag.Limits(**limits))


class DecodeTests(unittest.TestCase):
    def test_complete_capture_preserves_raw_words_and_addresses(self):
        result = decode(capture())
        self.assertTrue(result["ok"])
        self.assertEqual(result["complete_captures"], 1)
        frame = result["captures"][0]
        self.assertEqual((frame["gpu_id"], frame["unit"], frame["service_passes"]), (0, 0, 119))
        self.assertEqual((frame["first_line"], frame["last_line"]), (1, 30))
        self.assertTrue(frame["anchors_match"])
        self.assertEqual(frame["registers"]["hdr_shadow"]["value"], "0x20038090")
        self.assertEqual(frame["registers"]["intr0_before"]["bar0_offset"], "0x00040108")
        self.assertEqual(frame["registers"]["hub_mmu_fault_status"]["bar0_offset"], "0x00100e60")

    def test_unit_offset_does_not_shift_absolute_registers(self):
        lines = capture()
        lines[1] = lines[1].replace("50310001 00000000", "50310001 00000003")
        frame = decode(lines)["captures"][0]
        self.assertEqual(frame["registers"]["channel_before"]["bar0_offset"], "0x00046120")
        self.assertEqual(frame["registers"]["pfifo_intr0"]["bar0_offset"], "0x00002100")

    def test_interleaved_gpus_are_kept_separate_even_with_equal_gpu_ids(self):
        first = capture("0000:01:00.0", gpu=0)
        second = capture("0000:02:00.0", gpu=0, changes={14: 0xDEADBEEF})
        result = decode([line for pair in zip(first, second) for line in pair])
        self.assertTrue(result["ok"])
        self.assertEqual(result["complete_captures"], 2)
        frames = {frame["bdf"]: frame for frame in result["captures"]}
        self.assertEqual(frames["0000:01:00.0"]["registers"]["hdr_shadow"]["value"], "0x20038090")
        self.assertEqual(frames["0000:02:00.0"]["registers"]["hdr_shadow"]["value"], "0xdeadbeef")

    def test_fields_from_another_gpu_do_not_complete_the_first(self):
        lines = capture()
        lines[18] = lines[18].replace("0000:01:00.0", "0000:02:00.0")
        result = decode(lines)
        self.assertFalse(result["ok"])
        self.assertEqual(result["complete_captures"], 0)

    def test_duplicate_interior_note_rejects_capture(self):
        lines = capture()
        lines.insert(11, lines[10])
        result = decode(lines)
        self.assertEqual(result["complete_captures"], 0)
        self.assertEqual(result["captures"][0]["status"], "invalid")
        self.assertIn("expected note", result["errors"][0]["reason"])

    def test_duplicate_start_cannot_be_reinterpreted_as_a_fresh_frame(self):
        lines = capture()
        lines.insert(1, lines[0])
        result = decode(lines)
        self.assertEqual(result["complete_captures"], 0)
        self.assertFalse(result["ok"])
        self.assertGreater(result["discarded_notes"], 0)

    def test_missing_or_reordered_note_rejects_capture(self):
        for kind in ("missing", "reordered"):
            with self.subTest(kind=kind):
                lines = capture()
                if kind == "missing":
                    del lines[9]
                else:
                    lines[8], lines[9] = lines[9], lines[8]
                result = decode(lines)
                self.assertEqual(result["complete_captures"], 0)
                self.assertFalse(result["ok"])

    def test_truncated_capture_reports_missing_codes(self):
        result = decode(capture()[:28])
        frame = result["captures"][0]
        self.assertEqual(frame["status"], "incomplete")
        self.assertEqual(frame["received_notes"], 28)
        self.assertEqual(frame["missing_codes"], ["0x50310037", "0x50310038"])
        self.assertFalse(result["ok"])

    def test_orphan_tail_never_becomes_a_capture(self):
        result = decode(capture()[5:])
        self.assertEqual(result["complete_captures"], 0)
        self.assertIn("without a preceding", result["errors"][0]["reason"])

    def test_later_explicit_header_recovers_after_rejected_frame(self):
        broken = capture()
        broken.insert(11, broken[10])
        result = decode(broken + capture(gpu=2))
        self.assertEqual(result["complete_captures"], 1)
        self.assertEqual(result["captures"][-1]["gpu_id"], 2)
        self.assertFalse(result["ok"])

    def test_successive_complete_captures_remain_separate(self):
        result = decode(capture() + capture(gpu=3))
        self.assertTrue(result["ok"])
        self.assertEqual([frame["gpu_id"] for frame in result["captures"]], [0, 3])
        self.assertEqual(result["captures"][1]["first_line"], 31)

    def test_unknown_note_numeric_corruption_and_trailing_text_are_rejected(self):
        for replacement in ("503100ff 00000000", "50310021 fffffffff", "50310021 00000007 extra"):
            with self.subTest(replacement=replacement):
                lines = capture()
                lines[6] = f"nvidia_rs 0000:01:00.0: bringup note {replacement}\n"
                result = decode(lines)
                self.assertEqual(result["complete_captures"], 0)
                self.assertFalse(result["ok"])

    def test_unattributable_diagnostic_invalidates_pending_frames(self):
        lines = capture()
        lines[10] = "bringup note 50310025 00200000\n"
        result = decode(lines)
        self.assertEqual(result["complete_captures"], 0)
        self.assertIn("PCI BDF", result["errors"][0]["reason"])

    def test_invalid_pci_device_number_is_not_accepted(self):
        result = decode(capture("0000:01:ff.0"))
        self.assertFalse(result["ok"])
        self.assertEqual(result["complete_captures"], 0)

    def test_journal_prefix_case_and_unrelated_notes(self):
        lines = capture("ABCD:EF:01.7")
        lines = ["Dec 03 host kernel: " + line.upper().replace("BRINGUP NOTE", "bringup note") for line in lines]
        lines.insert(7, "nvidia_rs 0000:01:00.0: bringup note 4c470001 00000001\n")
        result = decode(lines)
        self.assertTrue(result["ok"])
        self.assertEqual(result["captures"][0]["bdf"], "abcd:ef:01.7")

    def test_changed_anchors_remain_observations_with_a_warning(self):
        result = decode(capture(changes={23: 8}, anchors=0))
        self.assertTrue(result["ok"])
        frame = result["captures"][0]
        self.assertFalse(frame["anchors_match"])
        self.assertIn("capture coherence is unproven", frame["warnings"][0])

    def test_unavailable_nonanchors_preserve_raw_values(self):
        result = decode(capture(changes={2: 0xFFFFFFFF, 12: 0xBADF1000}, unavailable=(1 << 2) | (1 << 12)))
        frame = result["captures"][0]
        self.assertTrue(result["ok"])
        self.assertTrue(frame["anchors_match"])
        self.assertEqual(frame["registers"]["pb_header"]["value"], "0xbadf1000")
        self.assertTrue(frame["registers"]["pb_header"]["unavailable"])
        self.assertEqual(len(frame["warnings"]), 1)

    def test_equal_unavailable_anchors_never_imply_matching_anchors(self):
        result = decode(capture(changes={1: 0xFFFFFFFF, 23: 0xFFFFFFFF}, unavailable=(1 << 1) | (1 << 23), anchors=0))
        frame = result["captures"][0]
        self.assertTrue(result["ok"])
        self.assertFalse(frame["anchors_match"])
        self.assertEqual(len(frame["warnings"]), 2)

    def test_forged_anchor_match_or_unavailable_mask_is_rejected(self):
        cases = (
            capture(changes={23: 8}, anchors=1),
            capture(changes={2: 0xFFFFFFFF}, unavailable=0),
            capture(unavailable=1 << 31),
            capture(anchors=2),
            capture(changes={0: 0, 24: 0}),
        )
        for index, lines in enumerate(cases):
            with self.subTest(index=index):
                result = decode(lines)
                self.assertFalse(result["ok"])
                self.assertEqual(result["complete_captures"], 0)

    def test_unit_beyond_producer_bound_is_rejected(self):
        lines = capture()
        lines[1] = lines[1].replace("50310001 00000000", "50310001 0000000e")
        self.assertFalse(decode(lines)["ok"])

    def test_input_limits_terminate_without_silent_success(self):
        cases = (
            (["x" * 100 + "\n"], {"max_line_bytes": 32}),
            (capture(), {"max_bytes": 100}),
            (capture() + capture(gpu=3), {"max_captures": 1}),
            (["bringup note 50310000 00000000\n"] * 5, {"max_errors": 1}),
        )
        for lines, limits in cases:
            with self.subTest(limits=limits):
                result = decode(lines, **limits)
                self.assertTrue(result["input_truncated"])
                self.assertFalse(result["ok"])
        self.assertLessEqual(decode(capture(), max_bytes=100)["bytes_read"], 101)

    def test_empty_or_unrelated_input_is_not_success(self):
        for lines in ([], ["unrelated kernel message\n"]):
            result = decode(lines)
            self.assertFalse(result["ok"])
            self.assertEqual(result["complete_captures"], 0)

    def test_non_utf8_noise_does_not_corrupt_a_valid_frame(self):
        data = b"unrelated \xff kernel message\n" + "".join(capture()).encode()
        self.assertTrue(diag.decode(io.BytesIO(data))["ok"])

    def test_nonpositive_limits_are_rejected(self):
        with self.assertRaises(ValueError):
            diag.Limits(max_captures=0)

    def test_cli_reports_status_and_refuses_output_replacement(self):
        script = TOOLS / "decode_p100_context_diag.py"
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder) / "dmesg.log"
            output = Path(folder) / "capture.json"
            log.write_text("".join(capture()))
            completed = subprocess.run([sys.executable, str(script), str(log), "-o", str(output)], capture_output=True, text=True, timeout=5)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            original = output.read_bytes()
            self.assertTrue(json.loads(original)["ok"])
            duplicate = subprocess.run([sys.executable, str(script), str(log), "-o", str(output)], capture_output=True, text=True, timeout=5)
            self.assertEqual(duplicate.returncode, 2)
            self.assertEqual(output.read_bytes(), original)
            truncated = subprocess.run([sys.executable, str(script), "-"], input="".join(capture()[:10]), capture_output=True, text=True, timeout=5)
            self.assertEqual(truncated.returncode, 2)
            self.assertFalse(json.loads(truncated.stdout)["ok"])


if __name__ == "__main__":
    unittest.main()
