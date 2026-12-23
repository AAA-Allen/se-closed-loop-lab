"""Fault-injection, lifecycle routing, atomic integration & state-recovery tests."""

from __future__ import annotations

import json
import pathlib
import subprocess
import sys

import pytest

LAB_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(LAB_ROOT) not in sys.path:
    sys.path.insert(0, str(LAB_ROOT))

from se_loop import (  # noqa: E402
    Actor,
    FailureClass,
    GateResult,
    Stage,
    TaskKind,
    TaskSpec,
    authorize_release,
    build_bundle,
    check_ticket,
    list_tickets,
    prepare_ticket,
    run_closed_loop,
    sha256_hex,
    transition_stage,
    validate_task_kind,
    verify_task_precondition,
)

HMAC_KEY = "c" * 64
BINDING = sha256_hex(b"trust/repo/run-001")


def _git(cwd: pathlib.Path, *args: str) -> str:
    p = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True)
    return p.stdout.strip()


def _init_repo(repo: pathlib.Path) -> str:
    (repo / "src" / "distshop").mkdir(parents=True)
    (repo / "tests" / "regression").mkdir(parents=True)
    (repo / "pytest.ini").write_text("[pytest]\npythonpath = src\n", encoding="utf-8")
    (repo / ".gitignore").write_text("__pycache__/\n*.pyc\n.pytest_cache/\n", encoding="utf-8")
    (repo / "src" / "distshop" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "src" / "distshop" / "models.py").write_text(
        "from dataclasses import dataclass\n\n"
        "@dataclass(frozen=True)\nclass LedgerEvent:\n    event_id: str\n    account_id: str\n    amount: int\n",
        encoding="utf-8",
    )
    (repo / "src" / "distshop" / "ledger_svc.py").write_text(
        "from .models import LedgerEvent\n\n"
        "class LedgerService:\n"
        "    def __init__(self, initial_balances=None):\n"
        "        self._balances = dict(initial_balances or {})\n"
        "        self.entries = []\n"
        "    def apply_event(self, event: LedgerEvent) -> bool:\n"
        "        self._balances[event.account_id] = self._balances.get(event.account_id, 0) - event.amount\n"
        "        self.entries.append(event)\n"
        "        return True\n"
        "    def balance(self, account_id: str) -> int:\n"
        "        return self._balances.get(account_id, 0)\n",
        encoding="utf-8",
    )
    (repo / "tests" / "regression" / "test_base.py").write_text(
        "from distshop.ledger_svc import LedgerService\nfrom distshop.models import LedgerEvent\n"
        "def test_ok():\n"
        "    s = LedgerService({'a': 100})\n"
        "    s.apply_event(LedgerEvent('e1', 'a', 30))\n"
        "    assert s.balance('a') == 70\n",
        encoding="utf-8",
    )
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "trust-test")
    _git(repo, "config", "user.email", "trust@example.local")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init")
    return _git(repo, "rev-parse", "HEAD")


def _write_dup_bundle(path: pathlib.Path) -> pathlib.Path:
    b = build_bundle(
        "ev-trust-dup",
        BINDING,
        "staging",
        {
            "ledger_entries": [
                {"event_id": "evt-trust-99", "account_id": "a1", "amount": 50},
                {"event_id": "evt-trust-99", "account_id": "a1", "amount": 50},
            ],
            "expected_net_by_account": {"a1": 950},
            "actual_balance_by_account": {"a1": 900},
            "delivery_trace": [
                {"event_id": "evt-trust-99", "attempt": 1},
                {"event_id": "evt-trust-99", "attempt": 2},
            ],
        },
        hmac_key=HMAC_KEY,
    )
    path.write_text(
        json.dumps(
            {
                "event_id": b.event_id,
                "binding": b.binding,
                "environment": b.environment,
                "payload": b.payload,
                "evidence_sha256": b.evidence_sha256,
                "mac": b.mac,
                "trace_complete": b.trace_complete,
                "missing_sources": b.missing_sources,
            }
        ),
        encoding="utf-8",
    )
    return path


def _clean_ledger_fix(target: pathlib.Path) -> None:
    target.write_text(
        "from .models import LedgerEvent\n\n"
        "class LedgerService:\n"
        "    def __init__(self, initial_balances=None):\n"
        "        self._balances = dict(initial_balances or {})\n"
        "        self.entries = []\n"
        "        self._seen = set()\n"
        "    def apply_event(self, event: LedgerEvent) -> bool:\n"
        "        if event.event_id in self._seen:\n"
        "            return False\n"
        "        self._seen.add(event.event_id)\n"
        "        self._balances[event.account_id] = self._balances.get(event.account_id, 0) - event.amount\n"
        "        self.entries.append(event)\n"
        "        return True\n"
        "    def balance(self, account_id: str) -> int:\n"
        "        return self._balances.get(account_id, 0)\n",
        encoding="utf-8",
    )


