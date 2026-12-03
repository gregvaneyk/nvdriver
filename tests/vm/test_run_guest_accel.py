"""Test accelerator selection and reporting without launching QEMU or a guest."""

import contextlib
import io
import json
import os
from pathlib import Path
import pwd
import runpy
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
MODULE = ROOT / "tools/vm/run_guest.py"
sys.path.insert(0, str(MODULE.parent))


class GuestAcceleratorTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.runner = self.root / "tools/vm/run_guest.py"
        self.runner.parent.mkdir(parents=True)
        shutil.copyfile(MODULE, self.runner)
        for name in ("vm/vmlinuz", "vm/initramfs.cpio.gz", "vm-module/nv_rs_edu_test.ko"):
            artifact = self.root / "target" / name
            artifact.parent.mkdir(parents=True, exist_ok=True)
            artifact.write_bytes(b"synthetic test artifact, never executed")

    def run_fixture(self, argv, *, outcome=None, accessible=True, expected_exit=1):
        launch = Mock()
        if isinstance(outcome, Exception):
            launch.side_effect = outcome
        else:
            launch.return_value = outcome or subprocess.CompletedProcess([], 0, "", "")
        with (
            patch.object(sys, "argv", [str(self.runner), *argv]),
            patch.object(os, "access", return_value=accessible) as access,
            patch.object(pwd, "getpwuid", return_value=SimpleNamespace(pw_name="fixture-user")) as user,
            patch.object(subprocess, "run", launch),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            with self.assertRaises(SystemExit) as status:
                runpy.run_path(str(self.runner), run_name="__main__")
        self.assertEqual(status.exception.code, expected_exit)
        return launch, access, user

    def read_report(self, suffix=""):
        return json.loads((self.root / f"reports/vm-adapter{suffix}-validation.json").read_text())

    def recorded_serial(self, iommu=False):
        # Historical fixture input for parser tests, not evidence of a fresh VM run.
        suffix = "-iommu" if iommu else ""
        return (ROOT / f"reports/vm-adapter{suffix}-serial.log").read_text()

    def test_default_and_explicit_kvm_preserve_host_cpu_and_report_path(self):
        for argv in ([], ["--accel", "kvm"]):
            with self.subTest(argv=argv):
                launch, access, user = self.run_fixture(argv)
                args = launch.call_args.args[0]
                self.assertEqual(args[0], "qemu-system-x86_64")
                self.assertEqual(args[args.index("-machine") + 1], "q35,accel=kvm")
                self.assertEqual(args[args.index("-cpu") + 1], "host")
                access.assert_called_once_with("/dev/kvm", os.R_OK | os.W_OK)
                user.assert_called_once()
                self.assertEqual(self.read_report()["accelerator"], "kvm")
                self.assertEqual(self.read_report()["cpu_model"], "host")

    def test_kvm_retains_existing_group_invocation_without_tcg_fallback(self):
        launch, _, _ = self.run_fixture([], accessible=False)
        self.assertEqual(launch.call_args.args[0][:7], [
            "sudo", "-n", "-u", "fixture-user", "-g", "kvm", "qemu-system-x86_64",
        ])
        self.assertEqual(self.read_report()["accelerator"], "kvm")
        launch.assert_called_once()

    def test_tcg_uses_software_cpu_without_kvm_probe_or_credential_lookup(self):
        launch, access, user = self.run_fixture(["--accel", "tcg"], accessible=False)
        args = launch.call_args.args[0]
        self.assertEqual(args[0], "qemu-system-x86_64")
        self.assertEqual(args[args.index("-machine") + 1], "q35,accel=tcg")
        self.assertEqual(args[args.index("-cpu") + 1], "max")
        self.assertNotIn("sudo", args)
        access.assert_not_called()
        user.assert_not_called()
        self.assertEqual(launch.call_args.kwargs, {"capture_output": True, "text": True, "timeout": 90})
        report = self.read_report("-tcg")
        self.assertEqual(report["accelerator"], "tcg")
        self.assertEqual(report["cpu_model"], "max")
        self.assertEqual(report["command"], args)

    def test_tcg_plain_and_iommu_use_only_edu_and_keep_the_dma_gate(self):
        for iommu in (False, True):
            with self.subTest(iommu=iommu):
                argv = ["--accel", "tcg"] + (["--iommu"] if iommu else [])
                outcome = subprocess.CompletedProcess([], 0, self.recorded_serial(iommu), "")
                launch, _, _ = self.run_fixture(argv, outcome=outcome, expected_exit=0)
                args = launch.call_args.args[0]
                devices = [args[index + 1] for index, arg in enumerate(args) if arg == "-device"]
                expected = ["edu,addr=01.0,dma_mask=4294967295"]
                if iommu:
                    expected.append("intel-iommu,intremap=off,caching-mode=on")
                self.assertEqual(devices, expected)
                self.assertEqual(args[args.index("-nic") + 1], "none")
                self.assertFalse(set(args) & {"-drive", "-blockdev", "-hda"})
                self.assertEqual("intel_iommu=on iommu.strict=1" in args[args.index("-append") + 1], iommu)
                suffix = "-tcg-iommu" if iommu else "-tcg"
                report = self.read_report(suffix)
                self.assertTrue(report["passed"])
                self.assertEqual(report["validation_errors"], [])
                self.assertEqual(len(report["inputs"]), 3)
                self.assertTrue(all(row["iommu_dma_domain"] is iommu for row in report["guest_results"]))

    def test_tcg_does_not_overwrite_kvm_evidence(self):
        reports = self.root / "reports"
        reports.mkdir()
        original = '{"synthetic_kvm_sentinel": true}\n'
        (reports / "vm-adapter-validation.json").write_text(original)
        (reports / "vm-adapter-serial.log").write_text("synthetic KVM serial sentinel\n")
        self.run_fixture(["--accel", "tcg"])
        self.assertEqual((reports / "vm-adapter-validation.json").read_text(), original)
        self.assertEqual((reports / "vm-adapter-serial.log").read_text(), "synthetic KVM serial sentinel\n")
        self.assertFalse(self.read_report("-tcg")["passed"])

    def test_unknown_or_fallback_accelerator_is_rejected_before_launch(self):
        for accel in ("auto", "kvm:tcg", "bogus"):
            with self.subTest(accel=accel):
                launch, access, user = self.run_fixture(["--accel", accel], expected_exit=2)
                launch.assert_not_called()
                access.assert_not_called()
                user.assert_not_called()

    def test_tcg_timeout_cannot_pass_even_with_complete_result_markers(self):
        outcome = subprocess.TimeoutExpired("synthetic qemu", 90, output=self.recorded_serial().encode())
        launch, _, _ = self.run_fixture(["--accel", "tcg"], outcome=outcome)
        launch.assert_called_once()
        report = self.read_report("-tcg")
        self.assertTrue(report["timeout"])
        self.assertFalse(report["passed"])

    def test_tcg_nonzero_exit_cannot_pass_even_with_complete_result_markers(self):
        outcome = subprocess.CompletedProcess([], 1, self.recorded_serial(), "synthetic failure")
        self.run_fixture(["--accel", "tcg"], outcome=outcome)
        report = self.read_report("-tcg")
        self.assertEqual(report["exit_code"], 1)
        self.assertFalse(report["passed"])


if __name__ == "__main__":
    unittest.main()
