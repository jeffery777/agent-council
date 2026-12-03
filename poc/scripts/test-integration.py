#!/usr/bin/env python3
"""Offline tests for poc/integration/. They start no real CLI.

The server runs in this process on a free port; the driver starts a fake CLI
that speaks MCP over HTTP the way a participant would.
"""

import http.client
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

POC = pathlib.Path(__file__).resolve().parent.parent
# Requests to the loopback server must not go to a proxy, whatever the host is set to.
os.environ["NO_PROXY"] = os.environ["no_proxy"] = "127.0.0.1,localhost"
sys.path.insert(0, str(POC / "integration"))
import server  # noqa: E402

FAKE_CLI = r'''
import json, sys, time, urllib.request
url, name, mode = sys.argv[1], sys.argv[2], sys.argv[3]
sys.stdin.read()
if mode == "hang":
    time.sleep(60)
def call(tool, arguments):
    data = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                       "params": {"name": tool, "arguments": arguments}}).encode()
    request = urllib.request.Request(url, data, {"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(request))["result"]["structuredContent"]
if mode == "idle":
    print("did nothing"); sys.exit(0)
if mode == "no-reply":
    call("read_inbox", {"participant": name})
    call("submit_message", {"sender": name, "recipient": "claude", "body": "forgot the id"})
    sys.exit(0)
inbox = call("read_inbox", {"participant": name})["messages"]
if not inbox:
    print("NO_MESSAGES"); sys.exit(0)
first = inbox[0]
done = call("submit_message", {"sender": name, "recipient": first["sender"],
                               "in_reply_to": first["id"], "body": "answer"})
print(("DUPLICATE " if done["duplicate"] else "SUBMITTED ") + done["id"])
sys.exit(3 if mode == "fail-after-submit" else 0)
'''


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self.tmp.name)
        self.db = str(self.dir / "council.sqlite")
        self.start()

    def start(self):
        self.server = server.serve(self.db, 0)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/mcp"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()

    def tearDown(self):
        self.stop()
        self.tmp.cleanup()

    def post(self, body, headers=None, raw=False):
        request = urllib.request.Request(
            self.url, body if raw else json.dumps(body).encode(),
            {"Content-Type": "application/json", **(headers or {})})
        try:
            with urllib.request.urlopen(request) as reply:
                text = reply.read()
                return reply.status, json.loads(text) if text else None
        except urllib.error.HTTPError as error:
            return error.code, None

    def tool(self, name, arguments):
        status, reply = self.post({"jsonrpc": "2.0", "id": 7, "method": "tools/call",
                                   "params": {"name": name, "arguments": arguments}})
        self.assertEqual(status, 200)
        return reply["result"]

    def ok(self, name, arguments):
        result = self.tool(name, arguments)
        self.assertFalse(result["isError"], result)
        return result["structuredContent"]


