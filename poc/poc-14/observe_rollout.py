#!/usr/bin/env python3
"""Observe only the dedicated receiver's rollout with rb; never start a server."""

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

from terminal import LOCAL


def observe(label):
    if Path(label).name != label or label in (".", ".."):
        raise ValueError("label must be one directory name")
    target = json.loads((LOCAL / "target.json").read_text())
    home = (LOCAL / "codex-home").resolve(strict=True)
    source = Path(target["rollout"]).resolve(strict=True)
    if not source.is_relative_to(home / "sessions"):
        raise ValueError("rollout must be in the dedicated CODEX_HOME/sessions")
    directory = LOCAL / "observations" / label
    directory.mkdir(parents=True, exist_ok=False, mode=0o700)
    # Recipient file is opened read-only. Writes below are evidence copies only.
    started = datetime.now(timezone.utc).isoformat()
    with source.open("rb") as stream:
        raw = stream.read()
    rows = [json.loads(line) for line in raw.splitlines() if line.strip()]
    meta = [r["payload"] for r in rows if r.get("type") == "session_meta"]
    if len(meta) != 1 or meta[0].get("id") != target["thread_id"]:
        raise ValueError("rollout identity does not match the dedicated receiver")
    events = [{"timestamp": r.get("timestamp"), "type": r["payload"]["type"],
               "last_agent_message": r["payload"].get("last_agent_message")}
              for r in rows if r.get("type") == "event_msg" and
              r.get("payload", {}).get("type") in ("task_started", "task_complete")]
    user_texts = []
    for row in rows:
        payload = row.get("payload", {})
        item = payload.get("item", {})
        if row.get("type") == "event_msg" and item.get("type") == "UserMessage":
            user_texts.extend(c["text"] for c in item.get("content", []) if "text" in c)
        if row.get("type") == "response_item" and payload.get("role") == "user":
            user_texts.extend(c["text"] for c in payload.get("content", []) if "text" in c)
    with (directory / "rollout.jsonl").open("xb") as output:
        output.write(raw)
    result = {"read_started_at": started,
              "read_finished_at": datetime.now(timezone.utc).isoformat(),
              "method": "Python source.open(rb), JSON parsing; no CLI/server/DB or recipient writes",
              "recipient_open_mode": "rb", "thread_id": target["thread_id"],
              "source_relative_to_home": str(source.relative_to(home)),
              "raw_copy": str((directory / "rollout.jsonl").relative_to(LOCAL)),
              "source_sha256": hashlib.sha256(raw).hexdigest(),
              "task_started_count": sum(e["type"] == "task_started" for e in events),
              "task_complete_count": sum(e["type"] == "task_complete" for e in events),
              "turn_events": events, "observed_user_texts": user_texts}
    with (directory / "rollout-read.json").open("x") as output:
        json.dump(result, output, ensure_ascii=False, indent=2)
        output.write("\n")
    return directory / "rollout-read.json"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("label")
    print(observe(parser.parse_args().label).relative_to(LOCAL))
