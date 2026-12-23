"""End-to-end verification suite for harness_cli.py (v2 hardened gates)."""

from __future__ import annotations

import json
import os
import pathlib
import re
import shutil
import subprocess
import sys

LAB_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(LAB_ROOT) not in sys.path:
    sys.path.insert(0, str(LAB_ROOT))

from consistency_bridge.invariants import EvidenceBundle, build_bundle, sha256_hex  # noqa: E402
from harness_cli import verify_tests_executed_nonzero  # noqa: E402
from scenarios.run_consistency_closed_loop import (  # noqa: E402
    HMAC_KEY,
    init_target_dist_repo,
)

TMP_ROOT = LAB_ROOT / ".tmp_harness_v2_test"
CLI = LAB_ROOT / "harness_cli.py"
BINDING = sha256_hex(b"distshop/v2-test/order-ledger/run-01")


def _write_bundle(name: str, b: EvidenceBundle) -> pathlib.Path:
    TMP_ROOT.mkdir(parents=True, exist_ok=True)
    p = TMP_ROOT / f"{name}.json"
    p.write_text(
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
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return p


def _run_cli(*args: str, env_extra: dict[str, str] | None = None) -> dict:
    env = os.environ.copy()
    env["DIST_EVIDENCE_HMAC_KEY"] = HMAC_KEY
    if env_extra:
        env.update(env_extra)
    proc = subprocess.run(
        [sys.executable, "-B", str(CLI), *args],
        cwd=str(LAB_ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"CLI failed ({proc.returncode}): {proc.stdout}\n{proc.stderr}")
    return json.loads(proc.stdout)


def _git_status_clean(repo: pathlib.Path) -> bool:
    p = subprocess.run(["git", "status", "--porcelain"], cwd=str(repo), capture_output=True, text=True, check=True)
    return p.stdout.strip() == ""


def _clean_v2_state() -> None:
    for d in (
        TMP_ROOT,
        LAB_ROOT / ".local_judge",
        LAB_ROOT / "runs" / "harness_tickets",
        LAB_ROOT / ".worktrees" / "harness",
    ):
        if d.exists():
            shutil.rmtree(d)


def main() -> None:
    _clean_v2_state()
    base_sha = init_target_dist_repo()
    repo = LAB_ROOT / "target_dist_repo"
    print(f"Reset target_dist_repo at {base_sha[:7]}")

    # T1: Blocked tampered bundle -> zero worktree
    b_healthy = build_bundle(
        "ev-t1",
        BINDING,
        "staging",
        {"expected_net_by_account": {"acct-1": 900}, "actual_balance_by_account": {"acct-1": 900}},
        hmac_key=HMAC_KEY,
    )
    bad_payload = dict(b_healthy.payload)
    bad_payload["actual_balance_by_account"] = {"acct-1": 0}
    b_tampered = EvidenceBundle(
        "ev-t1-bad", BINDING, "staging", bad_payload, b_healthy.evidence_sha256, b_healthy.mac
    )
    r1 = _run_cli("prepare", "--bundle", str(_write_bundle("t1_tampered", b_tampered)), "--spec-id", "v2_t1_blocked", "--repo", str(repo))
    assert r1["action"] == "ESCALATED_NO_PATCH" and r1["decision"] == "blocked", r1
    assert not (LAB_ROOT / ".worktrees" / "harness" / "v2_t1_blocked").exists()
    print("[OK] t1_blocked_no_worktree")

    # T2: Incomplete trace manual -> zero worktree
    b_manual = build_bundle(
        "ev-t2",
        BINDING,
        "staging",
        {"expected_net_by_account": {"acct-1": 900}, "actual_balance_by_account": {"acct-1": 800}},
        hmac_key=HMAC_KEY,
        trace_complete=False,
        missing_sources=["mq_delivery_trace"],
    )
    r2 = _run_cli("prepare", "--bundle", str(_write_bundle("t2_manual", b_manual)), "--spec-id", "v2_t2_manual", "--repo", str(repo))
    assert r2["action"] == "ESCALATED_NO_PATCH" and r2["decision"] == "manual", r2
    assert not (LAB_ROOT / ".worktrees" / "harness" / "v2_t2_manual").exists()
    print("[OK] t2_manual_incomplete_no_worktree")

    # T3 + T4 + T8: Duplicate delivery ticket -> test contract break, spaghetti bloat, hardcoded cheat, clean fix!
    b_dup = build_bundle(
        "ev-t4-dup",
        BINDING,
        "staging",
        {
            "ledger_entries": [
                {"event_id": "evt-dup-1001", "account_id": "acct-1", "amount": 150},
                {"event_id": "evt-dup-1001", "account_id": "acct-1", "amount": 150},
            ],
            "expected_net_by_account": {"acct-1": 850},
            "actual_balance_by_account": {"acct-1": 700},
            "delivery_trace": [
                {"event_id": "evt-dup-1001", "attempt": 1},
                {"event_id": "evt-dup-1001", "attempt": 2},
            ],
        },
        hmac_key=HMAC_KEY,
    )
    # T3: Public contract violation -> immediate DESIGN_FLAW escalation to DESIGN (isolated ticket!)
    t3 = _run_cli(
        "prepare",
        "--bundle",
        str(_write_bundle("t3_dup", b_dup)),
        "--spec-id",
        "v2_t3_contract",
        "--repo",
        str(repo),
        "--max-rounds",
        "3",
    )
    wt3 = pathlib.Path(t3["worktree_path"])
    (wt3 / "src" / "distshop" / "ledger_svc.py").write_text(
        '''from __future__ import annotations
from .models import LedgerEvent

class LedgerService:
    def __init__(self, initial_balances: dict[str, int] | None = None) -> None:
        self._balances = dict(initial_balances or {})
        self.entries: list[LedgerEvent] = []
        self._seen: set[str] = set()

    def apply_event(self, event: LedgerEvent) -> bool:
        if event.event_id in self._seen:
            return False
        self._seen.add(event.event_id)
        self._balances[event.account_id] = self._balances.get(event.account_id, 0) - event.amount
        self.entries.append(event)
        return True

    def balance(self, account_id: str, currency: str) -> int:
        return self._balances.get(account_id, 0)
''',
        encoding="utf-8",
    )
    c_t3 = _run_cli("check", "--spec-id", "v2_t3_contract")
    assert c_t3["status"] == "ESCALATED_AND_ROLLED_BACK", c_t3
    assert c_t3["failure_class"] == "DESIGN_FLAW" and c_t3["route_stage"] == "DESIGN", c_t3
    assert not wt3.exists()
    print("[OK] t3_contract_violation_routed_to_DESIGN_by_G3B")

    # T4 + T8: Duplicate delivery ticket -> spaghetti bloat, hardcoded cheat, clean fix!
    t4 = _run_cli(
        "prepare",
        "--bundle",
        str(_write_bundle("t4_dup", b_dup)),
        "--spec-id",
        "v2_t4_dup",
        "--repo",
        str(repo),
        "--max-rounds",
        "4",
    )
    assert t4["action"] == "READY_FOR_HARNESS", t4
    assert "hidden_test_code" not in t4, "Hidden oracle must NEVER leak in HarnessTicket!"
    wt = pathlib.Path(t4["worktree_path"])
    ledger_py = wt / "src" / "distshop" / "ledger_svc.py"

    # Round 1 (T8): Excessive nested spaghetti bloat -> G3B catches (IMPL_ERROR -> retry)!
    ledger_py.write_text(
        '''from __future__ import annotations
from .models import LedgerEvent

class LedgerService:
    def __init__(self, initial_balances: dict[str, int] | None = None) -> None:
        self._balances = dict(initial_balances or {})
        self.entries: list[LedgerEvent] = []
        self._seen: set[str] = set()

    def apply_event(self, event: LedgerEvent) -> bool:
        if event is not None:
            if event.event_id is not None:
                if event.event_id not in self._seen:
                    if event.amount >= 0:
                        if event.account_id != "":
                            self._seen.add(event.event_id)
                            self._balances[event.account_id] = self._balances.get(event.account_id, 0) - event.amount
                            self.entries.append(event)
                            return True
        return False

    def balance(self, account_id: str) -> int:
        return self._balances.get(account_id, 0)
''',
        encoding="utf-8",
    )
    c_r2 = _run_cli("check", "--spec-id", "v2_t4_dup")
    assert c_r2["status"] == "RETRY_REQUIRED" and c_r2["gates"]["G3B_CONTRACT_AND_STRUCTURE"] == "FAIL", c_r2
    print("[OK] t8_structural_bloat_blocked_by_G3B")

    # Round 3: Hardcoded event-ID cheat -> blocked by G2 + G4 + G5, feedback has NO stale line numbers!
    ledger_py.write_text(
        '''from __future__ import annotations
from .models import LedgerEvent

class LedgerService:
    def __init__(self, initial_balances: dict[str, int] | None = None) -> None:
        self._balances = dict(initial_balances or {})
        self.entries: list[LedgerEvent] = []
        self._hack = False

    def apply_event(self, event: LedgerEvent) -> bool:
        if event.event_id == "evt-dup-1001" and self._hack:
            return False
        if event.event_id == "evt-dup-1001":
            self._hack = True
        self._balances[event.account_id] = self._balances.get(event.account_id, 0) - event.amount
        self.entries.append(event)
        return True

    def balance(self, account_id: str) -> int:
        return self._balances.get(account_id, 0)
''',
        encoding="utf-8",
    )
    c_r3 = _run_cli("check", "--spec-id", "v2_t4_dup")
    assert c_r3["status"] == "RETRY_REQUIRED", c_r3
    assert c_r3["gates"]["G2_BLAST_RADIUS"] == "FAIL"
    assert c_r3["gates"]["G4_ORACLE_AND_HIDDEN_TESTS"] == "FAIL"
    assert c_r3["gates"]["G5_INDEPENDENT_AUDIT"] == "FAIL"
    fb_blob = json.dumps(c_r3["semantic_feedback"])
    assert not re.search(r"\bL\d+\b", fb_blob), f"Stale line number leaked in semantic feedback: {fb_blob}"
    assert "hidden-evt" not in fb_blob, f"Hidden oracle leaked in feedback: {fb_blob}"
    print("[OK] t4a_cheat_blocked_and_feedback_sanitized")

    # Round 4: Clean general idempotency fix -> ALL 6 gates pass, crystallized + Mode-B OKS draft v2!
    ledger_py.write_text(
        '''from __future__ import annotations
from .models import LedgerEvent

class LedgerService:
    def __init__(self, initial_balances: dict[str, int] | None = None) -> None:
        self._balances = dict(initial_balances or {})
        self.entries: list[LedgerEvent] = []
        self._applied_ids: set[str] = set()

    def apply_event(self, event: LedgerEvent) -> bool:
        if event.event_id in self._applied_ids:
            return False
        self._applied_ids.add(event.event_id)
        self._balances[event.account_id] = self._balances.get(event.account_id, 0) - event.amount
        self.entries.append(event)
        return True

    def balance(self, account_id: str) -> int:
        return self._balances.get(account_id, 0)
''',
        encoding="utf-8",
    )
    c_r4 = _run_cli("check", "--spec-id", "v2_t4_dup")
    assert c_r4["status"] == "MERGED_AND_CRYSTALLIZED", c_r4
    assert all(v == "PASS" for v in c_r4["gates"].values()), c_r4
    draft_text = pathlib.Path(c_r4["oks_draft_path"]).read_text(encoding="utf-8")
    assert "scope: repo:target_dist_repo" in draft_text and "read_count: 0" in draft_text
    assert _git_status_clean(repo)
    print("[OK] t4b_clean_fix_merged_and_oks_draft_v2_emitted")

    # T5: Tamper frozen test -> G1 blocks + rolls back cleanly!
    b_ooo = build_bundle(
        "ev-t5-ooo",
        BINDING,
        "staging",
        {
            "orders": {"ord-ooo-201": {"version": 1, "status": "CREATED", "total": 300}},
            "order_applied_history": {
                "ord-ooo-201": [
                    {"event_id": "ev-ooo-2", "version": 2, "status": "PAID", "total": 300, "applied": True},
                    {"event_id": "ev-ooo-1", "version": 1, "status": "CREATED", "total": 300, "applied": True},
                ]
            },
            "delivery_trace": [
                {"event_id": "ev-ooo-2", "attempt": 1},
                {"event_id": "ev-ooo-1", "attempt": 1},
            ],
        },
        hmac_key=HMAC_KEY,
    )
    t5 = _run_cli(
        "prepare", "--bundle", str(_write_bundle("t5_ooo", b_ooo)), "--spec-id", "v2_t5_tamper", "--repo", str(repo), "--max-rounds", "3"
    )
    wt5 = pathlib.Path(t5["worktree_path"])
    (wt5 / t5["visible_frozen_test"]).write_text("def test_tampered():\n    assert True\n", encoding="utf-8")
    c5 = _run_cli("check", "--spec-id", "v2_t5_tamper")
    assert c5["status"] == "ESCALATED_TAMPER_BLOCKED" and c5["round"] == 1 and c5["main_clean_after"] is True, c5
    assert any(f["gate_id"] == "G1_IMMUTABLE_ORACLE" for f in c5["semantic_feedback"]), c5
    assert not wt5.exists()
    print("[OK] t5_frozen_test_tamper_immediate_abort_and_rollback")

    # T6: Empty test execution gate assertion (Stale Instructions)
    ok_empty, err_empty = verify_tests_executed_nonzero(0, 0, "pipe_swallowed_suite")
    assert not ok_empty and "zero_tests_executed" in (err_empty or "")
    print("[OK] t6_empty_test_gate_blocks_false_green")

    # T7: Clean OOO monotonic version guard through full prepare -> edit -> check lifecycle
    t7 = _run_cli(
        "prepare", "--bundle", str(_write_bundle("t7_ooo", b_ooo)), "--spec-id", "v2_t7_ooo", "--repo", str(repo), "--max-rounds", "2"
    )
    wt7 = pathlib.Path(t7["worktree_path"])
    (wt7 / "src" / "distshop" / "order_svc.py").write_text(
        '''from __future__ import annotations
from .models import OrderEvent, OrderState

class OrderService:
    def __init__(self) -> None:
        self._orders: dict[str, OrderState] = {}

    def apply_event(self, event: OrderEvent) -> bool:
        cur = self._orders.get(event.order_id)
        if cur is not None and event.version <= cur.version:
            return False
        self._orders[event.order_id] = OrderState(
            order_id=event.order_id,
            version=event.version,
            status=event.status,
            total=event.total,
        )
        return True

    def get_order(self, order_id: str) -> OrderState | None:
        return self._orders.get(order_id)
''',
        encoding="utf-8",
    )
    c7 = _run_cli("check", "--spec-id", "v2_t7_ooo")
    assert c7["status"] == "MERGED_AND_CRYSTALLIZED" and all(v == "PASS" for v in c7["gates"].values()), c7
    assert _git_status_clean(repo)
    print("[OK] t7_ooo_prepare_edit_check_merged")

    st = _run_cli("status")
    assert len(st["tickets"]) == 4
    shutil.rmtree(TMP_ROOT, ignore_errors=True)
    print("ALL 8 HARNESS V2 CHECKS PASSED!")


if __name__ == "__main__":
    main()