class ServerTest(Base):
    def test_handshake_lists_exactly_two_tools(self):
        status, reply = self.post({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                   "params": {"protocolVersion": "2025-06-18"}})
        self.assertEqual((status, reply["result"]["capabilities"]), (200, {"tools": {}}))
        status, reply = self.post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.assertEqual((status, reply), (202, None))
        _, reply = self.post({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        self.assertEqual([t["name"] for t in reply["result"]["tools"]],
                         ["read_inbox", "submit_message"])
        _, reply = self.post({"jsonrpc": "2.0", "id": 3, "method": "resources/list"})
        self.assertEqual(reply["error"]["code"], -32601)

    def test_a_message_stays_in_the_inbox_until_it_is_answered(self):
        sent = self.ok("submit_message", {"sender": "claude", "recipient": "codex", "body": "q"})
        for _ in range(2):  # reading does not consume it
            inbox = self.ok("read_inbox", {"participant": "codex"})["messages"]
            self.assertEqual([m["id"] for m in inbox], [sent["id"]])
        answer = self.ok("submit_message", {"sender": "codex", "recipient": "claude",
                                            "body": "a", "in_reply_to": sent["id"]})
        self.assertEqual(answer["thread"], sent["thread"])
        self.assertEqual(self.ok("read_inbox", {"participant": "codex"})["messages"], [])
        self.assertEqual(len(self.ok("read_inbox", {"participant": "claude"})["messages"]), 1)

    def test_a_second_answer_is_not_stored(self):
        sent = self.ok("submit_message", {"sender": "claude", "recipient": "codex", "body": "q"})
        reply = {"sender": "codex", "recipient": "claude", "body": "a", "in_reply_to": sent["id"]}
        first = self.ok("submit_message", reply)
        again = self.ok("submit_message", {**reply, "body": "another"})
        self.assertEqual((again["id"], again["duplicate"]), (first["id"], True))
        self.assertEqual(len(server.Store(self.db).rows("messages")), 2)

    def test_an_answer_to_the_wrong_recipient_is_refused_and_can_be_corrected(self):
        sent = self.ok("submit_message", {"sender": "claude", "recipient": "codex", "body": "q"})
        reply = {"sender": "codex", "body": "a", "in_reply_to": sent["id"]}
        for wrong in ("codex", "someone"):
            self.assertTrue(self.tool("submit_message", {**reply, "recipient": wrong})["isError"])
        inbox = self.ok("read_inbox", {"participant": "codex"})["messages"]
        self.assertEqual([m["id"] for m in inbox], [sent["id"]])  # still pending
        right = self.ok("submit_message", {**reply, "recipient": "claude"})
        self.assertFalse(right["duplicate"])
        self.assertTrue(self.ok("submit_message", {**reply, "recipient": "claude"})["duplicate"])
        answers = self.ok("read_inbox", {"participant": "claude"})["messages"]
        self.assertEqual([m["id"] for m in answers], [right["id"]])
        self.assertEqual(len(server.Store(self.db).rows("messages")), 2)

    def test_resending_a_seed_with_the_same_id_is_not_stored_twice(self):
        seed = {"sender": "claude", "recipient": "codex", "body": "q", "message_id": "q1"}
        self.assertFalse(self.ok("submit_message", seed)["duplicate"])
        self.assertTrue(self.ok("submit_message", seed)["duplicate"])
        clash = self.tool("submit_message", {**seed, "sender": "codex", "recipient": "claude"})
        self.assertTrue(clash["isError"])
        both = self.tool("submit_message", {"sender": "codex", "recipient": "claude", "body": "a",
                                            "in_reply_to": "q1", "message_id": "a1"})
        self.assertTrue(both["isError"])

    def test_wrong_calls_are_tool_errors_and_store_nothing(self):
        sent = self.ok("submit_message", {"sender": "claude", "recipient": "codex", "body": "q"})
        wrong = [("submit_message", {"sender": "claude", "recipient": "codex", "body": "x",
                                     "in_reply_to": sent["id"]}),  # not the recipient
                 ("submit_message", {"sender": "codex", "recipient": "claude", "body": "x",
                                     "in_reply_to": "missing"}),
                 ("submit_message", {"sender": "Codex!", "recipient": "claude", "body": "x"}),
                 ("submit_message", {"sender": "codex", "recipient": "claude", "body": ""}),
                 ("read_inbox", {"participant": "codex", "extra": "x"}),
                 ("read_inbox", {}),
                 ("delete_everything", {})]
        for name, arguments in wrong:
            self.assertTrue(self.tool(name, arguments)["isError"], (name, arguments))
        self.assertEqual(len(server.Store(self.db).rows("messages")), 1)

    def test_messages_survive_a_restart(self):
        sent = self.ok("submit_message", {"sender": "claude", "recipient": "codex", "body": "q"})
        self.stop()
        self.start()
        inbox = self.ok("read_inbox", {"participant": "codex"})["messages"]
        self.assertEqual([m["id"] for m in inbox], [sent["id"]])

    def test_only_local_json_posts_to_the_endpoint_are_served(self):
        ping = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
        self.assertEqual(self.post(ping)[0], 200)
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1])
        for _ in range(2):  # a client that reuses its connection must still be served
            connection.request("POST", "/mcp", json.dumps(ping),
                               {"Content-Type": "application/json"})
            reply = connection.getresponse()
            self.assertEqual((reply.status, reply.getheader("Connection")), (200, "close"))
            reply.read()
        connection.close()
        self.assertEqual(self.post(ping, {"Origin": "https://example.com"})[0], 403)
        self.assertEqual(self.post(ping, {"Host": "example.com"})[0], 403)
        self.assertEqual(self.post(ping, {"Origin": "null"})[0], 403)
        self.assertEqual(self.post(ping, {"Host": "example.com:8765"})[0], 403)
        self.assertEqual(self.post(b"not json", raw=True)[0], 400)
        for length, status in ((server.MAX_BODY + 1, 413), (0, 413), ("abc", 411)):
            connection = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1])
            connection.putrequest("POST", "/mcp")
            connection.putheader("Content-Length", str(length))
            connection.endheaders()  # the server answers before any body is sent
            self.assertEqual(connection.getresponse().status, status, length)
            connection.close()
        self.assertEqual(self.server.server_address[0], "127.0.0.1")


