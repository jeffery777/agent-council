#!/usr/bin/env python3
"""Prepare notLoaded using reversible native archive/unarchive, never delete."""

import json
import os
from pathlib import Path
import subprocess
import sys

from queue_once import capture
from terminal import CLI, LOCAL


def main():
    target = json.loads((LOCAL / "target.json").read_text())["thread_id"]
    before = json.loads((LOCAL / "observations/unloaded-before/snapshot.json").read_text())
    thread = before["responses"]["thread/read"]["result"]["thread"]
    if thread["id"] != target or thread["status"]["type"] != "idle":
        raise RuntimeError("expected the exact idle test thread before reversible setup")
    directory = LOCAL / "unloaded-setup"
    directory.mkdir(mode=0o700, exist_ok=False)
    env = {k: os.environ[k] for k in
           ("HOME", "PATH", "LANG", "LC_ALL", "TMPDIR", "SHELL") if k in os.environ}
    env.update(CODEX_HOME=str(LOCAL / "codex-home"),
               CODEX_SQLITE_HOME=str(LOCAL / "codex-home"),
               NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost")
    for action in ("archive", "unarchive"):
        result = capture([CLI, action, target], directory, action, env,
                         LOCAL / "test-repo", timeout=30)
        print(json.dumps({"action": action, "exit_code": result["exit_code"],
                          "error": result["error"]}), flush=True)
        if result["error"] or result["exit_code"] != 0:
            return 1
    return subprocess.run([sys.executable, "-B", str(Path(__file__).with_name("observe.py")),
                           "unloaded-ready", "--thread", target], check=False).returncode


if __name__ == "__main__":
    raise SystemExit(main())
