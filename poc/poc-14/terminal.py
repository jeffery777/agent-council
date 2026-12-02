#!/usr/bin/env python3
"""Manual terminal entry for the isolated PoC-14 subscription login/session."""

import argparse
import json
import os
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
LOCAL = ROOT / "poc/local/poc-14"
CLI = "/opt/homebrew/Caskroom/codex/0.172.0/bin/codex"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("login", "status", "session", "resume"))
    args = parser.parse_args()
    home = LOCAL / "codex-home"
    repo = LOCAL / "test-repo"
    if not (home / "config.toml").is_file() or not (repo / ".poc-testrepo-marker").is_file():
        parser.error("PoC-14 local environment has not been prepared")
    env = {name: os.environ[name] for name in
           ("HOME", "PATH", "LANG", "LC_ALL", "TMPDIR", "SHELL", "TERM")
           if name in os.environ}
    env.update(CODEX_HOME=str(home), CODEX_SQLITE_HOME=str(home),
               NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost")
    if args.action == "login":
        argv = [CLI, "login"]
    elif args.action == "status":
        argv = [CLI, "login", "status"]
    else:
        argv = [CLI, "--cd", str(repo), "--no-alt-screen",
                "--model", "gpt-6.1-sol", "--sandbox", "read-only",
                "--ask-for-approval", "never"]
        if args.action == "resume":
            target = json.loads((LOCAL / "target.json").read_text())
            argv += ["resume", target["thread_id"]]
    os.chdir(repo)
    os.execve(CLI, argv, env)


if __name__ == "__main__":
    main()
