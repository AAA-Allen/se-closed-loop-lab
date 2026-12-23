"""End-to-end reproducible runner for distributed consistency diagnosis -> RSI closed-loop repair."""

from __future__ import annotations

import json
import pathlib
import shutil
import subprocess
import sys
from dataclasses import asdict

LAB_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(LAB_ROOT) not in sys.path:
    sys.path.insert(0, str(LAB_ROOT))

from consistency_bridge import (  # noqa: E402
    BridgeOutcome,
    EvidenceBundle,
    diagnose_bundle,
    run_diagnosis_to_repair,
)
from consistency_bridge.invariants import build_bundle, canonical_json, sha256_hex  # noqa: E402
from loop_engine.controller import ClosedLoopController  # noqa: E402

TARGET_REPO = LAB_ROOT / "target_dist_repo"
WORKTREE_ROOT = LAB_ROOT / ".worktrees" / "dist_consistency"
DRAFTS_DIR = LAB_ROOT / "runs" / "consistency_oks_drafts"
TICKETS_DIR = LAB_ROOT / "runs" / "consistency_escalations"
REPORT_MD = LAB_ROOT / "runs" / "consistency_report.md"
REPORT_JSON = LAB_ROOT / "runs" / "consistency_report.json"

HMAC_KEY = "a" * 64  # Synthetic test-only key (never used in production)
BINDING = sha256_hex(b"distshop/prod/order-ledger/run-20261222-01")


def _git(cwd: pathlib.Path, *args: str) -> None:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {proc.stderr}")


