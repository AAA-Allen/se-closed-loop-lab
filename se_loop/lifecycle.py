"""Eight-stage software engineering lifecycle state machine, TaskKind contracts & FailureClass routing."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any


class Stage(str, Enum):
    INTAKE = "INTAKE"
    DESIGN = "DESIGN"
    CONTRACT = "CONTRACT"
    IMPLEMENT = "IMPLEMENT"
    VERIFY = "VERIFY"
    RELEASE = "RELEASE"
    ATTEST = "ATTEST"
    EVOLVE = "EVOLVE"


class TaskKind(str, Enum):
    BUGFIX = "BUGFIX"
    FEATURE = "FEATURE"
    REFACTOR = "REFACTOR"
    PERFORMANCE = "PERFORMANCE"
    MAINTENANCE = "MAINTENANCE"


class FailureClass(str, Enum):
    IMPL_ERROR = "IMPL_ERROR"
    DESIGN_FLAW = "DESIGN_FLAW"
    BAD_ORACLE = "BAD_ORACLE"
    SPEC_CONFLICT = "SPEC_CONFLICT"
    ENV_ERROR = "ENV_ERROR"
    FLAKY_TEST = "FLAKY_TEST"
    WRONG_TARGET = "WRONG_TARGET"
    PROD_INCIDENT = "PROD_INCIDENT"
    TAMPER_OR_AUTH = "TAMPER_OR_AUTH"
    MISSING_EVIDENCE = "MISSING_EVIDENCE"


class Actor(str, Enum):
    CORE = "core"
    HARNESS = "harness"
    CI_CD = "ci_cd"
    VERIFIER = "verifier"
    HUMAN = "human"


SUPPORTED_TASK_KINDS: frozenset[TaskKind] = frozenset({TaskKind.BUGFIX, TaskKind.FEATURE})

# Allowed forward/backward transitions inside the 8-stage state machine.
ALLOWED_TRANSITIONS: dict[Stage, frozenset[Stage]] = {
    Stage.INTAKE: frozenset({Stage.DESIGN, Stage.CONTRACT}),
    Stage.DESIGN: frozenset({Stage.INTAKE, Stage.CONTRACT}),
    Stage.CONTRACT: frozenset({Stage.INTAKE, Stage.DESIGN, Stage.IMPLEMENT}),
    Stage.IMPLEMENT: frozenset({Stage.DESIGN, Stage.CONTRACT, Stage.VERIFY}),
    Stage.VERIFY: frozenset({Stage.INTAKE, Stage.DESIGN, Stage.CONTRACT, Stage.IMPLEMENT, Stage.RELEASE}),
    Stage.RELEASE: frozenset({Stage.VERIFY, Stage.ATTEST}),
    Stage.ATTEST: frozenset({Stage.RELEASE, Stage.EVOLVE}),
    Stage.EVOLVE: frozenset({Stage.INTAKE, Stage.DESIGN}),
}

# Permitted actors to enter each target stage.
STAGE_ENTRY_ACTORS: dict[Stage, frozenset[Actor]] = {
    Stage.INTAKE: frozenset({Actor.CORE, Actor.HUMAN}),
    Stage.DESIGN: frozenset({Actor.HARNESS, Actor.HUMAN, Actor.CORE}),
    Stage.CONTRACT: frozenset({Actor.CORE, Actor.HUMAN}),
    Stage.IMPLEMENT: frozenset({Actor.CORE, Actor.HARNESS}),
    Stage.VERIFY: frozenset({Actor.CORE, Actor.VERIFIER}),
    Stage.RELEASE: frozenset({Actor.CI_CD, Actor.HUMAN}),
    Stage.ATTEST: frozenset({Actor.VERIFIER, Actor.CORE}),
    Stage.EVOLVE: frozenset({Actor.CORE, Actor.HUMAN}),
}


@dataclass(frozen=True)
class FailureRoute:
    failure_class: FailureClass
    target_stage: Stage | None
    allow_retry: bool
    immediate_escalate: bool
    requires_human: bool
    default_action: str


FAILURE_ROUTING: dict[FailureClass, FailureRoute] = {
    FailureClass.IMPL_ERROR: FailureRoute(
        FailureClass.IMPL_ERROR, Stage.IMPLEMENT, True, False, False, "retry_in_worktree"
    ),
    FailureClass.DESIGN_FLAW: FailureRoute(
        FailureClass.DESIGN_FLAW, Stage.DESIGN, False, True, True, "redesign_required"
    ),
    FailureClass.BAD_ORACLE: FailureRoute(
        FailureClass.BAD_ORACLE, Stage.CONTRACT, False, True, True, "refreeze_contract"
    ),
    FailureClass.SPEC_CONFLICT: FailureRoute(
        FailureClass.SPEC_CONFLICT, Stage.INTAKE, False, True, True, "clarify_requirement"
    ),
    FailureClass.ENV_ERROR: FailureRoute(
        FailureClass.ENV_ERROR, Stage.VERIFY, False, True, False, "rebuild_env_and_reverify"
    ),
    FailureClass.FLAKY_TEST: FailureRoute(
        FailureClass.FLAKY_TEST, Stage.VERIFY, False, True, False, "retest_for_stability"
    ),
    FailureClass.WRONG_TARGET: FailureRoute(
        FailureClass.WRONG_TARGET, Stage.RELEASE, False, True, True, "block_release_and_rebind"
    ),
    FailureClass.PROD_INCIDENT: FailureRoute(
        FailureClass.PROD_INCIDENT, Stage.RELEASE, False, True, True, "recover_first_then_diagnose"
    ),
    FailureClass.TAMPER_OR_AUTH: FailureRoute(
        FailureClass.TAMPER_OR_AUTH, None, False, True, True, "immediate_abort_and_escalate"
    ),
    FailureClass.MISSING_EVIDENCE: FailureRoute(
        FailureClass.MISSING_EVIDENCE, None, False, True, True, "collect_evidence_or_human_review"
    ),
}


@dataclass(frozen=True)
class TaskKindPolicy:
    kind: TaskKind
    implemented: bool
    precondition_mode: str
    default_max_rounds: int
    description: str


TASK_KIND_POLICIES: dict[TaskKind, TaskKindPolicy] = {
    TaskKind.BUGFIX: TaskKindPolicy(
        kind=TaskKind.BUGFIX,
        implemented=True,
        precondition_mode="separate_regression_pass_and_frozen_fail",
        default_max_rounds=3,
        description="Repro test fails on clean baseline while existing regression suite passes.",
    ),
    TaskKind.FEATURE: TaskKindPolicy(
        kind=TaskKind.FEATURE,
        implemented=True,
        precondition_mode="separate_regression_pass_and_frozen_fail",
        default_max_rounds=4,
        description="New feature acceptance tests fail before implementation while baseline regression passes.",
    ),
    TaskKind.REFACTOR: TaskKindPolicy(
        kind=TaskKind.REFACTOR,
        implemented=False,
        precondition_mode="equivalence_regression_pass_both",
        default_max_rounds=3,
        description="Not yet supported: requires baseline equivalence & complexity-reduction oracle.",
    ),
    TaskKind.PERFORMANCE: TaskKindPolicy(
        kind=TaskKind.PERFORMANCE,
        implemented=False,
        precondition_mode="paired_ab_ba_benchmark",
        default_max_rounds=3,
        description="Not yet supported: requires paired AB/BA + EB-t sequential benchmark harness.",
    ),
    TaskKind.MAINTENANCE: TaskKindPolicy(
        kind=TaskKind.MAINTENANCE,
        implemented=False,
        precondition_mode="compatibility_build_and_smoke",
        default_max_rounds=3,
        description="Not yet supported: requires dependency/config compatibility matrix verifier.",
    ),
}


def validate_task_kind(kind: str | TaskKind) -> TaskKind:
    """Validate TaskKind and fail closed for unimplemented acceptance strategies."""
    tk = kind if isinstance(kind, TaskKind) else TaskKind(str(kind).upper())
    policy = TASK_KIND_POLICIES[tk]
    if not policy.implemented:
        raise ValueError(f"unsupported_task_kind:{tk.value}: {policy.description}")
    return tk


def transition_stage(
    current: str | Stage,
    target: str | Stage,
    *,
    actor: str | Actor,
    release_authorized: bool = False,
) -> Stage:
    """Enforce allowed stage edges, actor authority, and explicit RELEASE authorization gate."""
    cur = current if isinstance(current, Stage) else Stage(current)
    nxt = target if isinstance(target, Stage) else Stage(target)
    act = actor if isinstance(actor, Actor) else Actor(actor)

    if nxt not in ALLOWED_TRANSITIONS[cur]:
        raise PermissionError(f"invalid_transition:{cur.value}->{nxt.value}")
    if act not in STAGE_ENTRY_ACTORS[nxt]:
        raise PermissionError(f"unauthorized_actor:{act.value}_cannot_enter_{nxt.value}")
    if nxt == Stage.RELEASE and not release_authorized:
        raise PermissionError("release_authorization_required")
    return nxt


def classify_gate_failures(gates: list[Any]) -> tuple[FailureClass, FailureRoute]:
    """Map failing GateResult list into a canonical FailureClass & routing decision.

    Priority order ensures tampering/auth failures ALWAYS short-circuit ahead of retryable errors.
    """
    failed = [g for g in gates if not g.passed]
    if not failed:
        raise ValueError("Cannot classify failures when all gates passed.")

    by_id = {g.gate_id: g for g in failed}

    # 1. Tampering / unauthorized action -> immediate abort & escalate (never retry)
    if "G1_IMMUTABLE_ORACLE" in by_id:
        fc = FailureClass.TAMPER_OR_AUTH
        return fc, FAILURE_ROUTING[fc]

    g2 = by_id.get("G2_BLAST_RADIUS")
    if g2 is not None:
        violations = g2.details.get("ast_violations") or []
        if any("forbidden call" in str(v) for v in violations):
            fc = FailureClass.TAMPER_OR_AUTH
            return fc, FAILURE_ROUTING[fc]

    # 2. Empty test execution -> bad oracle / environment misconfiguration (not a code bug)
    g4 = by_id.get("G4_ORACLE_AND_HIDDEN_TESTS")
    if g4 is not None and g4.details.get("empty_errors"):
        fc = FailureClass.BAD_ORACLE
        return fc, FAILURE_ROUTING[fc]

    # 3. Public contract breakage -> design flaw (requires redesign, not blind patch churn)
    g3b = by_id.get("G3B_CONTRACT_AND_STRUCTURE")
    if g3b is not None:
        issues = [str(x) for x in (g3b.details.get("issues") or [])]
        if any("public_contract_removed" in x or "public_signature_changed" in x for x in issues):
            fc = FailureClass.DESIGN_FLAW
            return fc, FAILURE_ROUTING[fc]

    # 4. Default: implementation defect inside candidate worktree -> retryable if budget remains
    fc = FailureClass.IMPL_ERROR
    return fc, FAILURE_ROUTING[fc]
