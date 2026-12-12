"""Local MCP server (stdio transport) for worker-side support tools.

Framing: newline-delimited JSON-RPC 2.0 messages on stdin/stdout (the MCP
stdio transport; messages contain no embedded newlines).  Claude Code spawns
this process from the per-worker --mcp-config file, so it lives inside the
worker's owned process tree and writes straight to the state database.

Tools: request_support, get_support_result, report_progress, submit_result.
None of them blocks waiting for Codex; none can change task state.
"""
from __future__ import annotations

import json
import sys

from . import __version__, support
from .schemas import check, load
from .store import open_store
from .util import AutoDispatchError, canonical_json, now

SUPPORTED_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")

TOOLS = [
    {"name": "request_support",
     "description": "Register an asynchronous support request (image, research, browser_check, test_run, "
                    "asset_convert). Returns immediately with request_id and status; keep working and poll "
                    "get_support_result later. BLOCKED means the capability is unavailable.",
     "inputSchema": load("support_request")},
    {"name": "get_support_result",
     "description": "Get status/result/files of a support request by request_id. Does not wait.",
     "inputSchema": {"type": "object", "required": ["request_id"],
                     "properties": {"request_id": {"type": "string"}}, "additionalProperties": False}},
    {"name": "report_progress",
     "description": "Record a progress note (milestone, files in progress) for the orchestrator.",
     "inputSchema": {"type": "object", "required": ["message"], "additionalProperties": False,
                     "properties": {"message": {"type": "string", "maxLength": 2000},
                                    "files": {"type": "array", "items": {"type": "string"}}}}},
    {"name": "submit_result",
     "description": "Submit the structured result of the current turn (call once before ending the turn).",
     "inputSchema": load("worker_result")},
]


class Server:
    def __init__(self, state_root: str, task_id: str, role: str):
        self.store = open_store(state_root)
        self.task_id = task_id
        self.role = role

    def current_turn(self) -> str | None:
        row = self.store.q1("SELECT turn_id FROM turns WHERE task_id=? AND role=? AND status='SENT' "
                            "ORDER BY sent_at DESC LIMIT 1", (self.task_id, self.role))
        return row["turn_id"] if row else None

    # ------------------------------------------------------------------ tools
    def call(self, name: str, args: dict) -> tuple[dict, bool]:
        if not isinstance(args, dict):
            return {"error": "arguments must be an object"}, True
        try:
            if name == "request_support":
                row = support.request(self.store, self.task_id, self.current_turn(), self.role, args)
                return {"request_id": row["request_id"], "status": row["status"], "reason": row.get("reason"),
                        "deduplicated": bool(row.get("deduplicated"))}, False
            if name == "get_support_result":
                row = support.get(self.store, str(args.get("request_id", "")))
                if row["task_id"] != self.task_id:
                    return {"error": "request belongs to another task"}, True
                return {k: row.get(k) for k in ("request_id", "type", "status", "reason", "result",
                                                "result_paths")}, False
            if name == "report_progress":
                turn = self.current_turn()
                with self.store.tx():
                    self.store.insert("progress", {"task_id": self.task_id, "turn_id": turn, "source": self.role,
                                                   "message": str(args.get("message", ""))[:2000],
                                                   "data_json": canonical_json({"files": args.get("files") or []}),
                                                   "created_at": now()})
                    self.store.notice(self.task_id, "progress", turn, source=self.role,
                                      message=str(args.get("message", ""))[:300])
                return {"recorded": True}, False
            if name == "submit_result":
                turn = self.current_turn()
                if turn is None:
                    return {"error": "no turn in progress for this worker"}, True
                errors = check("worker_result", args)
                with self.store.tx():
                    self.store.ex("INSERT OR REPLACE INTO structured_results(turn_id, task_id, payload_json, valid, "
                                  "errors_json, created_at) VALUES(?,?,?,?,?,?)",
                                  (turn, self.task_id, canonical_json(args), 0 if errors else 1,
                                   canonical_json(errors), now()))
                    self.store.notice(self.task_id, "structured_result", turn, valid=not errors)
                if errors:
                    return {"recorded": True, "valid": False, "errors": errors}, True
                return {"recorded": True, "valid": True}, False
            return {"error": f"unknown tool {name}"}, True
        except AutoDispatchError as exc:
            return exc.to_dict(), True

    # ---------------------------------------------------------------- JSON-RPC
    def handle(self, msg) -> dict | None:
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
            return _error(None, -32600, "invalid request")
        mid = msg.get("id")
        method = msg.get("method")
        is_request = "id" in msg and method is not None
        if not is_request:
            return None  # notification or a response to us; nothing to send
        params = msg.get("params") or {}
        if method == "initialize":
            wanted = params.get("protocolVersion")
            version = wanted if wanted in SUPPORTED_VERSIONS else SUPPORTED_VERSIONS[0]
            return _ok(mid, {"protocolVersion": version,
                             "capabilities": {"tools": {"listChanged": False}},
                             "serverInfo": {"name": "autodispatch", "version": __version__}})
        if method == "ping":
            return _ok(mid, {})
        if method == "tools/list":
            return _ok(mid, {"tools": TOOLS})
        if method == "tools/call":
            payload, is_error = self.call(params.get("name"), params.get("arguments") or {})
            return _ok(mid, {"content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
                             "structuredContent": payload, "isError": is_error})
        return _error(mid, -32601, f"method not found: {method}")

    def serve(self, stdin=None, stdout=None) -> None:
        stdin = stdin or sys.stdin.buffer
        stdout = stdout or sys.stdout.buffer
        for raw in iter(stdin.readline, b""):
            line = raw.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                reply = _error(None, -32700, "parse error")
            else:
                if isinstance(msg, list):  # batches are not used by MCP >= 2025-06-18
                    reply = _error(None, -32600, "batch requests are not supported")
                else:
                    reply = self.handle(msg)
            if reply is not None:
                stdout.write((json.dumps(reply, ensure_ascii=True) + "\n").encode("utf-8"))
                stdout.flush()


def _ok(mid, result) -> dict:
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def _error(mid, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}


def main(state_root: str, task_id: str, role: str) -> int:
    Server(state_root, task_id, role).serve()
    return 0
