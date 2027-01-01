"""Serve Nexus's tools to a client that only takes tools from an MCP server.

The server listens on this computer only, belongs to one client process and wants the secret
that this process was given. Its threads only pass calls on: the turn's own loop answers them.
"""
from __future__ import annotations

from contextlib import contextmanager, suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
import json
import queue
import secrets
import threading

from . import __version__, team

SERVER = "nexus"
PATIENCE = 140  # seconds. Antigravity gives a call up after three minutes.
LIMIT = PATIENCE + 25
MAX_BODY = 2_000_000
STILL = "Still working. Call collect to go on waiting for the report."
NOT_STARTED = "Nexus was busy. Nothing was started. Send this call again."


class Call:
    def __init__(self, name, args, ident):
        self.name, self.args, self.ident = name, args, ident
        self.unseen = {}  # report -> which of the two marks around it the client has not shown yet
        self.taken = False
        self.answer = None
        self.lock = threading.Lock()
        self.done = threading.Event()

    def wrap(self, report, text):
        """Antigravity never says which call an output belongs to, so each report carries a number of its own at both ends."""
        number = secrets.token_hex(3)
        first, last = f"[Report {number}]", f"[End of report {number}]"
        self.unseen[report] = {first, last}
        return "\n".join((first, text, last))

    def came_back(self, output):
        """The reports whose two ends the client has shown by now. It saves a long reply to a file and reads that in parts."""
        for marks in self.unseen.values():
            marks.difference_update([mark for mark in marks if mark in output])
        return [report for report, marks in self.unseen.items() if not marks]

    def reply(self, ok, text):
        """False when the call was answered before: then nobody reads this text."""
        with self.lock:
            if self.done.is_set():
                return False
            self.answer = ok, text
            self.done.set()
            return True


