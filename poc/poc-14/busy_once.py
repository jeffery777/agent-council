#!/usr/bin/env python3
"""Wait for the maintainer's busy turn, then send exactly one busy test message."""

import json
from pathlib import Path
import subprocess
import sys
import time

from terminal import CLI, LOCAL


def main():
    directory = Path(__file__).resolve().parent
    target = json.loads((LOCAL / "target.json").read_text())["thread_id"]
    before = LOCAL / "observations/busy-before/snapshot.json"
    print("Waiting up to 180 seconds for the target session to become active.", flush=True)
    result = subprocess.run([sys.executable, "-B", str(directory / "observe.py"),
                             "busy-before", "--thread", target, "--wait-active"], check=False)
    if result.returncode:
        return result.returncode
    snapshot = json.loads(before.read_text())
    thread = snapshot["responses"]["thread/read"]["result"]["thread"]
    if thread["id"] != target or thread["status"]["type"] != "active":
        raise RuntimeError("target identity or active state not confirmed; no delivery")
    result = subprocess.run([sys.executable, "-B", str(directory / "queue_once.py"),
                             "--codex", CLI, "--codex-home", str(LOCAL / "codex-home"),
                             "--test-repo", str(LOCAL / "test-repo"), "--state", "busy",
                             "--thread", target, "--resume", "--state-evidence", str(before)],
                            check=False)
    print("The one busy delivery attempt has finished; retaining its actual result.", flush=True)
    # Observe independently even if delivery failed. Never retry the message.
    time.sleep(50)
    observed = subprocess.run([sys.executable, "-B", str(directory / "observe.py"),
                               "busy-after", "--thread", target], check=False)
    return result.returncode or observed.returncode


if __name__ == "__main__":
    raise SystemExit(main())
