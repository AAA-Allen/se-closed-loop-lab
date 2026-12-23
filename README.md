# se-loop (`se-closed-loop-lab`)

[![mcp-wiring-selftest](https://github.com/AAA-Allen/se-closed-loop-lab/actions/workflows/mcp-wiring-selftest.yml/badge.svg)](https://github.com/AAA-Allen/se-closed-loop-lab/actions/workflows/mcp-wiring-selftest.yml)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)
![Runtime Deps: 0](https://img.shields.io/badge/runtime%20deps-0-brightgreen)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

> **Zero-API, zero-dependency closed-loop engineering primitive & cross-language MCP wiring parity gate** for Agent Harnesses (**Codex**, **Antigravity**, **Claude Code**).

---

## 10-Second Quickstart: `mcp-wiring` PR Gate

Tests pass, yet your Coding Agent still cannot call the new MCP tool because the **live server `tools/list`**, **host allowlist (`config.toml` / `mcp.json`)**, and **frozen `contract.json`** silently drifted out of sync. `mcp-wiring` checks all three deterministically for **TypeScript / Node.js, Python, Rust, and Go** MCP servers (stdio newline, `Content-Length` framed stdio, and Streamable HTTP).

```yaml
# .github/workflows/mcp-wiring.yml
- uses: AAA-Allen/se-closed-loop-lab@v0.1.0
  with:
    server: my-mcp
    host: config/mcp.json            # Codex config.toml or Claude/Cursor mcp.json
    contract: config/mcp-contract.json
    command: node dist/index.js      # or python mcp_server.py / ./target/release/my-mcp
    format: github
```

Or run locally:

```bash
se-loop mcp-wiring --server my-mcp --host mcp.json --contract contract.json --format text -- node dist/index.js
```

**Real evidence (not synthetic demos):**
- Official TS `@modelcontextprotocol/server-everything` (16 tools) rehearsal: [runs/mcp-wiring-ts-rehearsal.md](./runs/mcp-wiring-ts-rehearsal.md)
- Honest blind test on `sqlite-utils`, `datasette`, `fastmcp`, `modelcontextprotocol/python-sdk` (why we dropped regex bug-guessing for deterministic contract parity): [runs/oss-domain-blindtest.md](./runs/oss-domain-blindtest.md)
- Full CLI / protocol / error-code reference: [docs/mcp-wiring.md](./docs/mcp-wiring.md)

---

`se-loop` contains **zero LLM API calls** and **zero third-party runtime dependencies**. Your Agent Harness provides reasoning and code editing; `se-loop` enforces **trustworthy evidence integrity, causal blame with abstention, isolated `git worktree` tickets, 6 hardened verification gates (`G1–G5 + G3B`), permanent regression crystallization, and Mode-B OKS `anti-pattern` draft emission**.

---

## Install & Plug Into Any Agent (OKS-style)

```bash
pip install -e .                              # zero-dep Core (or: pipx install .)
pip install -e ".[verify]"                    # adds griffe + coverage + diff-cover + hypothesis
cd /path/to/your-repo
se-loop init                                  # creates .se-loop/ workspace (idempotent)
se-loop install --editor codex                # also supports: antigravity | claude
```

### Core CLI

```bash
se-loop diagnose --bundle <evidence.json>
se-loop prepare  --bundle <evidence.json> --spec-id <id> --repo .
se-loop check    --spec-id <id> --repo .
se-loop status   --repo .
se-loop mcp-wiring --server <name> --host <config.toml|mcp.json> --contract <contract.json> -- <server cmd>
se-loop plan-evidence --git-range HEAD~1..HEAD --repo . --format text
se-loop gate run-all --policy evidence-policy.json --base-ref main --receipts-dir .tmp-receipts --format markdown
```

> **Lean 3-Part PR Evidence Gate (`se-loop gate`)**: Protected `evidence-policy.json` (pre-registered commands only, no arbitrary `echo "10 passed"`), candidate-checkout SHA + env + optional HMAC-SHA256 origin signing, and PR-readable Step Summary table. Preregistered unseen-PR evaluation protocol: [runs/evidence-gate-10pr-protocol.md](./runs/evidence-gate-10pr-protocol.md).
> **Cross-language MCP PR Gate (`action.yml`)**: Works on TypeScript/Node, Python, Rust, and Go MCP servers over stdio (newline or `Content-Length`) and Streamable HTTP (`--url`). See [docs/mcp-wiring.md](./docs/mcp-wiring.md).
> **Sequential Evidence Planner (`se-loop plan-evidence`)**: Given a `git diff`, derives required verification obligations ordered by `risk / cost` and outputs `STOP_NO_ACTION / STOP_VERIFIED / CONTINUE_VERIFY / ABSTAIN_INSUFFICIENT_CONTEXT`. See [runs/dogfood-003-receipt.md](./runs/dogfood-003-receipt.md).

### Zero-Dependency MCP stdio Server (`se-loop-mcp`)

Exposes 4 strict tools (unknown arguments rejected; no shell, no secrets, no hidden oracle leakage, no direct `wiki/` writes):
- `se_loop_status`
- `se_loop_diagnose`
- `se_loop_prepare`
- `se_loop_check`

---

## Architecture (`se_loop/` Canonical Package)

| Module | Responsibility |
| :--- | :--- |
| `se_loop/evidence.py` | `flow-controller`-compatible canonical JSON, SHA-256/HMAC checks, 4 distributed consistency invariants |
| `se_loop/diagnoser.py` | Causal blame localizer with fail-closed `verified / blocked / manual / failed(localized)` decisions |
| `se_loop/compiler.py` | Compiles localized counterexamples into `TaskSpec` (frozen Fail-to-Pass + hidden randomized oracle) |
| `se_loop/gates.py` | `G1` immutable oracle, `G2` blast radius/AST, `G3` hygiene, `G3B` public contract (**`griffe` primary**, AST fallback) & structure delta + `AGENTS.md` path liveness, `G4` hidden oracle + **`tests_executed > 0`**, `G4B` **`coverage --branch` + `diff-cover`** (skips cleanly if optional deps absent), `G5` **zero-commentary** audit, `sanitize_feedback()` |
| `se_loop/git_ops.py` | Single canonical git / worktree lifecycle helper |
| `se_loop/artifacts.py` | Mode-B OKS draft writer (`scope`, `trust_level`, `valid_time`, `relates_to`, `read_count: 0`) & escalation tickets |
| `se_loop/engine.py` | Unified orchestrator (`init_workspace`, `prepare_ticket`, `check_ticket`, `list_tickets`, `run_closed_loop`) |
| `se_loop/mcp_server.py` | Pure stdlib MCP `2025-11-25` stdio server |
| `se_loop/installer.py` | Non-destructive host adapter installer (`skills/se-loop/SKILL.md` + MCP snippet) |
| `se_loop/cli.py` | Unified `se-loop` console entry point |

Legacy shims (`loop_engine/`, `consistency_bridge/`, `harness_cli.py`) re-export from `se_loop/` with zero duplicated logic. See [RSI_PLAN.md](./RSI_PLAN.md) and [HARNESS_GUIDE.md](./HARNESS_GUIDE.md).

---

## Verify Everything (WSL2 Linux)

```bash
cd /mnt/d/AAA-My-project/se-closed-loop-lab
~/.venvs/Auto-research/bin/python -m pytest -q tests/test_se_loop.py
~/.venvs/Auto-research/bin/python -B scenarios/run_consistency_closed_loop.py
```
