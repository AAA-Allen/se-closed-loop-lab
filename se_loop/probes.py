"""Risk-triggered proprietary probes targeting AI coding false-green blind spots.

Covers the 3 gaps that standard unit tests, griffe, and diff-cover consistently miss:
  1. Host/config wiring disconnect (new MCP tool / route missing from host allowlist TOML/JSON).
  2. Persistence migration & lease/concurrency risks (untested ALTER TABLE backfill or RUNNING lease).
  3. Cross-module operation/enum allowlist drift (new sibling name missing from existing tuple/set guards).

All probes are pure stdlib, deterministic, zero-API, and designed for LOW false-positive rate.
"""

from __future__ import annotations

import ast
import json
import pathlib
import re
from dataclasses import dataclass, field
from typing import Any

try:
    import tomllib as _tomllib  # Python 3.11+
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 fallback
    try:
        import tomli as _tomllib  # type: ignore[no-redef]
    except ModuleNotFoundError:
        _tomllib = None  # type: ignore[assignment]


@dataclass
class ProbeFinding:
    probe_id: str
    severity: str  # error | warning
    file_path: str
    symbol: str
    message: str
    evidence: dict[str, Any] = field(default_factory=dict)


def _added_code_lines_by_file(diff_text: str) -> dict[str, list[str]]:
    """Extract added lines per non-test file from a unified git diff."""
    out: dict[str, list[str]] = {}
    cur_file: str | None = None
    for line in diff_text.splitlines():
        if line.startswith("+++ b/"):
            cur_file = line[6:].strip()
            continue
        if line.startswith("+++ /dev/null"):
            cur_file = None
            continue
        if not cur_file:
            continue
        norm = cur_file.replace("\\", "/")
        if norm.startswith("tests/") or pathlib.Path(norm).name.startswith("test_"):
            continue
        if not norm.endswith(".py"):
            continue
        if line.startswith("+") and not line.startswith("+++"):
            out.setdefault(norm, []).append(line[1:])
    return out


def _added_test_text(diff_text: str) -> str:
    """Collect added lines inside test files from a unified git diff."""
    chunks: list[str] = []
    cur_is_test = False
    for line in diff_text.splitlines():
        if line.startswith("+++ b/"):
            norm = line[6:].strip().replace("\\", "/")
            cur_is_test = norm.startswith("tests/") or pathlib.Path(norm).name.startswith("test_")
            continue
        if cur_is_test and line.startswith("+") and not line.startswith("+++"):
            chunks.append(line[1:])
    return "\n".join(chunks)


def _load_allowlist_tools(config_path: pathlib.Path) -> set[str] | None:
    """Extract enabled_tools / tools list from a TOML (Codex) or JSON (MCP/host) config file."""
    if not config_path.exists():
        return None
    suffix = config_path.suffix.lower()
    raw = config_path.read_text(encoding="utf-8-sig", errors="replace")
    found: set[str] = set()
    parse_errors: tuple[type[BaseException], ...] = (ValueError,)
    if _tomllib is not None:
        parse_errors = (ValueError, _tomllib.TOMLDecodeError)
    try:
        if suffix == ".toml":
            if _tomllib is None:
                return None
            data = _tomllib.loads(raw)
            for server_cfg in (data.get("mcp_servers") or {}).values():
                if isinstance(server_cfg, dict) and isinstance(server_cfg.get("enabled_tools"), list):
                    found.update(str(x) for x in server_cfg["enabled_tools"])
        elif suffix == ".json":
            data = json.loads(raw)
            if isinstance(data.get("enabled_tools"), list):
                found.update(str(x) for x in data["enabled_tools"])
            for server_cfg in (data.get("mcpServers") or {}).values():
                if isinstance(server_cfg, dict) and isinstance(server_cfg.get("enabled_tools"), list):
                    found.update(str(x) for x in server_cfg["enabled_tools"])
        else:
            return None
    except parse_errors:
        return None
    return found if found else None


def probe_host_wiring(
    diff_text: str,
    host_config_paths: list[pathlib.Path] | None = None,
) -> list[ProbeFinding]:
    """Detect newly registered MCP tools missing from provided host allowlist configs."""
    added = _added_code_lines_by_file(diff_text)
    new_tools: list[tuple[str, str]] = []
    # Match explicit tool("name", ...) or {"name": "foo_bar", "inputSchema": ...}
    tool_fn_re = re.compile(r'\btool\(\s*["\']([a-z][a-z0-9_]{2,48})["\']')
    tool_dict_re = re.compile(r'["\']name["\']\s*:\s*["\']([a-z][a-z0-9_]{2,48})["\']')
    for fpath, lines in added.items():
        if "mcp" not in fpath.lower() and "tool" not in fpath.lower():
            continue
        for ln in lines:
            m = tool_fn_re.search(ln)
            if m:
                new_tools.append((fpath, m.group(1)))
                continue
            if "schema" in ln.lower() or "tool" in ln.lower():
                m2 = tool_dict_re.search(ln)
                if m2:
                    new_tools.append((fpath, m2.group(1)))

    if not new_tools or not host_config_paths:
        return []

    findings: list[ProbeFinding] = []
    seen: set[tuple[str, str]] = set()
    for cfg_path in host_config_paths:
        allowed = _load_allowlist_tools(cfg_path)
        if allowed is None:
            continue
        for fpath, tname in new_tools:
            if tname not in allowed and (str(cfg_path), tname) not in seen:
                seen.add((str(cfg_path), tname))
                findings.append(
                    ProbeFinding(
                        probe_id="HOST_WIRING_MISSING_TOOL",
                        severity="error",
                        file_path=fpath,
                        symbol=tname,
                        message=f"Newly added tool '{tname}' is missing from host allowlist {cfg_path.name}.",
                        evidence={"host_config": str(cfg_path), "allowlist_size": len(allowed)},
                    )
                )
    return findings


