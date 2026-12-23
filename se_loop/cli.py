"""Unified OKS-style CLI for se-loop."""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys

from . import __version__
from .diagnoser import diagnose_bundle
from .engine import check_ticket, init_workspace, list_tickets, prepare_ticket
from .evidence import load_bundle_file
from .evidence_planner import (
    format_plan_text,
    load_evidence_input,
    load_git_change_set,
    parse_diff_changeset,
    plan_evidence_for_changeset,
)
from .evidence_runner import run_unit_regression_evidence
from .installer import install_host_adapter
from .policy_gate import (
    ENV_HMAC_KEY,
    PolicyError,
    evaluate_policy_gate,
    execute_policy_obligation,
    load_policy,
    render_gate_markdown,
    select_required_obligations,
)
from .mcp_wiring import (
    WiringRuntimeError,
    audit_mcp_wiring,
    format_report_github,
    format_report_text,
    load_tools_json,
    probe_mcp_http_tools,
    probe_mcp_stdio_tools,
    write_contract_snapshot,
)


def _meta_opt(raw: str | None) -> pathlib.Path | None:
    return pathlib.Path(raw).resolve() if raw else None


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="se-loop",
        description="Zero-API closed-loop engineering primitive for Agent Harnesses.",
    )
    parser.add_argument("--version", action="version", version=f"se-loop {__version__}")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_init = sub.add_parser("init", help="Initialize .se-loop/ workspace inside a target repo")
    p_init.add_argument("--repo", default=".", type=pathlib.Path)
    p_init.add_argument("--meta-dir", default=None)

    p_diag = sub.add_parser("diagnose", help="Read-only diagnosis of an EvidenceBundle JSON")
    p_diag.add_argument("--bundle", required=True, type=pathlib.Path)

    p_prep = sub.add_parser("prepare", help="Diagnose bundle and prepare isolated worktree ticket")
    p_prep.add_argument("--bundle", required=True, type=pathlib.Path)
    p_prep.add_argument("--spec-id", required=True)
    p_prep.add_argument("--repo", default=".", type=pathlib.Path)
    p_prep.add_argument("--max-rounds", default=3, type=int)
    p_prep.add_argument("--meta-dir", default=None)

    p_chk = sub.add_parser("check", help="Run 6 hardened gates (G1-G5 + G3B) on a ticket")
    p_chk.add_argument("--spec-id", required=True)
    p_chk.add_argument("--repo", default=".", type=pathlib.Path)
    p_chk.add_argument("--meta-dir", default=None)

    p_st = sub.add_parser("status", help="List tickets and escalation records")
    p_st.add_argument("--spec-id", default=None)
    p_st.add_argument("--repo", default=".", type=pathlib.Path)
    p_st.add_argument("--meta-dir", default=None)

    p_inst = sub.add_parser("install", help="Install minimal Skill + MCP snippet for an Agent host")
    p_inst.add_argument("--editor", required=True, choices=["codex", "antigravity", "claude"])
    p_inst.add_argument("--target", default=".", type=pathlib.Path)

    p_wire = sub.add_parser(
        "mcp-wiring",
        help="Language-agnostic 3-way MCP parity check (live tools/list vs host allowlist vs contract)",
    )
    p_wire.add_argument("--server", default=None, help="MCP server key inside host config TOML/JSON")
    p_wire.add_argument("--host", action="append", default=[], type=pathlib.Path, help="Host config file (TOML/JSON)")
    p_wire.add_argument("--contract", default=None, type=pathlib.Path, help="Frozen contract snapshot JSON")
    p_wire.add_argument("--live-json", default=None, type=pathlib.Path, help="Offline tools/list JSON instead of spawning")
    p_wire.add_argument("--url", default=None, help="Streamable HTTP MCP endpoint URL (http:// or https://)")
    p_wire.add_argument("--header", action="append", default=[], help="Extra HTTP header as 'Name: Value' (repeatable)")
    p_wire.add_argument("--write-snapshot", default=None, type=pathlib.Path, help="Write normalized live snapshot JSON")
    p_wire.add_argument("--cwd", default=None, type=pathlib.Path, help="Working directory for live MCP server")
    p_wire.add_argument("--timeout", default=15.0, type=float, help="Per-request RPC timeout in seconds")
    p_wire.add_argument("--strict", action="store_true", help="Escalate missing host server declarations to errors")
    p_wire.add_argument("--format", default="json", choices=["json", "text", "github"])
    p_wire.add_argument("command", nargs=argparse.REMAINDER, help="Live MCP server command after `--`")

    p_plan = sub.add_parser(
        "plan-evidence",
        help="Deterministically derive required verification obligations, VOI order, and STOP/CONTINUE/ABSTAIN decision",
    )
    p_plan.add_argument("--diff-file", default=None, type=pathlib.Path, help="Unified diff file")
    p_plan.add_argument("--git-range", default=None, help="Git diff range (e.g. HEAD~1..HEAD or 70d1d02..bc4a7a3)")
    p_plan.add_argument("--worktree", action="store_true", help="Inspect uncommitted changes + untracked files against HEAD")
    p_plan.add_argument("--repo", default=".", type=pathlib.Path, help="Git repo path when using --git-range/--worktree")
    p_plan.add_argument("--evidence", default=None, type=pathlib.Path, help="JSON receipt (or list of receipts) bound to candidate_digest")
    p_plan.add_argument("--format", default="json", choices=["json", "text"])
    p_plan.add_argument("--fail-on-missing", action="store_true", help="Exit 1 when decision is CONTINUE_VERIFY or ABSTAIN_*")

    p_ver = sub.add_parser(
        "verify-evidence",
        help="Run EV_UNIT_REGRESSION and emit a tamper-evident, candidate-bound receipt.json",
    )
    p_ver.add_argument("--repo", default=".", type=pathlib.Path, help="Target git repo path")
    p_ver.add_argument("--git-range", default=None, help="Bind receipt to git diff range")
    p_ver.add_argument("--worktree", action="store_true", help="Bind receipt to uncommitted worktree + untracked files vs HEAD")
    p_ver.add_argument("--output", required=True, type=pathlib.Path, help="Path to write signed receipt.json")
    p_ver.add_argument("--timeout", default=180.0, type=float, help="Test runner timeout in seconds")
    p_ver.add_argument("command", nargs=argparse.REMAINDER, help="Test command after `--`")

    p_gate = sub.add_parser(
        "gate",
        help="Lean 3-part PR Evidence Gate (protected policy x bound execution x readable summary)",
    )
    gate_sub = p_gate.add_subparsers(dest="gate_cmd", required=True)

    p_grun = gate_sub.add_parser("run", help="Run a pre-registered policy obligation (no arbitrary command)")
    p_grun.add_argument("--policy", default="evidence-policy.json", type=pathlib.Path)
    p_grun.add_argument("--repo", default=".", type=pathlib.Path)
    p_grun.add_argument("--obligation", required=True, help="Obligation ID from policy JSON")
    p_grun.add_argument("--expect-sha", default=None, help="Refuse unless repo HEAD resolves to this SHA")
    p_grun.add_argument("--allow-dirty", action="store_true", help="Explicitly allow running on dirty worktree")
    p_grun.add_argument("--output", required=True, type=pathlib.Path, help="Write signed receipt JSON")

    p_gchk = gate_sub.add_parser("check", help="Evaluate required policy obligations against receipts")
    p_gchk.add_argument("--policy", default="evidence-policy.json", type=pathlib.Path)
    p_gchk.add_argument("--repo", default=".", type=pathlib.Path)
    p_gchk.add_argument("--base-ref", default=None, help="Diff base ref against HEAD to select triggered obligations")
    p_gchk.add_argument("--expect-sha", default=None)
    p_gchk.add_argument("--allow-dirty", action="store_true")
    p_gchk.add_argument("--receipts-dir", default=None, type=pathlib.Path, help="Directory of *.json receipts")
    p_gchk.add_argument("--require-signature", action="store_true", help=f"Require valid HMAC via {ENV_HMAC_KEY}")
    p_gchk.add_argument("--format", default="markdown", choices=["markdown", "json"])
    p_gchk.add_argument("--summary-file", default=None, type=pathlib.Path, help="Also append Markdown table to file (e.g. $GITHUB_STEP_SUMMARY)")

    p_gauto = gate_sub.add_parser("run-all", help="Execute all triggered policy obligations and render gate summary")
    p_gauto.add_argument("--policy", default="evidence-policy.json", type=pathlib.Path)
    p_gauto.add_argument("--repo", default=".", type=pathlib.Path)
    p_gauto.add_argument("--base-ref", default=None)
    p_gauto.add_argument("--expect-sha", default=None)
    p_gauto.add_argument("--allow-dirty", action="store_true")
    p_gauto.add_argument("--receipts-dir", required=True, type=pathlib.Path)
    p_gauto.add_argument("--require-signature", action="store_true")
    p_gauto.add_argument("--format", default="markdown", choices=["markdown", "json"])
    p_gauto.add_argument("--summary-file", default=None, type=pathlib.Path)

    args = parser.parse_args(argv)
    hmac_key = os.getenv("DIST_EVIDENCE_HMAC_KEY") or None

    if args.cmd == "init":
        out = init_workspace(args.repo, base_dir=_meta_opt(args.meta_dir))
    elif args.cmd == "diagnose":
        diag = diagnose_bundle(load_bundle_file(args.bundle), hmac_key=hmac_key)
        out = {
            "event_id": diag.event_id,
            "decision": diag.decision,
            "reason": diag.reason,
            "root_cause_status": diag.root_cause_status,
            "blamed_files": diag.hypotheses[0].blamed_files if diag.hypotheses else [],
            "violations": [v.invariant_id for v in diag.violations],
        }
    elif args.cmd == "prepare":
        out = prepare_ticket(
            args.bundle,
            args.spec_id,
            args.repo,
            max_rounds=args.max_rounds,
            hmac_key=hmac_key,
            meta_dir=_meta_opt(args.meta_dir),
        )
    elif args.cmd == "check":
        out = check_ticket(args.spec_id, args.repo, meta_dir=_meta_opt(args.meta_dir))
    elif args.cmd == "status":
        out = list_tickets(args.repo, spec_id=args.spec_id, meta_dir=_meta_opt(args.meta_dir))
    elif args.cmd == "mcp-wiring":
        raw_cmd = list(args.command or [])
        if raw_cmd and raw_cmd[0] == "--":
            raw_cmd = raw_cmd[1:]
        try:
            if args.live_json is not None:
                live_tools = load_tools_json(args.live_json)
            elif args.url is not None:
                hdrs: dict[str, str] = {}
                for raw_h in args.header:
                    if ":" not in raw_h:
                        raise WiringRuntimeError(f"Invalid --header value (expected 'Name: Value'): {raw_h!r}")
                    k, v = raw_h.split(":", 1)
                    hdrs[k.strip()] = v.strip()
                live_tools = probe_mcp_http_tools(args.url, headers=hdrs, timeout=args.timeout)
            elif raw_cmd:
                live_tools = probe_mcp_stdio_tools(raw_cmd, cwd=args.cwd, timeout=args.timeout)
            else:
                raise WiringRuntimeError("Provide --live-json <file>, --url <endpoint>, or a server command after `--`")
            if args.write_snapshot is not None:
                write_contract_snapshot(args.write_snapshot, live_tools, server_name=args.server)
            report = audit_mcp_wiring(
                live_tools,
                host_configs=args.host,
                server_name=args.server,
                contract_path=args.contract,
                strict=args.strict,
            )
        except WiringRuntimeError as exc:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
            raise SystemExit(2) from exc

        if args.format == "text":
            print(format_report_text(report))
        elif args.format == "github":
            print(format_report_github(report))
        else:
            print(json.dumps(report.to_dict(), indent=2, ensure_ascii=False))
        raise SystemExit(0 if report.ok else 1)
    elif args.cmd == "plan-evidence":
        try:
            if args.diff_file is not None:
                cs = parse_diff_changeset(args.diff_file.read_text(encoding="utf-8-sig"))
            elif args.worktree or args.git_range is not None:
                cs = load_git_change_set(args.repo, git_range=args.git_range, worktree=args.worktree)
            else:
                raise ValueError("Provide --diff-file <path>, --git-range <A..B>, or --worktree")
            ev_input = load_evidence_input(args.evidence) if args.evidence is not None else None
            plan = plan_evidence_for_changeset(cs, evidence_input=ev_input)
        except Exception as exc:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
            raise SystemExit(2) from exc
        if args.format == "text":
            print(format_plan_text(plan))
        else:
            print(json.dumps(plan.to_dict(), indent=2, ensure_ascii=False))
        if args.fail_on_missing and plan.decision not in ("STOP_NO_ACTION", "STOP_VERIFIED"):
            raise SystemExit(1)
        raise SystemExit(0)
    elif args.cmd == "verify-evidence":
        raw_cmd = list(args.command or [])
        if raw_cmd and raw_cmd[0] == "--":
            raw_cmd = raw_cmd[1:]
        try:
            if not (args.worktree or args.git_range):
                raise ValueError("Provide either --worktree or --git-range <A..B>")
            receipt = run_unit_regression_evidence(
                args.repo,
                raw_cmd,
                git_range=args.git_range,
                worktree=args.worktree,
                output_path=args.output,
                timeout=args.timeout,
            )
        except Exception as exc:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
            raise SystemExit(2) from exc
        print(json.dumps(receipt, indent=2, ensure_ascii=False))
        raise SystemExit(0 if receipt["passed"] else 1)
    elif args.cmd == "gate":
        gate_hmac = os.getenv(ENV_HMAC_KEY) or None
        try:
            policy = load_policy(args.policy)
            if args.gate_cmd == "run":
                rec = execute_policy_obligation(
                    args.repo,
                    policy,
                    args.obligation,
                    expect_sha=args.expect_sha,
                    allow_dirty=args.allow_dirty,
                    hmac_key=gate_hmac,
                )
                args.output.parent.mkdir(parents=True, exist_ok=True)
                args.output.write_text(json.dumps(rec, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
                print(json.dumps(rec, indent=2, ensure_ascii=False))
                raise SystemExit(0 if rec["passed"] else 1)

            if args.gate_cmd == "run-all":
                args.receipts_dir.mkdir(parents=True, exist_ok=True)
                pre = evaluate_policy_gate(
                    args.repo,
                    policy,
                    base_ref=args.base_ref,
                    expect_sha=args.expect_sha,
                    allow_dirty=args.allow_dirty,
                    hmac_key=gate_hmac,
                    require_signature=False,
                )
                target_obs = select_required_obligations(policy, pre["changed_paths"])
                for ob in target_obs:
                    rec = execute_policy_obligation(
                        args.repo,
                        policy,
                        ob.obligation_id,
                        expect_sha=args.expect_sha,
                        allow_dirty=args.allow_dirty,
                        hmac_key=gate_hmac,
                    )
                    (args.receipts_dir / f"{ob.obligation_id}.json").write_text(
                        json.dumps(rec, indent=2, ensure_ascii=False) + "\n",
                        encoding="utf-8",
                    )

            loaded_receipts: list[dict] = []
            if args.receipts_dir and args.receipts_dir.exists():
                for fp in sorted(args.receipts_dir.glob("*.json")):
                    loaded_receipts.append(json.loads(fp.read_text(encoding="utf-8-sig")))
            result = evaluate_policy_gate(
                args.repo,
                policy,
                base_ref=args.base_ref,
                receipts=loaded_receipts,
                expect_sha=args.expect_sha,
                allow_dirty=args.allow_dirty,
                hmac_key=gate_hmac,
                require_signature=args.require_signature,
            )
        except (PolicyError, OSError, ValueError) as exc:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
            raise SystemExit(2) from exc

        md = render_gate_markdown(result)
        if args.summary_file is not None:
            args.summary_file.parent.mkdir(parents=True, exist_ok=True)
            with args.summary_file.open("a", encoding="utf-8") as fh:
                fh.write(md + "\n")
        if args.format == "json":
            print(json.dumps(result, indent=2, ensure_ascii=False))
        else:
            print(md, end="")
        raise SystemExit(0 if result["ok"] else 1)
    else:
        out = install_host_adapter(args.editor, args.target)

    print(json.dumps(out, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
