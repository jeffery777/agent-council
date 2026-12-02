#!/usr/bin/env python3
"""Minimal MCP server for the M1 integration test (plan section 6).

Throwaway M1 PoC code. Do not reuse it in the product.

- Transport: MCP Streamable HTTP, JSON responses only, on 127.0.0.1.
- Tools: read_inbox and submit_message. Nothing else.
- Storage: one local SQLite file. It survives a server restart.

Usage:
  server.py --db <file> [--port 8765]

The interface is described in poc/integration/README.md.
"""

import argparse
import json
import pathlib
import sqlite3
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOST = "127.0.0.1"
DEFAULT_PORT = 8765
PROTOCOL = "2025-06-18"
MAX_BODY = 1 << 20  # bytes in one request
PARTICIPANT = {"type": "string", "pattern": "^[a-z][a-z0-9_-]{0,31}$"}
TOOLS = [
    {"name": "read_inbox",
     "description": "Return the messages addressed to `participant` that it has not answered yet.",
     "inputSchema": {"type": "object", "additionalProperties": False,
                     "required": ["participant"],
                     "properties": {"participant": PARTICIPANT}}},
    {"name": "submit_message",
     "description": ("Store one message from `sender` to `recipient`. Set `in_reply_to` to the "
                     "id of the message being answered. A second answer to the same message "
                     "is not stored; the first one is returned with duplicate=true."),
     "inputSchema": {"type": "object", "additionalProperties": False,
                     "required": ["sender", "recipient", "body"],
                     "properties": {"sender": PARTICIPANT, "recipient": PARTICIPANT,
                                    "body": {"type": "string", "minLength": 1, "maxLength": 8000},
                                    "in_reply_to": {"type": "string"},
                                    "message_id": {"type": "string",
                                                   "pattern": "^[A-Za-z0-9_-]{1,40}$"}}}},
]
SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
  id TEXT PRIMARY KEY, thread TEXT NOT NULL, sender TEXT NOT NULL, recipient TEXT NOT NULL,
  body TEXT NOT NULL, in_reply_to TEXT REFERENCES messages(id), created_at REAL NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS one_reply ON messages(in_reply_to, sender)
  WHERE in_reply_to IS NOT NULL;
CREATE TABLE IF NOT EXISTS events (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, kind TEXT NOT NULL,
  message_id TEXT, participant TEXT, detail TEXT);
