"""Language-agnostic 3-way MCP contract & host-wiring verifier.

Compares three deterministic sources of truth without heuristics or LLM calls:
  1. Live MCP Server (`tools/list` via stdio JSON-RPC; works for Python, TS/Node, Rust, Go).
  2. Host Allowlist Config(s) (Codex TOML `[mcp_servers.<name>]`, Claude/Cursor/Antigravity JSON).
  3. Optional Frozen Contract Snapshot (`contract.json`).

Exit semantics (CLI):
  0 -> OK (no `error` findings; warnings may be present)
  1 -> One or more `error` findings detected
  2 -> Runtime/launch/input error (could not probe server or read input)
"""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import threading
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from typing import Any

try:
    import tomllib as _tomllib  # Python 3.11+
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 fallback
    try:
        import tomli as _tomllib  # type: ignore[no-redef]
    except ModuleNotFoundError:
        _tomllib = None  # type: ignore[assignment]

MCP_PROTOCOL_VERSION = "2024-11-05"
ALLOWLIST_KEYS = ("enabled_tools", "allowed_tools")
DENYLIST_KEYS = ("disabled_tools", "disallowed_tools")


class WiringRuntimeError(RuntimeError):
    """Raised when live MCP probing or input loading fails operationally."""


@dataclass
class WiringFinding:
    code: str
    severity: str  # error | warning
    source: str  # schema | host | contract
    target: str
    message: str
    evidence: dict[str, Any] = field(default_factory=dict)


@dataclass
class WiringReport:
    server_name: str | None
    live_tool_count: int
    live_tools: list[str]
    host_configs_checked: list[str]
    contract_path: str | None
    findings: list[WiringFinding] = field(default_factory=list)

    @property
    def error_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == "error")

    @property
    def warning_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == "warning")

    @property
    def ok(self) -> bool:
        return self.error_count == 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "server_name": self.server_name,
            "live_tool_count": self.live_tool_count,
            "live_tools": self.live_tools,
            "host_configs_checked": self.host_configs_checked,
            "contract_path": self.contract_path,
            "error_count": self.error_count,
            "warning_count": self.warning_count,
            "findings": [asdict(f) for f in self.findings],
        }


def _send_json_line(proc: subprocess.Popen[bytes], payload: dict[str, Any]) -> None:
    if proc.stdin is None:
        raise WiringRuntimeError("MCP subprocess stdin is closed")
    proc.stdin.write((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
    proc.stdin.flush()


def _read_exact_bytes(stream: Any, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = stream.read(n - len(buf))
        if not chunk:
            break
        buf.extend(chunk)
    return bytes(buf)


def _read_rpc_response(
    proc: subprocess.Popen[bytes],
    expected_id: int,
    timeout: float,
) -> dict[str, Any]:
    if proc.stdout is None:
        raise WiringRuntimeError("MCP subprocess stdout is closed")

    result_box: list[dict[str, Any]] = []
    err_box: list[BaseException] = []

    def _reader() -> None:
        try:
            while True:
                raw_line = proc.stdout.readline()  # type: ignore[union-attr]
                if not raw_line:
                    err_box.append(WiringRuntimeError(f"EOF waiting for JSON-RPC response id={expected_id}"))
                    return
                text = raw_line.decode("utf-8", errors="replace").strip()
                if not text:
                    continue
                if text.lower().startswith("content-length:"):
                    length = int(text.split(":", 1)[1].strip())
                    # Drain remaining headers until blank line
                    while True:
                        hdr = proc.stdout.readline()  # type: ignore[union-attr]
                        if not hdr:
                            err_box.append(WiringRuntimeError("EOF reading Content-Length headers"))
                            return
                        if hdr.strip() == b"":
                            break
                    body = _read_exact_bytes(proc.stdout, length)
                    if len(body) != length:
                        err_box.append(WiringRuntimeError(f"Truncated Content-Length body ({len(body)}/{length})"))
                        return
                    msg = json.loads(body.decode("utf-8"))
                elif text.startswith("{"):
                    msg = json.loads(text)
                else:
                    continue
                if msg.get("id") == expected_id:
                    result_box.append(msg)
                    return
        except Exception as exc:  # pragma: no cover - defensive
            err_box.append(exc)

    th = threading.Thread(target=_reader, daemon=True)
    th.start()
    th.join(timeout)
    if th.is_alive():
        raise WiringRuntimeError(f"Timed out after {timeout:.1f}s waiting for MCP response id={expected_id}")
    if err_box:
        raise WiringRuntimeError(str(err_box[0])) from err_box[0]
    msg = result_box[0]
    if "error" in msg:
        raise WiringRuntimeError(f"MCP error for id={expected_id}: {msg['error']}")
    return msg


def probe_mcp_stdio_tools(
    command: list[str],
    *,
    cwd: pathlib.Path | None = None,
    env: dict[str, str] | None = None,
    timeout: float = 15.0,
) -> list[dict[str, Any]]:
    """Spawn any MCP stdio server (Python/TS/Rust/Go) and fetch its full `tools/list`.

    Auto-detects both newline-delimited JSON-RPC and `Content-Length` framed stdio.
    """
    if not command:
        raise WiringRuntimeError("Empty MCP server command")

    proc_env = os.environ.copy()
    if env:
        proc_env.update(env)

    try:
        proc = subprocess.Popen(
            command,
            cwd=str(cwd) if cwd else None,
            env=proc_env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=False,
            bufsize=0,
        )
    except OSError as exc:
        raise WiringRuntimeError(f"Failed to launch MCP server {command[0]!r}: {exc}") from exc

    try:
        _send_json_line(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "se-loop-mcp-wiring", "version": "0.1.0"},
                },
            },
        )
        _read_rpc_response(proc, 1, timeout)
        _send_json_line(proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})

        tools: list[dict[str, Any]] = []
        cursor: str | None = None
        req_id = 2
        while True:
            params: dict[str, Any] = {"cursor": cursor} if cursor else {}
            _send_json_line(proc, {"jsonrpc": "2.0", "id": req_id, "method": "tools/list", "params": params})
            resp = _read_rpc_response(proc, req_id, timeout)
            res = resp.get("result") or {}
            page_tools = res.get("tools")
            if not isinstance(page_tools, list):
                raise WiringRuntimeError("Invalid tools/list response: `result.tools` must be a list")
            tools.extend(page_tools)
            cursor = res.get("nextCursor")
            if not cursor:
                break
            req_id += 1
        return tools
    finally:
        if proc.stdin:
            try:
                proc.stdin.close()
            except OSError:
                pass
        try:
            proc.terminate()
            proc.wait(timeout=3)
        except Exception:
            try:
                proc.kill()
            except OSError:
                pass