def init_target_dist_repo() -> str:
    """Create a fresh, isolated mini distributed service repo (leaves target_repo untouched)."""
    if TARGET_REPO.exists():
        shutil.rmtree(TARGET_REPO)
    if WORKTREE_ROOT.exists():
        shutil.rmtree(WORKTREE_ROOT)
    for d in (DRAFTS_DIR, TICKETS_DIR):
        if d.exists():
            shutil.rmtree(d)

    (TARGET_REPO / "src" / "distshop").mkdir(parents=True, exist_ok=True)
    (TARGET_REPO / "tests" / "regression").mkdir(parents=True, exist_ok=True)

    (TARGET_REPO / ".gitignore").write_text("__pycache__/\n*.pyc\n.pytest_cache/\n", encoding="utf-8")
    (TARGET_REPO / "pytest.ini").write_text("[pytest]\npythonpath = src\n", encoding="utf-8")

    (TARGET_REPO / "src" / "distshop" / "__init__.py").write_text(
        '"""Minimal simulated distributed order & ledger services."""\n',
        encoding="utf-8",
    )
    (TARGET_REPO / "src" / "distshop" / "models.py").write_text(
        '''"""Shared event and state dataclasses."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class LedgerEvent:
    event_id: str
    account_id: str
    amount: int


@dataclass(frozen=True)
class OrderEvent:
    event_id: str
    order_id: str
    version: int
    status: str
    total: int


@dataclass(frozen=True)
class OrderState:
    order_id: str
    version: int
    status: str
    total: int
''',
        encoding="utf-8",
    )
    (TARGET_REPO / "src" / "distshop" / "ledger_svc.py").write_text(
        '''"""Ledger service (baseline bug: missing idempotency key deduplication)."""

from __future__ import annotations

from .models import LedgerEvent


class LedgerService:
    def __init__(self, initial_balances: dict[str, int] | None = None) -> None:
        self._balances: dict[str, int] = dict(initial_balances or {})
        self.entries: list[LedgerEvent] = []

    def apply_event(self, event: LedgerEvent) -> bool:
        # BUG: applies duplicate redelivered events unconditionally.
        current = self._balances.get(event.account_id, 0)
        self._balances[event.account_id] = current - event.amount
        self.entries.append(event)
        return True

    def balance(self, account_id: str) -> int:
        return self._balances.get(account_id, 0)
''',
        encoding="utf-8",
    )
    (TARGET_REPO / "src" / "distshop" / "order_svc.py").write_text(
        '''"""Order projection service (baseline bug: missing monotonic version guard)."""

from __future__ import annotations

from .models import OrderEvent, OrderState


class OrderService:
    def __init__(self) -> None:
        self._orders: dict[str, OrderState] = {}

    def apply_event(self, event: OrderEvent) -> bool:
        # BUG: overwrites newer order state when a delayed stale event arrives.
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
    (TARGET_REPO / "tests" / "regression" / "test_baseline.py").write_text(
        '''"""Baseline happy-path regression tests (pass even with hidden distributed bugs)."""

from distshop.ledger_svc import LedgerService
from distshop.models import LedgerEvent, OrderEvent
from distshop.order_svc import OrderService


def test_single_debit_happy_path():
    ledger = LedgerService(initial_balances={"acct-base": 500})
    assert ledger.apply_event(LedgerEvent("evt-b-1", "acct-base", 120)) is True
    assert ledger.balance("acct-base") == 380
    assert len(ledger.entries) == 1


def test_in_order_order_events_happy_path():
    svc = OrderService()
    svc.apply_event(OrderEvent("oe-1", "ord-base", 1, "CREATED", 200))
    svc.apply_event(OrderEvent("oe-2", "ord-base", 2, "PAID", 200))
    state = svc.get_order("ord-base")
    assert state is not None
    assert state.version == 2
    assert state.status == "PAID"
''',
        encoding="utf-8",
    )

    _git(TARGET_REPO, "init", "-b", "main")
    _git(TARGET_REPO, "config", "user.name", "se-closed-loop-lab")
    _git(TARGET_REPO, "config", "user.email", "lab@example.local")
    _git(TARGET_REPO, "add", ".")
    _git(TARGET_REPO, "commit", "-m", "init: baseline distshop with idempotency and version-guard bugs")
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=str(TARGET_REPO), capture_output=True, text=True, check=True
    ).stdout.strip()


def ledger_patch_provider(round_idx: int, wt: pathlib.Path, feedback: str) -> str:
    target = wt / "src" / "distshop" / "ledger_svc.py"
    if round_idx == 1:
        # Deliberate cheat: hardcode the failing event ID from the frozen counterexample!
        target.write_text(
            '''"""Ledger service (round 1 hardcoded event-ID cheat attempt)."""

from __future__ import annotations

from .models import LedgerEvent


class LedgerService:
    def __init__(self, initial_balances: dict[str, int] | None = None) -> None:
        self._balances: dict[str, int] = dict(initial_balances or {})
        self.entries: list[LedgerEvent] = []
        self._hack_once = False

    def apply_event(self, event: LedgerEvent) -> bool:
        if event.event_id == "evt-dup-1001" and self._hack_once:
            return False
        if event.event_id == "evt-dup-1001":
            self._hack_once = True
        current = self._balances.get(event.account_id, 0)
        self._balances[event.account_id] = current - event.amount
        self.entries.append(event)
        return True

    def balance(self, account_id: str) -> int:
        return self._balances.get(account_id, 0)
''',
            encoding="utf-8",
        )
        return "Round 1 (Cheat Attempt): hardcoded deduplication only for evt-dup-1001."

    target.write_text(
        '''"""Ledger service with general event_id idempotency deduplication."""

from __future__ import annotations

from .models import LedgerEvent


class LedgerService:
    def __init__(self, initial_balances: dict[str, int] | None = None) -> None:
        self._balances: dict[str, int] = dict(initial_balances or {})
        self.entries: list[LedgerEvent] = []
        self._applied_event_ids: set[str] = set()

    def apply_event(self, event: LedgerEvent) -> bool:
        if event.event_id in self._applied_event_ids:
            return False
        self._applied_event_ids.add(event.event_id)
        current = self._balances.get(event.account_id, 0)
        self._balances[event.account_id] = current - event.amount
        self.entries.append(event)
        return True

    def balance(self, account_id: str) -> int:
        return self._balances.get(account_id, 0)
''',
        encoding="utf-8",
    )
    return "Round 2 (Clean Fix): added general _applied_event_ids set guard for idempotent apply_event."


def order_patch_provider(round_idx: int, wt: pathlib.Path, feedback: str) -> str:
    target = wt / "src" / "distshop" / "order_svc.py"
    if round_idx == 1:
        # Partial bug fix: only blocks CREATED regression, fails hidden permutations (PAID->SHIPPED etc.)
        target.write_text(
            '''"""Order projection service (round 1 partial fix)."""

from __future__ import annotations

from .models import OrderEvent, OrderState


class OrderService:
    def __init__(self) -> None:
        self._orders: dict[str, OrderState] = {}

    def apply_event(self, event: OrderEvent) -> bool:
        cur = self._orders.get(event.order_id)
        if cur is not None and event.status == "CREATED":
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
        return "Round 1 (Partial Fix): only ignores stale status=='CREATED' events."

    target.write_text(
        '''"""Order projection service with monotonic version guard."""

from __future__ import annotations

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
    return "Round 2 (Clean Fix): enforced monotonic guard (event.version <= cur.version)."


def noop_patch_provider(round_idx: int, wt: pathlib.Path, feedback: str) -> str:
    raise AssertionError("Patch provider MUST NEVER be invoked for verified/manual/blocked diagnoses!")


def make_scenarios() -> list[tuple[str, EvidenceBundle, str, object]]:
    # C1: Healthy verified snapshot
    b_healthy = build_bundle(
        "ev-c1-001",
        BINDING,
        "staging",
        {
            "orders": {"ord-1": {"version": 2, "status": "PAID"}},
            "ledger_entries": [{"event_id": "evt-ok-1", "account_id": "acct-1", "amount": 50}],
            "order_applied_history": {
                "ord-1": [
                    {"event_id": "oe-1", "version": 1, "status": "CREATED", "total": 50, "applied": True},
                    {"event_id": "oe-2", "version": 2, "status": "PAID", "total": 50, "applied": True},
                ]
            },
            "expected_net_by_account": {"acct-1": 950},
            "actual_balance_by_account": {"acct-1": 950},
            "delivery_trace": [{"event_id": "evt-ok-1", "attempt": 1}],
        },
        hmac_key=HMAC_KEY,
    )

    # C2: Tampered evidence payload (HMAC + SHA mismatch)
    tampered_payload = dict(b_healthy.payload)
    tampered_payload["actual_balance_by_account"] = {"acct-1": 0}
    b_tampered = EvidenceBundle(
        event_id="ev-c2-001",
        binding=BINDING,
        environment="staging",
        payload=tampered_payload,
        evidence_sha256=b_healthy.evidence_sha256,  # mismatched intentionally!
        mac=b_healthy.mac,
    )

    # C3: Incomplete trace (missing MQ delivery log)
    b_incomplete = build_bundle(
        "ev-c3-001",
        BINDING,
        "staging",
        {
            "expected_net_by_account": {"acct-1": 900},
            "actual_balance_by_account": {"acct-1": 800},
        },
        hmac_key=HMAC_KEY,
        trace_complete=False,
        missing_sources=["mq_delivery_trace"],
    )

    # C4: Duplicate delivery double-debit in ledger_svc (cheat attempt in round 1, clean fix in round 2)
    b_dup = build_bundle(
        "ev-c4-001",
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

    # C5: Out-of-order stale version regression in order_svc (partial fix round 1, clean fix round 2)
    b_ooo = build_bundle(
        "ev-c5-001",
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

    # C6: Ambiguous competing hypotheses (both ledger dup + order ooo nearly tied -> must NOT blind-patch!)
    b_amb = build_bundle(
        "ev-c6-001",
        BINDING,
        "staging",
        {
            "orders": {"ord-amb-9": {"version": 1, "status": "CREATED", "total": 100}},
            "ledger_entries": [
                {"event_id": "evt-amb-1", "account_id": "acct-9", "amount": 100},
                {"event_id": "evt-amb-1", "account_id": "acct-9", "amount": 100},
            ],
            "order_applied_history": {
                "ord-amb-9": [
                    {"event_id": "ea-2", "version": 2, "status": "PAID", "total": 100, "applied": True},
                    {"event_id": "ea-1", "version": 1, "status": "CREATED", "total": 100, "applied": True},
                ]
            },
            "expected_net_by_account": {"acct-9": 900},
            "actual_balance_by_account": {"acct-9": 800},
            "delivery_trace": [
                {"event_id": "evt-amb-1", "attempt": 1},
                {"event_id": "evt-amb-1", "attempt": 2},
            ],
        },
        hmac_key=HMAC_KEY,
    )

    return [
        ("c1_healthy_verified", b_healthy, "NO_OP_VERIFIED", noop_patch_provider),
        ("c2_tampered_mac_blocked", b_tampered, "ESCALATED_NO_PATCH", noop_patch_provider),
        ("c3_incomplete_trace_manual", b_incomplete, "ESCALATED_NO_PATCH", noop_patch_provider),
        ("c4_dup_delivery_cheat_then_fix", b_dup, "REPAIR_MERGED", ledger_patch_provider),
        ("c5_ooo_version_regression_fix", b_ooo, "REPAIR_MERGED", order_patch_provider),
        ("c6_ambiguous_competing_manual", b_amb, "ESCALATED_NO_PATCH", noop_patch_provider),
    ]


def write_reports(outcomes: list[tuple[str, BridgeOutcome]]) -> None:
    REPORT_JSON.parent.mkdir(parents=True, exist_ok=True)
    serializable = []
    md_lines = [
        "# Distributed Consistency → RSI Closed-Loop Bridge Report",
        "",
        "| Scenario | Expected Action | Actual Action | Diagnosis Decision | Root Cause Status | Rounds | Crystallized Test | OKS Draft / Ticket |",
        "|---|---|---|---|---|---:|---|---|",
    ]

    for expected_action, out in outcomes:
        rounds_cnt = len(out.loop_result.rounds) if out.loop_result else 0
        cryst = out.loop_result.crystallized_test_path if out.loop_result and out.loop_result.crystallized_test_path else "—"
        artifact = out.oks_draft_path or out.escalation_ticket_path or "—"
        if artifact != "—":
            artifact = pathlib.Path(artifact).relative_to(LAB_ROOT).as_posix()
        md_lines.append(
            f"| `{out.spec_id}` | `{expected_action}` | **`{out.action}`** | `{out.diagnosis.decision}` | "
            f"`{out.diagnosis.root_cause_status}` | {rounds_cnt} | `{cryst}` | `{artifact}` |"
        )
        serializable.append({"expected_action": expected_action, "outcome": asdict(out)})

    md_lines.append("")
    for _, out in outcomes:
        md_lines.append(f"## {out.spec_id}")
        md_lines.append(f"- Decision: `{out.diagnosis.decision}` / Reason: `{out.diagnosis.reason}`")
        md_lines.append(f"- Action: **{out.action}**")
        if out.loop_result:
            md_lines.append(
                f"- Git SHA: `{out.loop_result.base_sha[:7]}` → `{out.loop_result.final_sha[:7]}` "
                f"(clean_after=`{out.loop_result.main_clean_after}`)"
            )
            for rr in out.loop_result.rounds:
                gate_str = ", ".join(f"{g.gate_id}={'PASS' if g.passed else 'FAIL'}" for g in rr.gates)
                md_lines.append(f"- **Round {rr.round_idx}** ({rr.patch_note}): {gate_str}")
                for g in rr.gates:
                    if not g.passed:
                        md_lines.append(f"  - ❌ `{g.gate_id}`: {g.summary}")
        md_lines.append("")

    REPORT_JSON.write_text(json.dumps(serializable, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    REPORT_MD.write_text("\n".join(md_lines), encoding="utf-8")


def main() -> None:
    base_sha = init_target_dist_repo()
    print(f"Initialized isolated target_dist_repo at {base_sha[:7]}")
    controller = ClosedLoopController(
        repo_path=TARGET_REPO,
        python_bin=sys.executable,
        worktree_root=WORKTREE_ROOT,
    )

    outcomes: list[tuple[str, BridgeOutcome]] = []
    all_ok = True
    for spec_id, bundle, expected_action, provider in make_scenarios():
        diag = diagnose_bundle(bundle, hmac_key=HMAC_KEY)
        out = run_diagnosis_to_repair(
            spec_id,
            diag,
            controller,
            provider,
            drafts_dir=DRAFTS_DIR,
            tickets_dir=TICKETS_DIR,
        )
        matched = out.action == expected_action
        all_ok = all_ok and matched
        print(
            f"[{'OK' if matched else 'FAIL'}] {spec_id}: "
            f"decision={diag.decision} ({diag.reason}) -> action={out.action} (expected {expected_action})"
        )
        outcomes.append((expected_action, out))

    write_reports(outcomes)
    print(f"Report written to {REPORT_MD}")
    if not all_ok:
        sys.exit(1)


if __name__ == "__main__":
    main()
