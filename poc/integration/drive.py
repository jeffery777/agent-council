#!/usr/bin/env python3
"""Driver for the M1 integration test (plan section 6).

Throwaway M1 PoC code. It starts one headless CLI session per turn.

Usage:
  drive.py --db <file> seed --from <name> --to <name> --message-id <id> --body-file <file>
  drive.py --db <file> turn --participant <name> --model <model> [--url ...] [--timeout 300]
  drive.py --db <file> state

`seed` and `state` read and write the SQLite file directly; the server need not run.
`turn` starts the participant's CLI once, in the local test repo, and writes one record to
poc/local/integration/. The CLI reaches the MCP server at --url; start server.py first.

What counts as evidence (FR-22): the CLI's exit code is recorded but proves nothing.
"started" means the server saw this participant read its inbox during the turn.
"completed" means the server stored a new answer from this participant during the turn.
A message the participant stored without `in_reply_to` answers nothing; it is listed
separately and the original message stays in the inbox.

Run one turn at a time. Events are matched to a turn by position and participant name, so
two turns of the same participant at the same moment would be mixed up.
"""

import argparse
import json
import os
import pathlib
import signal
import subprocess
import sys
import time
import urllib.parse

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import server  # noqa: E402  (same directory)

POC = HERE.parent
KEPT_ENV = ("HOME", "PATH", "LANG", "LC_ALL", "TMPDIR", "SHELL", "USER", "LOGNAME")


def test_repo():
    out = subprocess.run([str(POC / "scripts" / "create-test-repo.sh"), "--print-path"],
                         capture_output=True, text=True, check=True, timeout=30)
    path = pathlib.Path(out.stdout.strip())
    if not (path / ".poc-testrepo-marker").is_file():
        sys.exit("test repo not found: run create-test-repo.sh first")
    return path


def participant(name, path):
    known = json.loads(pathlib.Path(path).read_text())
    if name not in known:
        sys.exit(f"participant {name} is not in {path}")
    return known[name]


def logged_in(spec, env):
    """Stop unless the CLI reports the login this PoC is allowed to use."""
    rule = spec.get("login")
    expected = {"expect_text", "expect_json"}
    if (not isinstance(rule, dict) or not rule.get("argv") or set(rule) - expected - {"argv"}
            or not any(rule.get(key) for key in expected)):
        # A check that compares nothing would let any login through.
        sys.exit("participants file has no usable login check for this participant")
    try:
        out = subprocess.run(rule["argv"], env=env, capture_output=True, text=True, timeout=30)
    except (subprocess.TimeoutExpired, OSError):
        sys.exit("the login check did not answer; not starting the CLI")
    text = out.stdout + out.stderr
    if "expect_text" in rule and rule["expect_text"] not in text:
        sys.exit("the login check did not report the expected login; not starting the CLI")
    if "expect_json" in rule:
        try:
            status = json.loads(out.stdout)
        except ValueError:
            status = None
        if not isinstance(status, dict) or any(
                status.get(key) != value for key, value in rule["expect_json"].items()):
            sys.exit("the login check did not report the expected login; not starting the CLI")


