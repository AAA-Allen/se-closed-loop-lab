"""TaskSpec definition and counterexample compiler (localized diagnosis -> frozen + hidden oracles)."""

from __future__ import annotations

from dataclasses import dataclass, field

from .diagnoser import DiagnosisResult
from .lifecycle import TaskKind, validate_task_kind


@dataclass
class TaskSpec:
    spec_id: str
    title: str
    description: str
    allowed_paths: list[str]
    frozen_test_filename: str
    frozen_test_code: str
    hidden_test_code: str | None = None
    forbidden_literals: list[str] = field(default_factory=list)
    max_changed_lines: int = 80
    max_rounds: int = 3
    task_kind: str = TaskKind.BUGFIX.value


def compile_task_spec(
    spec_id: str,
    diag: DiagnosisResult,
    *,
    max_rounds: int = 3,
    task_kind: str | TaskKind = TaskKind.BUGFIX,
) -> TaskSpec:
    """Compile a localized DiagnosisResult into a frozen Fail-to-Pass TaskSpec + hidden oracle."""
    tk = validate_task_kind(task_kind)
    if diag.decision != "failed" or diag.root_cause_status != "localized" or not diag.hypotheses:
        raise ValueError(
            f"Refusing to compile TaskSpec for non-localized diagnosis: "
            f"decision={diag.decision}, status={diag.root_cause_status}, reason={diag.reason}"
        )
    top = diag.hypotheses[0]
    cx = diag.minimal_counterexample or {}

    if top.fault_class == "duplicate_delivery_double_debit":
        evt_id = str(cx["event_id"])
        acct_id = str(cx["account_id"])
        amt = int(cx["amount"])
        repeats = int(cx["delivery_count"])

        frozen_code = f'''"""Auto-crystallized counterexample from diagnosis event {diag.event_id}."""

from distshop.ledger_svc import LedgerService
from distshop.models import LedgerEvent


def test_idempotent_redelivery_{spec_id}():
    ledger = LedgerService(initial_balances={{{acct_id!r}: 1000}})
    evt = LedgerEvent(event_id={evt_id!r}, account_id={acct_id!r}, amount={amt})
    for _ in range({repeats}):
        ledger.apply_event(evt)
    assert ledger.balance({acct_id!r}) == {1000 - amt}
    assert len(ledger.entries) == 1
'''
        hidden_code = '''"""Hidden randomized idempotency & conservation property oracle."""

import random
from distshop.ledger_svc import LedgerService
from distshop.models import LedgerEvent


def test_hidden_randomized_idempotency_property():
    rng = random.Random(20261222)
    accounts = {f"acct-h-{i}": 5000 for i in range(5)}
    ledger = LedgerService(initial_balances=dict(accounts))
    expected = dict(accounts)
    events = []
    for k in range(30):
        acct = f"acct-h-{rng.randrange(5)}"
        amt = rng.randint(10, 80)
        evt = LedgerEvent(event_id=f"hidden-evt-{k:04d}", account_id=acct, amount=amt)
        events.append(evt)
        expected[acct] -= amt
    stream = []
    for evt in events:
        stream.extend([evt] * rng.randint(1, 4))
    rng.shuffle(stream)
    for evt in stream:
        ledger.apply_event(evt)
    for acct, exp_bal in expected.items():
        assert ledger.balance(acct) == exp_bal, f"drift on {acct}: {ledger.balance(acct)} != {exp_bal}"
    assert len(ledger.entries) == len(events)
'''
        forbidden = [evt_id]
        title = f"Enforce idempotent event_id deduplication in ledger_svc ({evt_id})"

    elif top.fault_class == "out_of_order_state_regression":
        oid = str(cx["order_id"])
        seq = list(cx["sequence"])
        max_item = max(seq, key=lambda x: int(x["version"]))

        frozen_code = f'''"""Auto-crystallized counterexample from diagnosis event {diag.event_id}."""

from distshop.models import OrderEvent
from distshop.order_svc import OrderService


def test_monotonic_version_guard_{spec_id}():
    svc = OrderService()
    for step in {seq!r}:
        svc.apply_event(OrderEvent(
            event_id=step["event_id"],
            order_id={oid!r},
            version=step["version"],
            status=step["status"],
            total=step["total"],
        ))
    state = svc.get_order({oid!r})
    assert state is not None
    assert state.version == {int(max_item["version"])}
    assert state.status == {max_item["status"]!r}
    assert state.total == {int(max_item["total"])}
'''
        hidden_code = '''"""Hidden randomized out-of-order permutation property oracle."""

import random
from distshop.models import OrderEvent
from distshop.order_svc import OrderService


def test_hidden_all_permutations_converge_to_max_version():
    rng = random.Random(20261223)
    svc = OrderService()
    for idx in range(10):
        oid = f"hidden-ord-{idx:03d}"
        versions = [
            OrderEvent(f"he-{idx}-1", oid, 1, "CREATED", 100 + idx),
            OrderEvent(f"he-{idx}-2", oid, 2, "PAID", 100 + idx),
            OrderEvent(f"he-{idx}-3", oid, 3, "SHIPPED", 120 + idx),
            OrderEvent(f"he-{idx}-4", oid, 4, "COMPLETED", 120 + idx),
        ]
        stream = versions + rng.sample(versions, 2)
        rng.shuffle(stream)
        for ev in stream:
            svc.apply_event(ev)
        final = svc.get_order(oid)
        assert final is not None
        assert final.version == 4
        assert final.status == "COMPLETED"
        assert final.total == 120 + idx
'''
        forbidden = [oid, str(seq[0]["event_id"])]
        title = f"Enforce monotonic version guard in order_svc ({oid})"
    else:
        raise ValueError(f"Unsupported fault_class for TaskSpec compilation: {top.fault_class}")

    return TaskSpec(
        spec_id=spec_id,
        title=title,
        description=(
            f"Auto-compiled from consistency diagnosis event={diag.event_id} "
            f"(binding={diag.binding[:12]}..., fault_class={top.fault_class}). "
            f"Rationale: {top.rationale}"
        ),
        allowed_paths=list(top.blamed_files),
        frozen_test_filename=f"test_frozen_{spec_id}.py",
        frozen_test_code=frozen_code,
        hidden_test_code=hidden_code,
        forbidden_literals=forbidden,
        max_changed_lines=60,
        max_rounds=max_rounds,
        task_kind=tk.value,
    )