def _parse_http_rpc_body(content_type: str, raw_body: bytes, expected_id: int) -> dict[str, Any]:
    text = raw_body.decode("utf-8", errors="replace")
    if "text/event-stream" in content_type.lower():
        data_lines: list[str] = []
        events: list[dict[str, Any]] = []
        for line in text.splitlines() + [""]:
            if line.startswith("data:"):
                data_lines.append(line[5:].lstrip())
            elif line.strip() == "" and data_lines:
                payload = "\n".join(data_lines).strip()
                data_lines.clear()
                if payload and payload.startswith("{"):
                    events.append(json.loads(payload))
        for evt in events:
            if evt.get("id") == expected_id:
                return evt
        raise WiringRuntimeError(f"SSE stream did not contain JSON-RPC response id={expected_id}")
    if not text.strip():
        return {}
    return json.loads(text)


def probe_mcp_http_tools(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: float = 15.0,
) -> list[dict[str, Any]]:
    """Query a Streamable HTTP MCP endpoint for its full paginated `tools/list`."""
    if not url.startswith(("http://", "https://")):
        raise WiringRuntimeError(f"Invalid MCP HTTP URL (expected http:// or https://): {url!r}")

    session_id: str | None = None

    def _post(payload: dict[str, Any], *, expect_id: int | None) -> dict[str, Any]:
        nonlocal session_id
        req_headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if headers:
            req_headers.update(headers)
        if session_id:
            req_headers["Mcp-Session-Id"] = session_id
        req = urllib.request.Request(
            url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers=req_headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                sid = resp.headers.get("Mcp-Session-Id")
                if sid:
                    session_id = sid
                ctype = resp.headers.get("Content-Type", "")
                body = resp.read()
        except urllib.error.HTTPError as exc:
            raise WiringRuntimeError(f"HTTP {exc.code} from MCP endpoint {url}: {exc.reason}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise WiringRuntimeError(f"Failed to reach MCP endpoint {url}: {exc}") from exc

        if expect_id is None:
            return {}
        msg = _parse_http_rpc_body(ctype, body, expect_id)
        if "error" in msg:
            raise WiringRuntimeError(f"MCP HTTP error for id={expect_id}: {msg['error']}")
        return msg

    _post(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "se-loop-mcp-wiring", "version": "0.1.0"},
            },
        },
        expect_id=1,
    )
    try:
        _post({"jsonrpc": "2.0", "method": "notifications/initialized"}, expect_id=None)
    except WiringRuntimeError:
        pass

    tools: list[dict[str, Any]] = []
    cursor: str | None = None
    req_id = 2
    while True:
        params: dict[str, Any] = {"cursor": cursor} if cursor else {}
        resp = _post({"jsonrpc": "2.0", "id": req_id, "method": "tools/list", "params": params}, expect_id=req_id)
        res = resp.get("result") or {}
        page_tools = res.get("tools")
        if not isinstance(page_tools, list):
            raise WiringRuntimeError("Invalid HTTP tools/list response: `result.tools` must be a list")
        tools.extend(page_tools)
        cursor = res.get("nextCursor")
        if not cursor:
            break
        req_id += 1
    return tools


