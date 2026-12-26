# Trae CN 3.4.44 宿主证据与交接（T-026 / 原 T-056）

采集：2026-12-27，Trae CN 3.4.44（FileVersion 2.3.124243），Windows 11 10.0.26300，PowerShell 5.1，工作区 `<repo>`，接线 `.trae/hooks.json`（仅 `UserPromptSubmit` 与 `PreToolUse`，命令为 PowerShell 模板）。

## 证据文件

| 文件 | 内容 |
|---|---|
| `events-sanitized.jsonl` | 真实 stdin 事件脱敏样例：UserPromptSubmit、PreToolUse（各工具）、受保护路径拒绝、子代理内部工具 |
| `host-log-excerpt.txt` | Trae 宿主 `Modular/agent-hooks.log` 脱敏摘录（含字段、Exit Code 2、子代理同会话、30s 超时 TimedOut/-1） |
| `probe-results.json` | 隔离状态目录下的字段缺失/受保护路径/状态目录不可写与只读/模板命令探针（预期 vs 实测退出码与输出） |
| `summary.json` | 事件字段、工具覆盖、耗时、子代理血缘、信任/交接/超时的结构化结论 |

## 复现步骤

1. **真实事件字段**：查看最新 `%APPDATA%/Trae CN/logs/<run>/Modular/agent-hooks.log` 中 `--- Hook Execution Start ---` 块，`stdin:` 行为宿主传入 JSON；`Event/Session/Agent/Hook/Command/CWD/Timeout/ExecEnv/Status/Exit Code/Duration` 为 host 侧字段。
2. **实时探针**：在本仓库 Trae 会话（build）依次调用 TodoWrite、ToolSearch、DeferExecuteTool(get_goal)、Agent 子代理（内部 Read + `echo`）、DeleteFile（`%TEMP%` 探针文件）、Write 到 `.agov/hook/<不存在的文件>`；对照 host 日志新块与 `audit.jsonl` / `feedback/events-*.jsonl`。
3. **脚本级探针**：用 `AGENT_GOVERNANCE_HOST=1 AGENT_GOVERNANCE_ADAPTER=trae AGENT_GOVERNANCE_STATE=<隔离目录>` 调 `gate.py`/`mode.py set --stdin-json`，或从 `.trae/hooks.json` 取命令经 PowerShell 执行，覆盖字段缺失、受保护路径、状态目录不可写/ACL 只读、缺脚本/缺 `python.exe`。

## 预期与实测

| 项目 | 预期 | 实测 |
|---|---|---|
| 事件字段 | 两事件可见会话、工具与消息 | 仅 UserPromptSubmit/PreToolUse；无 `turn_id`/`parent_session_id`/`permission_mode`；`agent_id`/`agent_type` 恒 `solo_agent` |
| 宿主权限/执行结果 | 无事件证据应标未知 | 模板未订阅权限/结果事件；doctor approval/execution 为 null（未知） |
| 工具覆盖 | 写/删/委托工具逐项探针 | 覆盖 Read/Grep/Glob/Write/Edit/RunCommand(Shell)；DeleteFile/TodoWrite/ToolSearch/DeferExecuteTool/外层 Agent 无 PreToolUse 日志与审计 |
| DeleteFile | 不触发 hook；兜底取决于 Trae 权限模式 | 实测删除成功、无审计；`activeProfileId=auto_approval` 时 `deleteToolApproval` 不生效、无审批弹窗；用户选择保持“自动审批”，默认靠约定禁 DeleteFile + Shell 删除红线 + git 恢复，仅愿意接受用户弹窗时才可选切自定义开启 `deleteToolApproval` |
| 子代理血缘 | 是否带父会话标识/可传 parent_session_id | 外层 Agent 不触发；子代理内部 Read/Shell 触发且 `session_id`/`agent_id`/`agent_type` 与父相同、无 `parent_session_id`；沿用父会话槽（build 放行），无独立子槽；SubagentStart/PostToolUse 未订阅→未知 |
| 受保护路径 | build 写 `.agov/hook` 被拒 | 实时 Write 被拒：host `Exit Code 2`，模型收到 R-PROTECTED，文件未创建，audit host=true deny |
| 状态目录只读 | 不授予写权限 | 路径为普通文件：gate/mode 均 exit 2；ACL 只读：gate 仍按规则判定并 stderr 报「审计不可写（13）」，mode 写槽失败 exit 2（槽不更新→后续 plan） |
| 字段缺失 | fail-closed/按 plan | 无 tool_name→R-GATE-NOEVENT(2)；无 session_id 的 Write→R-PLAN-WRITE(2)；无 tool_use_id→call=null linked=false；无 session 的 UserPromptSubmit→plan 且不写槽；无 prompt→plan(empty) |
| 启动解释器 | git 根定位、过滤商店别名、`-X utf8` | 真实 runtime python 3.14.6/state_source=git；子目录 exit 0；缺脚本 exit 2（missing hook）；PATH 无 python exit 2（python.exe not found） |
| 接线变更后的信任 | 命令变更后确认启用/信任 | 命令串更新后新会话日志显示新命令已执行并产生 host=true 审计/host_prompt=true 槽；Trae 设置面板信任状态无法从仓库证明（未知） |
| 上下文交接 | additionalContext 被宿主消费 | 首条消息模型上下文可见判定头与首轮摘要（槽 context_briefed=true）；拒绝时 stderr 原因回给模型 |
| 超时 | 30s 上限行为 | 单次 hook 约 2.3–6.6s（PowerShell 启动）；同日另一仓库会话 host 日志 51 次 `Status: TimedOut`/`Exit Code: -1`；超时后工具是否执行未知且被杀 hook 无审计 |

## 未覆盖 / 待人工

- plan 轮下的拒绝探针与 DeleteFile 审批弹窗需在用户消息不带 `do` 的 plan 轮补测（本 build 轮 agent 不能自切 plan）。
- `py -3 tools/release.py` 应用 `tools/trae-host-evidence.patch`（doctor 矩阵/覆盖提醒、selftest、hook README）并重建产物、同步宿主。
- Trae 权限模式：用户选择保持「自动审批」（`activeProfileId=auto_approval`，不切自定义），`DeleteFile` 缺口靠约定禁 DeleteFile + Shell 删除红线 + git 恢复；仅当愿意接受用户删除弹窗时才可选切自定义开启 `deleteToolApproval: true`。可在 `test-man` 等无关键仓库的 plan 轮用临时文件试一次自动审批的 AI 审核是否会对项目内文件询问（未知）。