def stop(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def seed(args):
    store = server.Store(args.db)
    body = pathlib.Path(args.body_file).read_text(encoding="utf-8").strip()
    try:
        server.check({"sender": args.sender, "recipient": args.to, "body": body,
                      "message_id": args.message_id}, server.TOOLS[1]["inputSchema"])
        print(json.dumps(store.submit(args.sender, args.to, body, message_id=args.message_id)))
    except server.ToolError as error:
        sys.exit(str(error))


def state(args):
    store = server.Store(args.db)
    print(json.dumps({"messages": store.rows("messages"), "events": store.rows("events")},
                     ensure_ascii=False, indent=2))


def turn(args):
    spec = participant(args.participant, args.participants)
    for name in spec.get("forbidden_env", []):
        if os.environ.get(name):
            sys.exit(f"{name} is set; not starting the CLI")
    target = urllib.parse.urlsplit(args.url)
    if target.scheme != "http" or target.hostname not in (server.HOST, "localhost"):
        sys.exit("--url must be a loopback address")
    env = {key: os.environ[key] for key in KEPT_ENV if key in os.environ}
    # The MCP server is on the loopback address. On a host with a proxy setting, a client
    # may send even that request to the proxy unless it is told not to.
    for key in ("NO_PROXY", "no_proxy"):
        env[key] = ",".join(filter(None, [os.environ.get(key), server.HOST, "localhost"]))
    run_dir = pathlib.Path(args.out)
    run_id = f"{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}-{args.participant}-{os.getpid()}"
    mcp_config = run_dir / f"{run_id}.mcp.json"
    fill = {"model": args.model, "mcp_config": str(mcp_config), "url": args.url}
    argv = [part.format(**fill) for part in spec["argv"]]
    prompt = (HERE / "turn-prompt.md").read_text().replace("{{PARTICIPANT}}", args.participant)
    if args.dry_run:
        print(json.dumps(argv))  # contains local paths: do not paste it into public text
        return
    cwd = pathlib.Path(args.cwd) if args.cwd else test_repo()
    leftovers = [name for name in (".claude/settings.local.json", ".mcp.json")
                 if (cwd / name).exists()]
    if leftovers:
        # For example the PoC-13 hooks, which would add their own messages to the turn.
        sys.exit(f"{', '.join(leftovers)} exists in the working directory; remove it first")
    logged_in(spec, env)
    run_dir.mkdir(parents=True, exist_ok=True)
    mcp_config.write_text(json.dumps(
        {"mcpServers": {"council": {"type": "http", "url": args.url}}}))
    version = subprocess.run(spec["version"], env=env, capture_output=True, text=True,
                             timeout=30).stdout.strip() or "unknown"
    store = server.Store(args.db)
    before = len(store.rows("events"))
    started_at = time.time()
    proc = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            start_new_session=True)
    timed_out = False
    try:
        stdout, stderr = proc.communicate(prompt, timeout=args.timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        stop(proc)
        try:
            stdout, stderr = proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:  # something outside the group holds the pipes
            stdout, stderr = "", "output not collected: pipes still open after the kill"
    except BaseException:
        stop(proc)  # do not leave the CLI running when the driver itself is interrupted
        raise
    (run_dir / f"{run_id}.stdout.txt").write_text(stdout)
    (run_dir / f"{run_id}.stderr.txt").write_text(stderr)
    events = [e for e in store.rows("events")[before:] if e["participant"] == args.participant]
    record = {
        "run_id": run_id, "participant": args.participant, "cli_version": version,
        "requested_model": args.model, "exit_code": proc.returncode, "timed_out": timed_out,
        "duration_ms": round((time.time() - started_at) * 1000),
        "started": any(e["kind"] == "inbox_read" for e in events),
        "messages_read": [e["message_id"] for e in events if e["kind"] == "read"],
        "completed": [e["message_id"] for e in events if e["kind"] == "stored" and e["detail"]],
        "stored_without_reply": [e["message_id"] for e in events
                                 if e["kind"] == "stored" and not e["detail"]],
        "duplicates": [e["message_id"] for e in events if e["kind"] == "duplicate_submit"],
    }
    (run_dir / f"{run_id}.record.json").write_text(json.dumps(record, indent=2) + "\n")
    print(json.dumps(record))
    # The exit status reports what the server saw, not what the CLI returned.
    sys.exit(0 if record["started"] and not timed_out else 1)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", required=True)
    sub = parser.add_subparsers(dest="command", required=True)
    one = sub.add_parser("seed")
    one.add_argument("--from", dest="sender", required=True)
    one.add_argument("--to", required=True)
    one.add_argument("--message-id", required=True)
    one.add_argument("--body-file", required=True)
    one.set_defaults(run=seed)
    two = sub.add_parser("turn")
    two.add_argument("--participant", required=True)
    two.add_argument("--model", required=True)
    two.add_argument("--url", default=f"http://{server.HOST}:{server.DEFAULT_PORT}/mcp")
    two.add_argument("--timeout", type=int, default=300)
    two.add_argument("--participants", default=str(HERE / "participants.json"))
    two.add_argument("--cwd", help="working directory of the CLI (default: the local test repo)")
    two.add_argument("--out", default=str(POC / "local" / "integration"),
                     help="directory for the records and raw output")
    two.add_argument("--dry-run", action="store_true", help="print the command and exit")
    two.set_defaults(run=turn)
    sub.add_parser("state").set_defaults(run=state)
    args = parser.parse_args()
    args.run(args)


if __name__ == "__main__":
    main()