def load_tools_json(path: pathlib.Path) -> list[dict[str, Any]]:
    """Load tools list from a snapshot JSON (`{\"tools\": [...]}` or bare `[...]`)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise WiringRuntimeError(f"Failed to read tools JSON {path}: {exc}") from exc
    if isinstance(data, list):
        return data
    if isinstance(data, dict) and isinstance(data.get("tools"), list):
        return data["tools"]
    raise WiringRuntimeError(f"Tools JSON {path} must be a list or an object with a `tools` array")


def write_contract_snapshot(path: pathlib.Path, tools: list[dict[str, Any]], *, server_name: str | None = None) -> None:
    """Persist a deterministic, sorted contract snapshot for CI/PR diffing."""
    normalized = sorted(
        (
            {
                "name": t.get("name"),
                "inputSchema": t.get("inputSchema") or {"type": "object", "properties": {}},
            }
            for t in tools
        ),
        key=lambda item: str(item.get("name") or ""),
    )
    payload: dict[str, Any] = {"schema_version": 1, "tools": normalized}
    if server_name:
        payload["server_name"] = server_name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _extract_host_server_entries(cfg_path: pathlib.Path, server_name: str | None) -> tuple[dict[str, dict[str, Any]] | None, str | None]:
    if not cfg_path.exists():
        return None, f"Host config file does not exist: {cfg_path}"
    suffix = cfg_path.suffix.lower()
    parse_errors: tuple[type[BaseException], ...] = (OSError, ValueError)
    if _tomllib is not None:
        parse_errors = (OSError, ValueError, _tomllib.TOMLDecodeError)
    try:
        raw = cfg_path.read_text(encoding="utf-8-sig")
        if suffix == ".toml":
            if _tomllib is None:
                return None, "Python <3.11 requires `tomli` to parse .toml host configs (`pip install tomli`)."
            data = _tomllib.loads(raw)
            servers = data.get("mcp_servers")
        elif suffix == ".json":
            data = json.loads(raw)
            if isinstance(data.get("mcpServers"), dict):
                servers = data["mcpServers"]
            elif isinstance(data.get("mcp_servers"), dict):
                servers = data["mcp_servers"]
            elif isinstance(data.get("servers"), dict):
                servers = data["servers"]
            elif any(k in data for k in (*ALLOWLIST_KEYS, *DENYLIST_KEYS, "enabled", "disabled")):
                key = server_name or cfg_path.stem
                servers = {key: data}
            else:
                servers = {}
        else:
            return None, f"Unsupported host config format (expected .toml or .json): {cfg_path.name}"
    except parse_errors as exc:
        return None, f"Failed to parse host config {cfg_path.name}: {exc}"

    if not isinstance(servers, dict):
        return {}, None
    return {str(k): v for k, v in servers.items() if isinstance(v, dict)}, None


def _check_live_schema_sanity(tools: list[dict[str, Any]]) -> tuple[dict[str, dict[str, Any]], list[WiringFinding]]:
    findings: list[WiringFinding] = []
    by_name: dict[str, dict[str, Any]] = {}
    for idx, tool in enumerate(tools):
        name = tool.get("name")
        if not isinstance(name, str) or not name.strip():
            findings.append(
                WiringFinding(
                    code="INVALID_TOOL_NAME",
                    severity="error",
                    source="schema",
                    target=f"tools[{idx}]",
                    message=f"Tool entry at index {idx} has missing or non-string name: {name!r}.",
                )
            )
            continue
        if name in by_name:
            findings.append(
                WiringFinding(
                    code="DUPLICATE_TOOL_NAME",
                    severity="error",
                    source="schema",
                    target=name,
                    message=f"Live server returned duplicate tool name '{name}'.",
                )
            )
            continue
        by_name[name] = tool

        schema = tool.get("inputSchema")
        if schema is None:
            findings.append(
                WiringFinding(
                    code="INVALID_INPUT_SCHEMA",
                    severity="error",
                    source="schema",
                    target=name,
                    message=f"Tool '{name}' is missing required `inputSchema`.",
                )
            )
            continue
        if not isinstance(schema, dict):
            findings.append(
                WiringFinding(
                    code="INVALID_INPUT_SCHEMA",
                    severity="error",
                    source="schema",
                    target=name,
                    message=f"Tool '{name}' has non-object `inputSchema`.",
                )
            )
            continue
        stype = schema.get("type")
        if stype is not None and stype != "object":
            findings.append(
                WiringFinding(
                    code="INVALID_INPUT_SCHEMA",
                    severity="error",
                    source="schema",
                    target=name,
                    message=f"Tool '{name}' `inputSchema.type` must be 'object', got {stype!r}.",
                )
            )
        props = schema.get("properties")
        req = schema.get("required")
        if isinstance(req, list) and isinstance(props, dict):
            missing = sorted(str(r) for r in req if r not in props)
            if missing:
                findings.append(
                    WiringFinding(
                        code="INVALID_INPUT_SCHEMA",
                        severity="error",
                        source="schema",
                        target=name,
                        message=f"Tool '{name}' lists required field(s) {missing} absent from `properties`.",
                        evidence={"missing_properties": missing},
                    )
                )
    return by_name, findings


def _type_set(raw_type: Any) -> set[str] | None:
    if isinstance(raw_type, str):
        return {raw_type}
    if isinstance(raw_type, list) and all(isinstance(x, str) for x in raw_type):
        return set(raw_type)
    return None


def _canonical_json_value(val: Any) -> str:
    return json.dumps(val, sort_keys=True, ensure_ascii=False)


def _check_contract_diff(
    live_by_name: dict[str, dict[str, Any]],
    contract_tools: list[dict[str, Any]],
) -> tuple[set[str], list[WiringFinding]]:
    findings: list[WiringFinding] = []
    contract_by_name: dict[str, dict[str, Any]] = {}
    for t in contract_tools:
        name = t.get("name")
        if isinstance(name, str) and name.strip():
            contract_by_name[name] = t

    for name in sorted(contract_by_name):
        if name not in live_by_name:
            findings.append(
                WiringFinding(
                    code="CONTRACT_MISSING_TOOL",
                    severity="error",
                    source="contract",
                    target=name,
                    message=f"Contract tool '{name}' is missing from live server `tools/list`.",
                )
            )
            continue
        old_s = contract_by_name[name].get("inputSchema") or {}
        new_s = live_by_name[name].get("inputSchema") or {}
        old_props = old_s.get("properties") if isinstance(old_s.get("properties"), dict) else {}
        new_props = new_s.get("properties") if isinstance(new_s.get("properties"), dict) else {}
        old_req = set(old_s.get("required") or []) if isinstance(old_s.get("required"), list) else set()
        new_req = set(new_s.get("required") or []) if isinstance(new_s.get("required"), list) else set()

        for added_req in sorted(new_req - old_req):
            findings.append(
                WiringFinding(
                    code="CONTRACT_REQUIRED_PARAM_ADDED",
                    severity="error",
                    source="contract",
                    target=f"{name}.{added_req}",
                    message=f"Tool '{name}' added required parameter '{added_req}' (breaking change).",
                )
            )
        for rem_param in sorted(set(old_props) - set(new_props)):
            findings.append(
                WiringFinding(
                    code="CONTRACT_PARAM_REMOVED",
                    severity="error",
                    source="contract",
                    target=f"{name}.{rem_param}",
                    message=f"Tool '{name}' removed parameter '{rem_param}' (breaking change).",
                )
            )
        for common in sorted(set(old_props) & set(new_props)):
            op = old_props[common] if isinstance(old_props[common], dict) else {}
            np = new_props[common] if isinstance(new_props[common], dict) else {}
            old_ts = _type_set(op.get("type"))
            new_ts = _type_set(np.get("type"))
            if old_ts is not None and new_ts is not None and not old_ts.issubset(new_ts):
                old_t = op.get("type")
                new_t = np.get("type")
                findings.append(
                    WiringFinding(
                        code="CONTRACT_PARAM_TYPE_CHANGED",
                        severity="error",
                        source="contract",
                        target=f"{name}.{common}",
                        message=f"Tool '{name}' parameter '{common}' narrowed/changed type from {old_t!r} to {new_t!r}.",
                        evidence={"old_type": old_t, "new_type": new_t},
                    )
                )

            old_enum = op.get("enum")
            new_enum = np.get("enum")
            if isinstance(old_enum, list):
                if isinstance(new_enum, list):
                    old_map = {_canonical_json_value(v): v for v in old_enum}
                    new_keys = {_canonical_json_value(v) for v in new_enum}
                    removed_keys = sorted(set(old_map) - new_keys)
                    if removed_keys:
                        removed_vals = [old_map[k] for k in removed_keys]
                        findings.append(
                            WiringFinding(
                                code="CONTRACT_ENUM_VALUE_REMOVED",
                                severity="error",
                                source="contract",
                                target=f"{name}.{common}",
                                message=(
                                    f"Tool '{name}' parameter '{common}' removed enum value(s) "
                                    f"{removed_vals!r} (breaking change)."
                                ),
                                evidence={"removed": removed_vals, "new_enum": new_enum},
                            )
                        )
            elif isinstance(new_enum, list):
                findings.append(
                    WiringFinding(
                        code="CONTRACT_ENUM_ADDED",
                        severity="warning",
                        source="contract",
                        target=f"{name}.{common}",
                        message=f"Tool '{name}' parameter '{common}' restricted values to enum {new_enum!r}.",
                        evidence={"new_enum": new_enum},
                    )
                )

            has_old_const = "const" in op
            has_new_const = "const" in np
            if (has_new_const and not has_old_const) or (
                has_old_const and has_new_const and _canonical_json_value(op["const"]) != _canonical_json_value(np["const"])
            ):
                findings.append(
                    WiringFinding(
                        code="CONTRACT_CONST_CHANGED",
                        severity="error",
                        source="contract",
                        target=f"{name}.{common}",
                        message=(
                            f"Tool '{name}' parameter '{common}' changed/added `const` constraint "
                            f"({op.get('const')!r} -> {np.get('const')!r})."
                        ),
                        evidence={"old_const": op.get("const"), "new_const": np.get("const")},
                    )
                )
        if old_s.get("additionalProperties") is not False and new_s.get("additionalProperties") is False:
            findings.append(
                WiringFinding(
                    code="CONTRACT_ADDITIONAL_PROPERTIES_TIGHTENED",
                    severity="warning",
                    source="contract",
                    target=name,
                    message=f"Tool '{name}' tightened `additionalProperties` to false.",
                )
            )

    for name in sorted(set(live_by_name) - set(contract_by_name)):
        findings.append(
            WiringFinding(
                code="CONTRACT_EXTRA_TOOL",
                severity="warning",
                source="contract",
                target=name,
                message=f"Live server exposes unreviewed tool '{name}' not yet in contract snapshot.",
            )
        )

    return set(contract_by_name), findings


def _check_host_configs(
    live_names: set[str],
    contract_names: set[str],
    host_configs: list[pathlib.Path],
    server_name: str | None,
    *,
    strict: bool = False,
) -> list[WiringFinding]:
    findings: list[WiringFinding] = []
    for cfg_path in host_configs:
        servers, err = _extract_host_server_entries(cfg_path, server_name)
        if err is not None:
            findings.append(
                WiringFinding(
                    code="HOST_CONFIG_PARSE_ERROR",
                    severity="error",
                    source="host",
                    target=str(cfg_path),
                    message=err,
                )
            )
            continue
        assert servers is not None
        if server_name:
            if server_name not in servers:
                findings.append(
                    WiringFinding(
                        code="HOST_MISSING_SERVER",
                        severity="error" if strict else "warning",
                        source="host",
                        target=server_name,
                        message=f"Server '{server_name}' is not declared in {cfg_path.name}.",
                        evidence={"host_config": str(cfg_path), "strict": strict},
                    )
                )
                continue
            target_entries = [(server_name, servers[server_name])]
        elif len(servers) == 1:
            target_entries = list(servers.items())
        else:
            findings.append(
                WiringFinding(
                    code="HOST_SERVER_AMBIGUOUS",
                    severity="error",
                    source="host",
                    target=str(cfg_path),
                    message=(
                        f"{cfg_path.name} defines {len(servers)} MCP servers ({sorted(servers)}); "
                        "pass --server <name> to select which server to verify."
                    ),
                )
            )
            continue

        for sname, scfg in target_entries:
            if scfg.get("enabled") is False or scfg.get("disabled") is True:
                findings.append(
                    WiringFinding(
                        code="HOST_SERVER_DISABLED",
                        severity="error",
                        source="host",
                        target=sname,
                        message=(
                            f"Server '{sname}' is explicitly disabled in {cfg_path.name} "
                            "(enabled=false or disabled=true)."
                        ),
                        evidence={
                            "host_config": str(cfg_path),
                            "server": sname,
                            "enabled": scfg.get("enabled"),
                            "disabled": scfg.get("disabled"),
                        },
                    )
                )
            allow_key = next((k for k in ALLOWLIST_KEYS if isinstance(scfg.get(k), list)), None)
            if allow_key is not None:
                allowed = {str(x) for x in scfg[allow_key]}
                for missing_tool in sorted(live_names - allowed):
                    findings.append(
                        WiringFinding(
                            code="HOST_MISSING_TOOL",
                            severity="error",
                            source="host",
                            target=missing_tool,
                            message=(
                                f"Live tool '{missing_tool}' is missing from {cfg_path.name} "
                                f"[{sname}].{allow_key}."
                            ),
                            evidence={"host_config": str(cfg_path), "server": sname, "key": allow_key},
                        )
                    )
                for stale_tool in sorted(allowed - live_names):
                    findings.append(
                        WiringFinding(
                            code="HOST_STALE_ALLOWLIST_TOOL",
                            severity="error",
                            source="host",
                            target=stale_tool,
                            message=(
                                f"Allowlisted tool '{stale_tool}' in {cfg_path.name} "
                                f"[{sname}].{allow_key} is not exposed by live server."
                            ),
                            evidence={"host_config": str(cfg_path), "server": sname, "key": allow_key},
                        )
                    )

            deny_key = next((k for k in DENYLIST_KEYS if isinstance(scfg.get(k), list)), None)
            if deny_key is not None:
                denied = {str(x) for x in scfg[deny_key]}
                for blocked in sorted((contract_names or set()) & denied):
                    findings.append(
                        WiringFinding(
                            code="HOST_DISABLED_CONTRACT_TOOL",
                            severity="error",
                            source="host",
                            target=blocked,
                            message=(
                                f"Contract tool '{blocked}' is explicitly disabled in {cfg_path.name} "
                                f"[{sname}].{deny_key}."
                            ),
                            evidence={"host_config": str(cfg_path), "server": sname, "key": deny_key},
                        )
                    )
    return findings


def audit_mcp_wiring(
    live_tools: list[dict[str, Any]],
    *,
    host_configs: list[pathlib.Path] | None = None,
    server_name: str | None = None,
    contract_path: pathlib.Path | None = None,
    strict: bool = False,
) -> WiringReport:
    """Run deterministic 3-way parity checks against live tools, host configs, and contract."""
    live_by_name, findings = _check_live_schema_sanity(live_tools)

    contract_names: set[str] = set()
    if contract_path is not None:
        contract_tools = load_tools_json(contract_path)
        contract_names, contract_findings = _check_contract_diff(live_by_name, contract_tools)
        findings.extend(contract_findings)

    cfgs = [pathlib.Path(p) for p in (host_configs or [])]
    if cfgs:
        findings.extend(
            _check_host_configs(set(live_by_name), contract_names, cfgs, server_name, strict=strict)
        )

    return WiringReport(
        server_name=server_name,
        live_tool_count=len(live_by_name),
        live_tools=sorted(live_by_name),
        host_configs_checked=[str(p) for p in cfgs],
        contract_path=str(contract_path) if contract_path else None,
        findings=findings,
    )


def format_report_text(report: WiringReport) -> str:
    status = "PASS" if report.ok else "FAIL"
    lines = [
        f"mcp-wiring: {status} | live_tools={report.live_tool_count} | "
        f"errors={report.error_count} | warnings={report.warning_count}",
    ]
    for f in report.findings:
        lines.append(f"  [{f.severity.upper()}] {f.code} ({f.source}:{f.target}) — {f.message}")
    return "\n".join(lines)


def format_report_github(report: WiringReport) -> str:
    lines: list[str] = []
    for f in report.findings:
        level = "error" if f.severity == "error" else "warning"
        title = f"{f.code} ({f.target})"
        lines.append(f"::{level} title={title}::{f.message}")
    if not lines:
        lines.append(f"::notice title=mcp-wiring::PASS ({report.live_tool_count} live tools verified)")
    return "\n".join(lines)