def probe_persistence_risk(diff_text: str) -> list[ProbeFinding]:
    """Flag unverified SQLite/SQL schema migrations and stateful RUNNING/lease transitions in diff."""
    added = _added_code_lines_by_file(diff_text)
    test_text = _added_test_text(diff_text).lower()
    findings: list[ProbeFinding] = []

    # Exclude read-only PRAGMA table_info checks so defensive schema assertions do not false-positive.
    mig_re = re.compile(r"\b(ALTER\s+TABLE|ADD\s+COLUMN|DROP\s+COLUMN|RENAME\s+COLUMN)\b", re.I)
    lease_re = re.compile(r"(?:\bBEGIN\s+IMMEDIATE\b|\bstate\s*=\s*['\"]RUNNING['\"]|\bSET\s+state\s*=)", re.I)

    has_mig_test = any(k in test_text for k in ("legacy", "migrat", "alter table", "backfill"))
    has_lease_test = any(k in test_text for k in ("in_progress", "lease", "interrupted", "concurrent", "threadpoolexecutor"))

    for fpath, lines in added.items():
        mig_hits = [ln.strip() for ln in lines if mig_re.search(ln)]
        if mig_hits and not has_mig_test:
            findings.append(
                ProbeFinding(
                    probe_id="PERSISTENCE_UNVERIFIED_MIGRATION",
                    severity="warning",
                    file_path=fpath,
                    symbol="schema_migration",
                    message=(
                        f"Schema migration change detected ({len(mig_hits)} line(s)) "
                        "without legacy-data migration/backfill test in diff."
                    ),
                    evidence={"sample": mig_hits[0][:120]},
                )
            )
        lease_hits = [ln.strip() for ln in lines if lease_re.search(ln)]
        if lease_hits and not has_lease_test:
            findings.append(
                ProbeFinding(
                    probe_id="CONCURRENCY_UNVERIFIED_LEASE",
                    severity="warning",
                    file_path=fpath,
                    symbol="state_lease_transition",
                    message=(
                        f"Transactional/state-lease transition detected ({len(lease_hits)} line(s)) "
                        "without concurrency/lease/interruption test in diff."
                    ),
                    evidence={"sample": lease_hits[0][:120]},
                )
            )
    return findings


def probe_cross_enum_dispatch(
    diff_text: str,
    repo_root: pathlib.Path | None = None,
    *,
    operation_call_re: re.Pattern[str] = re.compile(r'\bsave\s*\([^)]*,\s*["\']([a-z][a-z0-9_]{2,32})["\']'),
) -> list[ProbeFinding]:
    """Detect newly introduced operation strings missing from sibling `not in (...)` tuple guards."""
    if repo_root is None or not repo_root.exists():
        return []
    added = _added_code_lines_by_file(diff_text)
    new_ops: dict[str, set[str]] = {}
    for fpath, lines in added.items():
        for ln in lines:
            m = operation_call_re.search(ln)
            if m:
                new_ops.setdefault(m.group(1), set()).add(fpath)
    if not new_ops:
        return []

    findings: list[ProbeFinding] = []
    # Known sibling operations that commonly share dispatch/validation tuples
    for py_file in sorted(repo_root.glob("*.py")):
        if py_file.name.startswith("test_"):
            continue
        src = py_file.read_text(encoding="utf-8", errors="replace")
        try:
            tree = ast.parse(src, filename=py_file.name)
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Compare):
                continue
            if not any(isinstance(op, (ast.NotIn, ast.In)) for op in node.ops):
                continue
            # Check subscript key name like data["operation"]
            if not (isinstance(node.left, ast.Subscript) and isinstance(node.left.slice, ast.Constant)):
                continue
            if node.left.slice.value != "operation":
                continue
            comp = node.comparators[0]
            if not isinstance(comp, (ast.Tuple, ast.List, ast.Set)):
                continue
            members = {
                elt.value for elt in comp.elts
                if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
            }
            if len(members) < 2:
                continue
            for new_op, src_files in sorted(new_ops.items()):
                if new_op not in members:
                    findings.append(
                        ProbeFinding(
                            probe_id="CROSS_ENUM_MISSING_OPERATION",
                            severity="error",
                            file_path=py_file.name,
                            symbol=new_op,
                            message=(
                                f"Operation '{new_op}' (added in {sorted(src_files)}) is missing from "
                                f"guard {sorted(members)} at L{node.lineno}."
                            ),
                            evidence={"existing_members": sorted(members), "line": node.lineno},
                        )
                    )
    return findings
