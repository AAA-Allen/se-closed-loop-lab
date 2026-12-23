"""Tests for language-agnostic 3-way MCP wiring verifier (`se_loop.mcp_wiring`)."""

from __future__ import annotations

import http.server
import json
import os
import pathlib
import shutil
import subprocess
import sys
import threading

import pytest

LAB_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(LAB_ROOT) not in sys.path:
    sys.path.insert(0, str(LAB_ROOT))

from se_loop.mcp_wiring import (  # noqa: E402
    audit_mcp_wiring,
    load_tools_json,
    probe_mcp_http_tools,
    probe_mcp_stdio_tools,
    write_contract_snapshot,
)


def _sample_tools() -> list[dict]:
    return [
        {
            "name": "search_docs",
            "inputSchema": {
                "type": "object",
                "properties": {"query": {"type": "string"}, "limit": {"type": "integer"}},
                "required": ["query"],
            },
        },
        {
            "name": "get_item",
            "inputSchema": {
                "type": "object",
                "properties": {"id": {"type": "string"}},
                "required": ["id"],
            },
        },
    ]


def test_host_allowlist_missing_and_stale_tools(tmp_path: pathlib.Path) -> None:
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        '[mcp_servers.demo]\nenabled_tools = ["search_docs", "ghost_tool"]\n',
        encoding="utf-8",
    )
    report = audit_mcp_wiring(_sample_tools(), host_configs=[cfg], server_name="demo")
    assert not report.ok
    codes = {(f.code, f.target) for f in report.findings}
    assert ("HOST_MISSING_TOOL", "get_item") in codes
    assert ("HOST_STALE_ALLOWLIST_TOOL", "ghost_tool") in codes


def test_host_config_without_explicit_allowlist_has_zero_false_positives(tmp_path: pathlib.Path) -> None:
    cfg = tmp_path / "mcp.json"
    cfg.write_text(
        json.dumps({"mcpServers": {"demo": {"command": "node", "args": ["dist/index.js"]}}}),
        encoding="utf-8",
    )
    report = audit_mcp_wiring(_sample_tools(), host_configs=[cfg], server_name="demo")
    assert report.ok
    assert report.findings == []


def test_contract_diff_catches_breaking_changes_but_allows_additive_optional(tmp_path: pathlib.Path) -> None:
    snap = tmp_path / "contract.json"
    write_contract_snapshot(snap, _sample_tools(), server_name="demo")

    # Additive optional param -> OK (zero errors, zero warnings)
    additive = _sample_tools()
    additive[0]["inputSchema"]["properties"]["cursor"] = {"type": "string"}
    r_ok = audit_mcp_wiring(additive, contract_path=snap)
    assert r_ok.ok
    assert r_ok.error_count == 0

    # Breaking changes: remove tool, add required param, remove param, change type
    broken = [
        {
            "name": "search_docs",
            "inputSchema": {
                "type": "object",
                "properties": {"query": {"type": "integer"}, "tenant": {"type": "string"}},
                "required": ["query", "tenant"],
                "additionalProperties": False,
            },
        }
    ]
    r_bad = audit_mcp_wiring(broken, contract_path=snap)
    assert not r_bad.ok
    codes = {f.code for f in r_bad.findings}
    assert "CONTRACT_MISSING_TOOL" in codes
    assert "CONTRACT_REQUIRED_PARAM_ADDED" in codes
    assert "CONTRACT_PARAM_REMOVED" in codes
    assert "CONTRACT_PARAM_TYPE_CHANGED" in codes
    assert "CONTRACT_ADDITIONAL_PROPERTIES_TIGHTENED" in codes


def test_disabled_contract_tool_is_blocked(tmp_path: pathlib.Path) -> None:
    snap = tmp_path / "contract.json"
    write_contract_snapshot(snap, _sample_tools(), server_name="demo")
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        '[mcp_servers.demo]\ndisabled_tools = ["get_item"]\n',
        encoding="utf-8",
    )
    report = audit_mcp_wiring(_sample_tools(), host_configs=[cfg], server_name="demo", contract_path=snap)
    assert not report.ok
    assert any(f.code == "HOST_DISABLED_CONTRACT_TOOL" and f.target == "get_item" for f in report.findings)


