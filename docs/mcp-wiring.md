# `mcp-wiring` — Language-Agnostic 3-Way MCP Parity Gate

Zero runtime dependencies. Pure Python 3.10+ stdlib. Works identically for **TypeScript / Node.js**, **Python**, **Rust**, and **Go** MCP servers over **stdio** (newline-delimited **or** `Content-Length` framed) and **Streamable HTTP** (`application/json` or SSE `text/event-stream`).

## What It Checks (Deterministic Only)

| Source | Error / Warning Code | Meaning |
| :--- | :--- | :--- |
| Live Schema | `INVALID_TOOL_NAME`, `DUPLICATE_TOOL_NAME`, `INVALID_INPUT_SCHEMA` | Malformed tool entry, duplicate name, or `required` referencing missing property |
| Host Config | `HOST_SERVER_DISABLED` | Server is explicitly disabled (`enabled=false` or `disabled=true`) — always fails |
| Host Config | `HOST_MISSING_SERVER` | Declared `--server` is absent from host config (`warning` by default; `error` with `--strict`) |
| Host Allowlist | `HOST_MISSING_TOOL` | Live server exposes a tool missing from explicit `enabled_tools` / `allowed_tools` |
| Host Allowlist | `HOST_STALE_ALLOWLIST_TOOL` | Allowlist references a dead/renamed/typo tool not exposed by live server |
| Host Denylist | `HOST_DISABLED_CONTRACT_TOOL` | A tool promised by `contract.json` is explicitly disabled in `disabled_tools` / `disallowed_tools` |
| Contract Diff | `CONTRACT_MISSING_TOOL`, `CONTRACT_REQUIRED_PARAM_ADDED`, `CONTRACT_PARAM_REMOVED`, `CONTRACT_PARAM_TYPE_CHANGED`, `CONTRACT_ENUM_VALUE_REMOVED`, `CONTRACT_CONST_CHANGED` | Breaking schema/tool changes vs frozen `contract.json` (including union-type narrowing and removed enum values) |
| Contract Diff | `CONTRACT_EXTRA_TOOL`, `CONTRACT_ENUM_ADDED`, `CONTRACT_ADDITIONAL_PROPERTIES_TIGHTENED` | Warnings only (do not fail CI) |

No allowlist configured on a host entry means "allow all tools" and produces **zero false positives**. Adding optional parameters is backward-compatible and produces **zero errors**.

## What It Intentionally Does NOT Claim

- It does **not** verify runtime business logic, database migrations, or concurrency races.
- It does **not** guess bugs from source regexes.

## Quickstart CLI

```bash
# TypeScript / Node.js MCP server
se-loop mcp-wiring --server my-mcp --host mcp.json --contract contract.json --format text -- node dist/index.js

# Python MCP server (Codex config.toml)
se-loop mcp-wiring --server flow --host config.toml --format text -- python mcp_server.py

# Rust compiled binary — freeze baseline contract
se-loop mcp-wiring --server my-rust-mcp --write-snapshot contract.json -- ./target/release/my-rust-mcp

# Streamable HTTP MCP server
se-loop mcp-wiring --server remote-mcp --url http://127.0.0.1:8080/mcp --header "Authorization: Bearer $TOKEN" --contract contract.json
```

Exit codes: `0` pass (no errors), `1` contract/wiring error found, `2` server launch or input error.

## GitHub Action Workflow

```yaml
name: mcp-wiring
on: [pull_request]

jobs:
  verify:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: ./ # or <owner>/se-closed-loop-lab@v0.1.0
        with:
          server: my-mcp
          host: config/mcp.json
          contract: config/mcp-contract.json
          command: node dist/index.js
          format: github
```
