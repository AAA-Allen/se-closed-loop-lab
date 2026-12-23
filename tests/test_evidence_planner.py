"""Tests for diff-bound sequential evidence planner & EV_UNIT_REGRESSION runner."""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys

import pytest

LAB_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(LAB_ROOT) not in sys.path:
    sys.path.insert(0, str(LAB_ROOT))

from se_loop.evidence_planner import (  # noqa: E402
    compute_receipt_sha256,
    load_git_change_set,
    plan_evidence,
    plan_evidence_for_changeset,
)
from se_loop.evidence_runner import run_unit_regression_evidence  # noqa: E402


def _git(repo: pathlib.Path, *args: str) -> str:
    p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True)
    return p.stdout


def _init_repo(repo: pathlib.Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Tester")


def _make_valid_receipt(obligation_id: str, digest: str, *, tests_executed: int = 3) -> dict:
    rec = {
        "schema_version": 1,
        "obligation_id": obligation_id,
        "verifier_version": "test-runner/1",
        "candidate_digest": digest,
        "exit_code": 0,
        "tests_executed": tests_executed,
        "passed": True,
        "result_summary": f"{tests_executed} passed",
    }
    rec["receipt_sha256"] = compute_receipt_sha256(rec)
    return rec


def test_docs_and_tests_only_stop_no_action() -> None:
    diff = (
        "diff --git a/README.md b/README.md\n"
        "--- a/README.md\n"
        "+++ b/README.md\n"
        "+Updated onboarding notes with ALTER TABLE example.\n"
        "diff --git a/tests/test_sample.py b/tests/test_sample.py\n"
        "--- a/tests/test_sample.py\n"
        "+++ b/tests/test_sample.py\n"
        "+def test_ok():\n"
        "+    assert True\n"
    )
    plan = plan_evidence(diff)
    assert plan.decision == "STOP_NO_ACTION"
    assert plan.obligations == []
    assert plan.next_best_action is None


def test_requirements_txt_is_not_treated_as_docs() -> None:
    diff = (
        "diff --git a/requirements.txt b/requirements.txt\n"
        "--- a/requirements.txt\n"
        "+++ b/requirements.txt\n"
        "+tomli>=2.0; python_version < '3.11'\n"
    )
    plan = plan_evidence(diff)
    assert plan.decision == "CONTINUE_VERIFY"
    assert any(o.obligation_id == "EV_PY_COMPAT_MATRIX" for o in plan.obligations)


def test_intake_json_stays_opaque() -> None:
    diff = (
        "diff --git a/intake/ticket-99.json b/intake/ticket-99.json\n"
        "new file mode 100644\n"
        "--- /dev/null\n"
        "+++ b/intake/ticket-99.json\n"
        '+{"scope": "auth"}\n'
    )
    plan = plan_evidence(diff)
    assert plan.decision == "ABSTAIN_INSUFFICIENT_CONTEXT"
    assert "intake/ticket-99.json" in plan.opaque_files


def test_comment_docstring_and_help_text_do_not_trigger_persistence_obligations() -> None:
    diff = (
        "+++ b/pkg/db.py\n"
        "+# Since SQLite 3.25 ALTER TABLE ... RENAME TO rewrites references\n"
        '+"""Transform a table beyond ALTER TABLE and BEGIN IMMEDIATE."""\n'
        '+@click.option("--alter", help="Alter table to add missing columns")\n'
    )
    plan = plan_evidence(diff)
    ids = {o.obligation_id for o in plan.obligations}
    assert "EV_PERSISTENCE_LEGACY_MIGRATION" not in ids
    assert "EV_CONCURRENCY_LEASE_RACE" not in ids
    assert "EV_PUBLIC_API_COMPAT" in ids


def test_git_delete_rename_and_binary_are_never_stop_no_action(tmp_path: pathlib.Path) -> None:
    repo = tmp_path / "r"
    _init_repo(repo)
    (repo / "old_mod.py").write_text("def exported():\n    return 1\n", encoding="utf-8")
    (repo / "keep_mod.py").write_text("def helper():\n    return 2\n", encoding="utf-8")
    (repo / "blob.bin").write_bytes(b"\x00\x01\x02\x03")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "base")

    # Delete Python file, pure rename another, modify binary
    (repo / "old_mod.py").unlink()
    _git(repo, "mv", "keep_mod.py", "renamed_mod.py")
    (repo / "blob.bin").write_bytes(b"\x00\xff\xfe\x04")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "del-rename-bin")

    cs = load_git_change_set(repo, git_range="HEAD~1..HEAD")
    plan = plan_evidence_for_changeset(cs)
    assert plan.decision != "STOP_NO_ACTION"
    assert "old_mod.py" in plan.files_changed
    assert "keep_mod.py" in plan.files_changed
    assert "renamed_mod.py" in plan.files_changed
    assert "blob.bin" in plan.files_changed
    assert "blob.bin" in plan.opaque_files
    ids = {o.obligation_id for o in plan.obligations}
    assert "EV_PUBLIC_API_COMPAT" in ids
    assert "EV_UNIT_REGRESSION" in ids


