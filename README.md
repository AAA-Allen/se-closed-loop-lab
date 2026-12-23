# se-loop (`se-closed-loop-lab`)

> **Zero-API closed-loop software engineering primitive** for Agent Harnesses (**Codex**, **Antigravity**, **Claude Code**) — modeled after [OKS](file:///D:/AAA-My-project/OKS/README.md).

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
```

> **Cross-language MCP PR Gate (`action.yml`)**: Works on TypeScript/Node, Python, Rust, and Go MCP servers over stdio (newline or `Content-Length`) and Streamable HTTP (`--url`). See [docs/mcp-wiring.md](./docs/mcp-wiring.md).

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
