"""Offline regression checks for the explicit observations required by PR25-C-02."""

import hashlib
import json
from pathlib import Path
import time
import unittest

import assess as assessment
import observe_rollout
from terminal import LOCAL


class AssessmentTests(unittest.TestCase):
    def setUp(self):
        self.root = LOCAL / "offline-tests" / (self.id().split(".")[-1] + "-" + str(time.time_ns()))
        self.root.mkdir(parents=True)
        self.original = assessment.LOCAL
        assessment.LOCAL = self.root
        self.addCleanup(setattr, assessment, "LOCAL", self.original)
        self.write("target.json", {"thread_id": "fixture-thread"})
        self.write("deliveries/busy/queue.json", {
            "started_at": "2026-12-01T00:00:00+00:00",
            "ended_at": "2026-12-01T00:00:01+00:00", "exit_code": 0})
        self.snapshot = {"at": "2026-12-01T00:01:00+00:00", "error": None,
            "responses": {"thread/read": {"result": {"thread": {
                "id": "fixture-thread", "status": {"type": "idle"}}}},
                "thread/turns/list": {"result": {"data": [
                    {"status": "completed", "startedAt": 100, "completedAt": 102,
                     "items": [{"type": "agentMessage", "text": "DONE POC14-BUSY"}]},
                    {"status": "completed", "startedAt": 102, "completedAt": 104,
                     "items": [{"type": "userMessage", "content": [{"text":
                        "PoC-14: do not use tools; reply exactly ACK POC14-BUSY"}]},
                        {"type": "agentMessage", "text": "ACK POC14-BUSY"}]}]}}}}

    def write(self, relative, data):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data))

    def run_busy(self):
        self.write("observations/final/snapshot.json", self.snapshot)
        return assessment.assess("busy", "observations/final/snapshot.json")

    def test_completed_busy_turns_are_bound_to_one_saved_snapshot(self):
        output = self.run_busy()
        result = json.loads(output.read_text())
        self.assertTrue(result["work_started_observed"])
        self.assertEqual(result["queue_ended_at"], "2026-12-01T00:00:01+00:00")
        ref = result["evidence"][-1]
        self.assertEqual(ref["file"], "observations/final/snapshot.json")
        self.assertEqual(ref["sha256"], hashlib.sha256((self.root / ref["file"]).read_bytes()).hexdigest())
        with self.assertRaises(FileExistsError):
            self.run_busy()

    def test_active_snapshot_is_not_a_final_observation(self):
        self.snapshot["responses"]["thread/read"]["result"]["thread"]["status"]["type"] = "active"
        with self.assertRaises(ValueError):
            self.run_busy()

    def test_original_busy_turn_must_have_completed(self):
        self.snapshot["responses"]["thread/turns/list"]["result"]["data"][0]["status"] = "inProgress"
        with self.assertRaises(ValueError):
            self.run_busy()

    def test_wrong_receiver_is_rejected(self):
        self.snapshot["responses"]["thread/read"]["result"]["thread"]["id"] = "different-thread"
        with self.assertRaises(ValueError):
            self.run_busy()

    def test_observation_before_queue_end_is_rejected(self):
        self.snapshot["at"] = "2026-12-01T00:00:00+00:00"
        with self.assertRaises(ValueError):
            self.run_busy()

    def test_no_daemon_observation_has_a_bounded_readonly_source(self):
        self.write("deliveries/no-daemon/queue.json", {
            "started_at": "2026-12-01T00:00:00+00:00",
            "ended_at": "2026-12-01T00:00:01+00:00", "exit_code": 0})
        sample = {"thread_id": "fixture-thread", "recipient_open_mode": "rb",
                  "task_started_count": 4, "task_complete_count": 4,
                  "observed_user_texts": [], "method": "source.open(rb)",
                  "read_finished_at": "2026-12-01T00:00:12+00:00"}
        self.write("observations/no-daemon-before/rollout-read.json", sample)
        self.write("observations/no-daemon-final/rollout-read.json", sample)
        self.write("no-daemon-setup/absence.json", {"daemon_absent": True})
        self.write("no-daemon-setup/version-after.json", {"exit_code": 1})
        output = assessment.assess("no-daemon", setup="no-daemon-setup")
        result = json.loads(output.read_text())
        self.assertFalse(result["work_started_observed"])
        self.assertEqual(result["observation_window_seconds"], 11)

    def test_rollout_reader_preserves_original_and_saves_raw_copy(self):
        home = self.root / "codex-home"
        source = home / "sessions/fixture.jsonl"
        source.parent.mkdir(parents=True)
        rows = [{"type": "session_meta", "payload": {"id": "fixture-thread"}},
                {"type": "event_msg", "payload": {"type": "task_complete",
                                                 "last_agent_message": "ACK"}}]
        raw = ("\n".join(json.dumps(r) for r in rows) + "\n").encode()
        source.write_bytes(raw)
        self.write("target.json", {"thread_id": "fixture-thread", "rollout": str(source)})
        original = observe_rollout.LOCAL
        observe_rollout.LOCAL = self.root
        try:
            output = observe_rollout.observe("readonly")
        finally:
            observe_rollout.LOCAL = original
        self.assertEqual(source.read_bytes(), raw)
        result = json.loads(output.read_text())
        self.assertEqual(result["recipient_open_mode"], "rb")
        self.assertEqual((self.root / result["raw_copy"]).read_bytes(), raw)


if __name__ == "__main__":
    unittest.main()
