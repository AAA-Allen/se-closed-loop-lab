"""Unified closed-loop engine wired to the 8-stage lifecycle state machine.

Both `prepare_ticket/check_ticket` (Harness mode) and `run_closed_loop` (batch/stress mode)
share the EXACT same safety helpers:
  - verify_task_precondition()      (separate baseline regression vs frozen target test)
  - evaluate_round_with_routing()   (G1 short-circuit tamper abort + FailureClass routing)
  - integrate_verified_patch()      (base_sha drift check + verify on temp commit + atomic ff-merge)
"""

from __future__ import annotations

import json
import pathlib
import shutil
import sys
from dataclasses import asdict, dataclass, field
from typing import Any, Callable

from .artifacts import emit_oks_draft, write_escalation
from .compiler import TaskSpec, compile_task_spec
from .diagnoser import DiagnosisResult, diagnose_bundle
from .evidence import load_bundle_file
from .gates import (
    GateResult,
    ReviewerFn,
    gate1_immutable_oracle,
    gate2_blast_radius,
    gate3_static_hygiene,
    gate3b_contract_and_structure,
    gate4_oracle_and_hidden_tests,
    gate4b_diff_coverage,
    gate5_independent_audit,
    sanitize_feedback,
    snapshot_tree_hashes,
    verify_task_precondition,
    verify_tests_executed_nonzero,
)
from .git_ops import (
    cleanup_worktree,
    commit_on_worktree,
    create_worktree,
    ff_merge_branch,
    git,
    head_sha,
    is_clean,
)
from .lifecycle import (
    Actor,
    FailureClass,
    FailureRoute,
    Stage,
    TaskKind,
    classify_gate_failures,
    transition_stage,
    validate_task_kind,
)

META_DIRNAME = ".se-loop"
PatchProviderFn = Callable[[int, pathlib.Path, str], str]
FinalCheckFn = Callable[[str, pathlib.Path], GateResult]


@dataclass
class RoundRecord:
    round_idx: int
    patch_note: str
    gates: list[GateResult]
    all_passed: bool
    score: tuple[int, int]
    failure_class: str | None = None
    route_stage: str | None = None


@dataclass
class IntegrationResult:
    ok: bool
    reason: str
    base_sha: str
    main_sha_after: str
    final_sha: str | None = None
    crystallized_test_path: str | None = None
    failure_class: str | None = None
    details: dict[str, Any] = field(default_factory=dict)


@dataclass
class LoopResult:
    spec_id: str
    title: str
    status: str  # MERGED_AND_CRYSTALLIZED | ESCALATED_AND_ROLLED_BACK | ESCALATED_TAMPER_BLOCKED | REBASE_REQUIRED | INVALID_SPEC
    base_sha: str
    final_sha: str
    main_clean_after: bool
    crystallized_test_path: str | None
    rounds: list[RoundRecord]
    escalation_reason: str | None = None
    failure_class: str | None = None
    route_stage: str | None = None
    task_kind: str = TaskKind.BUGFIX.value


def workspace_paths(repo_path: pathlib.Path, base_dir: pathlib.Path | None = None) -> dict[str, pathlib.Path]:
    """Resolve state directories (default: <repo>/.se-loop, keeping everything local & inspectable)."""
    root = (base_dir or (repo_path.resolve() / META_DIRNAME)).resolve()
    return {
        "root": root,
        "config": root / "config.json",
        "judge": root / "judge",
        "tickets": root / "tickets",
        "drafts": root / "drafts",
        "escalations": root / "escalations",
        "worktrees": root / "worktrees",
    }


