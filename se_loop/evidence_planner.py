"""Deterministic sequential evidence planner for code changes.

Answers: given a `git diff` and optional already-verified evidence receipts,
  1. Which risk surfaces did this change actually touch (AST-clean, no comment/docstring noise)?
  2. Which concrete verification obligations are required, satisfied, or missing?
  3. What is the single highest-value next verification action (risk / cost ordering)?
  4. When is it safe to STOP, vs CONTINUE_VERIFY, vs ABSTAIN_INSUFFICIENT_CONTEXT?

Zero LLM calls, zero third-party dependencies, Python 3.10+ stdlib only.
"""

from __future__ import annotations

import ast
import json
import pathlib
import re
import subprocess
from dataclasses import asdict, dataclass, field
from typing import Any

# Canonical obligation metadata: (risk_rank [3=high,2=med,1=low], cost_tier [1=fast,2=med,3=slow], title, default_action)
OBLIGATION_CATALOG: dict[str, tuple[int, int, str, str]] = {
    "EV_MCP_WIRING_LIVE": (
        3,
        1,
        "Live 3-way MCP wiring parity (tools/list x host config x contract)",
        "se-loop mcp-wiring --strict --server <name> --host <cfg> --contract <contract.json> -- <cmd>",
    ),
    "EV_PERSISTENCE_LEGACY_MIGRATION": (
        3,
        2,
        "Legacy DB schema migration & backfill verification",
        "Run migration test against a pre-change DB fixture containing existing rows",
    ),
    "EV_CONCURRENCY_LEASE_RACE": (
        3,
        2,
        "Crash/interruption recovery & concurrent lease-race test",
        "Run multi-thread/process race + interrupted-state recovery test",
    ),
    "EV_PY_COMPAT_MATRIX": (
        3,
        3,
        "Declared Python version / dependency compatibility check",
        "Run pytest across minimum declared Python version (e.g. 3.10) and latest",
    ),
    "EV_CI_WORKFLOW_RUN": (
        2,
        3,
        "Live CI / deployment workflow execution verification",
        "Verify real GitHub Actions / CI run on the pushed commit completes green",
    ),
    "EV_PUBLIC_API_COMPAT": (
        2,
        1,
        "Public API / CLI contract compatibility check",
        "Run griffe / contract diff or backward-compatibility tests",
    ),
    "EV_UNIT_REGRESSION": (
        2,
        2,
        "Relevant unit/regression test execution (tests_executed > 0)",
        "Run pytest / test runner covering modified modules",
    ),
}

