"""Executable evidence runner producing tamper-evident, diff-bound receipts.

Currently wired for `EV_UNIT_REGRESSION`: executes the caller-provided test command
(pytest / unittest / custom runner), parses `tests_executed`, binds the receipt to
the exact `candidate_digest` (including uncommitted worktree + untracked files), and
signs it with `receipt_sha256`.

Other obligations stay explicitly unverified until their runners are wired.
"""

from __future__ import annotations

import json
import pathlib
import re
import subprocess
import time
from typing import Any

from .evidence_planner import (
    ChangeSet,
    RECEIPT_SCHEMA_VERSION,
    compute_receipt_sha256,
    load_git_change_set,
)

VERIFIER_VERSION = "se-loop-evidence-runner/0.2.1"


def parse_tests_executed(output: str) -> tuple[int, str]:
    """Extract executed test count and summary line from pytest or unittest output."""
    # pytest summary: e.g. "37 passed in 12.3s" or "1 failed, 3 passed, 2 skipped in 1.2s"
    pytest_line = ""
    for ln in reversed(output.splitlines()):
        s = ln.strip()
        if re.search(r"\b(\d+\s+(?:passed|failed|errors?))\b", s):
            pytest_line = s
            break
    if pytest_line:
        total = 0
        for m in re.finditer(r"\b(\d+)\s+(passed|failed|errors?|xfailed|xpassed)\b", pytest_line):
            total += int(m.group(1))
        return total, pytest_line[:160]

    # unittest summary: "Ran 117 tests in 2.211s"
    m_uni = re.search(r"\bRan\s+(\d+)\s+tests?\s+in\s+[0-9.]+s", output)
    if m_uni:
        return int(m_uni.group(1)), m_uni.group(0)

    return 0, (output.strip().splitlines()[-1][:160] if output.strip() else "no output")


def run_unit_regression_evidence(
    repo: pathlib.Path,
    command: list[str],
    *,
    git_range: str | None = None,
    worktree: bool = False,
    output_path: pathlib.Path | None = None,
    timeout: float = 180.0,
) -> dict[str, Any]:
    """Execute `command` and emit a candidate-bound `EV_UNIT_REGRESSION` receipt."""
    if not command:
        raise ValueError("Empty test command")
    cs: ChangeSet = load_git_change_set(repo, git_range=git_range, worktree=worktree)
    digest_before = cs.candidate_digest

    t0 = time.monotonic()
    proc = subprocess.run(
        command,
        cwd=str(repo),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )
    duration_s = round(time.monotonic() - t0, 3)
    combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
    tests_executed, summary = parse_tests_executed(combined)

    # Guard against the candidate mutating mid-run!
    cs_after: ChangeSet = load_git_change_set(repo, git_range=git_range, worktree=worktree)
    mutated_during_run = cs_after.candidate_digest != digest_before
    passed = (proc.returncode == 0) and (tests_executed > 0) and (not mutated_during_run)
    if mutated_during_run:
        summary = f"candidate_mutated_during_run ({digest_before[:12]} -> {cs_after.candidate_digest[:12]})"

    receipt: dict[str, Any] = {
        "schema_version": RECEIPT_SCHEMA_VERSION,
        "obligation_id": "EV_UNIT_REGRESSION",
        "verifier_version": VERIFIER_VERSION,
        "base_ref": cs.base_ref,
        "head_ref": cs.head_ref,
        "candidate_digest": digest_before,
        "command": command,
        "exit_code": proc.returncode,
        "tests_executed": tests_executed,
        "passed": passed,
        "duration_s": duration_s,
        "result_summary": summary,
    }
    receipt["receipt_sha256"] = compute_receipt_sha256(receipt)

    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(receipt, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return receipt
