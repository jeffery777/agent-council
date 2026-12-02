#!/usr/bin/env python3
"""Generate an assessment from explicitly named, saved observations only."""

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

from terminal import LOCAL


def load_evidence(relative):
    path = (LOCAL / relative).resolve(strict=True)
    if not path.is_relative_to(LOCAL.resolve()):
        raise ValueError("evidence must be within the dedicated local directory")
    return json.loads(path.read_text()), {
        "file": str(path.relative_to(LOCAL)),
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def assess(state, snapshot=None, setup=None):
    queue, queue_ref = load_evidence("deliveries/" + state + "/queue.json")
    target, unused = load_evidence("target.json")
    if not queue.get("started_at") or not queue.get("ended_at"):
        raise ValueError("queue start and end times are required")
    result = {"state": state, "generated_at": datetime.now(timezone.utc).isoformat(),
              "generated_by": "poc/poc-14/assess.py (offline; not a model judgement)",
              "queue_started_at": queue["started_at"], "queue_ended_at": queue["ended_at"],
              "queue_exit_code": queue["exit_code"], "evidence": [queue_ref],
              "delivery_observed": None, "work_started_observed": None}
    if state != "no-daemon":
        if snapshot is None:
            raise ValueError("a specific native snapshot is required")
        saved, ref = load_evidence(snapshot)
        responses = saved["responses"]
        thread = responses["thread/read"]["result"]["thread"]
        turns = responses["thread/turns/list"]["result"]["data"]
        ack = "ACK POC14-" + state.upper()
        matched = [t for t in turns if t["status"] == "completed" and
                   any(i.get("type") == "agentMessage" and i.get("text") == ack
                       for i in t.get("items", []))]
        if saved.get("error") or thread["id"] != target["thread_id"]:
            raise ValueError("successful observation of the exact receiver is required")
        if thread["status"]["type"] != "idle" or len(matched) != 1:
            raise ValueError("one completed ACK turn and idle receiver are required")
        turn = matched[0]
        expected = "PoC-14: do not use tools; reply exactly " + ack
        if not any(i.get("type") == "userMessage" and
                   any(c.get("text") == expected for c in i.get("content", []))
                   for i in turn["items"]):
            raise ValueError("ACK must correspond to the actual queued user input")
        if datetime.fromisoformat(saved["at"]) < datetime.fromisoformat(queue["ended_at"]):
            raise ValueError("observation predates the queue command end")
        if state == "busy":
            original = [t for t in turns if t["status"] == "completed" and
                        any(i.get("text") == "DONE POC14-BUSY" for i in t.get("items", []))]
            if len(original) != 1 or original[0]["completedAt"] > turn["startedAt"]:
                raise ValueError("original busy turn must complete before the ACK turn")
        result.update(delivery_observed=True, work_started_observed=True,
                      observation=ref["file"], ack=ack, ack_turn_status=turn["status"],
                      ack_started_at=turn["startedAt"], ack_completed_at=turn["completedAt"])
        result["evidence"].append(ref)
    else:
        if setup is None:
            raise ValueError("specific daemon setup directory is required")
        before, before_ref = load_evidence("observations/no-daemon-before/rollout-read.json")
        after, after_ref = load_evidence("observations/no-daemon-final/rollout-read.json")
        absent, absent_ref = load_evidence(setup + "/absence.json")
        version, version_ref = load_evidence(setup + "/version-after.json")
        if before["thread_id"] != target["thread_id"] or after["thread_id"] != target["thread_id"]:
            raise ValueError("rollout observation identity mismatch")
        if before["recipient_open_mode"] != "rb" or after["recipient_open_mode"] != "rb":
            raise ValueError("recipient observations must use read-only file opens")
        if not absent["daemon_absent"] or version["exit_code"] in (None, 0):
            raise ValueError("daemon absence must be observed before and after delivery")
        seconds = (datetime.fromisoformat(after["read_finished_at"]) -
                   datetime.fromisoformat(queue["ended_at"])).total_seconds()
        if seconds < 10:
            raise ValueError("at least ten seconds of post-queue observation is required")
        unchanged = (before["task_started_count"] == after["task_started_count"] and
                     before["task_complete_count"] == after["task_complete_count"])
        if not unchanged:
            raise ValueError("new turn events exist; inspect them instead of claiming no start")
        expected = "PoC-14: do not use tools; reply exactly ACK POC14-NO-DAEMON"
        if expected in before["observed_user_texts"]:
            raise ValueError("no-daemon message was already present before this delivery")
        result.update(delivery_observed=expected in after["observed_user_texts"],
                      work_started_observed=False,
                      observation=after_ref["file"], observation_window_seconds=seconds,
                      scope="Delivery flag describes the saved model input; no work start observed within this window",
                      observation_method=after["method"])
        result["evidence"].extend([before_ref, after_ref, absent_ref, version_ref])
    output = LOCAL / "deliveries" / state / "assessment.json"
    with output.open("x") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("state", choices=("idle", "busy", "unloaded", "no-daemon"))
    parser.add_argument("--snapshot")
    parser.add_argument("--setup")
    args = parser.parse_args()
    print(assess(args.state, args.snapshot, args.setup).relative_to(LOCAL))