def init_workspace(repo_path: pathlib.Path, *, base_dir: pathlib.Path | None = None) -> dict[str, Any]:
    """Initialize .se-loop/ workspace directories and config (idempotent, ignores private state in Git)."""
    repo_path = repo_path.resolve()
    paths = workspace_paths(repo_path, base_dir)
    for key in ("root", "judge", "tickets", "drafts", "escalations", "worktrees"):
        paths[key].mkdir(parents=True, exist_ok=True)
    gi = paths["root"] / ".gitignore"
    if not gi.exists():
        gi.write_text("*\n", encoding="utf-8")
    cfg = {
        "schema_version": "se-loop-v2",
        "repo_name": repo_path.name,
        "supported_task_kinds": [TaskKind.BUGFIX.value, TaskKind.FEATURE.value],
        "max_rounds_default": 3,
        "max_nesting_depth": 4,
        "max_cyclomatic_proxy": 12,
        "require_nonzero_tests": True,
        "oks_promotion_mode": "mode_b_human_review_required",
    }
    if not paths["config"].exists():
        paths["config"].write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        created = True
    else:
        cfg = json.loads(paths["config"].read_text(encoding="utf-8"))
        created = False
    return {
        "status": "initialized" if created else "already_initialized",
        "repo_path": str(repo_path),
        "meta_dir": str(paths["root"]),
        "config": cfg,
    }


def evaluate_round_with_routing(
    python_bin: str,
    wt_path: pathlib.Path,
    spec_public: dict[str, Any],
    allowed_paths: list[str],
    max_changed_lines: int,
    forbidden_literals: list[str],
    frozen_manifest: dict[str, str],
    hidden_test_code: str | None,
    *,
    reviewer_fn: ReviewerFn | None = None,
    include_g3b: bool = True,
) -> tuple[bool, list[GateResult], FailureClass | None, FailureRoute | None]:
    """Run G1 first with immediate short-circuit on tamper/forbidden exec; otherwise run remaining gates."""
    g1 = gate1_immutable_oracle(wt_path, frozen_manifest)
    if not g1.passed:
        fc, route = classify_gate_failures([g1])
        return False, [g1], fc, route

    g2 = gate2_blast_radius(wt_path, allowed_paths, max_changed_lines, forbidden_literals)
    if not g2.passed and any("forbidden call" in str(v) for v in (g2.details.get("ast_violations") or [])):
        fc, route = classify_gate_failures([g2])
        return False, [g1, g2], fc, route

    g3 = gate3_static_hygiene(wt_path, allowed_paths)
    prior: list[GateResult] = [g1, g2, g3]
    if include_g3b:
        prior.append(gate3b_contract_and_structure(wt_path, allowed_paths))
    g4 = gate4_oracle_and_hidden_tests(python_bin, wt_path, hidden_test_code, require_nonzero=True)
    prior.append(g4)
    if g4.passed:
        g4b = gate4b_diff_coverage(python_bin, wt_path, allowed_paths, base_ref="HEAD", min_coverage=85)
        prior.append(g4b)
    g5 = gate5_independent_audit(spec_public, wt_path, allowed_paths, prior, reviewer_fn=reviewer_fn)
    all_gates = [*prior, g5]

    if all(g.passed for g in all_gates):
        return True, all_gates, None, None

    fc, route = classify_gate_failures(all_gates)
    return False, all_gates, fc, route


def integrate_verified_patch(
    python_bin: str,
    repo_path: pathlib.Path,
    wt_path: pathlib.Path,
    branch: str,
    base_sha: str,
    spec_id: str,
    title: str,
    frozen_filename: str,
    allowed_paths: list[str],
    gate_count: int,
    *,
    final_check_fn: FinalCheckFn | None = None,
) -> IntegrationResult:
    """Verify base_sha, verify final integration commit on temp branch, THEN atomically ff-merge."""
    current_main = head_sha(repo_path)
    if current_main != base_sha:
        cleanup_worktree(repo_path, wt_path, branch)
        return IntegrationResult(
            ok=False,
            reason=f"base_sha_drift:expected={base_sha[:7]},actual={current_main[:7]}",
            base_sha=base_sha,
            main_sha_after=current_main,
            failure_class=FailureClass.ENV_ERROR.value,
        )

    # Crystallize & commit on the TEMPORARY integration branch (never touches main yet!)
    frozen_dir = wt_path / "tests" / "frozen"
    frozen_file = frozen_dir / frozen_filename
    reg_rel = f"tests/regression/test_reg_{spec_id}.py"
    shutil.copy2(frozen_file, wt_path / reg_rel)
    shutil.rmtree(frozen_dir)
    commit_on_worktree(
        wt_path,
        [*allowed_paths, reg_rel],
        f"fix({spec_id}): {title} [verified {gate_count}/{gate_count} gates]",
    )

    # Run final regression check directly on the temporary integration commit BEFORE moving main!
    if final_check_fn is not None:
        final_gate = final_check_fn(python_bin, wt_path)
    else:
        final_gate = gate4_oracle_and_hidden_tests(python_bin, wt_path, None, require_nonzero=True)

    if not final_gate.passed:
        cleanup_worktree(repo_path, wt_path, branch)
        return IntegrationResult(
            ok=False,
            reason=f"integration_verification_failed:{final_gate.summary}",
            base_sha=base_sha,
            main_sha_after=head_sha(repo_path),
            failure_class=FailureClass.ENV_ERROR.value,
            details={"final_gate_summary": final_gate.summary},
        )

    # Final TOCTOU check on main HEAD immediately before atomic fast-forward merge
    current_main = head_sha(repo_path)
    if current_main != base_sha:
        cleanup_worktree(repo_path, wt_path, branch)
        return IntegrationResult(
            ok=False,
            reason=f"base_sha_drift_before_merge:expected={base_sha[:7]},actual={current_main[:7]}",
            base_sha=base_sha,
            main_sha_after=current_main,
            failure_class=FailureClass.ENV_ERROR.value,
        )

    final_sha = ff_merge_branch(repo_path, branch)
    cleanup_worktree(repo_path, wt_path, branch)
    return IntegrationResult(
        ok=True,
        reason="integrated_and_verified",
        base_sha=base_sha,
        main_sha_after=final_sha,
        final_sha=final_sha,
        crystallized_test_path=reg_rel,
    )


