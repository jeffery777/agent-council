#!/usr/bin/env python3
"""Stop only the identified PoC daemon, verify absence, then queue once."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from queue_once import capture
from observe_rollout import observe as observe_rollout
from assess import assess
from terminal import CLI, LOCAL


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--setup-attempt", type=int, default=1)
    options = parser.parse_args()
    if options.setup_attempt < 1:
        parser.error("setup attempt must be positive")
    if (LOCAL / "deliveries/no-daemon").exists():
        raise RuntimeError("delivery was already attempted; inspect before any new daemon action")
    target = json.loads((LOCAL / "target.json").read_text())["thread_id"]
    home = LOCAL / "codex-home"
    repo = LOCAL / "test-repo"
    directory = LOCAL / ("no-daemon-setup" if options.setup_attempt == 1 else
                         "no-daemon-setup-" + str(options.setup_attempt))
    directory.mkdir(mode=0o700, exist_ok=False)
    before = json.loads((LOCAL / "observations/unloaded-after/snapshot.json").read_text())
    responses = before["responses"]
    thread = responses["thread/read"]["result"]["thread"]
    if thread["id"] != target or thread["status"]["type"] != "idle":
        raise RuntimeError("exact test thread must be idle before stopping its daemon")
    if responses["thread/loaded/list"]["result"]["data"] != [target]:
        raise RuntimeError("unexpected other loaded threads; do not stop the daemon")
    env = {k: os.environ[k] for k in
           ("HOME", "PATH", "LANG", "LC_ALL", "TMPDIR", "SHELL") if k in os.environ}
    env.update(CODEX_HOME=str(home), CODEX_SQLITE_HOME=str(home),
               NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost")
    args = [CLI, "app-server", "daemon"]
    version = capture(args + ["version"], directory, "version-before", env, repo, 15)
    if version["exit_code"] != 0 or version["error"]:
        return 1
    identity = json.loads((directory / "version-before.stdout").read_text())
    expected = json.loads((LOCAL / "preflight/daemon-start-host.stdout").read_text())
    if identity.get("socketPath") != expected["socketPath"]:
        raise RuntimeError("daemon socket identity does not match the PoC daemon")
    if Path(identity.get("managedCodexPath", "")).resolve() != Path(expected["managedCodexPath"]).resolve():
        raise RuntimeError("daemon executable identity changed")
    if identity.get("appServerVersion") != "0.172.0" or identity.get("cliVersion") != "0.172.0":
        raise RuntimeError("daemon or CLI version differs from the tested installation")
    if hashlib.sha256(Path(identity["managedCodexPath"]).read_bytes()).digest() != hashlib.sha256(Path(CLI).read_bytes()).digest():
        raise RuntimeError("daemon executable bytes differ from the tested CLI")
    stopped = capture(args + ["stop"], directory, "stop", env, repo, 30)
    if stopped["exit_code"] != 0 or stopped["error"]:
        return 1
    absent = capture(args + ["version"], directory, "version-absent", env, repo, 15)
    if absent["exit_code"] in (None, 0) or (home / "app-server-control/app-server-control.sock").exists():
        raise RuntimeError("daemon absence was not confirmed; no delivery")
    proof = {"daemon_absent": True, "version_exit_code": absent["exit_code"],
             "stop_exit_code": stopped["exit_code"], "socket_present": False,
             "evidence": str(directory.relative_to(LOCAL) / "version-absent.stderr")}
    (directory / "absence.json").write_text(json.dumps(proof, indent=2) + "\n")
    print(json.dumps(proof), flush=True)
    observe_rollout("no-daemon-before")
    result = subprocess.run([sys.executable, "-B", str(Path(__file__).with_name("queue_once.py")),
                             "--codex", CLI, "--codex-home", str(home),
                             "--test-repo", str(repo), "--state", "no-daemon",
                             "--thread", target, "--resume", "--state-evidence",
                             str(directory / "absence.json")], check=False)
    time.sleep(10)
    observed = subprocess.run([sys.executable, "-B", str(Path(__file__).with_name("observe.py")),
                               "no-daemon-after", "--thread", target], check=False)
    capture(args + ["version"], directory, "version-after", env, repo, 15)
    observe_rollout("no-daemon-final")
    assessment = assess("no-daemon", setup=str(directory.relative_to(LOCAL)))
    print(assessment.relative_to(LOCAL), flush=True)
    # Socket failure is expected here; it is retained, not treated as a successful read.
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