def test_bare_ids_tampered_failed_and_zero_test_receipts_are_rejected() -> None:
    diff = (
        "diff --git a/app/util.py b/app/util.py\n"
        "--- a/app/util.py\n"
        "+++ b/app/util.py\n"
        "+def _helper():\n+    return 1\n"
    )
    base_plan = plan_evidence(diff)
    digest = base_plan.candidate_digest

    # 1. Bare ID string -> rejected
    p_bare = plan_evidence(diff, evidence_input=["EV_UNIT_REGRESSION"])
    assert p_bare.decision == "CONTINUE_VERIFY"
    assert p_bare.invalid_evidence[0]["reason"] == "bare_id_not_bound_to_candidate"

    # 2. Tampered digest -> rejected
    bad_sig = _make_valid_receipt("EV_UNIT_REGRESSION", digest)
    bad_sig["tests_executed"] = 99
    p_sig = plan_evidence(diff, evidence_input=[bad_sig])
    assert p_sig.decision == "CONTINUE_VERIFY"
    assert p_sig.invalid_evidence[0]["reason"] == "receipt_integrity_mismatch"

    # 3. Failed execution -> rejected
    failed = _make_valid_receipt("EV_UNIT_REGRESSION", digest)
    failed["exit_code"] = 1
    failed["passed"] = False
    failed["receipt_sha256"] = compute_receipt_sha256(failed)
    p_fail = plan_evidence(diff, evidence_input=[failed])
    assert p_fail.decision == "CONTINUE_VERIFY"
    assert p_fail.invalid_evidence[0]["reason"] == "failed_execution"

    # 4. Zero tests executed -> rejected
    zero = _make_valid_receipt("EV_UNIT_REGRESSION", digest, tests_executed=0)
    p_zero = plan_evidence(diff, evidence_input=[zero])
    assert p_zero.decision == "CONTINUE_VERIFY"
    assert p_zero.invalid_evidence[0]["reason"] == "zero_tests_executed"


def test_real_sql_ddl_tx_mcp_and_py_compat_obligations_ordered_by_voi() -> None:
    diff = (
        "+++ b/app/store.py\n"
        '+def migrate(conn):\n'
        '+    conn.execute("BEGIN IMMEDIATE")\n'
        '+    conn.execute("ALTER TABLE items ADD COLUMN state TEXT")\n'
        "+++ b/app/mcp_server.py\n"
        '+def list_tools():\n'
        '+    return {"tools/list": []}\n'
        "+++ b/pyproject.toml\n"
        '+dependencies = ["tomli>=2.0; python_version < \'3.11\'"]\n'
        "+++ b/.github/workflows/ci.yml\n"
        "+name: ci\n"
    )
    plan = plan_evidence(diff)
    assert plan.decision == "CONTINUE_VERIFY"
    ids = [o.obligation_id for o in plan.obligations]
    for expected in (
        "EV_MCP_WIRING_LIVE",
        "EV_PERSISTENCE_LEGACY_MIGRATION",
        "EV_CONCURRENCY_LEASE_RACE",
        "EV_PY_COMPAT_MATRIX",
        "EV_CI_WORKFLOW_RUN",
        "EV_PUBLIC_API_COMPAT",
        "EV_UNIT_REGRESSION",
    ):
        assert expected in ids
    assert plan.next_best_action is not None
    assert plan.next_best_action["obligation_id"] == "EV_MCP_WIRING_LIVE"
    assert plan.next_best_action["voi_score"] == 3.0

    receipts = [_make_valid_receipt(oid, plan.candidate_digest) for oid in ids]
    done = plan_evidence(diff, evidence_input=receipts)
    assert done.decision == "STOP_VERIFIED"
    assert done.next_best_action is None


