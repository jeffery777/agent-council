"""Offline evidence-retention checks; these do not exercise Codex or a model."""

import os
import json
from pathlib import Path
import sys
import tempfile
import unittest

from queue_once import capture, LOCAL


class EvidenceRetentionTests(unittest.TestCase):
    def setUp(self):
        LOCAL.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=LOCAL, prefix="offline-")
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)

    def run_program(self, source, timeout=5):
        return capture([sys.executable, "-c", source], self.directory, "case",
                       dict(os.environ), self.directory, timeout)

    def test_failed_delivery_keeps_both_streams_and_actual_exit(self):
        result = self.run_program(
            "import sys; print('partial delivery'); "
            "print('service unavailable', file=sys.stderr); sys.exit(7)")
        self.assertEqual(result["exit_code"], 7)
        self.assertEqual(json.loads((self.directory / "case.json").read_text())
                         ["exit_code"], 7)
        self.assertIsNone(result["error"])
        self.assertEqual((self.directory / "case.stdout").read_bytes(),
                         b"partial delivery\n")
        self.assertEqual((self.directory / "case.stderr").read_bytes(),
                         b"service unavailable\n")

    def test_timeout_preserves_partial_output_without_inventing_exit(self):
        result = self.run_program(
            "import time; print('queued?', flush=True); time.sleep(10)", 0.2)
        self.assertIsNone(result["exit_code"])
        self.assertIsNone(json.loads((self.directory / "case.json").read_text())
                          ["exit_code"])
        self.assertIn("outcome unknown", result["error"])
        self.assertEqual((self.directory / "case.stdout").read_bytes(), b"queued?\n")

    def test_existing_evidence_is_not_overwritten(self):
        self.run_program("print('first attempt')")
        with self.assertRaises(FileExistsError):
            self.run_program("print('second attempt')")
        self.assertEqual((self.directory / "case.stdout").read_bytes(),
                         b"first attempt\n")

    def test_launch_failure_is_retained_without_inventing_exit(self):
        result = capture([str(self.directory / "missing-program")], self.directory,
                         "case", dict(os.environ), self.directory, 5)
        self.assertIsNone(result["exit_code"])
        self.assertEqual(result["error"], "FileNotFoundError")
        self.assertTrue((self.directory / "case.json").is_file())


if __name__ == "__main__":
    unittest.main()
