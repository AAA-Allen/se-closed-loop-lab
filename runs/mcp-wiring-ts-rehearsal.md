# 真实官方 TypeScript MCP 服务演练报告（`@modelcontextprotocol/server-everything`）

- 目标服务：`npx.cmd -y @modelcontextprotocol/server-everything stdio`（真实 npm 官方 TypeScript MCP 参考实现）
- 采集工具数：**`16`**
- 实际工具清单：`echo, get-annotated-message, get-env, get-header-params, get-resource-links, get-resource-reference, get-structured-content, get-sum, get-tiny-image, gzip-file-as-resource, toggle-simulated-logging, toggle-subscriber-updates, trigger-list-changed, trigger-log-messages, trigger-long-running-operation, trigger-resource-update`

## 四步实测结果

| 步骤 | 场景 | 退出码 | 输出摘要 |
| :--- | :--- | :---: | :--- |
| 1 | 实时连接 TS MCP 服务并冻结 `contract.json` | `0` | `mcp-wiring: PASS | live_tools=16 | errors=0 | warnings=0` |
| 2 | 无白名单 `mcp.json` + 冻结契约基线（测零误报） | `0` | `mcp-wiring: PASS | live_tools=16 | errors=0 | warnings=0` |
| 3 | 模拟宿主白名单漏掉 `echo` + 死条目 `nonexistent_typo_tool` | `1` | 精准报出 `HOST_MISSING_TOOL` 与 `HOST_STALE_ALLOWLIST_TOOL` |
| 4 | 模拟契约漂移（缺少 `removed_legacy_tool` + `echo.message: integer -> string`） | `1` | 精准报出 `CONTRACT_MISSING_TOOL` 与 `CONTRACT_PARAM_TYPE_CHANGED` |

## 原始 GitHub Action 注解输出（步骤 3）

```text
::error title=HOST_MISSING_TOOL (echo)::Live tool 'echo' is missing from mcp-bad.json [everything].enabled_tools.
::error title=HOST_STALE_ALLOWLIST_TOOL (nonexistent_typo_tool)::Allowlisted tool 'nonexistent_typo_tool' in mcp-bad.json [everything].enabled_tools is not exposed by live server.
```

## 原始文本输出（步骤 4）

```text
mcp-wiring: FAIL | live_tools=16 | errors=2 | warnings=0
  [ERROR] CONTRACT_PARAM_TYPE_CHANGED (contract:echo.message) — Tool 'echo' parameter 'message' changed type from 'integer' to 'string'.
  [ERROR] CONTRACT_MISSING_TOOL (contract:removed_legacy_tool) — Contract tool 'removed_legacy_tool' is missing from live server `tools/list`.
```