"""


class ToolError(Exception):
    """A tool call the caller got wrong. Reported as a tool result with isError."""


class Store:
    """All reads and writes of the SQLite file. One lock, one connection."""

    def __init__(self, path):
        self.lock = threading.Lock()
        if path != ":memory:":
            pathlib.Path(path).resolve().parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    def event(self, kind, message_id=None, participant=None, detail=None):
        self.db.execute("INSERT INTO events(at, kind, message_id, participant, detail) "
                        "VALUES (?,?,?,?,?)", (time.time(), kind, message_id, participant, detail))

    def message(self, ident):
        row = self.db.execute("SELECT * FROM messages WHERE id=?", (ident,)).fetchone()
        return dict(row) if row else None

    def read_inbox(self, participant):
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM messages m WHERE recipient=? AND NOT EXISTS ("
                "SELECT 1 FROM messages r WHERE r.in_reply_to=m.id AND r.sender=?) "
                "ORDER BY created_at, id", (participant, participant)).fetchall()
            self.event("inbox_read", participant=participant, detail=str(len(rows)))
            for row in rows:
                self.event("read", row["id"], participant)
            return {"participant": participant, "messages": [
                {key: row[key] for key in ("id", "thread", "sender", "body", "in_reply_to")}
                for row in rows]}

    def submit(self, sender, recipient, body, in_reply_to=None, message_id=None):
        with self.lock:
            thread = None
            if in_reply_to is not None and message_id is not None:
                # An answer is identified by the message it answers; a second id would
                # let one id stand for two different answers.
                raise ToolError("message_id is only for a message that is not an answer")
            if in_reply_to is not None:
                parent = self.message(in_reply_to)
                if parent is None:
                    raise ToolError(f"in_reply_to names no message: {in_reply_to}")
                if parent["recipient"] != sender:
                    raise ToolError("only the recipient of a message can answer it")
                if parent["sender"] != recipient:
                    # Checked before the duplicate rule: a misaddressed answer must not
                    # become the one stored answer, or the asker never receives it.
                    raise ToolError("an answer goes to the sender of the message it answers")
                thread = parent["thread"]
                first = self.db.execute("SELECT * FROM messages WHERE in_reply_to=? AND sender=?",
                                        (in_reply_to, sender)).fetchone()
                if first:
                    self.event("duplicate_submit", first["id"], sender)
                    return {"id": first["id"], "thread": first["thread"], "duplicate": True}
            if message_id is not None:
                same = self.message(message_id)
                if same:
                    if (same["sender"], same["recipient"]) != (sender, recipient):
                        raise ToolError(f"message_id is already used: {message_id}")
                    self.event("duplicate_submit", message_id, sender)
                    return {"id": message_id, "thread": same["thread"], "duplicate": True}
            ident = message_id or uuid.uuid4().hex[:12]
            self.db.execute("INSERT INTO messages VALUES (?,?,?,?,?,?,?)",
                            (ident, thread or ident, sender, recipient, body, in_reply_to,
                             time.time()))
            self.event("stored", ident, sender, in_reply_to)  # detail: the answered message
            return {"id": ident, "thread": thread or ident, "duplicate": False}

    def rows(self, table):
        order = "seq" if table == "events" else "created_at, id"
        with self.lock:
            return [dict(row) for row in self.db.execute(f"SELECT * FROM {table} ORDER BY {order}")]


def check(arguments, schema):
    """The small part of JSON Schema that TOOLS uses."""
    import re
    if not isinstance(arguments, dict):
        raise ToolError("arguments must be an object")
    unknown = set(arguments) - set(schema["properties"])
    missing = set(schema["required"]) - set(arguments)
    if unknown or missing:
        raise ToolError(f"unknown: {sorted(unknown)}; missing: {sorted(missing)}")
    for name, value in arguments.items():
        rule = schema["properties"][name]
        if not isinstance(value, str):
            raise ToolError(f"{name} must be a string")
        if "pattern" in rule and not re.fullmatch(rule["pattern"], value):
            raise ToolError(f"{name} has an invalid value")
        if not rule.get("minLength", 0) <= len(value) <= rule.get("maxLength", 10 ** 6):
            raise ToolError(f"{name} has an invalid length")


def call_tool(store, name, arguments):
    tool = next((t for t in TOOLS if t["name"] == name), None)
    if tool is None:
        raise ToolError(f"unknown tool: {name}")
    check(arguments, tool["inputSchema"])
    if name == "read_inbox":
        return store.read_inbox(arguments["participant"])
    return store.submit(arguments["sender"], arguments["recipient"], arguments["body"],
                        arguments.get("in_reply_to"), arguments.get("message_id"))


def handle(store, request):
    """Return the JSON-RPC result for one request, or (code, message) for an error."""
    method, params = request.get("method"), request.get("params")
    params = params if isinstance(params, dict) else {}
    if method == "initialize":
        with store.lock:
            store.event("initialize", detail=json.dumps(params.get("clientInfo"))[:300])
        return {"protocolVersion": params.get("protocolVersion", PROTOCOL),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "council-poc", "version": "0.0.1"}}
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": TOOLS}
    if method == "tools/call":
        try:
            result = call_tool(store, params.get("name"), params.get("arguments", {}))
            return {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}],
                    "structuredContent": result, "isError": False}
        except ToolError as error:
            return {"content": [{"type": "text", "text": str(error)}], "isError": True}
    return (-32601, f"method not found: {method}")


class Handler(BaseHTTPRequestHandler):
    store = None
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass  # the SQLite events table is the log

    def reply(self, status, body=None):
        data = json.dumps(body).encode() if body is not None else b""
        self.send_response(status)
        if data:
            self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        # One request per connection: say so, or a client will reuse the socket and fail.
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)

    def local_only(self):
        # A browser page on another origin must not reach this server.
        origin = self.headers.get("Origin")
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
        return host in (HOST, "localhost") and (
            origin is None or origin.split("//")[-1].rsplit(":", 1)[0] in (HOST, "localhost"))

    def do_GET(self):
        self.reply(405)  # no server-initiated stream

    do_DELETE = do_GET

    def do_POST(self):
        if self.path != "/mcp" or not self.local_only():
            return self.reply(403 if self.path == "/mcp" else 404)
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            return self.reply(411)
        if not 0 < length <= MAX_BODY:
            return self.reply(413)
        try:
            request = json.loads(self.rfile.read(length))
        except ValueError:
            return self.reply(400, {"jsonrpc": "2.0", "id": None,
                                    "error": {"code": -32700, "message": "parse error"}})
        if not isinstance(request, dict):
            return self.reply(400, {"jsonrpc": "2.0", "id": None,
                                    "error": {"code": -32600, "message": "one request per POST"}})
        if "id" not in request:
            return self.reply(202)  # a notification
        result = handle(self.store, request)
        answer = {"jsonrpc": "2.0", "id": request["id"]}
        if isinstance(result, tuple):
            answer["error"] = {"code": result[0], "message": result[1]}
        else:
            answer["result"] = result
        self.reply(200, answer)


def serve(db_path, port):
    Handler.store = Store(db_path)
    server = ThreadingHTTPServer((HOST, port), Handler)
    with Handler.store.lock:
        Handler.store.event("server_started", detail=str(server.server_address[1]))
    return server


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", required=True)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = parser.parse_args()
    server = serve(args.db, args.port)
    print(f"listening on http://{HOST}:{server.server_address[1]}/mcp", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        sys.exit(0)


if __name__ == "__main__":
    main()