class Bridge:
    def __init__(self, tools):
        self.tools = tools
        self.secret = secrets.token_urlsafe(32)
        self.lock = threading.Lock()
        self.calls, self.gone, self.open = queue.SimpleQueue(), queue.SimpleQueue(), set()
        self.closed = False
        self.wake = lambda: None  # ends the current wait of the turn's loop, see ``Pool.run``
        self.session = None
        self.generation = 0  # A standalone queue has no prompt boundaries until attached to a client.
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            timeout = 60  # for reading a request, not for answering it

            def log_message(self, *args):
                pass

            def do_GET(self):
                self.answer(405)

            do_DELETE = do_GET

            def do_POST(self):
                owner.receive(self)

            def answer(self, code, body=None):
                data = b"" if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
                with suppress(OSError):
                    self.send_response(code)
                    if data:
                        self.send_header("Content-Type", "application/json")
                    if code >= 400:
                        self.close_connection = True
                        self.send_header("Connection", "close")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return True
                return False

        class Server(ThreadingHTTPServer):
            daemon_threads = True
            allow_reuse_address = False

            def handle_error(self, request, client_address):
                pass  # the client closed its connection

        self.server = Server(("127.0.0.1", 0), Handler)
        self.address = f"127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": .2}, name="nexus-tools", daemon=True).start()

    def entry(self) -> dict:
        """What the client needs to connect. It travels over the client's own pipe."""
        with self.lock:
            if not self.generation:
                self.generation = 1  # Connected but idle until the first prompt.
        return {"type": "http", "name": SERVER, "url": f"http://{self.address}/mcp",
                "headers": [{"name": "Authorization", "value": f"Bearer {self.secret}"}]}

    def receive(self, http):
        """Runs on a thread of the server."""
        with self.lock:
            generation = self.generation  # Reading a request body can outlast the prompt that sent it.
        given = http.headers.get("Authorization") or ""
        # A web page can reach this port as well, but it knows neither the secret nor how to hide where it comes from.
        if (http.path != "/mcp" or http.headers.get("Origin") or http.headers.get("Host") != self.address
                or not hmac.compare_digest(given.encode("utf-8", "replace"), f"Bearer {self.secret}".encode())):
            return http.answer(403)
        try:
            size = int(http.headers.get("Content-Length") or "")
            if not 0 < size <= MAX_BODY:
                return http.answer(413)
            msg = json.loads(http.rfile.read(size))
        except (ValueError, OSError, RecursionError):
            return http.answer(400)
        if not isinstance(msg, dict) or not isinstance(msg.get("method"), str):
            return http.answer(400)
        method, params = msg["method"], msg.get("params") if isinstance(msg.get("params"), dict) else {}
        if "id" not in msg:
            if method == "notifications/cancelled":
                with self.lock:
                    lost = [c for c in self.open if c.ident == params.get("requestId")]
                for call in lost:
                    self.give_up(call)
            return http.answer(202)
        out = {"jsonrpc": "2.0", "id": msg["id"]}
        if method == "initialize":
            out["result"] = {"protocolVersion": params.get("protocolVersion", "2025-06-18"), "capabilities": {"tools": {}},
                             "serverInfo": {"name": SERVER, "version": __version__}}
        elif method == "ping":
            out["result"] = {}
        elif method == "tools/list":
            out["result"] = {"tools": list(self.tools)}
        elif method == "tools/call" and params.get("name") in [tool["name"] for tool in self.tools]:
            call = Call(params["name"], params.get("arguments", {}), msg["id"])
            ok, text = self.ask(call, msg, params, params.get("_meta"), generation=generation)
            out["result"] = {"content": [{"type": "text", "text": text}], "isError": not ok}
            if not http.answer(200, out):
                self.gone.put(call)  # the client hung up, so it never read this
            return
        else:
            out["error"] = {"code": -32601, "message": "Unsupported request"}
        http.answer(200, out)

    @contextmanager
    def prompt(self, session):
        """Only the active prompt can accept a tool call, even when the session is reused."""
        with self.lock:
            self.generation += 1
            self.session = session
        try:
            yield
        finally:
            with self.lock:
                self.session = None
                for call in self.open:
                    if not call.taken or call.name == team.RECALL:
                        call.reply(False, "This turn is over.")

    def ask(self, call, *headers, generation=None):
        with self.lock:
            if (self.closed or self.generation and self.session is None
                    or generation is not None and generation != self.generation):
                return False, "This turn is over."
            if call.name == team.RECALL and not team.recall_sender(self.session, *headers):
                return False, "Only the active main agent may read this chat's history."
            self.open.add(call)
        self.calls.put(call)
        self.wake()
        try:
            if not call.done.wait(LIMIT):
                self.give_up(call)
            return call.answer
        finally:
            with self.lock:
                self.open.discard(call)

    def give_up(self, call):
        """Answer without the turn's loop. A report that arrives later is then delivered by the next call."""
        with self.lock:
            taken = call.taken
            if call.name == team.RECALL:
                call.reply(False, "The chat search was cancelled.")
                return
            if not call.reply(taken, STILL if taken else NOT_STARTED):
                return
        if taken:
            self.gone.put(call)

    def lost(self, drop):
        """Answers that the client never read."""
        with suppress(queue.Empty):
            while True:
                drop(self.gone.get_nowait())

    def pump(self, serve, drop):
        """Called by the turn's loop: pass on new calls, and forget those nobody waits for any more."""
        self.lost(drop)
        with suppress(queue.Empty):
            while True:
                call = self.calls.get_nowait()
                with self.lock:
                    if call.done.is_set():
                        continue
                    call.taken = True
                serve(call)

    def close(self):
        with self.lock:
            if self.closed:
                return
            self.closed = True
            for call in self.open:
                call.reply(False, "This turn is over.")
        threading.Thread(target=self._stop, name="nexus-tools-end", daemon=True).start()

    def _stop(self):
        self.server.shutdown()
        self.server.server_close()