def test_two_edit_invalidation_scenario_same_head_worktree(tmp_path: pathlib.Path) -> None:
    """Acceptance scenario: edit 1 -> verified STOP; edit 2 (same HEAD!) -> receipt invalidated!"""
    repo = tmp_path / "app"
    _init_repo(repo)
    (repo / "calc.py").write_text("_BASE = 1\n", encoding="utf-8")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_calc.py").write_text(
        "import calc\ndef test_base():\n    assert calc._BASE >= 1\n",
        encoding="utf-8",
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "initial")

    receipt_path = tmp_path / "receipt_1.json"
    # Edit 1 (private symbol -> only EV_UNIT_REGRESSION required)
    (repo / "calc.py").write_text("_BASE = 2\n", encoding="utf-8")

    # Runner executes real pytest and emits signed receipt bound to Edit 1 worktree
    rec1 = run_unit_regression_evidence(
        repo,
        [sys.executable, "-B", "-m", "pytest", "-q"],
        worktree=True,
        output_path=receipt_path,
    )
    assert rec1["passed"] is True
    assert rec1["tests_executed"] == 1

    # Same candidate reuse -> STOP_VERIFIED (exit 0)
    cs1 = load_git_change_set(repo, worktree=True)
    p1 = plan_evidence_for_changeset(cs1, evidence_input=json.loads(receipt_path.read_text(encoding="utf-8")))
    assert p1.decision == "STOP_VERIFIED"

    # Edit 2 (same HEAD, uncommitted!) -> old receipt MUST be invalidated!
    (repo / "calc.py").write_text("_BASE = 3\n", encoding="utf-8")
    cs2 = load_git_change_set(repo, worktree=True)
    assert cs2.candidate_digest != cs1.candidate_digest
    p2 = plan_evidence_for_changeset(cs2, evidence_input=json.loads(receipt_path.read_text(encoding="utf-8")))
    assert p2.decision == "CONTINUE_VERIFY"
    assert any(inv["reason"] == "stale_candidate_digest" for inv in p2.invalid_evidence)
    assert p2.next_best_action is not None
    assert p2.next_best_action["obligation_id"] == "EV_UNIT_REGRESSION"

    # CLI check exits 1 on stale receipt, then exits 0 after re-running verify-evidence
    env = {**os.environ, "PYTHONPATH": str(LAB_ROOT)}
    r_stale = subprocess.run(
        [
            sys.executable, "-B", "-m", "se_loop.cli", "plan-evidence",
            "--repo", str(repo), "--worktree",
            "--evidence", str(receipt_path),
            "--fail-on-missing",
        ],
        capture_output=True, text=True, env=env, check=False,
    )
    assert r_stale.returncode == 1

    receipt2_path = tmp_path / "receipt_2.json"
    r_run = subprocess.run(
        [
            sys.executable, "-B", "-m", "se_loop.cli", "verify-evidence",
            "--repo", str(repo), "--worktree",
            "--output", str(receipt2_path),
            "--", sys.executable, "-B", "-m", "pytest", "-q",
        ],
        capture_output=True, text=True, env=env, check=False,
    )
    assert r_run.returncode == 0
    r_ok = subprocess.run(
        [
            sys.executable, "-B", "-m", "se_loop.cli", "plan-evidence",
            "--repo", str(repo), "--worktree",
            "--evidence", str(receipt2_path),
            "--fail-on-missing",
        ],
        capture_output=True, text=True, env=env, check=False,
    )
    assert r_ok.returncode == 0
    assert json.loads(r_ok.stdout)["decision"] == "STOP_VERIFIED"


def test_real_git_replay_dogfood_002_if_available() -> None:
    if not (LAB_ROOT / ".git").exists():
        pytest.skip("not a git checkout")
    try:
        cs = load_git_change_set(LAB_ROOT, git_range="70d1d02..bc4a7a3")
    except RuntimeError:
        pytest.skip("shallow clone missing dogfood-002 commits")
    plan = plan_evidence_for_changeset(cs)
    ids = {o.obligation_id for o in plan.obligations}
    assert "EV_MCP_WIRING_LIVE" in ids
    assert "EV_PY_COMPAT_MATRIX" in ids
    assert "EV_CI_WORKFLOW_RUN" in ids
    assert "intake/dogfood-002-mcp-wiring-blindspots.json" in plan.opaque_files
