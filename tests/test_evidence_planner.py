"""Tests for deterministic sequential evidence planner (`se_loop.evidence_planner`)."""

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

from se_loop.evidence_planner import load_diff_from_git, plan_evidence  # noqa: E402


def test_docs_and_tests_only_stop_no_action() -> None:
    diff = (
        "+++ b/README.md\n"
        "+Updated onboarding notes with ALTER TABLE example.\n"
        "+++ b/tests/test_sample.py\n"
        "+def test_ok():\n"
        "+    assert True\n"
    )
    plan = plan_evidence(diff)
    assert plan.decision == "STOP_NO_ACTION"
    assert plan.obligations == []
    assert plan.next_best_action is None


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

    # Highest VOI (high risk=3 / cost=1 = 3.0) MUST come first!
    assert plan.next_best_action is not None
    assert plan.next_best_action["obligation_id"] == "EV_MCP_WIRING_LIVE"
    assert plan.next_best_action["voi_score"] == 3.0

    # Once every required obligation is satisfied -> STOP_VERIFIED
    done = plan_evidence(diff, satisfied_evidence=set(ids))
    assert done.decision == "STOP_VERIFIED"
    assert done.next_best_action is None


def test_opaque_binary_file_abstains_fail_closed() -> None:
    diff = (
        "+++ b/assets/model_weights.bin\n"
        "+binary blob\n"
    )
    plan = plan_evidence(diff)
    assert plan.decision == "ABSTAIN_INSUFFICIENT_CONTEXT"
    assert plan.opaque_files == ["assets/model_weights.bin"]


def test_cli_plan_evidence_fail_on_missing_and_stop(tmp_path: pathlib.Path) -> None:
    diff_path = tmp_path / "change.diff"
    diff_path.write_text(
        "+++ b/se_loop/mcp_wiring.py\n+def check_enabled(x):\n+    return x.get('enabled')\n",
        encoding="utf-8",
    )
    env = {**os.environ, "PYTHONPATH": str(LAB_ROOT)}
    r1 = subprocess.run(
        [sys.executable, "-B", "-m", "se_loop.cli", "plan-evidence", "--diff-file", str(diff_path), "--fail-on-missing", "--format", "text"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert r1.returncode == 1
    assert "EV_MCP_WIRING_LIVE" in r1.stdout

    ev_path = tmp_path / "ev.json"
    ev_path.write_text(
        json.dumps(["EV_MCP_WIRING_LIVE", "EV_PUBLIC_API_COMPAT", "EV_UNIT_REGRESSION"]),
        encoding="utf-8",
    )
    r2 = subprocess.run(
        [
            sys.executable, "-B", "-m", "se_loop.cli", "plan-evidence",
            "--diff-file", str(diff_path),
            "--evidence", str(ev_path),
            "--fail-on-missing",
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert r2.returncode == 0
    assert json.loads(r2.stdout)["decision"] == "STOP_VERIFIED"


def test_real_git_replay_dogfood_002_if_available() -> None:
    if not (LAB_ROOT / ".git").exists():
        pytest.skip("not a git checkout")
    try:
        diff = load_diff_from_git(LAB_ROOT, "70d1d02..bc4a7a3")
    except RuntimeError:
        pytest.skip("shallow clone missing dogfood-002 commits")
    plan = plan_evidence(diff)
    ids = {o.obligation_id for o in plan.obligations}
    assert "EV_MCP_WIRING_LIVE" in ids
    assert "EV_PY_COMPAT_MATRIX" in ids
    assert "EV_CI_WORKFLOW_RUN" in ids