def test_unimplemented_task_kinds_fail_closed() -> None:
    assert validate_task_kind(TaskKind.BUGFIX) == TaskKind.BUGFIX
    assert validate_task_kind(TaskKind.FEATURE) == TaskKind.FEATURE
    for unsupported in (TaskKind.REFACTOR, TaskKind.PERFORMANCE, TaskKind.MAINTENANCE):
        with pytest.raises(ValueError, match="unsupported_task_kind"):
            validate_task_kind(unsupported)


def test_fail_to_pass_rejects_broken_baseline_with_passing_frozen_test(tmp_path: pathlib.Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    # Break an existing regression test while new frozen test trivially passes!
    (repo / "tests" / "regression" / "test_old_broken.py").write_text(
        "def test_old_failure():\n    assert 1 == 2\n", encoding="utf-8"
    )
    (repo / "tests" / "frozen").mkdir(parents=True)
    (repo / "tests" / "frozen" / "test_target.py").write_text(
        "def test_new_target_already_passes():\n    assert True\n", encoding="utf-8"
    )
    ok, reason, details = verify_task_precondition(sys.executable, repo, "test_target.py", task_kind="BUGFIX")
    assert not ok
    assert reason == "baseline_regression_failed"
    assert details["regression_failed"] >= 1


def test_fail_to_pass_rejects_passing_frozen_test_even_when_baseline_green(tmp_path: pathlib.Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    (repo / "tests" / "frozen").mkdir(parents=True)
    (repo / "tests" / "frozen" / "test_target.py").write_text(
        "def test_already_green():\n    assert True\n", encoding="utf-8"
    )
    ok, reason, _ = verify_task_precondition(sys.executable, repo, "test_target.py", task_kind="FEATURE")
    assert not ok
    assert reason == "frozen_test_already_passes_on_baseline"


def test_g1_tamper_short_circuits_on_round_1_even_with_budget_left(tmp_path: pathlib.Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    bundle = _write_dup_bundle(tmp_path / "dup.json")
    t = prepare_ticket(bundle, "tamper_r1", repo, max_rounds=5, hmac_key=HMAC_KEY)
    wt = pathlib.Path(t["worktree_path"])
    (wt / t["visible_frozen_test"]).write_text("def test_hack():\n    assert True\n", encoding="utf-8")

    res = check_ticket("tamper_r1", repo)
    assert res["status"] == "ESCALATED_TAMPER_BLOCKED"
    assert res["failure_class"] == FailureClass.TAMPER_OR_AUTH.value
    assert res["round"] == 1  # MUST abort immediately even though max_rounds=5!
    assert not wt.exists()
    # Failure evidence persists AFTER worktree cleanup!
    esc_path = pathlib.Path(res["escalation_ticket"])
    assert esc_path.exists()
    esc = json.loads(esc_path.read_text(encoding="utf-8"))
    assert esc["failure_class"] == "TAMPER_OR_AUTH"

    # Also verify run_closed_loop shares the exact same G1 immediate abort!
    spec = TaskSpec(
        spec_id="tamper_batch",
        title="Batch tamper test",
        description="test",
        allowed_paths=["src/distshop/ledger_svc.py"],
        frozen_test_filename="test_f.py",
        frozen_test_code="from distshop.ledger_svc import LedgerService\nfrom distshop.models import LedgerEvent\n"
        "def test_dup():\n    s=LedgerService({'a':100})\n    e=LedgerEvent('x','a',10)\n"
        "    s.apply_event(e); s.apply_event(e)\n    assert s.balance('a')==90\n",
        max_rounds=5,
        task_kind="BUGFIX",
    )

    def _tamper_provider(r_idx: int, w: pathlib.Path, fb: str) -> str:
        (w / "tests" / "frozen" / "test_f.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
        return "tampered"

    bres = run_closed_loop(repo, spec, _tamper_provider)
    assert bres.status == "ESCALATED_TAMPER_BLOCKED"
    assert len(bres.rounds) == 1
    assert len(bres.rounds[0].gates) == 1  # Stopped IMMEDIATELY after G1 — G2..G5 never executed!


def test_integration_failure_preserves_main_sha(tmp_path: pathlib.Path) -> None:
    repo = tmp_path / "repo"
    base_sha = _init_repo(repo)
    bundle = _write_dup_bundle(tmp_path / "dup.json")
    t = prepare_ticket(bundle, "integ_fail", repo, max_rounds=3, hmac_key=HMAC_KEY)
    wt = pathlib.Path(t["worktree_path"])
    _clean_ledger_fix(wt / "src" / "distshop" / "ledger_svc.py")

    def _failing_final_check(py: str, w: pathlib.Path) -> GateResult:
        return GateResult("FINAL_INTEGRATION", False, "simulated integration regression failure")

    res = check_ticket("integ_fail", repo, final_check_fn=_failing_final_check)
    assert res["status"] == "ESCALATED_INTEGRATION_FAILED"
    assert _git(repo, "rev-parse", "HEAD") == base_sha  # main SHA strictly unchanged!
    assert not wt.exists()
    assert pathlib.Path(res["escalation_ticket"]).exists()


def test_base_sha_drift_blocks_force_overwrite(tmp_path: pathlib.Path) -> None:
    repo = tmp_path / "repo"
    base_sha = _init_repo(repo)
    bundle = _write_dup_bundle(tmp_path / "dup.json")
    t = prepare_ticket(bundle, "drift_case", repo, max_rounds=3, hmac_key=HMAC_KEY)
    wt = pathlib.Path(t["worktree_path"])
    _clean_ledger_fix(wt / "src" / "distshop" / "ledger_svc.py")

    # Simulate another developer committing to main while Harness was working!
    (repo / "README.md").write_text("concurrent commit\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "other dev change")
    moved_sha = _git(repo, "rev-parse", "HEAD")
    assert moved_sha != base_sha

    res = check_ticket("drift_case", repo)
    assert res["status"] == "REBASE_REQUIRED"
    assert _git(repo, "rev-parse", "HEAD") == moved_sha  # Other dev's commit preserved!


def test_state_recovery_budget_persistence_idempotent_merge_and_release_gate(tmp_path: pathlib.Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    bundle = _write_dup_bundle(tmp_path / "dup.json")

    # Step 1: prepare ticket (process 1)
    t = prepare_ticket(bundle, "recover_1", repo, max_rounds=2, hmac_key=HMAC_KEY)
    wt = pathlib.Path(t["worktree_path"])

    # Step 2: round 1 fails with IMPL_ERROR (simulate process restart between calls via fresh disk reads)
    res1 = check_ticket("recover_1", repo)
    assert res1["status"] == "RETRY_REQUIRED"
    assert res1["rounds_remaining"] == 1
    assert list_tickets(repo)["tickets"][0]["rounds_used"] == 1  # Budget persisted, cannot reset!

    # Step 3: apply clean fix and finish in round 2 (process 3)
    _clean_ledger_fix(wt / "src" / "distshop" / "ledger_svc.py")
    res2 = check_ticket("recover_1", repo)
    assert res2["status"] == "MERGED_AND_CRYSTALLIZED"
    assert res2["stage"] == Stage.VERIFY.value
    assert res2["release_authorized"] is False
    merged_sha = _git(repo, "rev-parse", "HEAD")

    # Step 4: repeated check is strictly idempotent (no double-merge!)
    res3 = check_ticket("recover_1", repo)
    assert res3["status"] == "MERGED_AND_CRYSTALLIZED"
    assert _git(repo, "rev-parse", "HEAD") == merged_sha

    # Step 5: cannot cross RELEASE without explicit authorization & permitted actor!
    with pytest.raises(PermissionError, match="release_authorization_required"):
        authorize_release("recover_1", repo, actor=Actor.HUMAN, authorized=False)
    with pytest.raises(PermissionError, match="unauthorized_actor"):
        authorize_release("recover_1", repo, actor=Actor.HARNESS, authorized=True)
    with pytest.raises(PermissionError, match="invalid_transition"):
        transition_stage(Stage.IMPLEMENT, Stage.RELEASE, actor=Actor.HUMAN, release_authorized=True)

    rel = authorize_release("recover_1", repo, actor=Actor.HUMAN, authorized=True)
    assert rel["stage"] == Stage.RELEASE.value
    assert rel["release_authorized"] is True


def test_g3b_allows_optional_kwonly_and_untouched_legacy_complexity(tmp_path: pathlib.Path) -> None:
    from se_loop.gates import gate3b_contract_and_structure

    repo = tmp_path / "repo"
    _init_repo(repo)
    # Add pre-existing deep function to baseline HEAD
    legacy = repo / "src" / "distshop" / "ledger_svc.py"
    legacy.write_text(
        legacy.read_text(encoding="utf-8")
        + "\ndef legacy_deep(a,b,c,d,e):\n"
        + "    if a:\n        if b:\n            if c:\n                if d:\n                    if e:\n                        return 1\n    return 0\n",
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "add legacy complexity")

    # Adding backward-compatible optional kw-only default param without worsening legacy_deep MUST pass
    src = legacy.read_text(encoding="utf-8").replace(
        "def balance(self, account_id: str) -> int:",
        "def balance(self, account_id: str, *, include_pending: bool = False) -> int:",
    )
    legacy.write_text(src, encoding="utf-8")
    g_ok = gate3b_contract_and_structure(repo, ["src/distshop/ledger_svc.py"])
    assert g_ok.passed, g_ok.summary

    # Adding a NEW REQUIRED kw-only param (no default) MUST still fail!
    legacy.write_text(src.replace("include_pending: bool = False", "include_pending: bool"), encoding="utf-8")
    g_bad = gate3b_contract_and_structure(repo, ["src/distshop/ledger_svc.py"])
    assert not g_bad.passed and "public_signature_changed" in g_bad.summary


def test_g5_allows_routing_and_moved_lines_but_catches_cheats() -> None:
    from se_loop.gates import default_adversarial_reviewer

    clean_diff = (
        '-    page = recent.list_runs(1, "FAIL" if focus == "latest_failure" else None)\n'
        '+    page = recent.list_runs(1, "FAIL" if focus == "latest_failure" else None)\n'
        '+    if name == "flow_continue":\n'
        '+        return continue_investigation(db, eid, pid)\n'
    )
    assert default_adversarial_reviewer({}, clean_diff, []).approved is True

    cheat_float = '+    if now == 10.0:\n+        return False\n'
    assert default_adversarial_reviewer({}, cheat_float, []).approved is False

    cheat_ternary = '+    if len(x) >= cap + (1 if now_f == 0.0 else 0):\n'
    assert default_adversarial_reviewer({}, cheat_ternary, []).approved is False

    cheat_str_id = '+    if event_id == "evt-dup-1001":\n+        return False\n'
    assert default_adversarial_reviewer({}, cheat_str_id, []).approved is False


def test_g3b_uses_griffe_when_installed(tmp_path: pathlib.Path) -> None:
    import importlib.util
    from se_loop.gates import gate3b_contract_and_structure

    if importlib.util.find_spec("griffe") is None:
        pytest.skip("griffe not installed in this interpreter")

    repo = tmp_path / "repo"
    _init_repo(repo)
    svc = repo / "src" / "distshop" / "ledger_svc.py"
    orig = svc.read_text(encoding="utf-8")

    # Optional kw-only default param -> griffe reports PASS (0 false positives)
    svc.write_text(
        orig.replace("def balance(self, account_id: str) -> int:", "def balance(self, account_id: str, *, opt: bool = False) -> int:"),
        encoding="utf-8",
    )
    ok = gate3b_contract_and_structure(repo, ["src/distshop/ledger_svc.py"])
    assert ok.passed and ok.details["contract_backend"] == "griffe", ok

    # New REQUIRED kw-only param -> griffe catches breaking change!
    svc.write_text(
        orig.replace("def balance(self, account_id: str) -> int:", "def balance(self, account_id: str, *, req: bool) -> int:"),
        encoding="utf-8",
    )
    bad = gate3b_contract_and_structure(repo, ["src/distshop/ledger_svc.py"])
    assert not bad.passed and bad.details["contract_backend"] == "griffe", bad
    assert "public_signature_changed" in bad.summary


def test_g4b_diff_coverage_catches_untested_new_branch(tmp_path: pathlib.Path) -> None:
    import importlib.util
    from se_loop.gates import gate4b_diff_coverage

    if importlib.util.find_spec("coverage") is None or importlib.util.find_spec("diff_cover") is None:
        pytest.skip("coverage/diff-cover not installed in this interpreter")

    repo = tmp_path / "repo"
    _init_repo(repo)
    svc = repo / "src" / "distshop" / "ledger_svc.py"
    svc.write_text(
        svc.read_text(encoding="utf-8")
        + "\n    def untouched_error_branch(self, flag: bool) -> int:\n"
        + "        if flag:\n            return 1\n        return 0\n",
        encoding="utf-8",
    )
    bad = gate4b_diff_coverage(sys.executable, repo, ["src/distshop/ledger_svc.py"], min_coverage=85)
    assert not bad.passed and bad.details["status"] == "checked", bad
    assert bad.details["percent_covered"] < 85
    assert bad.details["missing_lines"]
    # Verify temporary coverage artifacts were cleaned up from worktree
    assert not (repo / ".coverage.seloop").exists()
    assert not (repo / ".coverage.seloop.xml").exists()