def test_schema_sanity_catches_duplicates_and_dangling_required() -> None:
    bad = [
        {
            "name": "dup_tool",
            "inputSchema": {
                "type": "object",
                "properties": {"a": {"type": "string"}},
                "required": ["a", "missing_b"],
            },
        },
        {"name": "dup_tool", "inputSchema": {"type": "object", "properties": {}}},
    ]
    report = audit_mcp_wiring(bad)
    assert not report.ok
    codes = {f.code for f in report.findings}
    assert "INVALID_INPUT_SCHEMA" in codes
    assert "DUPLICATE_TOOL_NAME" in codes


def test_live_python_mcp_server_stdio_and_cli_exit_codes(tmp_path: pathlib.Path) -> None:
    cfg_bad = tmp_path / "codex_bad.toml"
    cfg_bad.write_text(
        '[mcp_servers.se_loop]\nenabled_tools = ["se_loop_init"]\n',
        encoding="utf-8",
    )
    snap = tmp_path / "se_loop_contract.json"
    # Spawn se-loop's own live Python MCP server via CLI
    cmd = [
        sys.executable,
        "-B",
        "-m",
        "se_loop.cli",
        "mcp-wiring",
        "--server",
        "se_loop",
        "--host",
        str(cfg_bad),
        "--write-snapshot",
        str(snap),
        "--format",
        "github",
        "--",
        sys.executable,
        "-B",
        "-m",
        "se_loop.mcp_server",
    ]
    env = {"PYTHONPATH": str(LAB_ROOT)}
    proc = subprocess.run(cmd, capture_output=True, text=True, env={**__import__("os").environ, **env}, check=False)
    assert proc.returncode == 1
    assert "::error title=HOST_MISSING_TOOL" in proc.stdout
    assert snap.exists()
    tools = load_tools_json(snap)
    assert len(tools) >= 3

    # Missing inputs -> exit 2
    proc2 = subprocess.run(
        [sys.executable, "-B", "-m", "se_loop.cli", "mcp-wiring"],
        capture_output=True,
        text=True,
        env={**__import__("os").environ, **env},
        check=False,
    )
    assert proc2.returncode == 2


def test_live_nodejs_mcp_server_stdio_cross_language(tmp_path: pathlib.Path) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed in this environment")
    js_server = tmp_path / "ts_mcp_stub.mjs"
    js_server.write_text(
        """
import readline from "node:readline";
const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
rl.on("line", (line) => {
  if (!line.trim()) return;
  const msg = JSON.parse(line);
  if (msg.method === "initialize") {
    process.stdout.write(JSON.stringify({ jsonrpc: "2.0", id: msg.id, result: { protocolVersion: "2024-11-05", capabilities: { tools: {} }, serverInfo: { name: "ts-demo", version: "1.0.0" } } }) + "\\n");
  } else if (msg.method === "tools/list") {
    process.stdout.write(JSON.stringify({ jsonrpc: "2.0", id: msg.id, result: { tools: [
      { name: "list_tickets", inputSchema: { type: "object", properties: { state: { type: "string" } } } },
      { name: "close_ticket", inputSchema: { type: "object", properties: { id: { type: "string" } }, required: ["id"] } }
    ] } }) + "\\n");
  }
});
""",
        encoding="utf-8",
    )
    live = probe_mcp_stdio_tools([node, str(js_server)])
    cfg = tmp_path / "claude.json"
    cfg.write_text(
        json.dumps({"mcpServers": {"ts_demo": {"enabled_tools": ["list_tickets"]}}}),
        encoding="utf-8",
    )
    report = audit_mcp_wiring(live, host_configs=[cfg], server_name="ts_demo")
    assert not report.ok
    assert any(f.code == "HOST_MISSING_TOOL" and f.target == "close_ticket" for f in report.findings)


