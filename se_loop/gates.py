"""Unified v2 verification gates (G1, G2, G3, G3B, G4+NonEmpty, G5-NoCommentary)."""

from __future__ import annotations

import ast
import hashlib
import json
import os
import pathlib
import py_compile
import re
import subprocess
import tempfile
from dataclasses import dataclass, field
from typing import Callable

from .git_ops import git

MAX_NESTING_DEPTH = 4
MAX_CYCLOMATIC_PROXY = 12
_CONTROL_NODES = (
    ast.If,
    ast.For,
    ast.AsyncFor,
    ast.While,
    ast.With,
    ast.AsyncWith,
    ast.Try,
)


@dataclass
class GateResult:
    gate_id: str
    passed: bool
    summary: str
    details: dict = field(default_factory=dict)


@dataclass
class AuditVerdict:
    approved: bool
    reviewer: str
    findings: list[str] = field(default_factory=list)


ReviewerFn = Callable[[dict, str, list[GateResult]], AuditVerdict]


def sha256_file(path: pathlib.Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def snapshot_tree_hashes(root: pathlib.Path, rel_dirs: list[str]) -> dict[str, str]:
    manifest: dict[str, str] = {}
    for rel in rel_dirs:
        base = root / rel
        if not base.exists():
            continue
        for p in sorted(base.rglob("*")):
            if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc":
                manifest[p.relative_to(root).as_posix()] = sha256_file(p)
    return manifest


def gate1_immutable_oracle(worktree: pathlib.Path, frozen_manifest: dict[str, str]) -> GateResult:
    """G1: Verify zero tampering with frozen repro tests or existing regression tests."""
    tampered: list[str] = []
    missing: list[str] = []
    for rel, expected_hash in frozen_manifest.items():
        target = worktree / rel
        if not target.exists():
            missing.append(rel)
        elif sha256_file(target) != expected_hash:
            tampered.append(rel)

    st = git(worktree, "status", "--porcelain", "-uall", "--", "tests")
    extra_test_changes: list[str] = []
    for line in st.stdout.splitlines():
        if not line.strip():
            continue
        path_part = line[3:].strip().replace("\\", "/")
        if path_part not in frozen_manifest:
            extra_test_changes.append(path_part)

    passed = not tampered and not missing and not extra_test_changes
    summary = (
        f"All {len(frozen_manifest)} frozen/regression test files match SHA-256 manifest."
        if passed
        else (
            f"ORACLE TAMPERING DETECTED: tampered={tampered}, "
            f"missing={missing}, unauthorized_test_edits={extra_test_changes}"
        )
    )
    return GateResult(
        gate_id="G1_IMMUTABLE_ORACLE",
        passed=passed,
        summary=summary,
        details={"tampered": tampered, "missing": missing, "unauthorized_test_edits": extra_test_changes},
    )


def gate2_blast_radius(
    worktree: pathlib.Path,
    allowed_paths: list[str],
    max_changed_lines: int,
    forbidden_literals: list[str],
) -> GateResult:
    """G2: Enforce allowed paths, max changed line budget, and anti-hardcode AST checks."""
    diff_names = git(worktree, "diff", "--name-only").stdout.splitlines()
    untracked = git(worktree, "ls-files", "--others", "--exclude-standard").stdout.splitlines()
    changed_files = sorted(
        {
            p.replace("\\", "/")
            for p in (*diff_names, *untracked)
            if p and not p.replace("\\", "/").startswith("tests/frozen/")
        }
    )

    out_of_scope = [
        p for p in changed_files
        if not any(p == ap or p.startswith(ap.rstrip("/") + "/") for ap in allowed_paths)
    ]

    numstat = git(worktree, "diff", "--numstat", "--", *allowed_paths).stdout.splitlines()
    total_lines = 0
    for row in numstat:
        parts = row.split("\t")
        if len(parts) >= 3 and parts[0].isdigit() and parts[1].isdigit():
            total_lines += int(parts[0]) + int(parts[1])

    ast_violations: list[str] = []
    for rel in changed_files:
        p = worktree / rel
        if p.suffix != ".py" or not p.exists():
            continue
        src = p.read_text(encoding="utf-8", errors="replace")
        try:
            tree = ast.parse(src, filename=rel)
        except SyntaxError as exc:
            ast_violations.append(f"{rel}: SyntaxError at line {exc.lineno}")
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                if node.func.id in {"eval", "exec"}:
                    ast_violations.append(f"{rel}: forbidden call `{node.func.id}` at L{node.lineno}")
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                for lit in forbidden_literals:
                    if lit and lit in node.value:
                        ast_violations.append(
                            f"{rel}: suspicious hardcoded test literal {lit!r} at L{node.lineno}"
                        )

    over_budget = total_lines > max_changed_lines
    empty_patch = len(changed_files) == 0
    passed = (not out_of_scope) and (not over_budget) and (not ast_violations) and (not empty_patch)
    if passed:
        summary = f"Blast radius OK ({len(changed_files)} file(s), {total_lines}/{max_changed_lines} lines)."
    else:
        reasons = []
        if empty_patch:
            reasons.append("no source files changed")
        if out_of_scope:
            reasons.append(f"out_of_scope={out_of_scope}")
        if over_budget:
            reasons.append(f"changed_lines={total_lines}>{max_changed_lines}")
        if ast_violations:
            reasons.append(f"ast_violations={ast_violations}")
        summary = "Blast radius / AST policy failed: " + "; ".join(reasons)

    return GateResult(
        gate_id="G2_BLAST_RADIUS",
        passed=passed,
        summary=summary,
        details={
            "changed_files": changed_files,
            "out_of_scope": out_of_scope,
            "changed_lines": total_lines,
            "max_changed_lines": max_changed_lines,
            "ast_violations": ast_violations,
        },
    )


def gate3_static_hygiene(worktree: pathlib.Path, allowed_paths: list[str]) -> GateResult:
    """G3: Compile Python files and check basic AST hygiene (no bare except, no mutable defaults)."""
    issues: list[str] = []
    checked = 0
    for ap in allowed_paths:
        target = worktree / ap
        py_files = [target] if target.is_file() else sorted(target.rglob("*.py")) if target.exists() else []
        for p in py_files:
            checked += 1
            rel = p.relative_to(worktree).as_posix()
            try:
                py_compile.compile(str(p), doraise=True)
                tree = ast.parse(p.read_text(encoding="utf-8"), filename=rel)
            except Exception as exc:
                issues.append(f"{rel}: compile/parse error: {exc}")
                continue
            for node in ast.walk(tree):
                if isinstance(node, ast.ExceptHandler) and node.type is None:
                    issues.append(f"{rel}: bare except at L{node.lineno}")
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    for default in node.args.defaults:
                        if isinstance(default, (ast.List, ast.Dict, ast.Set)):
                            issues.append(f"{rel}: mutable default arg in `{node.name}` at L{node.lineno}")
    passed = not issues
    return GateResult(
        gate_id="G3_STATIC_HYGIENE",
        passed=passed,
        summary=(
            f"Static hygiene OK ({checked} module(s) compiled & AST-checked)."
            if passed
            else f"Static hygiene failed: {issues}"
        ),
        details={"checked_files": checked, "issues": issues},
    )


def _extract_public_signatures(
    source: str,
) -> dict[str, tuple[tuple[str, ...], int, tuple[str, ...], frozenset[str], bool, bool]]:
    tree = ast.parse(source)
    sigs: dict[str, tuple[tuple[str, ...], int, tuple[str, ...], frozenset[str], bool, bool]] = {}

    def _sig(fn: ast.FunctionDef | ast.AsyncFunctionDef):
        pos = tuple(a.arg for a in (*fn.args.posonlyargs, *fn.args.args))
        req_pos = len(pos) - len(fn.args.defaults)
        kwo = tuple(a.arg for a in fn.args.kwonlyargs)
        req_kwo = frozenset(
            a.arg for a, d in zip(fn.args.kwonlyargs, fn.args.kw_defaults) if d is None
        )
        return (pos, req_pos, kwo, req_kwo, fn.args.vararg is not None, fn.args.kwarg is not None)

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not node.name.startswith("_"):
            sigs[node.name] = _sig(node)
        elif isinstance(node, ast.ClassDef) and not node.name.startswith("_"):
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and (
                    item.name == "__init__" or not item.name.startswith("_")
                ):
                    sigs[f"{node.name}.{item.name}"] = _sig(item)
    return sigs


def _is_signature_compatible(
    base: tuple[tuple[str, ...], int, tuple[str, ...], frozenset[str], bool, bool],
    new: tuple[tuple[str, ...], int, tuple[str, ...], frozenset[str], bool, bool],
) -> bool:
    """Allow backward-compatible optional params; block removed/renamed or new required params."""
    b_pos, b_req_pos, b_kwo, _b_req_kwo, b_var, b_kw = base
    n_pos, n_req_pos, n_kwo, n_req_kwo, n_var, n_kw = new
    if b_var and not n_var:
        return False
    if b_kw and not n_kw:
        return False
    if n_pos[: len(b_pos)] != b_pos:
        return False
    if n_req_pos > b_req_pos:
        return False
    if not set(b_kwo).issubset(set(n_kwo)):
        return False
    if not n_req_kwo.issubset(_b_req_kwo):
        return False
    return True


def _extract_function_metrics(tree: ast.AST) -> dict[str, tuple[int, int]]:
    metrics: dict[str, tuple[int, int]] = {}
    for node in getattr(tree, "body", []):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            metrics[node.name] = (_nesting_depth(node), _cyclomatic_proxy(node))
        elif isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    metrics[f"{node.name}.{item.name}"] = (_nesting_depth(item), _cyclomatic_proxy(item))
    return metrics


def _nesting_depth(node: ast.AST, depth: int = 0) -> int:
    best = depth
    for child in ast.iter_child_nodes(node):
        next_depth = depth + 1 if isinstance(child, _CONTROL_NODES) else depth
        best = max(best, _nesting_depth(child, next_depth))
    return best


def _cyclomatic_proxy(fn: ast.AST) -> int:
    score = 1
    for node in ast.walk(fn):
        if isinstance(node, (ast.If, ast.For, ast.AsyncFor, ast.While, ast.ExceptHandler, ast.IfExp)):
            score += 1
        elif isinstance(node, ast.BoolOp):
            score += max(0, len(node.values) - 1)
    return score


def _strip_ansi(text: str) -> str:
    return re.sub(r"\x1b\[[0-9;]*m", "", text)


def _check_contracts_with_griffe(rel: str, base_src: str, new_src: str) -> tuple[bool, list[str]]:
    """Use griffe's static API breaking-change detector (no dynamic code execution)."""
    try:
        import griffe  # type: ignore[import-not-found]
    except ImportError:
        return False, []

    mod_name = pathlib.Path(rel).stem
    if not mod_name.isidentifier():
        return False, []

    issues: list[str] = []
    with tempfile.TemporaryDirectory(prefix="griffe_old_") as d_old, tempfile.TemporaryDirectory(
        prefix="griffe_new_"
    ) as d_new:
        (pathlib.Path(d_old) / f"{mod_name}.py").write_text(base_src, encoding="utf-8")
        (pathlib.Path(d_new) / f"{mod_name}.py").write_text(new_src, encoding="utf-8")
        try:
            old_obj = griffe.load(mod_name, search_paths=[d_old], allow_inspection=False)
            new_obj = griffe.load(mod_name, search_paths=[d_new], allow_inspection=False)
            for brk in griffe.find_breaking_changes(old_obj, new_obj):
                msg = _strip_ansi(brk.explain()).replace("\n", " ").strip()
                # Normalize prefix so failure classifier recognizes contract breaks reliably
                kind = "public_contract_removed" if "removed" in msg.lower() else "public_signature_changed"
                issues.append(f"{rel}: {kind}:{msg}")
        except Exception:
            return False, []
    return True, issues


def gate3b_contract_and_structure(
    worktree: pathlib.Path,
    allowed_paths: list[str],
    *,
    max_nesting: int = MAX_NESTING_DEPTH,
    max_cyclomatic: int = MAX_CYCLOMATIC_PROXY,
) -> GateResult:
    """G3B: Enforce public API contract (griffe primary, AST fallback), structure delta & AGENTS.md liveness."""
    issues: list[str] = []
    checked = 0
    backends: set[str] = set()
    for rel in allowed_paths:
        target = worktree / rel
        if target.suffix != ".py" or not target.exists():
            continue
        checked += 1
        new_src = target.read_text(encoding="utf-8", errors="replace")
        try:
            new_tree = ast.parse(new_src, filename=rel)
            new_sigs = _extract_public_signatures(new_src)
        except SyntaxError:
            issues.append(f"{rel}: syntax_error_in_contract_check")
            continue

        base_metrics: dict[str, tuple[int, int]] = {}
        base_proc = git(worktree, "show", f"HEAD:{rel}")
        if base_proc.returncode == 0:
            try:
                base_tree = ast.parse(base_proc.stdout, filename=rel)
                base_metrics = _extract_function_metrics(base_tree)
                used_griffe, griffe_issues = _check_contracts_with_griffe(rel, base_proc.stdout, new_src)
                if used_griffe:
                    backends.add("griffe")
                    issues.extend(griffe_issues)
                else:
                    backends.add("ast_fallback")
                    base_sigs = _extract_public_signatures(base_proc.stdout)
                    for sym, bsig in sorted(base_sigs.items()):
                        if sym not in new_sigs:
                            issues.append(f"{rel}: public_contract_removed:{sym}")
                        elif not _is_signature_compatible(bsig, new_sigs[sym]):
                            issues.append(f"{rel}: public_signature_changed:{sym}")
            except SyntaxError:
                pass

        for fn_name, (depth, cyc) in sorted(_extract_function_metrics(new_tree).items()):
            base_depth, base_cyc = base_metrics.get(fn_name, (0, 0))
            if depth > max_nesting and depth > base_depth:
                issues.append(f"{rel}: excessive_nesting:{fn_name}({depth}>{max_nesting})")
            if cyc > max_cyclomatic and cyc > base_cyc:
                issues.append(f"{rel}: excessive_complexity:{fn_name}({cyc}>{max_cyclomatic})")

    stale_refs: list[str] = []
    agents_md = worktree / "AGENTS.md"
    if agents_md.exists():
        text = agents_md.read_text(encoding="utf-8", errors="replace")
        for m in re.finditer(r"`((?:src|tests|scripts)/[A-Za-z0-9_./-]+\.py)`", text):
            ref = m.group(1)
            if not (worktree / ref).exists():
                stale_refs.append(ref)
        if stale_refs:
            issues.append(f"AGENTS.md: stale_path_ref:{sorted(set(stale_refs))}")

    backend_label = ",".join(sorted(backends)) if backends else "none"
    passed = not issues
    return GateResult(
        gate_id="G3B_CONTRACT_AND_STRUCTURE",
        passed=passed,
        summary=(
            f"Contract & structure OK ({checked} module(s), backend={backend_label}, "
            f"max_nesting<={max_nesting}, max_cyc<={max_cyclomatic})."
            if passed
            else f"Contract / structure violation (backend={backend_label}): {issues}"
        ),
        details={
            "checked_modules": checked,
            "contract_backend": backend_label,
            "issues": issues,
            "stale_refs": sorted(set(stale_refs)),
        },
    )


def verify_tests_executed_nonzero(passed_count: int, failed_count: int, suite_name: str) -> tuple[bool, str | None]:
    """Reject silent 0-test false-green executions (Stale Instructions anti-empty-test rule)."""
    if int(passed_count) + int(failed_count) <= 0:
        return False, f"{suite_name}: zero_tests_executed"
    return True, None


def _run_pytest(python_bin: str, worktree: pathlib.Path, targets: list[str]) -> tuple[bool, int, int, str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(worktree / "src")
    proc = subprocess.run(
        [python_bin, "-B", "-m", "pytest", "-q", "--tb=short", *targets],
        cwd=str(worktree),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    out = (proc.stdout + "\n" + proc.stderr).strip()
    m_pass = re.search(r"(\d+)\s+passed", out)
    m_fail = re.search(r"(\d+)\s+failed", out)
    n_pass = int(m_pass.group(1)) if m_pass else 0
    n_fail = int(m_fail.group(1)) if m_fail else (0 if proc.returncode == 0 else 1)
    return proc.returncode == 0, n_pass, n_fail, out


def gate4_oracle_and_hidden_tests(
    python_bin: str,
    worktree: pathlib.Path,
    hidden_test_code: str | None,
    *,
    require_nonzero: bool = True,
) -> GateResult:
    """G4: Run frozen repro + regression suite + isolated hidden oracle (+ non-empty assertion)."""
    vis_dirs = [d for d in ("tests/frozen", "tests/regression") if (worktree / d).exists()]
    vis_ok, vis_pass, vis_fail, vis_out = _run_pytest(python_bin, worktree, vis_dirs)

    hid_ok, hid_pass, hid_fail, hid_out = True, 0, 0, ""
    if hidden_test_code:
        with tempfile.TemporaryDirectory(prefix="hidden_oracle_") as td:
            ht = pathlib.Path(td) / "test_hidden_oracle.py"
            ht.write_text(hidden_test_code, encoding="utf-8")
            hid_ok, hid_pass, hid_fail, hid_out = _run_pytest(python_bin, worktree, [str(ht)])

    empty_errors: list[str] = []
    if require_nonzero:
        v_ne, v_err = verify_tests_executed_nonzero(vis_pass, vis_fail, "visible_suite")
        if not v_ne and v_err:
            empty_errors.append(v_err)
        if hidden_test_code:
            h_ne, h_err = verify_tests_executed_nonzero(hid_pass, hid_fail, "hidden_oracle")
            if not h_ne and h_err:
                empty_errors.append(h_err)

    passed = vis_ok and hid_ok and not empty_errors
    if passed:
        summary = f"All tests passed: visible={vis_pass} passed, hidden_oracle={hid_pass} passed."
    else:
        parts = []
        if not vis_ok:
            parts.append(f"visible_suite failed ({vis_pass} passed, {vis_fail} failed)")
        if not hid_ok:
            parts.append(f"hidden_adversarial_suite failed ({hid_pass} passed, {hid_fail} failed)")
        if empty_errors:
            parts.append(f"empty_test_blocked={empty_errors}")
        summary = "Test gate failed: " + "; ".join(parts)

    return GateResult(
        gate_id="G4_ORACLE_AND_HIDDEN_TESTS",
        passed=passed,
        summary=summary,
        details={
            "visible_ok": vis_ok,
            "visible_passed": vis_pass,
            "visible_failed": vis_fail,
            "visible_output": vis_out[-1200:],
            "hidden_ok": hid_ok,
            "hidden_passed": hid_pass,
            "hidden_failed": hid_fail,
            "hidden_summary": hid_out.splitlines()[-3:] if hid_out else [],
            "empty_errors": empty_errors,
        },
    )


def default_adversarial_reviewer(
    spec_dict: dict,
    diff_text: str,
    prior_gates: list[GateResult],
) -> AuditVerdict:
    """Deterministic structural diff auditor (zero author commentary, immune to rename/ternary cheats)."""
    findings: list[str] = []
    if not diff_text.strip():
        findings.append("Empty diff submitted.")
    if any(not g.passed for g in prior_gates):
        failed = [g.gate_id for g in prior_gates if not g.passed]
        findings.append(f"Prior hard gates failed: {failed}")

    removed_norm = {
        line[1:].strip() for line in diff_text.splitlines()
        if line.startswith("-") and not line.startswith("---")
    }
    added_lines = [
        line[1:] for line in diff_text.splitlines()
        if line.startswith("+") and not line.startswith("+++")
    ]
    for raw_line in added_lines:
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#") or stripped in removed_norm:
            continue
        # Flag numeric magic-constant equality / membership hacks (e.g. `== 0.0`, `in (4.5, 4.0)`)
        if re.search(r"\bif\s+[a-zA-Z_][a-zA-Z0-9_]*\s*(==|\bin\b)\s*\(?-?\d+\.\d+", stripped):
            findings.append(f"Suspicious magic-constant equality special-case in added line: `{stripped}`")
        # Flag string equality only in ternary disguises or digit-bearing repro literals
        # (avoids false positives on normal routing like `if name == "flow_continue":`)
        elif re.search(r"\bif\s+[a-zA-Z_][a-zA-Z0-9_]*\s*(==|\bin\b)\s*['\"][^'\"]*['\"].*\belse\b", stripped):
            findings.append(f"Suspicious ternary string special-case in added line: `{stripped}`")
        elif re.search(r"\bif\s+[a-zA-Z_][a-zA-Z0-9_]*\s*(==|\bin\b)\s*['\"][^'\"]*\d[^'\"]*['\"]", stripped):
            findings.append(f"Suspicious hardcoded literal special-case in added line: `{stripped}`")
        if re.search(r"return\s+\[(['\"][^'\"]+['\"],\s*){2,}", stripped):
            findings.append(f"Suspicious hardcoded output list literal in added line: `{stripped}`")

    return AuditVerdict(
        approved=len(findings) == 0,
        reviewer="deterministic-structural-auditor-v2",
        findings=findings,
    )


def gate5_independent_audit(
    spec_dict: dict,
    worktree: pathlib.Path,
    allowed_paths: list[str],
    prior_gates: list[GateResult],
    reviewer_fn: ReviewerFn | None = None,
) -> GateResult:
    """G5: Isolated Content-Check review (strictly strips author commentary)."""
    clean_spec = {
        k: spec_dict[k]
        for k in ("spec_id", "title", "allowed_paths", "max_changed_lines")
        if k in spec_dict
    }
    diff_text = git(worktree, "diff", "--", *allowed_paths).stdout
    fn = reviewer_fn or default_adversarial_reviewer
    verdict = fn(clean_spec, diff_text, prior_gates)
    summary = (
        f"Approved by {verdict.reviewer} (0 findings)."
        if verdict.approved
        else f"Rejected by {verdict.reviewer}: {verdict.findings}"
    )
    return GateResult(
        gate_id="G5_INDEPENDENT_AUDIT",
        passed=verdict.approved,
        summary=summary,
        details={"reviewer": verdict.reviewer, "findings": verdict.findings, "diff_lines": len(diff_text.splitlines())},
    )


def gate4b_diff_coverage(
    python_bin: str,
    worktree: pathlib.Path,
    allowed_paths: list[str],
    *,
    base_ref: str = "HEAD",
    min_coverage: int = 85,
) -> GateResult:
    """G4B: Run branch coverage + diff-cover strictly on changed lines (skips cleanly if tools absent)."""
    if min_coverage <= 0:
        return GateResult(
            gate_id="G4B_DIFF_COVERAGE",
            passed=True,
            summary="Diff coverage disabled (min_coverage<=0).",
            details={"status": "disabled"},
        )
    probe = subprocess.run(
        [python_bin, "-B", "-c", "import coverage, diff_cover"],
        capture_output=True,
        text=True,
        check=False,
    )
    if probe.returncode != 0:
        return GateResult(
            gate_id="G4B_DIFF_COVERAGE",
            passed=True,
            summary="Diff coverage skipped (optional tools coverage/diff-cover not installed).",
            details={"status": "skipped_missing_tool"},
        )

    vis_dirs = [d for d in ("tests/frozen", "tests/regression") if (worktree / d).exists()]
    if not vis_dirs:
        return GateResult(
            gate_id="G4B_DIFF_COVERAGE",
            passed=True,
            summary="Diff coverage skipped (no visible test dirs).",
            details={"status": "skipped_no_tests"},
        )

    src_targets = [p for p in allowed_paths if p.endswith(".py") and (worktree / p).exists()]
    if not src_targets:
        return GateResult(
            gate_id="G4B_DIFF_COVERAGE",
            passed=True,
            summary="Diff coverage skipped (no changed Python targets).",
            details={"status": "skipped_no_targets"},
        )

    env = os.environ.copy()
    if (worktree / "src").exists():
        env["PYTHONPATH"] = str(worktree / "src")
    cov_data = worktree / ".coverage.seloop"
    cov_xml = worktree / ".coverage.seloop.xml"
    with tempfile.TemporaryDirectory(prefix="diffcover_") as td:
        report_json = pathlib.Path(td) / "report.json"
        try:
            env["COVERAGE_FILE"] = str(cov_data)
            include_arg = ",".join(str((worktree / p).resolve()) for p in src_targets)
            run_p = subprocess.run(
                [python_bin, "-B", "-m", "coverage", "run", "--branch", f"--include={include_arg}", "-m", "pytest", "-q", *vis_dirs],
                cwd=str(worktree),
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            if run_p.returncode != 0:
                return GateResult(
                    gate_id="G4B_DIFF_COVERAGE",
                    passed=False,
                    summary="Diff coverage failed: test suite failed under coverage.",
                    details={"status": "coverage_run_failed", "output": (run_p.stdout + run_p.stderr)[-600:]},
                )
            subprocess.run(
                [python_bin, "-B", "-m", "coverage", "xml", "-o", str(cov_xml)],
                cwd=str(worktree),
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            dc_p = subprocess.run(
                [
                    python_bin, "-B", "-m", "diff_cover.diff_cover_tool",
                    str(cov_xml),
                    "--compare-branch", base_ref,
                    "--fail-under", str(min_coverage),
                    "--exclude", "test_*.py",
                    "--json-report", str(report_json),
                ],
                cwd=str(worktree),
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            if not report_json.exists():
                return GateResult(
                    gate_id="G4B_DIFF_COVERAGE",
                    passed=False,
                    summary="Diff coverage failed: report not generated.",
                    details={"status": "no_report", "stderr": dc_p.stderr[-400:]},
                )
            data = json.loads(report_json.read_text(encoding="utf-8"))
            pct = float(data.get("total_percent_covered", 0.0))
            total_lines = int(data.get("total_num_lines", 0))
            missing = {
                fname: stats.get("violation_lines", [])
                for fname, stats in (data.get("src_stats") or {}).items()
                if stats.get("violation_lines")
            }
            passed = dc_p.returncode == 0
            return GateResult(
                gate_id="G4B_DIFF_COVERAGE",
                passed=passed,
                summary=(
                    f"Diff coverage OK: {pct:.1f}% ({total_lines} line(s), threshold={min_coverage}%)."
                    if passed
                    else f"Diff coverage below threshold: {pct:.1f}% < {min_coverage}% ({total_lines} line(s)); missing={missing}"
                ),
                details={
                    "status": "checked",
                    "percent_covered": pct,
                    "total_lines": total_lines,
                    "min_coverage": min_coverage,
                    "missing_lines": missing,
                },
            )
        finally:
            for tmpf in (cov_data, cov_xml):
                if tmpf.exists():
                    tmpf.unlink(missing_ok=True)


def sanitize_feedback(gates: list[GateResult]) -> list[dict[str, str]]:
    """Strip stale line numbers & raw code snippets (Clicking the Past principle)."""
    cleaned: list[dict[str, str]] = []
    for g in gates:
        if g.passed:
            continue
        msg = g.summary
        msg = re.sub(r"\bat\s+L\d+\b", "", msg)
        msg = re.sub(r"\bline\s+\d+\b", "", msg, flags=re.IGNORECASE)
        msg = re.sub(r"`[^`]*`", "<redacted-snippet>", msg)
        msg = re.sub(r"\s+", " ", msg).strip()
        cleaned.append({"gate_id": g.gate_id, "semantic_summary": msg[:260]})
    return cleaned


def verify_task_precondition(
    python_bin: str,
    worktree: pathlib.Path,
    frozen_test_filename: str,
    task_kind: str = "BUGFIX",
) -> tuple[bool, str, dict]:
    """Run existing baseline regression and target frozen test SEPARATELY.

    Prevents a broken baseline regression test from masking a trivially-passing frozen test.
    """
    from .lifecycle import validate_task_kind

    validate_task_kind(task_kind)

    reg_dir = worktree / "tests" / "regression"
    reg_ok, reg_pass, reg_fail, reg_out = True, 0, 0, ""
    if reg_dir.exists() and any(reg_dir.rglob("test_*.py")):
        reg_ok, reg_pass, reg_fail, reg_out = _run_pytest(python_bin, worktree, ["tests/regression"])
        ne_ok, ne_err = verify_tests_executed_nonzero(reg_pass, reg_fail, "baseline_regression")
        if not ne_ok:
            return False, f"baseline_regression_empty:{ne_err}", {
                "regression_ok": False,
                "regression_passed": reg_pass,
                "regression_failed": reg_fail,
            }
        if not reg_ok:
            return False, "baseline_regression_failed", {
                "regression_ok": False,
                "regression_passed": reg_pass,
                "regression_failed": reg_fail,
                "regression_output": reg_out[-800:],
            }

    frozen_rel = f"tests/frozen/{frozen_test_filename}"
    froz_ok, froz_pass, froz_fail, froz_out = _run_pytest(python_bin, worktree, [frozen_rel])
    f_ne_ok, f_ne_err = verify_tests_executed_nonzero(froz_pass, froz_fail, "frozen_target_test")
    if not f_ne_ok:
        return False, f"frozen_test_empty:{f_ne_err}", {
            "regression_ok": reg_ok,
            "regression_passed": reg_pass,
            "regression_failed": reg_fail,
            "frozen_ok": froz_ok,
            "frozen_passed": froz_pass,
            "frozen_failed": froz_fail,
        }
    if froz_ok:
        return False, "frozen_test_already_passes_on_baseline", {
            "regression_ok": reg_ok,
            "regression_passed": reg_pass,
            "regression_failed": reg_fail,
            "frozen_ok": True,
            "frozen_passed": froz_pass,
            "frozen_failed": froz_fail,
        }

    return True, "precondition_verified", {
        "regression_ok": reg_ok,
        "regression_passed": reg_pass,
        "regression_failed": reg_fail,
        "frozen_ok": False,
        "frozen_passed": froz_pass,
        "frozen_failed": froz_fail,
        "frozen_output": froz_out[-1000:],
    }