class DriverTest(Base):
    def setUp(self):
        super().setUp()
        cli = self.dir / "fake_cli.py"
        cli.write_text(FAKE_CLI)
        self.participants = self.dir / "participants.json"
        self.participants.write_text(json.dumps({
            name: {"version": [sys.executable, "-c", "print('fake 0.0')"],
                   "argv": [sys.executable, "-B", str(cli), "{url}", name, mode],
                   "login": {"argv": [sys.executable, "-c",
                                      "print('{\"method\": \"%s\"}')" % login],
                             "expect_json": {"method": "subscription"}},
                   "forbidden_env": ["POC_FORBIDDEN"]}
            for name, mode, login in (
                ("codex", "ok", "subscription"), ("claude", "ok", "subscription"),
                ("codex-idle", "idle", "subscription"), ("codex-hang", "hang", "subscription"),
                ("codex-fail", "fail-after-submit", "subscription"),
                ("codex-noreply", "no-reply", "subscription"), ("codex-api", "ok", "api-key"))}))
        self.cli = cli
        self.env = {"PATH": os.environ["PATH"]}

    def drive(self, *args, env=None):
        done = subprocess.run([sys.executable, "-B", str(POC / "integration" / "drive.py"),
                               "--db", self.db, *args], env=env or self.env,
                              capture_output=True, text=True, timeout=60)
        return done.returncode, done.stdout, done.stderr

    def turn(self, name, *extra, env=None):
        code, out, err = self.drive("turn", "--participant", name, "--model", "fake",
                                    "--url", self.url, "--participants", str(self.participants),
                                    "--cwd", str(self.dir), "--out", str(self.dir / "out"),
                                    *extra, env=env)
        return code, (json.loads(out) if out.startswith("{") else out), err

    def seed(self, to="codex"):
        body = self.dir / "q.md"
        body.write_text("What is idempotency?\n")
        return self.drive("seed", "--from", "claude", "--to", to, "--message-id", "q1",
                          "--body-file", str(body))

    def test_two_participants_exchange_three_rounds(self):
        self.assertEqual(self.seed()[0], 0)
        self.assertIn('"duplicate": true', self.seed()[1])  # the seed can be resent
        for name in ("codex", "claude", "codex"):
            code, record, _ = self.turn(name)
            self.assertEqual((code, record["started"], len(record["completed"])), (0, True, 1))
            self.assertEqual(record["exit_code"], 0)
        self.assertEqual(len(server.Store(self.db).rows("messages")), 4)
        self.assertEqual(len(list((self.dir / "out").glob("*.record.json"))), 3)

    def test_a_repeated_turn_produces_no_second_answer(self):
        self.seed()
        self.turn("codex")
        code, record, _ = self.turn("codex")  # the same participant is started again
        self.assertEqual((code, record["started"], record["completed"]), (0, True, []))
        self.assertEqual(len(server.Store(self.db).rows("messages")), 2)

    def test_exit_code_zero_without_an_inbox_read_is_not_a_start(self):
        self.seed("codex-idle")
        code, record, _ = self.turn("codex-idle")
        self.assertEqual((code, record["exit_code"], record["started"]), (1, 0, False))

    def test_a_failing_cli_that_answered_is_recorded_as_completed(self):
        self.seed("codex-fail")
        code, record, _ = self.turn("codex-fail")
        self.assertEqual((code, record["exit_code"], len(record["completed"])), (0, 3, 1))

    def test_a_message_stored_without_in_reply_to_is_not_a_completed_turn(self):
        self.seed("codex-noreply")
        code, record, _ = self.turn("codex-noreply")
        self.assertEqual((record["started"], record["completed"]), (True, []))
        self.assertEqual(len(record["stored_without_reply"]), 1)
        inbox = server.Store(self.db).read_inbox("codex-noreply")["messages"]
        self.assertEqual([m["id"] for m in inbox], ["q1"])  # still waiting for an answer

    def test_a_login_that_is_not_the_expected_one_stops_the_turn(self):
        self.seed("codex-api")
        code, out, err = self.turn("codex-api")
        self.assertEqual(code, 1)
        self.assertIn("did not report the expected login", err)
        self.assertFalse((self.dir / "out").exists())
        self.assertEqual(len(server.Store(self.db).rows("messages")), 1)

    def test_a_login_check_that_compares_nothing_stops_the_turn(self):
        known = json.loads(self.participants.read_text())
        for broken in ({"argv": known["codex"]["login"]["argv"]},
                       {"argv": known["codex"]["login"]["argv"], "expect_json": {}},
                       {"argv": known["codex"]["login"]["argv"], "expected_json": {"a": 1}},
                       {"expect_text": "x"}, None):
            known["codex"]["login"] = broken
            self.participants.write_text(json.dumps(known))
            code, out, err = self.turn("codex")
            self.assertEqual(code, 1, broken)
            self.assertIn("no usable login check", err)

    def test_leftover_settings_in_the_working_directory_stop_the_turn(self):
        (self.dir / ".mcp.json").write_text("{}")
        code, out, err = self.turn("codex")
        self.assertEqual(code, 1)
        self.assertIn(".mcp.json exists", err)

    def test_the_url_must_be_a_loopback_address(self):
        code, out, err = self.drive("turn", "--participant", "codex", "--model", "fake",
                                    "--url", "http://example.com/mcp",
                                    "--participants", str(self.participants))
        self.assertEqual(code, 1)
        self.assertIn("loopback", err)
        code, out, err = self.drive("turn", "--participant", "codex", "--model", "fake",
                                    "--url", "http://127.0.0.1:80@example.com/mcp",
                                    "--participants", str(self.participants))
        self.assertIn("loopback", err)

    def test_a_hanging_cli_is_stopped(self):
        self.seed("codex-hang")
        code, record, _ = self.turn("codex-hang", "--timeout", "2")
        self.assertEqual((code, record["timed_out"], record["started"]), (1, True, False))

    def test_a_forbidden_variable_stops_the_turn_before_the_cli_starts(self):
        code, out, err = self.turn("codex", env={**self.env, "POC_FORBIDDEN": "x"})
        self.assertEqual(code, 1)
        self.assertIn("POC_FORBIDDEN is set", err)
        self.assertFalse((self.dir / "out").exists())

    def test_dry_run_prints_the_command_and_starts_nothing(self):
        code, out, _ = self.turn("codex", "--dry-run")
        self.assertEqual(code, 0)
        self.assertIn(self.url, out)
        self.assertEqual(server.Store(self.db).rows("messages"), [])
        self.assertFalse((self.dir / "out").exists())


if __name__ == "__main__":
    unittest.main()
