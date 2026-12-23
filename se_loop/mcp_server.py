"""Zero-dependency MCP stdio server for se-loop (aligned with flow-controller & MCP 2025-11-25)."""

from __future__ import annotations

import json
import os
import pathlib
import sys
from typing import Any

from .diagnoser import diagnose_bundle
from .engine import check_ticket, list_tickets, prepare_ticket
from .evidence import load_bundle_file

PROTOCOL_VERSION = "2025-11-25"
SERVER_INFO = {"name": "se-loop", "version": "0.1.0"}

TOOLS: list[dict[str, Any]] = [
    {
        "name": "se_loop_status",
        "description": "List open/closed se-loop tickets and escalation records in a repository.",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "repo": {"type": "string"},
                "spec_id": {"type": "string"},
            },
        },
    },
    {
        "name": "se_loop_diagnose",
        "description": "Read-only integrity check and causal root-cause diagnosis for an EvidenceBundle JSON file.",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["bundle"],
            "properties": {
                "bundle": {"type": "string"},
            },
        },
    },
    {
        "name": "se_loop_prepare",
        "description": "Diagnose EvidenceBundle; ONLY if failed+localized, create an isolated git worktree ticket.",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["bundle", "spec_id"],
            "properties": {
                "bundle": {"type": "string"},
                "spec_id": {"type": "string"},
                "repo": {"type": "string"},
                "max_rounds": {"type": "integer", "minimum": 1, "maximum": 10},
            },
        },
    },
    {
        "name": "se_loop_check",
        "description": "Run the 6 hardened verification gates (G1-G5 + G3B) on a prepared worktree ticket.",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["spec_id"],
            "properties": {
                "spec_id": {"type": "string"},
                "repo": {"type": "string"},
            },
        },
    },
]

_ALLOWED_ARGS = {
    t["name"]: set(t["inputSchema"].get("properties", {}).keys())
    for t in TOOLS
}


def _default_repo() -> pathlib.Path:
    return pathlib.Path(os.getenv("SE_LOOP_REPO") or os.getcwd()).resolve()


def _meta_dir_override() -> pathlib.Path | None:
    raw = os.getenv("SE_LOOP_META_DIR")
    return pathlib.Path(raw).resolve() if raw else None


def _dispatch(name: str, args: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    if name not in _ALLOWED_ARGS:
        return {"error": f"unknown_tool:{name}"}, True
    extra = sorted(set(args.keys()) - _ALLOWED_ARGS[name])
    if extra:
        return {"error": f"unknown_arguments:{extra}"}, True

    try:
        meta = _meta_dir_override()
        hmac_key = os.getenv("DIST_EVIDENCE_HMAC_KEY") or None
        if name == "se_loop_status":
            repo = pathlib.Path(args["repo"]) if args.get("repo") else _default_repo()
            return list_tickets(repo, spec_id=args.get("spec_id"), meta_dir=meta), False
        if name == "se_loop_diagnose":
            bundle = load_bundle_file(pathlib.Path(args["bundle"]))
            diag = diagnose_bundle(bundle, hmac_key=hmac_key)
            return {
                "event_id": diag.event_id,
                "decision": diag.decision,
                "reason": diag.reason,
                "root_cause_status": diag.root_cause_status,
                "blamed_files": diag.hypotheses[0].blamed_files if diag.hypotheses else [],
                "violations": [v.invariant_id for v in diag.violations],
            }, False
        if name == "se_loop_prepare":
            repo = pathlib.Path(args["repo"]) if args.get("repo") else _default_repo()
            return (
                prepare_ticket(
                    pathlib.Path(args["bundle"]),
                    str(args["spec_id"]),
                    repo,
                    max_rounds=int(args.get("max_rounds", 3)),
                    hmac_key=hmac_key,
                    meta_dir=meta,
                ),
                False,
            )
        if name == "se_loop_check":
            repo = pathlib.Path(args["repo"]) if args.get("repo") else _default_repo()
            return check_ticket(str(args["spec_id"]), repo, meta_dir=meta), False
    except Exception as exc:
        return {"error": str(exc)}, True

    return {"error": "unreachable"}, True


def handle_message(msg: dict[str, Any]) -> dict[str, Any] | None:
    method = msg.get("method")
    msg_id = msg.get("id")
    params = msg.get("params") or {}

    # Notifications have no id and expect no response
    if msg_id is None:
        return None

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": SERVER_INFO,
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        name = str(params.get("name", ""))
        args = params.get("arguments") or {}
        if not isinstance(args, dict):
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32602, "message": "arguments must be an object"},
            }
        data, is_error = _dispatch(name, args)
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}],
                "structuredContent": data,
                "isError": is_error,
            },
        }

    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def main() -> None:
    for line in sys.stdin:
        raw = line.strip()
        if not raw:
            continue
        try:
            msg = json.loads(raw)
        except json.JSONDecodeError:
            resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        else:
            resp = handle_message(msg)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