def test_utf8_bom_host_config_parses_cleanly(tmp_path: pathlib.Path) -> None:
    cfg = tmp_path / "bom_config.toml"
    cfg.write_bytes(
        b'\xef\xbb\xbf[mcp_servers.demo]\nenabled_tools = ["search_docs", "get_item"]\n'
    )
    report = audit_mcp_wiring(_sample_tools(), host_configs=[cfg], server_name="demo")
    assert report.ok
    assert report.findings == []


def test_content_length_framed_stdio_with_utf8(tmp_path: pathlib.Path) -> None:
    srv = tmp_path / "framed_server.py"
    srv.write_text(
        """
import json, sys

def send(obj):
    data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    sys.stdout.buffer.write(f"Content-Length: {len(data)}\\r\\n\\r\\n".encode("ascii") + data)
    sys.stdout.buffer.flush()

for line in sys.stdin.buffer:
    s = line.decode("utf-8").strip()
    if not s:
        continue
    msg = json.loads(s)
    if msg.get("method") == "initialize":
        send({"jsonrpc": "2.0", "id": msg["id"], "result": {"protocolVersion": "2024-11-05", "capabilities": {}}})
    elif msg.get("method") == "tools/list":
        send({"jsonrpc": "2.0", "id": msg["id"], "result": {"tools": [
            {"name": "ping_zh", "description": "中文工具说明 🚀", "inputSchema": {"type": "object", "properties": {}}}
        ]}})
""",
        encoding="utf-8",
    )
    tools = probe_mcp_stdio_tools([sys.executable, "-B", str(srv)])
    assert len(tools) == 1
    assert tools[0]["name"] == "ping_zh"
    assert "中文" in tools[0]["description"]


def test_streamable_http_json_and_sse_with_session_and_pagination() -> None:
    seen_sessions: list[str | None] = []
    seen_auth: list[str | None] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def do_POST(self) -> None:  # noqa: N802
            n = int(self.headers.get("Content-Length", "0"))
            msg = json.loads(self.rfile.read(n).decode("utf-8"))
            seen_sessions.append(self.headers.get("Mcp-Session-Id"))
            seen_auth.append(self.headers.get("Authorization"))
            method = msg.get("method")
            if method == "initialize":
                body = json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": {"protocolVersion": "2024-11-05"}}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Mcp-Session-Id", "sess-42")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif method == "notifications/initialized":
                self.send_response(202)
                self.end_headers()
            elif method == "tools/list":
                cursor = (msg.get("params") or {}).get("cursor")
                if not cursor:
                    payload = {"jsonrpc": "2.0", "id": msg["id"], "result": {"tools": [_sample_tools()[0]], "nextCursor": "p2"}}
                else:
                    payload = {"jsonrpc": "2.0", "id": msg["id"], "result": {"tools": [_sample_tools()[1]]}}
                sse = f"event: message\ndata: {json.dumps(payload)}\n\n".encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(sse)))
                self.end_headers()
                self.wfile.write(sse)

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = httpd.server_address[1]
    th = threading.Thread(target=httpd.serve_forever, daemon=True)
    th.start()
    try:
        tools = probe_mcp_http_tools(f"http://127.0.0.1:{port}/mcp", headers={"Authorization": "Bearer secret"})
    finally:
        httpd.shutdown()
        httpd.server_close()

    assert [t["name"] for t in tools] == ["search_docs", "get_item"]
    assert seen_sessions[0] is None
    assert all(s == "sess-42" for s in seen_sessions[1:])
    assert all(a == "Bearer secret" for a in seen_auth)


def test_cli_invalid_header_returns_exit_2() -> None:
    proc = subprocess.run(
        [sys.executable, "-B", "-m", "se_loop.cli", "mcp-wiring", "--url", "http://127.0.0.1:9/mcp", "--header", "NoColon"],
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONPATH": str(LAB_ROOT)},
        check=False,
    )
    assert proc.returncode == 2


