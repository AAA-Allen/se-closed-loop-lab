"""Deterministic sequential evidence planner with diff-bound receipt verification.

Answers: given a real git change set (or unified diff) and optional verified receipts,
  1. Which files actually changed (including deletions, renames, binary, untracked, and requirements*.txt)?
  2. Which risk surfaces were touched (AST-clean for Python; no comment/docstring noise)?
  3. Which required obligations are satisfied by VALID, candidate-bound receipts vs missing/invalidated?
  4. What is the single highest-value next verification action (risk / cost ordering)?
  5. When is it safe to STOP, vs CONTINUE_VERIFY, vs ABSTAIN_INSUFFICIENT_CONTEXT?

Zero LLM calls, zero third-party dependencies, Python 3.10+ stdlib only.
"""

from __future__ import annotations

import ast
import hashlib
import json
import pathlib
import re
import subprocess
from dataclasses import asdict, dataclass, field
from typing import Any

RECEIPT_SCHEMA_VERSION = 1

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
        "se-loop verify-evidence --worktree --output receipt.json -- python -m pytest ...",
    ),
}

_TESTS_REQUIRED_OBLIGATIONS = frozenset({"EV_UNIT_REGRESSION", "EV_PERSISTENCE_LEGACY_MIGRATION", "EV_CONCURRENCY_LEASE_RACE"})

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
_DOC_EXTS = frozenset({".md", ".rst", ".adoc"})
_CODE_EXTS = frozenset({".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".rs", ".go", ".sql"})
_CONFIG_EXTS = frozenset({".toml", ".json", ".yaml", ".yml", ".ini", ".cfg"})
_DEP_TXT_RE = re.compile(r"^(requirements|constraints)([._-].*)?\.txt$", re.I)


@dataclass
class ChangeEntry:
    status: str  # A | M | D | R | C | T | ??
    path: str
    old_path: str | None = None
    is_binary: bool = False


@dataclass
class ChangeSet:
    entries: list[ChangeEntry]
    diff_text: str
    added_lines_by_path: dict[str, list[str]]
    base_ref: str | None = None
    head_ref: str | None = None
    untracked_digests: dict[str, str] = field(default_factory=dict)

    @property
    def candidate_digest(self) -> str:
        return compute_candidate_digest(self)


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
    candidate_digest: str
    touched_surfaces: list[str]
    files_changed: list[str]
    obligations: list[EvidenceObligation]
    next_best_action: dict[str, Any] | None
    opaque_files: list[str] = field(default_factory=list)
    invalid_evidence: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "decision": self.decision,
            "summary": self.summary,
            "candidate_digest": self.candidate_digest,
            "touched_surfaces": self.touched_surfaces,
            "files_changed": self.files_changed,
            "next_best_action": self.next_best_action,
            "opaque_files": self.opaque_files,
            "invalid_evidence": self.invalid_evidence,
            "obligations": [asdict(o) for o in self.obligations],
        }


def compute_candidate_digest(change_set: ChangeSet) -> str:
    """Compute tamper-evident SHA-256 over exact candidate state (files, diff, untracked contents)."""
    canonical_entries = sorted(
        (
            {
                "status": e.status,
                "path": e.path.replace("\\", "/"),
                "old_path": e.old_path.replace("\\", "/") if e.old_path else None,
                "is_binary": bool(e.is_binary),
            }
            for e in change_set.entries
        ),
        key=lambda x: (x["path"], x["old_path"] or "", x["status"]),
    )
    payload = {
        "entries": canonical_entries,
        "diff_sha256": hashlib.sha256(change_set.diff_text.encode("utf-8", errors="replace")).hexdigest(),
        "untracked_digests": {k.replace("\\", "/"): v for k, v in sorted(change_set.untracked_digests.items())},
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def compute_receipt_sha256(receipt: dict[str, Any]) -> str:
    body = {k: v for k, v in receipt.items() if k != "receipt_sha256"}
    raw = json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _risk_label(rank: int) -> str:
    return {3: "high", 2: "medium", 1: "low"}.get(rank, "medium")


def _norm_path(path_str: str) -> str:
    return path_str.replace("\\", "/").lstrip("./") if path_str.startswith("./") else path_str.replace("\\", "/")


def parse_name_status_z(raw_bytes: bytes) -> list[ChangeEntry]:
    """Parse `git diff --name-status -z` NUL-delimited output safely (keeps old & new paths)."""
    parts = [p.decode("utf-8", errors="replace") for p in raw_bytes.split(b"\x00") if p != b""]
    entries: list[ChangeEntry] = []
    i = 0
    while i < len(parts):
        code = parts[i]
        i += 1
        kind = code[0]
        if kind in ("R", "C") and i + 1 < len(parts):
            old_p = _norm_path(parts[i])
            new_p = _norm_path(parts[i + 1])
            entries.append(ChangeEntry(status=kind, path=new_p, old_path=old_p))
            i += 2
        elif i < len(parts):
            p = _norm_path(parts[i])
            entries.append(ChangeEntry(status=kind, path=p))
            i += 1
    return entries


def parse_diff_changeset(diff_text: str) -> ChangeSet:
    """Parse raw unified git patch text, handling deletions, pure renames, and binary files."""
    added_by_path: dict[str, list[str]] = {}
    entries_by_key: dict[tuple[str, str, str | None], ChangeEntry] = {}
    binary_paths: set[str] = set()

    cur_header_old: str | None = None
    cur_header_new: str | None = None
    cur_rename_from: str | None = None
    cur_rename_to: str | None = None
    cur_deleted = False
    cur_added = False
    cur_plus_path: str | None = None

    def _flush_current() -> None:
        if cur_rename_from and cur_rename_to:
            key = ("R", cur_rename_to, cur_rename_from)
            entries_by_key[key] = ChangeEntry(
                status="R",
                path=cur_rename_to,
                old_path=cur_rename_from,
                is_binary=(cur_rename_to in binary_paths or cur_rename_from in binary_paths),
            )
            return
        if cur_deleted and (cur_header_old or cur_header_new):
            p = cur_header_old or cur_header_new or ""
            entries_by_key[("D", p, None)] = ChangeEntry(status="D", path=p, is_binary=(p in binary_paths))
            return
        if cur_added and (cur_header_new or cur_plus_path):
            p = cur_header_new or cur_plus_path or ""
            entries_by_key[("A", p, None)] = ChangeEntry(status="A", path=p, is_binary=(p in binary_paths))
            return
        target = cur_plus_path or cur_header_new or cur_header_old
        if target:
            entries_by_key[("M", target, None)] = ChangeEntry(status="M", path=target, is_binary=(target in binary_paths))

    saw_block = False
    cur_has_diff_header = False
    for line in diff_text.splitlines():
        if line.startswith("diff --git "):
            if saw_block:
                _flush_current()
            saw_block = True
            cur_has_diff_header = True
            cur_header_old = cur_header_new = cur_rename_from = cur_rename_to = cur_plus_path = None
            cur_deleted = cur_added = False
            m = re.match(r"^diff --git a/(.+?) b/(.+)$", line)
            if m:
                cur_header_old = _norm_path(m.group(1))
                cur_header_new = _norm_path(m.group(2))
            continue
        if line.startswith("deleted file mode "):
            cur_deleted = True
            continue
        if line.startswith("new file mode "):
            cur_added = True
            continue
        if line.startswith("rename from "):
            cur_rename_from = _norm_path(line[12:].strip())
            continue
        if line.startswith("rename to "):
            cur_rename_to = _norm_path(line[10:].strip())
            continue
        if line.startswith("Binary files ") and line.endswith(" differ"):
            bm = re.match(r"^Binary files (?:a/(.+)|/dev/null) and (?:b/(.+)|/dev/null) differ$", line)
            if bm:
                p_old, p_new = bm.group(1), bm.group(2)
                if p_old:
                    binary_paths.add(_norm_path(p_old))
                if p_new:
                    binary_paths.add(_norm_path(p_new))
                target = _norm_path(p_new or p_old or "")
                if target:
                    if not p_new:
                        cur_deleted = True
                    elif not p_old:
                        cur_added = True
                    cur_header_new = target
            continue
        if line.startswith("--- a/"):
            cur_header_old = _norm_path(line[6:].strip())
            continue
        if line.startswith("+++ b/"):
            if saw_block and not cur_has_diff_header:
                _flush_current()
                cur_header_old = cur_header_new = cur_rename_from = cur_rename_to = cur_plus_path = None
                cur_deleted = cur_added = False
            saw_block = True
            cur_has_diff_header = False
            cur_plus_path = _norm_path(line[6:].strip())
            added_by_path.setdefault(cur_plus_path, [])
            continue
        if line.startswith("+++ /dev/null"):
            cur_deleted = True
            cur_plus_path = None
            continue
        if cur_plus_path is not None and line.startswith("+") and not line.startswith("+++"):
            added_by_path[cur_plus_path].append(line[1:])

    if saw_block:
        _flush_current()

    # Ensure binary flags propagate even if recorded after header parsing.
    entries = list(entries_by_key.values())
    for e in entries:
        if e.path in binary_paths or (e.old_path and e.old_path in binary_paths):
            e.is_binary = True
    return ChangeSet(entries=entries, diff_text=diff_text, added_lines_by_path=added_by_path)


def _git_bytes(repo: pathlib.Path, *args: str) -> bytes:
    proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {proc.stderr.decode('utf-8', errors='replace').strip()}")
    return proc.stdout


def _git_text(repo: pathlib.Path, *args: str) -> str:
    return _git_bytes(repo, *args).decode("utf-8", errors="replace")


def _file_sha256(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def load_git_change_set(
    repo: pathlib.Path,
    *,
    git_range: str | None = None,
    worktree: bool = False,
) -> ChangeSet:
    """Build authoritative ChangeSet from git using `--name-status -z` + patch + optional untracked files."""
    if not worktree and not git_range:
        raise ValueError("Specify either git_range or worktree=True")

    if worktree:
        raw_ns = _git_bytes(repo, "diff", "--name-status", "-z", "HEAD")
        diff_text = _git_text(repo, "diff", "--no-color", "HEAD")
        entries = parse_name_status_z(raw_ns)
        base_ref = _git_text(repo, "rev-parse", "HEAD").strip()
        head_ref = "WORKTREE"
        untracked_raw = _git_bytes(repo, "ls-files", "--others", "--exclude-standard", "-z")
        untracked_paths = [_norm_path(p.decode("utf-8", errors="replace")) for p in untracked_raw.split(b"\x00") if p]
        untracked_digests: dict[str, str] = {}
        patch_cs = parse_diff_changeset(diff_text)
        added_by_path = dict(patch_cs.added_lines_by_path)
        for rel in sorted(untracked_paths):
            full = repo / rel
            if full.is_file():
                untracked_digests[rel] = _file_sha256(full)
                is_bin = False
                try:
                    sample = full.read_bytes()[:4096]
                    is_bin = b"\x00" in sample
                    if not is_bin:
                        added_by_path.setdefault(rel, sample.decode("utf-8", errors="replace").splitlines())
                        if full.stat().st_size > 4096:
                            added_by_path[rel] = full.read_text(encoding="utf-8", errors="replace").splitlines()
                except OSError:
                    is_bin = True
                entries.append(ChangeEntry(status="??", path=rel, is_binary=is_bin))
    else:
        assert git_range is not None
        raw_ns = _git_bytes(repo, "diff", "--name-status", "-z", git_range)
        diff_text = _git_text(repo, "diff", "--no-color", git_range)
        entries = parse_name_status_z(raw_ns)
        patch_cs = parse_diff_changeset(diff_text)
        added_by_path = dict(patch_cs.added_lines_by_path)
        untracked_digests = {}
        if ".." in git_range:
            left, right = git_range.split("...", 1) if "..." in git_range else git_range.split("..", 1)
            base_ref = left.strip() or None
            head_ref = right.strip() or None
        else:
            base_ref = git_range
            head_ref = None

    bin_lookup = {e.path for e in patch_cs.entries if e.is_binary} | {
        e.old_path for e in patch_cs.entries if e.is_binary and e.old_path
    }
    for e in entries:
        if e.path in bin_lookup or (e.old_path and e.old_path in bin_lookup):
            e.is_binary = True

    return ChangeSet(
        entries=entries,
        diff_text=diff_text,
        added_lines_by_path=added_by_path,
        base_ref=base_ref,
        head_ref=head_ref,
        untracked_digests=untracked_digests,
    )


def load_diff_from_git(repo: pathlib.Path, git_range: str) -> str:
    return _git_text(repo, "diff", "--no-color", git_range)


def _is_test_path(path_str: str) -> bool:
    norm = _norm_path(path_str)
    name = pathlib.Path(norm).name
    parts = pathlib.PurePosixPath(norm).parts
    return "tests" in parts or name.startswith("test_") or name.endswith(("_test.py", ".test.ts", ".spec.ts"))


def _is_dep_txt_path(path_str: str) -> bool:
    name = pathlib.PurePosixPath(_norm_path(path_str)).name
    return bool(_DEP_TXT_RE.match(name))


def _is_doc_path(path_str: str) -> bool:
    if _is_dep_txt_path(path_str):
        return False
    p = pathlib.PurePosixPath(_norm_path(path_str))
    return p.suffix.lower() in _DOC_EXTS or (p.suffix.lower() == ".txt") or p.name.upper() in ("LICENSE", "CHANGELOG", "NOTICE")


def _is_ci_or_deploy_path(path_str: str) -> bool:
    norm = _norm_path(path_str)
    name = pathlib.PurePosixPath(norm).name
    return (
        norm.startswith(".github/workflows/")
        or name in ("action.yml", "action.yaml", "Dockerfile", "docker-compose.yml", "Makefile")
        or "/deploy/" in f"/{norm}"
    )


def _strip_py_comments_and_docstrings(lines: list[str]) -> tuple[list[str], list[str], list[str]]:
    """Classify added Python lines into (sql_ddl_hits, sql_tx_hits, api_or_lock_hits)."""
    ddl_hits: list[str] = []
    tx_hits: list[str] = []
    other_hits: list[str] = []
    if not lines:
        return ddl_hits, tx_hits, other_hits

    snippet = "\n".join(lines)
    parsed: ast.AST | None = None
    for candidate in (snippet, "def _wrap():\n" + "\n".join("    " + ln for ln in lines)):
        try:
            parsed = ast.parse(candidate)
            break
        except SyntaxError:
            continue

    if parsed is not None:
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
        return ddl_hits, tx_hits, other_hits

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
    norm = _norm_path(path_str)
    name = pathlib.PurePosixPath(norm).name.lower()
    if any(k in name for k in ("mcp_server", "mcp_wiring", "mcp.json", "claude_desktop_config")):
        return f"MCP file changed: {norm}"
    if name in ("config.toml", "settings.toml"):
        if any(k in "\n".join(added_lines) for k in ("mcp_servers", "enabled_tools", "disabled_tools")):
            return f"Host MCP allowlist/config changed: {norm}"
    if norm.endswith((".py", ".ts", ".js", ".mjs")):
        body = "\n".join(added_lines)
        if re.search(r"tools/list|inputSchema|enabled_tools|allowed_tools|disabled_tools|HOST_MISSING_SERVER|HOST_SERVER_DISABLED", body):
            return f"MCP contract/schema surface touched in {norm}"
    return None


def _is_py_compat_surface(path_str: str, added_lines: list[str]) -> str | None:
    name = pathlib.PurePosixPath(_norm_path(path_str)).name.lower()
    joined = "\n".join(added_lines)
    if _is_dep_txt_path(path_str):
        return f"Python requirements/constraints file changed: {path_str}"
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


def validate_evidence_receipts(
    evidence_input: Any,
    candidate_digest: str,
) -> tuple[set[str], list[dict[str, Any]]]:
    """Validate caller-supplied evidence against exact candidate_digest & integrity rules.

    Rejects bare obligation ID strings, stale digests, tampered receipts, failed runs,
    and zero-test executions. Returns (valid_obligation_ids, invalid_entries).
    """
    valid: set[str] = set()
    invalid: list[dict[str, Any]] = []
    if evidence_input is None:
        return valid, invalid

    items: list[Any]
    if isinstance(evidence_input, list):
        items = evidence_input
    elif isinstance(evidence_input, dict):
        if "receipts" in evidence_input and isinstance(evidence_input["receipts"], list):
            items = evidence_input["receipts"]
        elif "obligation_id" in evidence_input:
            items = [evidence_input]
        elif "satisfied" in evidence_input and isinstance(evidence_input["satisfied"], list):
            items = evidence_input["satisfied"]
        else:
            invalid.append({"entry": str(evidence_input)[:80], "reason": "unrecognized_evidence_format"})
            return valid, invalid
    else:
        invalid.append({"entry": str(evidence_input)[:80], "reason": "unrecognized_evidence_format"})
        return valid, invalid

    for item in items:
        if isinstance(item, str):
            invalid.append({"obligation_id": item, "reason": "bare_id_not_bound_to_candidate"})
            continue
        if not isinstance(item, dict):
            invalid.append({"entry": str(item)[:80], "reason": "invalid_receipt_type"})
            continue

        oid = item.get("obligation_id")
        if not isinstance(oid, str) or oid not in OBLIGATION_CATALOG:
            invalid.append({"obligation_id": oid, "reason": "unknown_obligation_id"})
            continue

        rec_digest = item.get("candidate_digest")
        if not isinstance(rec_digest, str) or not rec_digest:
            invalid.append({"obligation_id": oid, "reason": "missing_candidate_digest"})
            continue

        declared_sha = item.get("receipt_sha256")
        if not isinstance(declared_sha, str) or compute_receipt_sha256(item) != declared_sha:
            invalid.append({"obligation_id": oid, "reason": "receipt_integrity_mismatch"})
            continue

        if rec_digest != candidate_digest:
            invalid.append(
                {
                    "obligation_id": oid,
                    "reason": "stale_candidate_digest",
                    "receipt_candidate_digest": rec_digest[:12],
                    "current_candidate_digest": candidate_digest[:12],
                }
            )
            continue

        if item.get("exit_code") != 0 or item.get("passed") is not True:
            invalid.append(
                {
                    "obligation_id": oid,
                    "reason": "failed_execution",
                    "exit_code": item.get("exit_code"),
                }
            )
            continue

        if oid in _TESTS_REQUIRED_OBLIGATIONS:
            executed = item.get("tests_executed")
            if not isinstance(executed, int) or isinstance(executed, bool) or executed <= 0:
                invalid.append({"obligation_id": oid, "reason": "zero_tests_executed", "tests_executed": executed})
                continue

        valid.add(oid)

    return valid, invalid


def load_evidence_input(path: pathlib.Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _classify_entry(
    entry: ChangeEntry,
    added_lines: list[str],
    raw_obligations: dict[str, list[str]],
    surfaces: set[str],
    opaque_files: list[str],
) -> bool:
    """Classify one ChangeEntry (handling deletions, renames, binary, dep txt, code, docs).

    Returns True if the entry represents non-doc/non-test executable or config impact.
    """
    path_str = entry.path
    p = pathlib.PurePosixPath(path_str)
    ext = p.suffix.lower()

    if entry.is_binary:
        if path_str not in opaque_files:
            opaque_files.append(path_str)
        return True

    # Renames keep both old and new path semantics.
    if entry.status == "R":
        old_ext = pathlib.PurePosixPath(entry.old_path or "").suffix.lower()
        if old_ext in _CODE_EXTS or ext in _CODE_EXTS:
            _record_obligation(
                raw_obligations,
                surfaces,
                "EV_PUBLIC_API_COMPAT",
                "public_api_contract",
                f"Module renamed: {entry.old_path} -> {path_str}",
            )
            _record_obligation(
                raw_obligations,
                surfaces,
                "EV_UNIT_REGRESSION",
                "executable_code",
                f"Module renamed: {entry.old_path} -> {path_str}",
            )
            return True

    if entry.status == "D":
        if _is_doc_path(path_str) or _is_test_path(path_str):
            return False
        if ext in _CODE_EXTS:
            _record_obligation(
                raw_obligations,
                surfaces,
                "EV_PUBLIC_API_COMPAT",
                "public_api_contract",
                f"Code file deleted: {path_str}",
            )
            _record_obligation(
                raw_obligations,
                surfaces,
                "EV_UNIT_REGRESSION",
                "executable_code",
                f"Code file deleted: {path_str}",
            )
            if _is_mcp_surface(path_str, []):
                _record_obligation(raw_obligations, surfaces, "EV_MCP_WIRING_LIVE", "mcp_tool_surface", f"MCP file deleted: {path_str}")
            if _is_py_compat_surface(path_str, []):
                _record_obligation(raw_obligations, surfaces, "EV_PY_COMPAT_MATRIX", "python_compat", f"Dependency file deleted: {path_str}")
            return True
        if _is_ci_or_deploy_path(path_str):
            _record_obligation(raw_obligations, surfaces, "EV_CI_WORKFLOW_RUN", "deploy_or_ci", f"CI/deploy file deleted: {path_str}")
            return True
        if path_str not in opaque_files:
            opaque_files.append(path_str)
        return True

    if _is_doc_path(path_str) or _is_test_path(path_str):
        return False

    saw_impact = False
    if _is_ci_or_deploy_path(path_str):
        saw_impact = True
        _record_obligation(raw_obligations, surfaces, "EV_CI_WORKFLOW_RUN", "deploy_or_ci", f"Workflow/deploy file changed: {path_str}")

    mcp_reason = _is_mcp_surface(path_str, added_lines)
    if mcp_reason:
        saw_impact = True
        _record_obligation(raw_obligations, surfaces, "EV_MCP_WIRING_LIVE", "mcp_tool_surface", mcp_reason)

    py_compat_reason = _is_py_compat_surface(path_str, added_lines)
    if py_compat_reason:
        saw_impact = True
        _record_obligation(raw_obligations, surfaces, "EV_PY_COMPAT_MATRIX", "python_compat", py_compat_reason)

    if ext == ".sql" or "/migrations/" in f"/{path_str}":
        _record_obligation(raw_obligations, surfaces, "EV_PERSISTENCE_LEGACY_MIGRATION", "persistence_schema", f"SQL/migration file changed: {path_str}")
        return True

    if ext == ".py":
        ddl_hits, tx_hits, other_hits = _strip_py_comments_and_docstrings(added_lines)
        for hit in ddl_hits[:2]:
            _record_obligation(raw_obligations, surfaces, "EV_PERSISTENCE_LEGACY_MIGRATION", "persistence_schema", f"{path_str}: {hit}")
        for hit in tx_hits[:2]:
            _record_obligation(raw_obligations, surfaces, "EV_CONCURRENCY_LEASE_RACE", "state_concurrency", f"{path_str}: {hit}")
        for hit in other_hits:
            if hit.startswith("lock:"):
                _record_obligation(raw_obligations, surfaces, "EV_CONCURRENCY_LEASE_RACE", "state_concurrency", f"{path_str}: {hit}")
            elif hit.startswith(("cli_flag:", "public_def:")):
                _record_obligation(raw_obligations, surfaces, "EV_PUBLIC_API_COMPAT", "public_api_contract", f"{path_str}: {hit}")
        _record_obligation(raw_obligations, surfaces, "EV_UNIT_REGRESSION", "executable_code", f"Executable Python changed: {path_str}")
        return True

    if ext in _CODE_EXTS:
        _record_obligation(raw_obligations, surfaces, "EV_UNIT_REGRESSION", "executable_code", f"Executable source changed: {path_str}")
        return True

    if not saw_impact:
        # Keep intake/*.json and other unclassified configs/unknown extensions fail-closed as OPAQUE.
        if path_str not in opaque_files:
            opaque_files.append(path_str)
        return True
    return True


def plan_evidence_for_changeset(
    change_set: ChangeSet,
    *,
    evidence_input: Any = None,
) -> EvidencePlan:
    """Compute required verification obligations, receipt validation, and stopping decision."""
    digest = change_set.candidate_digest
    file_list_set: set[str] = set()
    for e in change_set.entries:
        file_list_set.add(e.path)
        if e.old_path:
            file_list_set.add(e.old_path)
    file_list = sorted(file_list_set)

    satisfied, invalid_evidence = validate_evidence_receipts(evidence_input, digest)

    if not file_list:
        return EvidencePlan(
            decision="STOP_NO_ACTION",
            summary="Empty diff; no verification actions required.",
            candidate_digest=digest,
            touched_surfaces=[],
            files_changed=[],
            obligations=[],
            next_best_action=None,
            invalid_evidence=invalid_evidence,
        )

    raw_obligations: dict[str, list[str]] = {}
    surfaces: set[str] = set()
    opaque_files: list[str] = []
    saw_non_doc = False

    for entry in change_set.entries:
        added_lines = change_set.added_lines_by_path.get(entry.path, [])
        if _classify_entry(entry, added_lines, raw_obligations, surfaces, opaque_files):
            saw_non_doc = True

    if not saw_non_doc and not opaque_files:
        return EvidencePlan(
            decision="STOP_NO_ACTION",
            summary="Diff touches only docs/tests; no additional verification obligations required.",
            candidate_digest=digest,
            touched_surfaces=[],
            files_changed=file_list,
            obligations=[],
            next_best_action=None,
            invalid_evidence=invalid_evidence,
        )

    obligations: list[EvidenceObligation] = []
    for oid, reasons in raw_obligations.items():
        risk_rank, cost_tier, title, action = OBLIGATION_CATALOG[oid]
        obligations.append(
            EvidenceObligation(
                obligation_id=oid,
                title=title,
                risk=_risk_label(risk_rank),
                cost_tier=cost_tier,
                voi_score=round(risk_rank / cost_tier, 3),
                status=("satisfied" if oid in satisfied else "missing"),
                suggested_action=action,
                reasons=reasons[:3],
            )
        )
    obligations.sort(key=lambda o: (-o.voi_score, o.cost_tier, o.obligation_id))

    missing = [o for o in obligations if o.status == "missing"]
    if missing:
        best = missing[0]
        inv_note = f" ({len(invalid_evidence)} receipt(s) invalidated)" if invalid_evidence else ""
        return EvidencePlan(
            decision="CONTINUE_VERIFY",
            summary=f"{len(missing)}/{len(obligations)} required evidence obligation(s) still missing{inv_note}.",
            candidate_digest=digest,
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
            invalid_evidence=invalid_evidence,
        )

    if opaque_files:
        return EvidencePlan(
            decision="ABSTAIN_INSUFFICIENT_CONTEXT",
            summary=f"Opaque/unverifiable file(s) require manual review: {opaque_files}.",
            candidate_digest=digest,
            touched_surfaces=sorted(surfaces),
            files_changed=file_list,
            obligations=obligations,
            next_best_action=None,
            opaque_files=opaque_files,
            invalid_evidence=invalid_evidence,
        )

    return EvidencePlan(
        decision="STOP_VERIFIED",
        summary=f"All {len(obligations)} required evidence obligation(s) verified for candidate {digest[:12]}; safe to stop.",
        candidate_digest=digest,
        touched_surfaces=sorted(surfaces),
        files_changed=file_list,
        obligations=obligations,
        next_best_action=None,
        invalid_evidence=invalid_evidence,
    )


def plan_evidence(
    diff_text: str,
    *,
    evidence_input: Any = None,
) -> EvidencePlan:
    """Convenience entry point for raw unified diff text."""
    return plan_evidence_for_changeset(parse_diff_changeset(diff_text), evidence_input=evidence_input)


def format_plan_text(plan: EvidencePlan) -> str:
    lines = [
        f"evidence-plan: {plan.decision} | candidate={plan.candidate_digest[:12]} | "
        f"surfaces={plan.touched_surfaces or ['none']} | obligations={len(plan.obligations)}",
        f"  {plan.summary}",
    ]
    for inv in plan.invalid_evidence:
        oid = inv.get("obligation_id", inv.get("entry", "?"))
        lines.append(f"  [INVALID  ] {oid} — reason={inv.get('reason')}")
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
