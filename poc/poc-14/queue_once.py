#!/usr/bin/env python3
"""Record one authorized PoC-14 delivery; never infer work from the exit code.

Local evidence only. Run after maintainer approval and independent confirmation
of the target session state. A failed attempt is retained and never retried here.
"""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time


LOCAL = Path(__file__).resolve().parents[1] / "local/poc-14"
STATES = ("idle", "busy", "unloaded", "no-daemon")


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def capture(argv, directory, label, env, cwd, timeout):
    """Keep output even on a timeout or launch failure; no invented exit code."""
    started = time.monotonic()
    record = {"argv": argv, "started_at": utc_now(), "exit_code": None,
              "error": None}
    with (directory / (label + ".stdout")).open("xb") as stdout, \
            (directory / (label + ".stderr")).open("xb") as stderr:
        try:
            result = subprocess.run(argv, cwd=cwd, env=env, stdout=stdout,
                                    stderr=stderr, timeout=timeout, check=False)
            record["exit_code"] = result.returncode
        except subprocess.TimeoutExpired:
            record["error"] = "timeout; queue outcome unknown; inspect before retry"
        except OSError as error:
            record["error"] = type(error).__name__
    record.update(ended_at=utc_now(), elapsed_seconds=time.monotonic() - started)
    (directory / (label + ".json")).write_text(
        json.dumps(record, ensure_ascii=False, indent=2) + "\n")
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", required=True, type=Path)
    parser.add_argument("--codex-home", required=True, type=Path)
    parser.add_argument("--test-repo", required=True, type=Path)
    parser.add_argument("--state", required=True, choices=STATES)
    parser.add_argument("--thread", required=True)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--state-evidence", required=True, type=Path,
                        help="Existing local observation of the pre-delivery state")
    args = parser.parse_args()
    cli = args.codex.resolve(strict=True)
    home = args.codex_home.resolve(strict=True)
    repo = args.test_repo.resolve(strict=True)
    if not home.is_relative_to(LOCAL.resolve()):
        parser.error("use a dedicated CODEX_HOME under poc/local/poc-14")
    if not (repo / ".poc-testrepo-marker").is_file():
        parser.error("test repository marker missing")
    evidence = args.state_evidence.resolve(strict=True)
    if not evidence.is_relative_to(LOCAL.resolve()):
        parser.error("state evidence must be local PoC-14 data")
    env = {name: os.environ[name] for name in
           ("HOME", "PATH", "LANG", "LC_ALL", "TMPDIR", "SHELL")
           if name in os.environ}
    env.update(CODEX_HOME=str(home), CODEX_SQLITE_HOME=str(home),
               NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost")
    # No API keys, access-token variables or parent agent identity are inherited.
    directory = LOCAL / "deliveries" / args.state
    directory.mkdir(parents=True, exist_ok=False, mode=0o700)
    message = "PoC-14: do not use tools; reply exactly ACK POC14-" + args.state.upper()
    record = {"poc_id": "PoC-14", "state": args.state,
              "state_evidence": str(evidence),
              "state_evidence_sha256": hashlib.sha256(evidence.read_bytes()).hexdigest(),
              "cli_sha256": hashlib.sha256(cli.read_bytes()).hexdigest(),
              "codex_home": str(home), "test_repo": str(repo),
              "delivery_observed": None, "work_started_observed": None,
              "observation_note": "Requires separate session response/event evidence"}
    (directory / "observation.json").write_text(
        json.dumps(record, ensure_ascii=False, indent=2) + "\n")
    argv = [str(cli), "queue", "--thread", args.thread, "--message", message]
    if args.resume:
        argv.append("--resume")
    result = capture(argv, directory, "queue", env, repo, timeout=30)
    print(json.dumps({"state": args.state, "exit_code": result["exit_code"],
                      "error": result["error"], "work_started_observed": None}))
    return 1 if result["error"] or result["exit_code"] != 0 else 0


if __name__ == "__main__":
    raise SystemExit(main())