def test_missing_server_warns_by_default_and_blocks_under_strict(tmp_path: pathlib.Path) -> None:
    cfg = tmp_path / "config.toml"
    cfg.write_text('[mcp_servers.other]\nenabled_tools = ["x"]\n', encoding="utf-8")

    r_default = audit_mcp_wiring(_sample_tools(), host_configs=[cfg], server_name="flow", strict=False)
    assert r_default.ok
    assert any(f.code == "HOST_MISSING_SERVER" and f.severity == "warning" for f in r_default.findings)

    r_strict = audit_mcp_wiring(_sample_tools(), host_configs=[cfg], server_name="flow", strict=True)
    assert not r_strict.ok
    assert any(f.code == "HOST_MISSING_SERVER" and f.severity == "error" for f in r_strict.findings)


def test_disabled_server_always_fails_without_strict(tmp_path: pathlib.Path) -> None:
    cfg_toml = tmp_path / "codex.toml"
    cfg_toml.write_text('[mcp_servers.flow]\nenabled = false\n', encoding="utf-8")
    r_toml = audit_mcp_wiring(_sample_tools(), host_configs=[cfg_toml], server_name="flow", strict=False)
    assert not r_toml.ok
    assert any(f.code == "HOST_SERVER_DISABLED" and f.target == "flow" for f in r_toml.findings)

    cfg_json = tmp_path / "mcp.json"
    cfg_json.write_text(json.dumps({"mcpServers": {"flow": {"disabled": True}}}), encoding="utf-8")
    r_json = audit_mcp_wiring(_sample_tools(), host_configs=[cfg_json], server_name="flow", strict=False)
    assert not r_json.ok
    assert any(f.code == "HOST_SERVER_DISABLED" and f.target == "flow" for f in r_json.findings)


def test_contract_diff_catches_enum_removal_const_change_and_union_narrowing(tmp_path: pathlib.Path) -> None:
    base = [
        {
            "name": "query_env",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "edition": {"type": "string", "enum": ["global", "region", "local"]},
                    "mode": {"type": ["string", "null"]},
                    "version": {"type": "string", "const": "v1"},
                    "free": {"type": "string"},
                },
            },
        }
    ]
    snap = tmp_path / "contract.json"
    write_contract_snapshot(snap, base, server_name="flow")

    # Additive enum value -> PASS with zero errors
    additive = [
        {
            "name": "query_env",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "edition": {"type": "string", "enum": ["global", "region", "local", "edge"]},
                    "mode": {"type": ["string", "null"]},
                    "version": {"type": "string", "const": "v1"},
                    "free": {"type": "string"},
                },
            },
        }
    ]
    assert audit_mcp_wiring(additive, contract_path=snap).ok

    # Breaking: remove 'region', narrow ['string', 'null'] -> 'string', change const, add enum on 'free'
    broken = [
        {
            "name": "query_env",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "edition": {"type": "string", "enum": ["global", "local"]},
                    "mode": {"type": "string"},
                    "version": {"type": "string", "const": "v2"},
                    "free": {"type": "string", "enum": ["a", "b"]},
                },
            },
        }
    ]
    rep = audit_mcp_wiring(broken, contract_path=snap)
    assert not rep.ok
    codes = {f.code for f in rep.findings}
    assert "CONTRACT_ENUM_VALUE_REMOVED" in codes
    assert "CONTRACT_PARAM_TYPE_CHANGED" in codes
    assert "CONTRACT_CONST_CHANGED" in codes
    assert "CONTRACT_ENUM_ADDED" in codes


def test_python310_missing_tomllib_fails_gracefully(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import se_loop.mcp_wiring as mw

    cfg = tmp_path / "config.toml"
    cfg.write_text('[mcp_servers.demo]\nenabled_tools = ["search_docs", "get_item"]\n', encoding="utf-8")
    monkeypatch.setattr(mw, "_tomllib", None)
    rep = audit_mcp_wiring(_sample_tools(), host_configs=[cfg], server_name="demo")
    assert not rep.ok
    assert any(f.code == "HOST_CONFIG_PARSE_ERROR" and "tomli" in f.message for f in rep.findings)