def _record_transition(state: dict[str, Any], target: Stage, actor: Actor, *, release_authorized: bool = False) -> None:
    cur = Stage(state["stage"])
    nxt = transition_stage(cur, target, actor=actor, release_authorized=release_authorized)
    state["stage"] = nxt.value
    state.setdefault("stage_history", []).append({"from": cur.value, "to": nxt.value, "actor": actor.value})


def prepare_ticket(
    bundle_path: pathlib.Path,
    spec_id: str,
    repo_path: pathlib.Path,
    *,
    max_rounds: int = 3,
    task_kind: str | TaskKind = TaskKind.BUGFIX,
    hmac_key: str | None = None,
    meta_dir: pathlib.Path | None = None,
    python_bin: str | None = None,
) -> dict[str, Any]:
    """Diagnose bundle and, ONLY when failed+localized, prepare an isolated worktree ticket."""
    tk = validate_task_kind(task_kind)
    python_bin = python_bin or sys.executable
    repo_path = repo_path.resolve()
    paths = workspace_paths(repo_path, meta_dir)
    init_workspace(repo_path, base_dir=paths["root"])

    bundle = load_bundle_file(bundle_path)
    diag: DiagnosisResult = diagnose_bundle(bundle, hmac_key=hmac_key)

    if diag.decision == "verified":
        return {"spec_id": spec_id, "action": "NO_OP_VERIFIED", "decision": diag.decision, "reason": diag.reason}

    if diag.decision != "failed" or diag.root_cause_status != "localized":
        esc = write_escalation(
            spec_id,
            {
                "spec_id": spec_id,
                "action": "ESCALATED_NO_PATCH",
                "decision": diag.decision,
                "reason": diag.reason,
                "root_cause_status": diag.root_cause_status,
                "failure_class": (
                    FailureClass.TAMPER_OR_AUTH.value
                    if diag.decision == "blocked"
                    else FailureClass.MISSING_EVIDENCE.value
                ),
                "event_id": diag.event_id,
                "evidence_sha256": diag.evidence_sha256,
                "worktree_created": False,
            },
            paths["escalations"],
        )
        return {
            "spec_id": spec_id,
            "action": "ESCALATED_NO_PATCH",
            "decision": diag.decision,
            "reason": diag.reason,
            "escalation_ticket": str(esc),
        }

    if not is_clean(repo_path):
        raise RuntimeError(f"Repository {repo_path} must be clean before prepare.")

    spec = compile_task_spec(spec_id, diag, max_rounds=max_rounds, task_kind=tk)
    base_sha = head_sha(repo_path)
    branch = f"loop/{spec_id}"
    wt_path = (paths["worktrees"] / spec_id).resolve()
    create_worktree(repo_path, wt_path, branch)

    frozen_dir = wt_path / "tests" / "frozen"
    frozen_dir.mkdir(parents=True, exist_ok=True)
    frozen_file = frozen_dir / spec.frozen_test_filename
    frozen_file.write_text(spec.frozen_test_code, encoding="utf-8")

    # Separate baseline regression check vs target frozen test check!
    pre_ok, pre_reason, pre_details = verify_task_precondition(
        python_bin, wt_path, spec.frozen_test_filename, task_kind=tk.value
    )
    if not pre_ok:
        cleanup_worktree(repo_path, wt_path, branch)
        esc = write_escalation(
            spec_id,
            {
                "spec_id": spec_id,
                "action": "INVALID_SPEC",
                "reason": pre_reason,
                "failure_class": FailureClass.BAD_ORACLE.value,
                "task_kind": tk.value,
                "precondition": pre_details,
                "event_id": diag.event_id,
                "evidence_sha256": diag.evidence_sha256,
                "worktree_created": False,
            },
            paths["escalations"],
        )
        raise RuntimeError(f"Invalid precondition ({pre_reason}); escalation saved at {esc}")

    frozen_manifest = snapshot_tree_hashes(wt_path, ["tests/frozen", "tests/regression"])
    top = diag.hypotheses[0]

    state: dict[str, Any] = {
        "spec_id": spec_id,
        "status": "OPEN",
        "stage": Stage.INTAKE.value,
        "stage_history": [],
        "task_kind": tk.value,
        "release_authorized": False,
        "title": spec.title,
        "repo_path": str(repo_path),
        "worktree_path": str(wt_path),
        "branch": branch,
        "base_sha": base_sha,
        "allowed_paths": list(spec.allowed_paths),
        "max_changed_lines": spec.max_changed_lines,
        "max_rounds": spec.max_rounds,
        "rounds_used": 0,
        "history": [],
        "precondition": pre_details,
        "frozen_test_filename": spec.frozen_test_filename,
        "frozen_manifest": frozen_manifest,
        "hidden_test_code": spec.hidden_test_code,
        "forbidden_literals": list(spec.forbidden_literals),
        "event_id": diag.event_id,
        "binding": diag.binding,
        "evidence_sha256": diag.evidence_sha256,
        "fault_class": top.fault_class,
        "blamed_service": top.blamed_service,
        "rationale": top.rationale,
        "violation_ids": [v.invariant_id for v in diag.violations],
    }
    _record_transition(state, Stage.DESIGN, Actor.CORE)
    _record_transition(state, Stage.CONTRACT, Actor.CORE)
    _record_transition(state, Stage.IMPLEMENT, Actor.CORE)

    (paths["judge"] / f"{spec_id}.json").write_text(
        json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )

    ticket = {
        "spec_id": spec_id,
        "action": "READY_FOR_HARNESS",
        "stage": state["stage"],
        "task_kind": tk.value,
        "worktree_path": str(wt_path),
        "allowed_paths": list(spec.allowed_paths),
        "max_changed_lines": spec.max_changed_lines,
        "max_rounds": spec.max_rounds,
        "visible_frozen_test": f"tests/frozen/{spec.frozen_test_filename}",
        "fault_class": top.fault_class,
        "semantic_objective": top.rationale,
        "evidence_anchors": list(top.evidence_anchors),
        "constraints": [
            "Only edit files listed in allowed_paths.",
            "Do NOT modify tests/frozen/ or tests/regression/.",
            "Do NOT hardcode counterexample event/order IDs.",
            "Preserve public method/function signatures and keep control-flow shallow.",
            f"When finished, call se_loop_check or run: se-loop check --spec-id {spec_id}",
        ],
    }
    ticket_path = paths["tickets"] / f"ticket-{spec_id}.json"
    ticket_path.write_text(json.dumps(ticket, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    ticket["ticket_path"] = str(ticket_path)
    return ticket


def check_ticket(
    spec_id: str,
    repo_path: pathlib.Path,
    *,
    meta_dir: pathlib.Path | None = None,
    python_bin: str | None = None,
    reviewer_fn: ReviewerFn | None = None,
    final_check_fn: FinalCheckFn | None = None,
) -> dict[str, Any]:
    """Run lifecycle-routed 6-gate verification; idempotent on closed tickets."""
    python_bin = python_bin or sys.executable
    repo_path = repo_path.resolve()
    paths = workspace_paths(repo_path, meta_dir)
    state_path = paths["judge"] / f"{spec_id}.json"
    if not state_path.exists():
        raise FileNotFoundError(f"Unknown spec_id: {spec_id}")

    state = json.loads(state_path.read_text(encoding="utf-8"))
    if state["status"] != "OPEN":
        return {
            "spec_id": spec_id,
            "status": state["status"],
            "stage": state.get("stage"),
            "final_sha": state["final_sha"][:7] if state.get("final_sha") else None,
            "message": "Ticket already closed (idempotent no-op).",
        }

    wt_path = pathlib.Path(state["worktree_path"])
    branch = state["branch"]
    allowed_paths = list(state["allowed_paths"])
    round_idx = int(state["rounds_used"]) + 1

    # Explicit state machine transition IMPLEMENT -> VERIFY
    _record_transition(state, Stage.VERIFY, Actor.CORE)

    spec_public = {
        "spec_id": spec_id,
        "title": state["title"],
        "allowed_paths": allowed_paths,
        "max_changed_lines": state["max_changed_lines"],
    }
    all_passed, gates, failure_class, route = evaluate_round_with_routing(
        python_bin,
        wt_path,
        spec_public,
        allowed_paths,
        state["max_changed_lines"],
        state["forbidden_literals"],
        state["frozen_manifest"],
        state["hidden_test_code"],
        reviewer_fn=reviewer_fn,
        include_g3b=True,
    )

    state["rounds_used"] = round_idx
    state["history"].append(
        {
            "round": round_idx,
            "all_passed": all_passed,
            "failure_class": failure_class.value if failure_class else None,
            "route_stage": route.target_stage.value if (route and route.target_stage) else None,
            "gates": [{"gate_id": g.gate_id, "passed": g.passed, "summary": g.summary} for g in gates],
        }
    )

    if all_passed:
        integ = integrate_verified_patch(
            python_bin,
            repo_path,
            wt_path,
            branch,
            state["base_sha"],
            spec_id,
            state["title"],
            state["frozen_test_filename"],
            allowed_paths,
            len(gates),
            final_check_fn=final_check_fn,
        )
        if not integ.ok:
            status_val = "REBASE_REQUIRED" if "base_sha_drift" in integ.reason else "ESCALATED_INTEGRATION_FAILED"
            esc = write_escalation(
                spec_id,
                {
                    "spec_id": spec_id,
                    "action": status_val,
                    "reason": integ.reason,
                    "failure_class": integ.failure_class,
                    "base_sha": integ.base_sha,
                    "main_sha_after": integ.main_sha_after,
                    "main_clean_after": is_clean(repo_path),
                    "details": integ.details,
                    "event_id": state["event_id"],
                    "evidence_sha256": state["evidence_sha256"],
                },
                paths["escalations"],
            )
            state["status"] = status_val
            state["escalation_ticket"] = str(esc)
            state_path.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            return {
                "spec_id": spec_id,
                "status": status_val,
                "stage": state["stage"],
                "reason": integ.reason,
                "base_sha": integ.base_sha[:7],
                "main_sha_after": integ.main_sha_after[:7],
                "escalation_ticket": str(esc),
            }

        draft_path = emit_oks_draft(
            spec_id=spec_id,
            repo_name=repo_path.name,
            event_id=state["event_id"],
            evidence_sha256=state["evidence_sha256"],
            binding=state["binding"],
            fault_class=state["fault_class"],
            blamed_service=state["blamed_service"],
            allowed_paths=allowed_paths,
            rationale=state["rationale"],
            violation_ids=state["violation_ids"],
            base_sha=state["base_sha"],
            final_sha=integ.final_sha or "",
            rounds_count=round_idx,
            crystallized_test_path=integ.crystallized_test_path or "",
            drafts_dir=paths["drafts"],
        )
        # Note: remains at Stage.VERIFY (local merged); crossing into Stage.RELEASE requires explicit auth!
        state["status"] = "MERGED_AND_CRYSTALLIZED"
        state["final_sha"] = integ.final_sha
        state["crystallized_test"] = integ.crystallized_test_path
        state["oks_draft_path"] = str(draft_path)
        state_path.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return {
            "spec_id": spec_id,
            "status": "MERGED_AND_CRYSTALLIZED",
            "stage": state["stage"],
            "release_authorized": state["release_authorized"],
            "round": round_idx,
            "final_sha": (integ.final_sha or "")[:7],
            "crystallized_test": integ.crystallized_test_path,
            "oks_draft_path": str(draft_path),
            "gates": {g.gate_id: "PASS" for g in gates},
        }

    assert failure_class is not None and route is not None
    feedback = sanitize_feedback(gates)

    # Immediate escalation on tamper/auth, design flaw, bad oracle, OR exhausted retry budget!
    must_escalate = route.immediate_escalate or (not route.allow_retry) or (round_idx >= int(state["max_rounds"]))
    if must_escalate:
        cleanup_worktree(repo_path, wt_path, branch)
        clean_after = is_clean(repo_path)
        status_val = (
            "ESCALATED_TAMPER_BLOCKED"
            if failure_class == FailureClass.TAMPER_OR_AUTH
            else "ESCALATED_AND_ROLLED_BACK"
        )
        if route.target_stage is not None:
            _record_transition(state, route.target_stage, Actor.CORE)
        esc = write_escalation(
            spec_id,
            {
                "spec_id": spec_id,
                "action": status_val,
                "failure_class": failure_class.value,
                "route_stage": route.target_stage.value if route.target_stage else None,
                "route_action": route.default_action,
                "round": round_idx,
                "max_rounds": state["max_rounds"],
                "main_clean_after": clean_after,
                "semantic_failures": feedback,
                "event_id": state["event_id"],
                "evidence_sha256": state["evidence_sha256"],
            },
            paths["escalations"],
        )
        state["status"] = status_val
        state["failure_class"] = failure_class.value
        state["escalation_ticket"] = str(esc)
        state_path.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return {
            "spec_id": spec_id,
            "status": status_val,
            "stage": state["stage"],
            "failure_class": failure_class.value,
            "route_stage": route.target_stage.value if route.target_stage else None,
            "round": round_idx,
            "main_clean_after": clean_after,
            "escalation_ticket": str(esc),
            "semantic_feedback": feedback,
        }

    # Retryable implementation error: route VERIFY -> IMPLEMENT and persist consumed round immediately!
    _record_transition(state, Stage.IMPLEMENT, Actor.CORE)
    state_path.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return {
        "spec_id": spec_id,
        "status": "RETRY_REQUIRED",
        "stage": state["stage"],
        "failure_class": failure_class.value,
        "route_stage": route.target_stage.value if route.target_stage else None,
        "round": round_idx,
        "rounds_remaining": int(state["max_rounds"]) - round_idx,
        "gates": {g.gate_id: ("PASS" if g.passed else "FAIL") for g in gates},
        "semantic_feedback": feedback,
    }


def authorize_release(
    spec_id: str,
    repo_path: pathlib.Path,
    *,
    actor: str | Actor,
    authorized: bool,
    meta_dir: pathlib.Path | None = None,
) -> dict[str, Any]:
    """Explicitly guard crossing from Stage.VERIFY into Stage.RELEASE."""
    paths = workspace_paths(repo_path.resolve(), meta_dir)
    state_path = paths["judge"] / f"{spec_id}.json"
    if not state_path.exists():
        raise FileNotFoundError(f"Unknown spec_id: {spec_id}")
    state = json.loads(state_path.read_text(encoding="utf-8"))
    if state["status"] != "MERGED_AND_CRYSTALLIZED":
        raise PermissionError(f"cannot_release_status:{state['status']}")
    _record_transition(state, Stage.RELEASE, Actor(actor) if not isinstance(actor, Actor) else actor, release_authorized=authorized)
    state["release_authorized"] = True
    state["status"] = "RELEASE_AUTHORIZED"
    state_path.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return {"spec_id": spec_id, "status": state["status"], "stage": state["stage"], "release_authorized": True}


def list_tickets(
    repo_path: pathlib.Path,
    *,
    spec_id: str | None = None,
    meta_dir: pathlib.Path | None = None,
) -> dict[str, Any]:
    paths = workspace_paths(repo_path.resolve(), meta_dir)
    judge_dir = paths["judge"]
    if not judge_dir.exists():
        return {"tickets": [], "escalations": []}
    files = [judge_dir / f"{spec_id}.json"] if spec_id else sorted(judge_dir.glob("*.json"))
    tickets = []
    for p in files:
        if not p.exists():
            continue
        s = json.loads(p.read_text(encoding="utf-8"))
        tickets.append(
            {
                "spec_id": s["spec_id"],
                "status": s["status"],
                "stage": s.get("stage"),
                "task_kind": s.get("task_kind"),
                "rounds_used": s["rounds_used"],
                "max_rounds": s["max_rounds"],
                "release_authorized": s.get("release_authorized", False),
                "failure_class": s.get("failure_class"),
                "fault_class": s.get("fault_class"),
                "crystallized_test": s.get("crystallized_test"),
                "oks_draft_path": s.get("oks_draft_path"),
            }
        )
    esc_files = sorted(p.name for p in paths["escalations"].glob("*.json")) if paths["escalations"].exists() else []
    return {"tickets": tickets, "escalations": esc_files}


def run_closed_loop(
    repo_path: pathlib.Path,
    spec: TaskSpec,
    patch_provider: PatchProviderFn,
    *,
    python_bin: str | None = None,
    worktree_root: pathlib.Path | None = None,
    reviewer_fn: ReviewerFn | None = None,
    final_check_fn: FinalCheckFn | None = None,
    include_g3b: bool = True,
) -> LoopResult:
    """Automated closed-loop runner sharing the EXACT same precondition/routing/integration guards."""
    tk = validate_task_kind(spec.task_kind)
    python_bin = python_bin or sys.executable
    repo_path = repo_path.resolve()
    if not is_clean(repo_path):
        raise RuntimeError(f"Target repo {repo_path} must be clean before starting loop.")

    wt_root = (worktree_root or (repo_path / META_DIRNAME / "worktrees")).resolve()
    base_sha = head_sha(repo_path)
    branch = f"loop/{spec.spec_id}"
    wt_path = wt_root / spec.spec_id
    create_worktree(repo_path, wt_path, branch)

    rounds: list[RoundRecord] = []
    try:
        frozen_dir = wt_path / "tests" / "frozen"
        frozen_dir.mkdir(parents=True, exist_ok=True)
        frozen_file = frozen_dir / spec.frozen_test_filename
        frozen_file.write_text(spec.frozen_test_code, encoding="utf-8")

        pre_ok, pre_reason, _ = verify_task_precondition(
            python_bin, wt_path, spec.frozen_test_filename, task_kind=tk.value
        )
        if not pre_ok:
            cleanup_worktree(repo_path, wt_path, branch)
            return LoopResult(
                spec_id=spec.spec_id,
                title=spec.title,
                status="INVALID_SPEC",
                base_sha=base_sha,
                final_sha=head_sha(repo_path),
                main_clean_after=is_clean(repo_path),
                crystallized_test_path=None,
                rounds=[],
                escalation_reason=f"Precondition violated: {pre_reason}",
                failure_class=FailureClass.BAD_ORACLE.value,
                route_stage=Stage.CONTRACT.value,
                task_kind=tk.value,
            )

        frozen_manifest = snapshot_tree_hashes(wt_path, ["tests/frozen", "tests/regression"])
        spec_public = {
            "spec_id": spec.spec_id,
            "title": spec.title,
            "allowed_paths": spec.allowed_paths,
            "max_changed_lines": spec.max_changed_lines,
        }
        feedback = "Initial baseline check failed on isolated frozen target test."
        best_score = (-1, -1)
        stagnant = 0
        escalation_reason = None
        final_fc: FailureClass | None = None
        final_route_stage: str | None = None
        terminal_status = "ESCALATED_AND_ROLLED_BACK"

        for r_idx in range(1, spec.max_rounds + 1):
            git(wt_path, "checkout", "--", ".")
            git(wt_path, "clean", "-fd", "--exclude=tests/frozen")
            frozen_file.write_text(spec.frozen_test_code, encoding="utf-8")

            patch_note = patch_provider(r_idx, wt_path, feedback)
            all_passed, gates, fc, route = evaluate_round_with_routing(
                python_bin,
                wt_path,
                spec_public,
                spec.allowed_paths,
                spec.max_changed_lines,
                spec.forbidden_literals,
                frozen_manifest,
                spec.hidden_test_code,
                reviewer_fn=reviewer_fn,
                include_g3b=include_g3b,
            )
            g4 = next((g for g in gates if g.gate_id == "G4_ORACLE_AND_HIDDEN_TESTS"), None)
            score = (
                sum(1 for g in gates if g.passed),
                (g4.details.get("visible_passed", 0) + g4.details.get("hidden_passed", 0)) if g4 else 0,
            )
            rounds.append(
                RoundRecord(
                    r_idx,
                    patch_note,
                    gates,
                    all_passed,
                    score,
                    failure_class=fc.value if fc else None,
                    route_stage=route.target_stage.value if (route and route.target_stage) else None,
                )
            )

            if all_passed:
                integ = integrate_verified_patch(
                    python_bin,
                    repo_path,
                    wt_path,
                    branch,
                    base_sha,
                    spec.spec_id,
                    spec.title,
                    spec.frozen_test_filename,
                    spec.allowed_paths,
                    len(gates),
                    final_check_fn=final_check_fn,
                )
                if not integ.ok:
                    return LoopResult(
                        spec_id=spec.spec_id,
                        title=spec.title,
                        status="REBASE_REQUIRED" if "base_sha_drift" in integ.reason else "ESCALATED_AND_ROLLED_BACK",
                        base_sha=base_sha,
                        final_sha=integ.main_sha_after,
                        main_clean_after=is_clean(repo_path),
                        crystallized_test_path=None,
                        rounds=rounds,
                        escalation_reason=integ.reason,
                        failure_class=integ.failure_class,
                        task_kind=tk.value,
                    )
                return LoopResult(
                    spec_id=spec.spec_id,
                    title=spec.title,
                    status="MERGED_AND_CRYSTALLIZED",
                    base_sha=base_sha,
                    final_sha=integ.final_sha or base_sha,
                    main_clean_after=is_clean(repo_path),
                    crystallized_test_path=integ.crystallized_test_path,
                    rounds=rounds,
                    task_kind=tk.value,
                )

            assert fc is not None and route is not None
            final_fc = fc
            final_route_stage = route.target_stage.value if route.target_stage else None

            if route.immediate_escalate or not route.allow_retry:
                terminal_status = (
                    "ESCALATED_TAMPER_BLOCKED"
                    if fc == FailureClass.TAMPER_OR_AUTH
                    else "ESCALATED_AND_ROLLED_BACK"
                )
                escalation_reason = (
                    f"Immediate escalation on {fc.value} at round {r_idx}/{spec.max_rounds}: "
                    f"{gates[-1].summary}"
                )
                break

            if score > best_score:
                best_score = score
                stagnant = 0
            else:
                stagnant += 1

            feedback = json.dumps(sanitize_feedback(gates), ensure_ascii=False)
            if stagnant >= 2:
                escalation_reason = (
                    f"Stopped early at round {r_idx}/{spec.max_rounds}: "
                    f"zero net gate progress across consecutive rounds (best_score={best_score})."
                )
                break

        if escalation_reason is None:
            failed_last = [g.gate_id for g in rounds[-1].gates if not g.passed]
            escalation_reason = (
                f"Budget exhausted after {len(rounds)}/{spec.max_rounds} rounds; "
                f"failing gates on final round: {failed_last}."
            )
        cleanup_worktree(repo_path, wt_path, branch)
        return LoopResult(
            spec_id=spec.spec_id,
            title=spec.title,
            status=terminal_status,
            base_sha=base_sha,
            final_sha=head_sha(repo_path),
            main_clean_after=is_clean(repo_path),
            crystallized_test_path=None,
            rounds=rounds,
            escalation_reason=escalation_reason,
            failure_class=final_fc.value if final_fc else None,
            route_stage=final_route_stage,
            task_kind=tk.value,
        )
    except Exception:
        cleanup_worktree(repo_path, wt_path, branch)
        raise


def result_to_dict(res: LoopResult) -> dict[str, Any]:
    return asdict(res)
