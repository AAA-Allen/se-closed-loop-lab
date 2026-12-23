---
name: se-loop
description: Zero-API closed-loop software engineering primitive. Use when diagnosing distributed data consistency anomalies, claiming an isolated worktree repair ticket, or running G1-G5 + G3B verification gates before merging.
---

# se-loop (Minimal Entry Contract)

You are the **executor** (Codex / Antigravity / Claude Code). `se-loop` is the **independent judge & memory emitter**.

## Tools (MCP stdio or CLI)

- `se_loop_status` / `se-loop status`: inspect open tickets & escalations.
- `se_loop_diagnose` / `se-loop diagnose --bundle <json>`: read-only integrity check + causal blame.
- `se_loop_prepare` / `se-loop prepare --bundle <json> --spec-id <id>`: creates an isolated `git worktree` **only** if `decision == "failed"` and `root_cause_status == "localized"`.
- `se_loop_check` / `se-loop check --spec-id <id>`: runs `G1`, `G2`, `G3`, `G3B`, `G4` (+ non-empty test check), and `G5` (zero author commentary).

## Hard Rules

1. Never edit code when `decision` is `verified`, `manual`, or `blocked`.
2. Work **only** inside `ticket.worktree_path` and edit **only** `ticket.allowed_paths`.
3. Never modify `tests/frozen/` or `tests/regression/`, and never hardcode counterexample IDs.
4. Preserve public API signatures and keep nesting/branch complexity shallow (`G3B`).
5. On `RETRY_REQUIRED`, use `semantic_feedback` only to decide *what* defect to fix, then re-read the current clean `worktree` files directly (do not anchor on stale line numbers from earlier rounds).
6. Never promote `drafts/` into `wiki/` automatically — OKS promotion requires human Mode-B review.