_SQL_DDL_RE = re.compile(
    r"\b(ALTER\s+TABLE|ADD\s+COLUMN|DROP\s+COLUMN|RENAME\s+COLUMN|DROP\s+TABLE|CREATE\s+TABLE)\b",
    re.I,
)
_SQL_TX_RE = re.compile(
    r"(?:\bBEGIN\s+IMMEDIATE\b|\bBEGIN\s+EXCLUSIVE\b|\bSET\s+state\s*=|\bstate\s*=\s*['\"]RUNNING['\"])",
    re.I,
)
_SQL_CALL_NAMES = frozenset({"execute", "executemany", "executescript", "execute_sql"})
_LOCK_ATTR_NAMES = frozenset({"Lock", "RLock", "Semaphore", "flock", "lockf"})
_DOC_EXTS = frozenset({".md", ".rst", ".txt", ".adoc"})
_CODE_EXTS = frozenset({".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".rs", ".go", ".sql"})
_CONFIG_EXTS = frozenset({".toml", ".json", ".yaml", ".yml"})


@dataclass
class EvidenceObligation:
    obligation_id: str
    title: str
    risk: str  # high | medium | low
    cost_tier: int  # 1 (fast <2s) | 2 (unit/int 5-30s) | 3 (live host/CI >30s)
    voi_score: float  # risk_rank / cost_tier (higher = verify sooner)
    status: str  # satisfied | missing
    suggested_action: str
    reasons: list[str] = field(default_factory=list)


@dataclass
class EvidencePlan:
    decision: str  # STOP_NO_ACTION | STOP_VERIFIED | CONTINUE_VERIFY | ABSTAIN_INSUFFICIENT_CONTEXT
    summary: str
    touched_surfaces: list[str]
    files_changed: list[str]
    obligations: list[EvidenceObligation]
    next_best_action: dict[str, Any] | None
    opaque_files: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "decision": self.decision,
            "summary": self.summary,
            "touched_surfaces": self.touched_surfaces,
            "files_changed": self.files_changed,
            "next_best_action": self.next_best_action,
            "opaque_files": self.opaque_files,
            "obligations": [asdict(o) for o in self.obligations],
        }


def _risk_label(rank: int) -> str:
    return {3: "high", 2: "medium", 1: "low"}.get(rank, "medium")


def _parse_diff_files(diff_text: str) -> dict[str, list[str]]:
    """Map changed repo-relative paths -> added lines (excluding `+++` header)."""
    files: dict[str, list[str]] = {}
    cur: str | None = None
    for line in diff_text.splitlines():
        if line.startswith("+++ b/"):
            cur = line[6:].strip().replace("\\", "/")
            files.setdefault(cur, [])
            continue
        if line.startswith("+++ /dev/null"):
            cur = None
            continue
        if cur is not None and line.startswith("+") and not line.startswith("+++"):
            files[cur].append(line[1:])
    return files


def _is_test_path(path_str: str) -> bool:
    norm = path_str.replace("\\", "/")
    name = pathlib.Path(norm).name
    parts = pathlib.PurePosixPath(norm).parts
    return "tests" in parts or name.startswith("test_") or name.endswith(("_test.py", ".test.ts", ".spec.ts"))


def _is_doc_path(path_str: str) -> bool:
    p = pathlib.PurePosixPath(path_str.replace("\\", "/"))
    return p.suffix.lower() in _DOC_EXTS or p.name.upper() in ("LICENSE", "CHANGELOG", "NOTICE")


def _is_ci_or_deploy_path(path_str: str) -> bool:
    norm = path_str.replace("\\", "/")
    name = pathlib.PurePosixPath(norm).name
    return (
        norm.startswith(".github/workflows/")
        or name in ("action.yml", "action.yaml", "Dockerfile", "docker-compose.yml", "Makefile")
        or "/deploy/" in f"/{norm}"
    )


def _strip_py_comments_and_docstrings(lines: list[str]) -> tuple[list[str], list[str], list[str]]:
    """Classify added Python lines into (sql_ddl_hits, sql_tx_hits, api_or_lock_hits).

    Parses standalone code snippets (falling back to token-aware comment/docstring
    filtering) so comments, docstrings, and `help=` strings never trigger false signals.
    """
    ddl_hits: list[str] = []
    tx_hits: list[str] = []
    other_hits: list[str] = []

    # Try strict AST first by dedenting or wrapping inside a dummy function.
    snippet = "\n".join(lines)
    parsed: ast.AST | None = None
    for candidate in (snippet, "def _wrap():\n" + "\n".join("    " + ln for ln in lines)):
        try:
            parsed = ast.parse(candidate)
            break
        except SyntaxError:
            continue

    if parsed is not None:
        # Collect docstring node ids to ignore completely.
        doc_ids: set[int] = set()
        for node in ast.walk(parsed):
            if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if node.body and isinstance(node.body[0], ast.Expr):
                    val = node.body[0].value
                    if isinstance(val, ast.Constant) and isinstance(val.value, str):
                        doc_ids.add(id(val))

        for node in ast.walk(parsed):
            if isinstance(node, ast.Call):
                fn = node.func
                fn_name = fn.attr if isinstance(fn, ast.Attribute) else (fn.id if isinstance(fn, ast.Name) else "")
                if fn_name in _SQL_CALL_NAMES:
                    for arg in node.args:
                        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                            if _SQL_DDL_RE.search(arg.value):
                                ddl_hits.append(f"{fn_name}({arg.value.strip()[:60]!r})")
                            if _SQL_TX_RE.search(arg.value):
                                tx_hits.append(f"{fn_name}({arg.value.strip()[:60]!r})")
                        elif isinstance(arg, ast.JoinedStr):
                            joined = "".join(
                                v.value for v in arg.values if isinstance(v, ast.Constant) and isinstance(v.value, str)
                            )
                            if _SQL_DDL_RE.search(joined):
                                ddl_hits.append(f"{fn_name}(f{joined.strip()[:60]!r})")
                            if _SQL_TX_RE.search(joined):
                                tx_hits.append(f"{fn_name}(f{joined.strip()[:60]!r})")
                if fn_name in _LOCK_ATTR_NAMES:
                    other_hits.append(f"lock:{fn_name}")
                if fn_name in ("add_argument", "option") and any(k in snippet for k in ("argparse", "parser", "click")):
                    other_hits.append(f"cli_flag:{fn_name}")
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if not node.name.startswith("_"):
                    other_hits.append(f"public_def:{node.name}")
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                if id(node) in doc_ids:
                    continue
                # Ignore keyword-arg doc/help strings like help="Alter table..."
                continue
        return ddl_hits, tx_hits, other_hits

    # Fallback for partial hunk snippets that are not standalone-parseable Python:
    # strictly inspect only `execute(...` / `Lock(` lines and ignore `#` comments, docstrings, and `help=`.
    in_triple = False
    for raw in lines:
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        triple_count = s.count('"""') + s.count("'''")
        if in_triple:
            if triple_count % 2 == 1:
                in_triple = False
            continue
        if (s.startswith('"""') or s.startswith("'''")) and triple_count == 1:
            in_triple = True
            continue
        if s.startswith(('"""', "'''")):
            continue
        if re.search(r"\b(add_argument|add_parser)\s*\(|@click\.option\s*\(", s):
            other_hits.append("cli_flag:" + s[:60])
        if re.search(r"\b(threading\.Lock|asyncio\.Lock|RLock|fcntl\.flock)\b", s):
            other_hits.append("lock:" + s[:60])
        if re.match(r"^(async\s+)?def\s+[A-Za-z][A-Za-z0-9_]*\s*\(", s):
            fn = re.match(r"^(?:async\s+)?def\s+([A-Za-z][A-Za-z0-9_]*)", s).group(1)  # type: ignore[union-attr]
            if not fn.startswith("_"):
                other_hits.append(f"public_def:{fn}")
        if "help=" in s:
            continue
        if re.search(r"\b(execute|executemany|executescript)\s*\(", s):
            if _SQL_DDL_RE.search(s):
                ddl_hits.append(s[:80])
            if _SQL_TX_RE.search(s):
                tx_hits.append(s[:80])
    return ddl_hits, tx_hits, other_hits


def _is_mcp_surface(path_str: str, added_lines: list[str]) -> str | None:
    norm = path_str.replace("\\", "/")
    name = pathlib.PurePosixPath(norm).name.lower()
    if any(k in name for k in ("mcp_server", "mcp_wiring", "mcp.json", "claude_desktop_config")):
        return f"MCP file changed: {norm}"
    if name in ("config.toml", "settings.toml"):
        if any(k in "\n".join(added_lines) for k in ("mcp_servers", "enabled_tools", "disabled_tools")):
            return f"Host MCP allowlist/config changed: {norm}"
    if norm.endswith(".py") or norm.endswith((".ts", ".js", ".mjs")):
        body = "\n".join(added_lines)
        if re.search(r"tools/list|inputSchema|enabled_tools|allowed_tools|disabled_tools|HOST_MISSING_SERVER|HOST_SERVER_DISABLED", body):
            return f"MCP contract/schema surface touched in {norm}"
    return None


def _is_py_compat_surface(path_str: str, added_lines: list[str]) -> str | None:
    name = pathlib.PurePosixPath(path_str.replace("\\", "/")).name.lower()
    joined = "\n".join(added_lines)
    if name == "pyproject.toml" and re.search(r"requires-python|dependencies|python_version|tomli", joined):
        return f"Python version / dependency constraints changed in {path_str}"
    if path_str.endswith(".py") and re.search(r"\b(tomllib|tomli|python_version)\b", joined):
        return f"Python version-sensitive stdlib import/fallback changed in {path_str}"
    return None


def _record_obligation(
    obligations: dict[str, list[str]],
    surfaces: set[str],
    obligation_id: str,
    surface: str,
    reason: str,
) -> None:
    surfaces.add(surface)
    bucket = obligations.setdefault(obligation_id, [])
    if reason not in bucket:
        bucket.append(reason)


def plan_evidence(
    diff_text: str,
    *,
    satisfied_evidence: set[str] | None = None,
) -> EvidencePlan:
    """Compute required verification obligations and stopping decision for a unified diff."""
    satisfied = set(satisfied_evidence or ())
    files = _parse_diff_files(diff_text)
    file_list = sorted(files)
    if not file_list:
        return EvidencePlan(
            decision="STOP_NO_ACTION",
            summary="Empty diff; no verification actions required.",
            touched_surfaces=[],
            files_changed=[],
            obligations=[],
            next_best_action=None,
        )

    raw_obligations: dict[str, list[str]] = {}
    surfaces: set[str] = set()
    opaque_files: list[str] = []
    saw_non_doc_code = False

    for path_str, added_lines in files.items():
        if _is_doc_path(path_str) or _is_test_path(path_str):
            continue
        p = pathlib.PurePosixPath(path_str)
        ext = p.suffix.lower()

        if _is_ci_or_deploy_path(path_str):
            saw_non_doc_code = True
            _record_obligation(raw_obligations, surfaces, "EV_CI_WORKFLOW_RUN", "deploy_or_ci", f"Workflow/deploy file changed: {path_str}")

        mcp_reason = _is_mcp_surface(path_str, added_lines)
        if mcp_reason:
            saw_non_doc_code = True
            _record_obligation(raw_obligations, surfaces, "EV_MCP_WIRING_LIVE", "mcp_tool_surface", mcp_reason)

        py_compat_reason = _is_py_compat_surface(path_str, added_lines)
        if py_compat_reason:
            saw_non_doc_code = True
            _record_obligation(raw_obligations, surfaces, "EV_PY_COMPAT_MATRIX", "python_compat", py_compat_reason)

        if ext == ".sql" or "/migrations/" in f"/{path_str}":
            saw_non_doc_code = True
            _record_obligation(
                raw_obligations,
                surfaces,
                "EV_PERSISTENCE_LEGACY_MIGRATION",
                "persistence_schema",
                f"SQL/migration file changed: {path_str}",
            )
            continue

        if ext == ".py":
            saw_non_doc_code = True
            ddl_hits, tx_hits, other_hits = _strip_py_comments_and_docstrings(added_lines)
            for hit in ddl_hits[:2]:
                _record_obligation(
                    raw_obligations,
                    surfaces,
                    "EV_PERSISTENCE_LEGACY_MIGRATION",
                    "persistence_schema",
                    f"{path_str}: {hit}",
                )
            for hit in tx_hits[:2]:
                _record_obligation(
                    raw_obligations,
                    surfaces,
                    "EV_CONCURRENCY_LEASE_RACE",
                    "state_concurrency",
                    f"{path_str}: {hit}",
                )
            for hit in other_hits:
                if hit.startswith("lock:"):
                    _record_obligation(
                        raw_obligations,
                        surfaces,
                        "EV_CONCURRENCY_LEASE_RACE",
                        "state_concurrency",
                        f"{path_str}: {hit}",
                    )
                elif hit.startswith(("cli_flag:", "public_def:")):
                    _record_obligation(
                        raw_obligations,
                        surfaces,
                        "EV_PUBLIC_API_COMPAT",
                        "public_api_contract",
                        f"{path_str}: {hit}",
                    )
            _record_obligation(
                raw_obligations,
                surfaces,
                "EV_UNIT_REGRESSION",
                "executable_code",
                f"Executable Python changed: {path_str}",
            )
        elif ext in _CODE_EXTS:
            saw_non_doc_code = True
            _record_obligation(
                raw_obligations,
                surfaces,
                "EV_UNIT_REGRESSION",
                "executable_code",
                f"Executable source changed: {path_str}",
            )
        elif ext in _CONFIG_EXTS or p.name.startswith("."):
            if not _is_ci_or_deploy_path(path_str) and not mcp_reason and not py_compat_reason:
                opaque_files.append(path_str)
        else:
            opaque_files.append(path_str)

    if not saw_non_doc_code and not opaque_files:
        return EvidencePlan(
            decision="STOP_NO_ACTION",
            summary="Diff touches only docs/tests; no additional verification obligations required.",
            touched_surfaces=[],
            files_changed=file_list,
            obligations=[],
            next_best_action=None,
        )

    obligations: list[EvidenceObligation] = []
    for oid, reasons in raw_obligations.items():
        risk_rank, cost_tier, title, action = OBLIGATION_CATALOG[oid]
        status = "satisfied" if oid in satisfied else "missing"
        obligations.append(
            EvidenceObligation(
                obligation_id=oid,
                title=title,
                risk=_risk_label(risk_rank),
                cost_tier=cost_tier,
                voi_score=round(risk_rank / cost_tier, 3),
                status=status,
                suggested_action=action,
                reasons=reasons[:3],
            )
        )

    # Highest value-of-information (risk / cost) first, then stable obligation id.
    obligations.sort(key=lambda o: (-o.voi_score, o.cost_tier, o.obligation_id))

    missing = [o for o in obligations if o.status == "missing"]
    if missing:
        best = missing[0]
        return EvidencePlan(
            decision="CONTINUE_VERIFY",
            summary=f"{len(missing)}/{len(obligations)} required evidence obligation(s) still missing.",
            touched_surfaces=sorted(surfaces),
            files_changed=file_list,
            obligations=obligations,
            next_best_action={
                "obligation_id": best.obligation_id,
                "risk": best.risk,
                "cost_tier": best.cost_tier,
                "voi_score": best.voi_score,
                "suggested_action": best.suggested_action,
            },
            opaque_files=opaque_files,
        )

    if opaque_files and not obligations:
        return EvidencePlan(
            decision="ABSTAIN_INSUFFICIENT_CONTEXT",
            summary=f"Cannot derive verification plan for opaque/unclassified file(s): {opaque_files}.",
            touched_surfaces=sorted(surfaces),
            files_changed=file_list,
            obligations=[],
            next_best_action=None,
            opaque_files=opaque_files,
        )

    if opaque_files:
        return EvidencePlan(
            decision="ABSTAIN_INSUFFICIENT_CONTEXT",
            summary=f"Known obligations satisfied, but opaque file(s) remain unverified: {opaque_files}.",
            touched_surfaces=sorted(surfaces),
            files_changed=file_list,
            obligations=obligations,
            next_best_action=None,
            opaque_files=opaque_files,
        )

    return EvidencePlan(
        decision="STOP_VERIFIED",
        summary=f"All {len(obligations)} required evidence obligation(s) are satisfied; safe to stop.",
        touched_surfaces=sorted(surfaces),
        files_changed=file_list,
        obligations=obligations,
        next_best_action=None,
    )


def load_diff_from_git(repo: pathlib.Path, git_range: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), "diff", "--no-color", git_range],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git diff failed for {git_range!r}: {proc.stderr.strip()}")
    return proc.stdout


def load_satisfied_evidence(path: pathlib.Path) -> set[str]:
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if isinstance(data, list):
        return {str(x) for x in data}
    if isinstance(data, dict) and isinstance(data.get("satisfied"), list):
        return {str(x) for x in data["satisfied"]}
    raise ValueError("Evidence JSON must be a list of obligation IDs or {'satisfied': [...]}")


def format_plan_text(plan: EvidencePlan) -> str:
    lines = [
        f"evidence-plan: {plan.decision} | surfaces={plan.touched_surfaces or ['none']} | "
        f"obligations={len(plan.obligations)}",
        f"  {plan.summary}",
    ]
    for o in plan.obligations:
        lines.append(
            f"  [{o.status.upper():9s}] {o.obligation_id} (risk={o.risk}, cost={o.cost_tier}, voi={o.voi_score}) — {o.title}"
        )
    if plan.next_best_action:
        nba = plan.next_best_action
        lines.append(f"  NEXT -> {nba['obligation_id']}: {nba['suggested_action']}")
    if plan.opaque_files:
        lines.append(f"  OPAQUE -> {plan.opaque_files}")
    return "\n".join(lines)
