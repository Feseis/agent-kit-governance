# agent-governance 更新日志

给已经接入模型的仓库快速判断：自己装的是哪一版、新版改了什么、升级要做什么。
真源在源仓库 `skill/CHANGELOG.md`；打包后同时位于产物根 `CHANGELOG.md` 与目标仓库 `.agov/CHANGELOG.md`。

## 如何确认当前版本

1. 看 `<repo>/.agov/CHANGELOG.md`（或 skill 产物的 `CHANGELOG.md`）最上面一条的日期；
2. 跑 `python .agov/hook/selftest.py`，看用例数（当前 107/107）；
3. 产物源可用 `assets/SNAPSHOT.txt` 的逐文件哈希前 12 位核对；目标仓库用 `scripts/verify.py --target <repo>` 与 selftest 确认安装完整。

## 条目格式

每条按顺序写：日期、改了什么、升级既有项目要做什么、验证命令。只记录真实发生过的改动，不补造历史。

---

## 2026-12-27（T-026 Trae CN 3.4.44 宿主证据与血缘实测）

- 改动：Trae 真机实测（host `agent-hooks.log` 4 个 run 共 2200+ 事件 + 本会话实时探针）：仅 `UserPromptSubmit`/`PreToolUse` 两事件，字段无 `turn_id`/`parent_session_id`/`permission_mode`，`agent_id`/`agent_type` 恒为 `solo_agent`；子代理内部工具触发 PreToolUse 并沿用父会话槽（无独立子槽/无血缘字段），外层 `Agent`、`TodoWrite`、`ToolSearch`、`DeferExecuteTool`、`DeleteFile` 不触发；`DeleteFile` 在 `activeProfileId=auto_approval` 下无审批弹窗（`deleteToolApproval` 仅在自定义模式生效，用户选择保持“自动审批”不切自定义，默认兜底改为约定禁 DeleteFile + Shell 删除红线 + git 恢复）；状态目录不可写（exit 2）与只读（gate 仍判定+stderr 告警、mode 写槽失败 exit 2）、字段缺失、解释器/脚本缺失（exit 2）、上下文交接（`additionalContext` 注入）与 30s 超时（`TimedOut`/`Exit Code: -1`）边界已实测；脱敏样例落 `evaluation/host-evidence/trae-3.4.44/`。新增规则层补丁 `tools/trae-host-evidence.patch`（doctor 多代理矩阵 trae=已实测、Trae 覆盖提醒补未覆盖工具与自动审批兜底提示、selftest 同步、hook README 更新 Trae 工具覆盖与事件字段表；用例数 107 不变）；`skill/references/02-宿主接入.md`、`05-宿主权限兜底.md`、`docs/使用说明书.md` 同步。
- 升级：人工终端 `py -3 tools/release.py` 应用补丁并重建产物/同步宿主（受保护路径，agent 不直接改 `.agov/hook`）；Trae 默认保持“自动审批”即可，无需切自定义（仅当愿意接受用户删除弹窗时才可选切自定义并开启 `deleteToolApproval: true`）。
- 验证：临时副本 `git apply --check`/`apply` 通过且 selftest 107/107；工作树 `py -3 tools/ci.py` 全过（含旧 Trae 接线升级、未声明 adapter 升级与自定义 hook 保留回归）。

## 2026-12-27（selftest 临时目录泄漏修复补丁 + 历史残留清理）

- 改动：`.agov/hook/selftest.py` 自测每次运行用 `tempfile.mkdtemp` 建 `agenthook-`/`agenthook-work-` 两目录且无清理，2026-12-27 实测 `%TEMP%` 堆积 3869 个（已由 agent 清理清零）；新增规则层补丁 `tools/selftest-tmp-cleanup.patch`（`import shutil`，`main()` 用 `try/finally` 清理 TMP/WORK，用例数 107 不变），待人工终端 `release.py` 应用；T-064 建单跟踪。
- 升级：人工终端 `py -3 tools/release.py` 应用补丁并重建产物/同步宿主（受保护路径，agent 不直接改 `.agov/hook`）。
- 验证：补丁行号与上下文核对（`git apply --check` 被 hook R-GIT-REWRITE 拦，记 blocked-check，待人工终端 release 时验证）；`%TEMP%\agenthook-*` 清理后为 0。

## 2026-12-27（T-063 fall 反馈批次：就绪度/行内替换/正文路径告警/只读 verify 可见/brief 提示/锁重试）

- 改动：① T-063（docs 工具增量，保持 docs.db 真源，见 D-066）：`status_model.py` 新增 `READINESS_ORDER`（进行中/可做/待排期/保留/待定/阻塞）与 `readiness` 元数据；`schema.sql`/DDL/migrate 增可空 `doc.readiness`（仅 todo，R17 校验）；`new/set --readiness`、`list --readiness`、`brief` 按就绪度排序并输出计数、`docs.json`/预览页展示（老条目 NULL 不报错）。② `edit --replace 旧=新` 唯一匹配行内替换（可重复；零/多匹配拒绝）；`remap-anchor --body` 同时替换正文路径 token；`set` 默认同步 mentions（`--no-sync-mentions` 关闭，`--sync-mentions` 兼容），`set --note` 向「审批记录」章节追加带日期结论。③ `check` 新增 R17（就绪度非法）、R18（正文路径不存在，历史/已完成待办/代码块/临时补丁豁免，仅 WARN）、R19（待办子项≥8 或正文≥1500 字，仅 WARN）；`--read-only check` 列出 verify 命令与路径存在性（不执行）；`brief` 提示已启用派生目录过期、支持 `--limit 0`/`--all` 与截断提示；SQLite 连接加 15 秒 busy_timeout 与写锁中文提示。④ `selftest_docs.py` 46→52；`AGENTS.md`、`docs/使用说明书.md`、`skill/references/03`/`04`、`preview_template.html` 同步；T-063 关闭。
- 升级：人工终端 `py -3 tools/release.py` 重建产物并同步宿主/下游；已有项目升级 docs 后运行一次 `py -3 .agov/docs/ai_doc.py sync`（自动加 readiness 列并刷新 dump/export/预览），否则 check 会报 R10/R13。
- 验证：`py -3 -m compileall -q .agov/docs`；`py -3 .agov/docs/selftest_docs.py` 52/52；`py -3 .agov/docs/ai_doc.py --read-only check` 132 篇 0 项不通过（R18 告警不阻断）；`py -3 tools/check_consistency.py` PASS。

## 2026-12-27（T-062 .agov/scripts 效应映射 + T-033 死码/诊断清理；T-041 agov.pyz 实测）

- 改动：① T-062（补丁 tools/tail-cleanup.patch）：`.agov/hook/script_effects.py` 的 CANONICAL 登记 `.agov/scripts/verify.py`、`check_knowledge.py`（只读）与 `.agov/scripts/check_all.py`（`_check_all_spec`），`_install_spec` 写目标加 `.agov/scripts`；selftest case 56/63 扩断言（107 组不变），`.agov/hook/README.md` 与 `references/04` 同步。② T-033（决策 1A/2A）：删除可证明无调用死码（`_common._abs_cmp`/`REASON_HINT_MAX`/`feedback_dir`、`cmd_policy._build_root_abs`、`net_guard.loopback_target` 等），`feedback.py` summary/report 合并聚合与紧凑诊断输出（--json/事件结构/判定不变）；不改 gate/cmd_policy 规则与 `pending.KINDS`。③ T-041 实测记录：releases/latest/download/agov.pyz 下载 200（580758B），临时目标新装/升级 rc=0、脚本就位/AGENTS 与 knowledge 保留/UPSTREAM 更新行可见；verify 25/27 因新装骨架 AGENTS 占位符待已填目标复跑。
- 升级：人工终端 `py -3 tools/release.py` 应用 `tools/tail-cleanup.patch` 并重建产物/同步宿主；重启宿主生效。
- 验证：补丁在全新 HEAD 副本零 fuzz；`selftest 107/107`、`selftest_docs 46/46`、`check_consistency` PASS；`ai_doc check` 0 不通过；agov.pyz 临时安装/升级实测通过。

## 2026-12-27（T-044 摩擦指标、T-033 文档/记录清理、规则层诊断与待办归属补丁）

- 改动：① T-044（决策 4A）：新增 `evaluation/friction_metrics.py`（只读聚合 mode/adapter/rule 拒绝率、只读误拒候选、deny 后重试统计，缺字段记缺口）；`evaluation/feedback/README.md` 增约定“今后真实反馈先按 YYYY-MM-DD-主题.md 逐字保存原文再评估”，2026-12-26 原文缺失按 4A 跳过归档；M-001/T-044 记录裁决与关联。② T-033（决策 3A）：P3 文档合并去重（AGENTS/模板/说明书/SKILL/references/prompts 按主真源短引用，AGENTS.md 压到 5988 字符）、P4 记录体系文档（T 自解释不复述 P、回执真源收敛到 references/03、pending 归属说明）、P2 非保护文件机械清理（selftest_docs helper、preview 去重、check_all 合并 run_*）；hook 死码/feedback 诊断精简未做留 T-033。③ T-043/T-050 直写：`check_all.py --strict`；`ai_doc.py` 摘要上限共用 `brief_max`；`check_knowledge.py` 范围跨度读 `limits.knowledge_max_range_span`。④ 规则层补丁 `tools/hook-batch-2026-12-26.patch`（受保护路径，人工终端 `py -3 tools/release.py` 应用）：T-031 build 范围提醒（1B）；T-032 pending 会话归属+跨会话 `--takeover`、T-048 target 不再固定 23 字；T-042 审计轮转/摘要/Trae 字段/prompt triggers/denies --group；T-043 全窗口只读误判候选/hook 耗时/覆盖矩阵/report 合并；T-045 doctor 信任与扩展状态、state_dir 误判说明；T-049 `*_len` 字段；T-050 py_analysis SQL 上限引用 LIMITS。
- 升级：先人工终端运行 `py -3 tools/release.py` 应用补丁并重建产物/宿主；随后按常规用新产物升级目标仓库（新增 `.agov/scripts/` 随仓库入库）。`--strict` 与限制键口径见 references/04。
- 验证：`tools/ci.py --timings` 全过（含 hook 自检 107/107、文档 46/46、临时安装、`.agov/scripts` 统一校验）；补丁在 HEAD 临时副本 `patch -p1` 零 fuzz 应用后 selftest 107/107、selftest_docs 46/46、check_consistency PASS、ai_doc check 0 不通过（副本需先 export）。

## 2026-12-26（T-037 校验脚本随安装入库 .agov/scripts + T-030 模板缺失脚本/解释器 exit 2）

- 改动：① T-037（决策 5A）：`skill/scripts/install.py` 全量/升级/`--only` 均把 `_paths.py`、`_installation.py`、`verify.py`、`check_knowledge.py`、`check_all.py` 复制到目标仓库 `.agov/scripts/`（内容一致跳过、`--dry-run` 不落盘、随仓库入库）；`AGENTS.md.template`/`example-AGENTS.md` 命令表改指 `.agov/scripts/...` 并删除「安装包目录未入库可跳过」；`_paths.py` 增加技能包/已安装 `.agov/scripts/` 解析（`package_root`/`installed_root`/`scripts_dir`），`verify.py`/`check_all.py`/`check_knowledge.py` 在安装位置可独立运行（无技能包时跳过产物基线与脏树告警，verify 新增 `.agov/scripts` 就位检查）；`selftest_docs.py` case 31 安装后改用 `.agov/scripts/check_knowledge.py`；`UPSTREAM.md.template`、`references/02`/`04`、`使用说明书`、`SKILL`、`installer-README/AGENTS`、`tools/ci.py` 同步。② T-030 模板侧：`.codex/hooks.json`、`.trae/hooks.json`、`skill/assets/hooks/workbuddy.json` 增加 hook 脚本与解释器存在性检查，缺失时写 stderr 并 `exit 2`（WorkBuddy 非受治理仓库无 `.agov/hook/` 仍静默放行）；`install.py` 识别旧模板命令原位升级；`references/02`/`04`、`SKILL` 同步口径。
- 升级：下游用新版产物重装/升级（`py -3 agov.pyz` 或 `install.py --target <repo>`）即补齐 `.agov/scripts/` 并原位替换旧宿主模板命令（改过命令的 Codex 需重新在 `/hooks` 信任）；源仓库自举仍走人工终端。
- 验证：`py -3 -m compileall -q skill/scripts tools`；`py -3 .agov/docs/selftest_docs.py` 46/46；`py -3 tools/check_consistency.py` PASS；临时空目标（%TEMP%）安装后排除安装包目录运行 `.agov/scripts/check_all.py --target .` 全过；缺脚本 verify/check_all 失败、旧目标升级补回 `.agov/scripts/` 并替换旧模板、重跑幂等（5 个脚本跳过）、`--dry-run` 不落盘；T-030 探针缺脚本/缺解释器在 bash 与 PowerShell 下均返回退出码 2（WorkBuddy 非受治理仓库返回 0）。

## 2026-12-26（收尾：T-058/T-059/T-061 置已完成；验证副本约定）

- 改动：① release `e992381` 成功后按 M-002 步骤 3 复核：`selftest` 107/107、`selftest_docs` 46/46、`ci.py` 全过，`T-058`（复述去重）与 `T-059`（workbuddy-lineage 补丁已应用并发布）置已完成；doctor 多代理矩阵 workbuddy=已实测。② 挂起项 P-025 转正为 T-061 并关闭：规则层验证副本建在系统临时目录（`%TEMP%`）并即用即删，不落在仓库上级目录；约定写入 `AGENTS.md` 与 `skill/references/01-模型与边界.md`。
- 升级：仅文档口径，无安装动作；上级目录遗留的 12 个 `agov-*` 验证克隆由用户人工终端按点名命令清理（`.agov/hook/fs_guard.py` 不对 agent 放行目录/递归删除）。
- 验证：`py -3 tools/check_consistency.py` PASS、`ai_doc.py check --verify` 0 项不通过、`selftest 107/107`、`selftest_docs 46/46`、`tools/ci.py` 全过；AGENTS.md 字符预算 7485 < 8000。

## 2026-12-26（release 收尾自愈：补丁锚点自动迁移 + 校验前重建标识页）

- 改动：① `tools/release.py` `apply_patches()` 在清理 `tools/*.patch` 前用 `patch_targets()` 读 `+++ b/` 目标文件，清理后 `remap_patch_anchors()` 调 `ai_doc.py remap-anchor --map <补丁>=<首个存在目标>` 自动迁移指向补丁的文档锚点（否则 R11 锚点不存在必失败，已两次：M-002/T-059）；dry-run 打印「将迁移指向该补丁的文档锚点 →」。② `run_checks()` 前新增 `rebuild_whatis()`：调用 `tools/build_whatis.py` 重建 `docs/what-is-agent-governance.html`（规则层补丁改 mode.py/gate.py 文案或正则后，ci「标识页与规则同源」不再必失败）；dry-run 打印将重建标识页。③ T-059 锚点由 `tools/workbuddy-lineage.patch` 改为 `.agov/hook/doctor.py;.agov/hook/selftest.py`；挂起项 P-024 转正实现、T-060（anchor 迁移与 whatis 重建两步）关闭。
- 升级：下游无需动作；源仓库人工终端 `py -3 tools/release.py` 即可（补丁已清理时自动跳过；无补丁时这两步为空开销）。
- 验证：`release.py --dry-run --skip-checks --skip-package` 正常；`patch_targets()`/`remap_patch_anchors([])` 单元边界通过；`selftest 107/107`、`selftest_docs 46/46`、`check_consistency` PASS、`ai_doc.py check` 0 项不通过、`tools/ci.py` 全过。

## 2026-12-26（ci 耗时优化：入口链去重复自检 + `--timings` 耗时表）

- 改动：① `skill/scripts/verify.py` 新增 `--skip-selftest`（默认行为不变；传入时跳过 hook/docs 两套自检子进程，仍对被测 `selftest.py` 的 `@case(` 数做规则层静态基线比对，防止旧规则层被误判为已同步）；`skill/scripts/check_all.py` 调 `verify.py` 时传 `--skip-selftest`（`check_all` 自己已显式跑两套自检，下游双跑一并消除）。② `tools/ci.py` 去除重复调用：`smoke_install` 不再单独调 `verify.py`（由 `check_all` 覆盖其全部非自检检查）；`smoke_zipapp` 第二次（升级）运行 `agov.pyz` 传 `--no-verify`（首次保留默认走安装器自检路径）；`package.py` 传 `--skip-selftest`（ci 开头已跑 hook 自检）；新增 opt-in `--timings`（默认输出不变）。hook 自检 7→3 次、docs 自检 4→2 次。③ `skill/references/04-排障与验收.md` 同步 `--skip-selftest` 与 `--timings` 一行；AGENTS.md 命令表补 `--timings`。④ 挂起项 P-023 转正为 T-060（`release.py` 在 `run_checks` 前重建 whatis 标识页，本次未做）。
- 升级：下游重新安装/升级产物后 `check_all.py` 自动去重；单独 `verify.py --target <repo>` 行为不变。
- 验证：`py -3 -m compileall -q agent tools skill/scripts`、`py -3 .agov/hook/selftest.py` 107/107、`py -3 .agov/docs/selftest_docs.py` 46/46、`py -3 tools/check_consistency.py` PASS、`py -3 tools/ci.py --timings` 全过（顶层耗时 83–86s，原约 2 分钟；去掉 hook 自检 8.4s×4 次、docs 自检 5.9s×2 次重复）；`verify.py --target .` 默认 30/30 与 `--skip-selftest` 30/30 行数与结论一致（仅两套自检行改为「已跳过执行…静态用例 107 组」）。

## 2026-12-26（一条命令安装：agov.pyz 单文件安装器 + Release 附件；安装后 AI 对齐工作链）

- 改动：① 新增 `tools/build_zipapp.py`：标准库 `zipapp` 打单文件 `dist/agov.pyz`（内容同 `tools/package.py` 产物，内嵌 `__main__.py` 自解包到临时目录后调 `scripts/install.py`）；`.github/workflows/release.yml`：push tag `v*` 时构建并上传 Release 附件；`tools/release.py` 推送后自动打 `v<YYYY-MM-DD>` tag 并推送（同日顺延 `-N`，`--no-tag` 跳过）。② `install.py`：`--target` 默认 `.`；目标已有 `.agov/hook/gate.py` 时自动走升级（`--upgrade` 可显式）：刷新 hook+docs、保留 `.agov/knowledge`/`AGENTS.md` 原文/`.gitignore`、全宿主接线统一更新；`copy_agent` 内容一致即使 `--force` 也跳过（幂等）；`INSTALLATION.json` 记 `package_version`/`previous_version`；`UPSTREAM.md` 增「本次更新」行（模板占位符 `{{CHANGE_NOTE}}`）；结束固定输出「【贴给 AI 的对齐指令】」；zipapp 运行时保留 `<agent-governance-installer>` 占位符（不写临时解包路径）、重跑命令给 `py -3 agov.pyz`。③ `skill/assets/install.cmd` 改为单次 `install.py` 调用（走默认全宿主与自动升级，修掉写死的 `--host trae,codex,workbuddy` 缺 pi）。④ `check_all.py` 在 UPSTREAM 有待对齐待办时输出 NOTE；`ci.py` 增 agov.pyz 构建＋全新安装＋升级（保留 AGENTS.md/knowledge、不写临时路径）冒烟；`check_consistency.py` 守卫 `agov.pyz` 口径、`releases/latest/download/agov.pyz` 链接与 UPSTREAM `{{CHANGE_NOTE}}`。⑤ 文档：README、使用说明书 §3.2/§7、SKILL、installer-README、UPSTREAM 模板、根 AGENTS 同步一条命令安装/升级与安装后对齐；新增 D-062、D-063、T-041；`.gitignore` 增 `dist/`。⑥ 文档工具 W2（`.agov/docs/ai_doc.py`）：`set --sync-mentions` 可与 `--supersedes` 等参数组合；`remap-anchor` 改为最长前缀优先，并输出遮蔽警告与失效锚点修正建议；`skipped_sync_hint` 改为指向 `py -3 .agov/docs/ai_doc.py sync`，`sync` 增 `--quiet`；`edit` 支持 `--rename-section 旧名=新名` / `--delete-section 名称`（含必填段不可删、seq 重排）；`selftest_docs.py` 42 → 46。⑦ 规则层补丁（人工终端 `release.py` 自动 `git apply`）：`tools/subagent-limits.patch`（`subagent` 入 `_common.DELEGATE_TOOLS`，按 D-053 委托类默认放行并继承会话模式；`pending.py` `MAX_TEXT 240→2000`、`MAX_TARGET 120→300`、`add` 增 `--text-file`；hook README 补 `subagent` 与 pi 探针清单）与 `tools/hook-readonly-build.patch`（plan 只读扩容：只读 `subprocess` 字面量 argv、`sqlite3` URI `mode=ro`、只读 python heredoc、控制流剥离后全只读、`git stash list/show`、`ai_doc.py check` 无 `--verify` 且 docs.db 存在；build 下 `build/**` 写/删白名单，受保护路径优先）。⑧ 多代理工作流建模（D-065，批次 2）：新增 `tools/multiagent-inheritance.patch`——`mode.py set --stdin-json` 收 `parent_session_id`（或环境变量 `AGENT_GOVERNANCE_PARENT_SESSION`）且不等于自身会话时，槽记 `origin=delegated` + `parent_session_id`，**不按任务文本末词判授权**（do 无效，记审计 `R-DELEGATE-NOAUTH`），模式实时跟随父槽（父 build 才 build，父 plan/父槽缺失/循环一律 plan）；`_common.effective_slot` 每次实时读父槽，父降级子随降。pi 接线 `.pi/extensions/agent-governance.ts` 与模板 `skill/assets/hooks/pi.ts` 在 `input` 时把当前 session id 写 `process.env.AGENT_GOVERNANCE_SESSION_ID`，子 pi 进程继承后 env 不等于自身 session 则作为 `parent_session_id` 传入，子进程再将自己 id 写回 env（孙代理链式继承）。hook README、AGENTS.md 子代理口径同步。⑨ 多代理批次 2 收尾（T-053/T-055）：`tools/t055-multiagent-fixes.patch`（受保护路径，人工终端 `release.py` 应用）：`py_analysis` 扩 `os`/`os.path` 只读属性（getsize/isfile/exists/join 等显式清单）；`_sql_readonly` 增只读 PRAGMA 白名单（无 `=` 赋值；写型 PRAGMA 仍拒）；`script_effects`/`cmd_policy` 新增 `governed_root(cwd)` 统一解析下游受治理仓库根（从 cwd 向上找 `.agov/hook/gate.py`），下游 `ai_doc.py` 按产品签名 + 仅只读子命令识别，`build_target_allowed` 按下游仓库 `build/` 判定；`cmd_policy` 控制流剥离支持 PowerShell `if (cond) { body }`；`doctor` 输出四宿主多代理血缘矩阵（pi 已实测，codex/workbuddy/trae 待探针）。应用后 `evaluation/corpus/deny-baseline.json` 的 5 条应归零。⑩ 同轮复述去重（P-021）：`mode.py` 判定头改为「〔首步〕复述需求边界并确认（同轮不重复）」并压缩回 420 字预算（plan 415 / build 419）；pi 扩展与模板 `skill/assets/hooks/pi.ts` 在同轮第二次及以后的 `context` 注入剔除 `〔首步〕…；` 段（`input` 新消息重置计数），避免每步重复要求复述；`selftest` case 65 补首步限定断言。⑪ 限制体系单一真源（T-047/T-049/T-050 + T-048 残余）：`tools/limits.patch`（受保护路径，人工终端 `release.py` 应用）在 `_common.py` 建 `LIMITS` 表（`cmd_audit_max`/`reason_audit_max`/`reason_hint_max`/`feedback_cmd_max`/`brief_max`/`pending_max_*`/`mode_max_slots`/`audit_max_bytes`/`max_code`/`sql_max`/`sql_limit_max`/`sql_default_limit`/`approval_result_max`），`limit(name)` 读 `config.json` 的 `limits.<key>`（非法值回退默认），各模块常量改为引用生效值，超限报错带实际值与上限；`doctor` 主输出与 `--diagnostic` 增「限制」；文档工具侧 `ai_doc` 索引正文截断 180→320、`retrieval` 变体 16→64。另将 T-040/T-046/T-054 置已完成（pi 实机证据：delegated 子会话为 build、内部工具逐个过 gate、audit `host:true`）；T-048 的 `pending` 显示截断 `target[:23]` 留待下一份规则层补丁。⑫ 复述去重彻底化（P-022）：`tools/restate-scope.patch` 去掉 `mode.py` `PLAN_MINIMAL` 的「方案未确认先复述」（与〔首步〕句重复且每步注入）；`AGENTS.md`、`AGENTS.md.template`、`skill/assets/example-AGENTS.md`、`docs/使用说明书.md`、`skill/references/01-模型与边界.md`、`skill/SKILL.md` 统一改为「接到新需求先复述理解与边界一次（同轮后续步骤不重复复述）」，保留「复述」「确认」关键词供 `verify.py` 建议项检查；`selftest` case 65 断言注入不再含「方案未确认先复述」。⑬ WorkBuddy 血缘探针（T-056/T-028）：在 WorkBuddy 会话实测子代理（Agent）内 Read 触发 PreToolUse 且沿用父 session 槽（同 session_id、继承父模式，无独立子槽；事件无 parent_session_id/agent_id 字段，模板未订阅 SubagentStart）；新增 `tools/workbuddy-lineage.patch`（受保护路径：`doctor.py` 矩阵 workbuddy 行改已实测、`selftest.py` 断言同步，临时副本应用后 107/107）。T-028/T-056/D-039 进展与边界已回填。
- 升级：源仓库人工终端 `py -3 tools/release.py`（应用补丁→校验→重建产物→全宿主更新→提交推送→自动打 v<日期> tag→Actions 出 agov.pyz 附件）；下游推荐 `irm https://github.com/Feseis/agent-governance/releases/latest/download/agov.pyz -OutFile agov.pyz; py -3 agov.pyz`（升级重跑同一命令），再把安装器输出的「【贴给 AI 的对齐指令】」贴给下游 AI；旧版产物目录方式仍可用。
- 验证：`agov.pyz` 在临时空目标全新安装、在已装目标重跑走升级（0 文件复制、保留 AGENTS.md 与 knowledge、UPSTREAM 出「本次更新」）；`tools/ci.py` 全通过（含 zipapp 冒烟、SNAPSHOT、verify 30/30）；真实 Release 附件待首次 tag 推送验证（T-041）；另 W4 审计回放：新增 `evaluation/corpus/deny-corpus.json`（32 条 fall 脱敏用例，保留原字段，顶层 `version`/`source`/`items`）、`evaluation/replay_audit.py`（纯标准库，把 `command` 适配为 `tool_input.command` 调用 `gate.decide`，输出期望/实际 ALLOW·DENY + rule 对比表，支持 `--corpus`/`--baseline`/`--json`，退出码 0 一致 / 1 翻转 / 2 语料错误）、`evaluation/corpus/deny-baseline.json`（11 条待 W1-a/W1-b 规则补丁修复的已知翻转），`tools/ci.py` 新增「审计语料回放」步骤（语料存在才运行，新增翻转按 CiError 报错）；W2 改 `.agov/docs/ai_doc.py`，`selftest_docs.py` 46/46（新增 43–46）；计数同步 42→46（AGENTS.md、docs/使用说明书.md、skill/references/04-排障与验收.md）；两份规则层补丁在仓库外副本验证 `selftest.py` 107/107，应用后需清空 `deny-baseline.json` 的 11 条已知翻转。

## 2026-12-26（pi 宿主适配：薄传输层扩展、全宿主统一更新、计数守卫补齐）

- 改动：① 新增 pi 宿主接线（模板 `skill/assets/hooks/pi.ts`，源仓库自举写入 `.pi/extensions/agent-governance.ts`）：pi 没有外部命令 hook，宿主侧是运行在 pi 进程内的 TypeScript 扩展，只做**薄传输层**——`input`（用户消息）→ `mode.py set --stdin-json`；`context`（每次模型请求前）把判定说明临时挂到当次请求（不落会话记录）；`tool_call`（工具执行前，含嵌套调用）→ `gate.py`，退出码 2 → `{block:true, reason}`；脚本/解释器缺失、超时（30 秒）与异常一律 fail-closed；找不到 `.agov/hook/gate.py` 的非 agent-governance 仓库静默放行；`AGENT_GOVERNANCE_HOST=1`/`AGENT_GOVERNANCE_ADAPTER=pi`，过滤 `WindowsApps` 下的 Python 别名并回退 `py -3`。② `install.py`/`_installation.py` 新增 `pi` 宿主与默认全宿主 `trae,codex,workbuddy,pi`（非 JSON 扩展模板：一致不动、不同则原位覆盖）；`release.py` 全宿主回读校验支持 pi 扩展文件；`package.py` 分发 `assets/hooks/pi.ts`；`verify.py` 加 pi 扩展静态检查；`ci.py` 加 pi 写入/幂等/覆盖断言；`tools/check_consistency.py` 新增「全宿主」与「.pi/extensions」口径守卫。③ 规则层补丁 `tools/pi-adaptation.patch`（人工终端双击根目录 `release.cmd` 或 `py -3 tools/release.py` 自动应用并清理）：`_common.host_adapter()` 登记 `pi`（只影响审计/诊断归因，判定不变）、`READ_TOOLS` 补 `tool_search`（与 `toolsearch` 同义）、`doctor.py` 加 pi 覆盖提醒、`selftest.py` 扩展 88/107（用例数保持 107）、`.agov/hook/README.md` 加 pi 宿主配置与探针清单。④ 文档：全宿主统一更新口径写入 AGENTS.md、README、SKILL、references/02、使用说明书；references/02 新增 pi 段、references/05 新增 pi 权限兜底段；`prompts/06-反馈.md` 加 pi 核对项；标识页重建。⑤ 修计数漂移：AGENTS.md 三处文档回归计数（39、41/41 → 42）；`check_consistency.py` 计数守卫补「（N/N）」与「文档回归 N」形态。新增决策 D-060、D-061。
- 升级：源仓库人工终端双击根目录 `release.cmd`（自动应用 `tools/pi-adaptation.patch` 并清理、校验、重建产物、全宿主更新含本仓库 `.pi/extensions/agent-governance.ts`、提交推送）；pi 里需**信任当前项目**（project trust）才会加载 `.pi/extensions`；目标项目重新复制 `agent-governance-installer/` 后双击 `install.cmd`。
- 验证：临时副本应用补丁后 `selftest.py` 107/107、`selftest_docs.py` 42/42、`check_consistency.py`、`build_whatis.py --check`、`ai_doc.py check`、`tools/ci.py` 全通过（pi 模板与安装链路在临时空目标与 `ci.py` 冒烟断言覆盖）；实机 pi 探针（信任项目后 plan 写被拒且 `audit` 记 `host=true`、末词 `do` 后放行）待人工验收。

## 2026-12-26（fall 二次反馈：PowerShell 括号只读、plan 例外单一真源、锚点批量迁移、git 暂存护栏与 checks tier）

- 改动：① 规则层补丁 `tools/feedback-2026-12-26c.patch`（人工终端双击根目录 `release.cmd` 或 `py -3 tools/release.py` 自动应用并清理）：`shell_lex.py` 记录括号深度、只在顶层拆 `; | &` 换行；`cmd_policy.py` 对 `(...)`/`@(...)` 加属性/索引链递归判定（内层全只读且后缀仅 `.Prop`/`[i]` 判 read；方法调用、静态调用、赋值、内层非只读仍拒），单 token 变量属性 `$x.Count` 判 read；`script_effects.py` 新增 `PLAN_WRITE_EXCEPTIONS` 作为 plan 例外单一真源（当前仅 `pending.py add`），`mode.py` 注入头与 `PLAN_MINIMAL` 由它派生（纯问答 plan 也说明例外）；`gate.py` 新增 `R-GIT-PROTECTED`：build 下 `git add` 显式 pathspec 命中受保护路径或上游同步文件（`commit_guard_paths`，默认 `.agov/UPSTREAM.md`、`.agov/CHANGELOG.md`、`.agov/INSTALLATION.json`、`.agov/.install-journal.json`）直接拒，全量暂存/`commit -a`/裸 `git commit` 运行时查 git 状态与已暂存清单，受保护 dirty 或已暂存即拒、干净放行、查询失败 fail-closed；`selftest.py` 扩展 34/70/71（用例数保持 107），`.agov/hook/README.md` 同步。② `ai_doc.py` 新增 `remap-anchor`（`--map` 可重复/`--map-file`/`--dry-run`/`--no-dump`，整段或前缀替换、保序去重、幂等、单事务写 `anchor`+rev 并同步 dump/export，列出正文仍提及旧路径的条目）；`script_effects.py` 登记其写面（`--dry-run` 为 read）；`retrieval.py` 增 `route_pattern_matcher`；`check_knowledge.py` 对 `scope`/`exclude` 零匹配仓库文件告警（`--strict` 下失败）；`selftest_docs.py` 扩展 31、新增 42（41→42）。③ `check_all.py` 的 `checks.json` 每项可选 `tier: auto|manual`（`manual` 为人工/专项检查，默认 SKIP、`--include-manual` 才执行，非法值报错）；`tools/package.py` 把 `prompts/06-反馈.md` 以 `feedback-prompt.md` 分发到产物根，`installer-README.md`/使用说明书/SKILL/references 同步。④ 文档口径：references/01/03/04/06、使用说明书、SKILL、example-AGENTS、AGENTS.md.template、根 AGENTS、prompts/06 同步 PowerShell 括号只读、plan 例外单一真源、`remap-anchor`、scope 零匹配、checks tier、`R-GIT-PROTECTED`、运行中本地库（`-wal`/`-shm`）提交提醒、宿主并发上限（Trae 实测 5）与 `ParseFailed`/recycle-bin 属宿主噪声的区分；新增 D-059、T-039。
- 升级：源仓库人工终端双击根目录 `release.cmd`（自动应用 `tools/feedback-2026-12-26c.patch` 并清理、校验、重建产物、更新宿主、提交推送）；目标项目重新复制 `agent-governance-installer/` 后双击 `install.cmd` 并由下游 AI 按 `.agov/UPSTREAM.md` 对齐 `AGENTS.md`；下游可用 `ai_doc.py remap-anchor` 迁移锚点、给 E2E 等人工检查在 `.agov/checks.json` 标 `"tier": "manual"`，并注意受保护/上游同步文件不再能被 agent 的 `git add`/全量暂存混入提交。
- 验证：规则层补丁在应用后的临时副本 `selftest.py` 107/107、`selftest_docs.py` 42/42、`check_consistency.py`、`build_whatis.py --check`、`ai_doc.py check --verify`、`tools/ci.py` 全通过（SNAPSHOT 56 文件哈希一致、临时安装 verify 通过）；补丁由人工终端 `release.py` 应用后复跑。

## 2026-12-26（D-058 复核补丁：动态写目标/sink 级判定、awk -e/-l 选项、check_all 口径）

- 改动：① 规则层补丁 `tools/feedback-2026-12-26b.patch`（人工终端双击根目录 `release.cmd` 或 `py -3 tools/release.py` 自动应用并清理）：`py_analysis.py` 解析 `Path.cwd()`/`Path(".")`/`os.getcwd()`/`os.path.abspath|realpath` 动态根；`analyze_script(code, cwd=)` 对可解析脚本的 unknown 返回写/执行 sink 及其传递赋值的 `risk_literals`；`gate.py` 据此按实际写目标判定（注释/无关替换数据里的受保护字样不再误伤，sink 内受保护字面量/变量别名/exec 仍拒，语法错误等无法解析仍回退行内扫描）；`cmd_policy.py` 的 `_awk_spec` 合并所有 `-e/--source`（含贴写与 `=` 形式）程序后统一扫描，拒绝 `-f`/`-l`/`--load`/非 inplace 的 `-i`/未知 `-` 选项与缺值；`selftest.py` 扩展用例 49/50（动态根/未知根/变量别名/通配根、多 `-e`/`--source`/`--`/`-l`/未知选项；用例数保持 107），`.agov/hook/README.md` 同步。② `skill/scripts/check_all.py` 输出标签改为 `verify.py（安装/形态）` 与 `ai_doc 条目 verify`，汇总后固定输出口径行（区分两类 verify，条目 verify 默认不执行）；`skill/references/04-排障与验收.md`、`docs/使用说明书.md`、`skill/SKILL.md` 补 `.agov/checks.json` 示例与口径说明。③ 更新 D-058/T-038 进展。
- 升级：源仓库人工终端双击根目录 `release.cmd`（自动应用 `tools/feedback-2026-12-26b.patch` 并清理、校验、重建产物、更新宿主、提交推送）；目标项目重新复制 `agent-governance-installer/` 后双击 `install.cmd`；项目可在根目录按需新建 `.agov/checks.json` 接入 gradle/node/asset_gate 等检查（格式见使用说明书 §3.5）。
- 验证：临时副本 `git apply --check/apply` 通过；`selftest.py` 107/107、`selftest_docs.py` 41/41、`check_consistency.py`、`build_whatis.py --check`、`ai_doc.py check --verify` 98 篇 0 项不通过、`tools/ci.py` 全通过（SNAPSHOT 55 文件一致、临时安装 verify 29/29、`check_all` 输出新口径）。

## 2026-12-26（fall 使用反馈内化：注入减负、只读精细化、轻量档与校验/同步入口）

- 改动：① 规则层补丁 `tools/feedback-2026-12-26.patch`（人工终端双击根目录 `release.cmd` 或 `py -3 tools/release.py` 自动应用并清理）：`mode.py` 注入压缩与分层——纯问答 plan 只留最小约束（新增 `PLAN_MINIMAL`：问答确认≠授权+验证档），去重授权行与契约重复表述，改动类（全文扫描改动词与 `PATH_RE` 路径/文件类型，Python/JS 语义一致）加结构判定契约（轻量改动一句根因→落点，触发条件才展开四格+边界矩阵），检索类加外搜提醒，build 恒全量；触发摘要按首轮/改动类/检索类/build 注入（纯问答后续轮省略）；判定头说明宿主默认模式不参与判定并引导用户用「… do」回复；补 `todo`/`undo`/`do。` 边界说明；新增 `py_analysis.py`（`readonly_expr` 严格 AST 只读白名单：json/re/math/datetime/pathlib/collections/itertools/string 只读属性与只读方法、open 仅只读模式，拒绝 os/sqlite3/json.dump/写方法/dunder/getattr/动态调用；`analyze_script` 提取写/执行目标）；`cmd_policy.py` 对 `python -c` 命中白名单判 read、`awk` 无写/管道/system 时保守只读（`-i inplace` 按 write）；`gate.py` 对 build 下 Python 内联脚本（`-c`/heredoc）按实际写目标判受保护路径（字符串/注释含受保护字样放行，无法解析的写/执行回退行内扫描 fail-closed），hint 补 `ai_doc.py --read-only check`、`sqlite_ro.py` 用法、`check_all` 只读替代；`script_effects.py` 登记 `ai_doc.py sync` 写面与 `scripts/check_all.py`（`--verify` 归 `R-STATE-WRITE`）；`selftest.py` 扩展 30/49/50/56/57/68/76/105/106 断言（用例数保持 107），`.agov/hook/README.md` 同步。② `ai_doc.py` 新增 `sync`（一次刷新 dump+export+已启用 `.agov/view`，提示 `check_knowledge --strict` 与索引同步）、`new --section-file 名称=路径`、`edit --from-file -` 读 stdin；`selftest_docs.py` 用例 40 扩展（用例数保持 41）。③ `skill/scripts/check_all.py` 支持项目级 `.agov/checks.json`（`version: 1`，`checks: [{name, command, timeout}]`，目标目录执行并计入汇总）、`--verify` 透传 `ai_doc check --verify`（人工/CI）、输出区分 `verify.py` 与 `ai_doc` 条目 verify 条数并 `NOTE` 未执行数；`verify.py` 对 `agent-governance-installer` 目录未入库的脚本引用提示可跳过。④ 协议与文案：`AGENTS.md.template`、`skill/assets/example-AGENTS.md`、根 `AGENTS.md`、`skill/references/01`/`03`/`04`、`skill/SKILL.md`、`docs/使用说明书.md`、`README.md`、`prompts/06-反馈.md` 同步轻量档、宿主默认模式说明、软化回执措辞（不写空泛「无需沉淀」，有内容才写、全无省略）、installer 跳过说明与新命令说明；`tools/check_consistency.py` 增补 `checks.json`/`--verify`、`py_analysis`/`sqlite_ro.py`、宿主默认模式/轻量档守卫与过期短语；`tools/build_whatis.py`/`tools/whatis_template.html` 同步新注入结构、`PATH_RE` 与样例并重建 `docs/what-is-agent-governance.html`；新增决策 D-058、待办 T-037/T-038。
- 升级：源仓库人工终端双击根目录 `release.cmd`（或 `py -3 tools/release.py`，自动应用 `tools/feedback-2026-12-26.patch` 并清理、校验、重建产物、更新宿主、提交推送）；目标项目重新复制 `agent-governance-installer/` 后双击 `install.cmd` 并由下游 AI 按 `.agov/UPSTREAM.md` 对齐 `AGENTS.md`；项目可按需新建 `.agov/checks.json` 把 gradle/node/asset_gate 等项目检查接入 `check_all.py`（`--verify` 仍仅人工终端/CI）。
- 验证：临时副本应用补丁后 `tools/ci.py` 全通过（`selftest.py` 107/107、`selftest_docs.py` 41/41、`check_consistency.py`、`build_whatis.py --check`、`ai_doc.py check --verify` 98 篇 0 项不通过、打包 SNAPSHOT 55 文件哈希一致、临时安装 verify 29/29、`check_all.py` 通过 5/跳过 1）；标识页页面 JS 样例 13/13；`git apply --check` 通过。

## 2026-12-26（AGENTS.md 工作流参考随安装下发，由下游 AI 对齐）

- 改动：`skill/scripts/install.py` 每次安装/升级（含 `--only hook|docs|knowledge`）把上游 `AGENTS.md.template` 刷新到目标只读参考 `.agov/AGENTS.md.template`（走安装日志可回滚），不覆盖项目自有 `AGENTS.md`；`.agov/UPSTREAM.md` 新增「给下游 AI：AGENTS.md 工作流对齐」段，由安装器检测旧收尾短语、缺失工作流标记与缺失章节并写入待办与做法指令（下游 AI 阅读参考后合并更新，不靠人手工合并）；`skill/scripts/verify.py` 新增 `.agov/AGENTS.md.template` 就位硬检查与 `AGENTS.md` 工作流待对齐告警；`AGENTS.md.template`/`skill/assets/example-AGENTS.md` 头部、安装器输出、`skill/SKILL.md`、`docs/使用说明书.md`、`README.md`、安装包 `README.md`/`AGENTS.md`、`prompts/06-反馈.md`、`skill/references/03-文档资产.md` 同步；新增决策 D-057。
- 升级：源仓库人工终端双击根目录 `release.cmd`（或 `py -3 tools/release.py`）；目标项目重新复制 `agent-governance-installer/` 后双击 `install.cmd`，再由下游 AI 阅读 `.agov/UPSTREAM.md` 待办与 `.agov/AGENTS.md.template` 更新 `AGENTS.md`（已有原文不被覆盖）。
- 验证：临时副本 `compileall`、`check_consistency.py`、`build_whatis.py --check`、`selftest_docs.py` 41/41、`ai_doc.py check`、`tools/ci.py` 全通过；隔离用例：旧 `AGENTS.md` 目标安装后原文不变、`.agov/AGENTS.md.template` 含关键口径、`UPSTREAM.md` 列 6 项待办、`verify.py` 参考检查 PASS 且给出待对齐告警；新装目标生成 `AGENTS.md`、`UPSTREAM.md` 显示已对齐、`verify.py` 无待对齐告警；`--only hook --force` 仍刷新参考。

## 2026-12-26（收尾指令块与回执按需输出）

- 改动：`AGENTS.md`、`AGENTS.md.template`、`skill/assets/example-AGENTS.md`、`skill/references/03-文档资产.md`、`docs/使用说明书.md` §4.6、`skill/SKILL.md` 统一改为：指令块仅按需（有需用户复制到人工终端执行的命令才给「【需要你输入的指令】」代码块，没有就整块省略，不写空占位）；回执四行有内容才写一行（docs/knowledge/todo/审查场景 任一项有落盘/待写入/命中才写，全「无」省略；改了文档/知识库或建/转/关 T-xxx 必须写对应行）；`tools/check_consistency.py` 守卫改查新口径并把旧短语加入过期清单；新增决策 D-056。`tools/release.py` 自身固定指令块保留不变，不改 `.agov/hook`。
- 升级：无需人工终端动作；目标项目按需重新复制 `agent-governance-installer/` 双击 `install.cmd` 即可获得新模板与协议。
- 验证：`check_consistency.py`、`selftest_docs.py` 41/41、`ai_doc.py check`、`build_whatis.py --check`、`tools/ci.py` 全通过；活跃文档旧口径残留为空；产物重打包 SNAPSHOT 校验通过。

## 2026-12-26（release.cmd 移到仓库根；installer 根新增 README/AGENTS 导航）

- 改动：`tools/release.cmd` 移到源仓库根目录 `release.cmd`（`cd /d "%~dp0"`，纯 ASCII+CRLF）并删除 `tools/release.cmd`，`AGENTS.md`、`docs/使用说明书.md`、`README.md`、`skill/SKILL.md` 同步引用；`tools/package.py` 在产物 `agent-governance-installer` 根新增 `README.md`（人读包导航：包定位、目录地图、安装/升级/回滚、文件归属与上下游边界）与 `AGENTS.md`（AI 薄索引：只放包卡与命令/模块路由），源文件为 `skill/assets/installer-README.md`、`skill/assets/installer-AGENTS.md`，纳入 `assets/SNAPSHOT.txt` 与 OWNED 覆盖清理（OWNED 同时补齐 `CHANGELOG.md`、`install.cmd`、`what-is-agent-governance.html`）；新增决策 D-055。
- 升级：源仓库人工终端改为双击根目录 `release.cmd`（或 `py -3 tools/release.py`）；目标项目重新复制 `agent-governance-installer/` 后双击 `install.cmd`。
- 验证：`compileall`、`check_consistency.py`、`build_whatis.py --check`、`selftest.py` 107/107、`selftest_docs.py` 41/41、`ai_doc.py check`、`tools/ci.py` 全通过（SNAPSHOT 54 文件哈希一致、临时安装验证 28/28）；隔离副本从其它目录运行根 `release.cmd`，cwd 落到仓库根并调用 `tools/release.py`；重新打包后产物根含 `README.md` 与 `AGENTS.md` 且 SNAPSHOT 覆盖。

## 2026-12-26（修复双击 .cmd 在中文字符页下乱码报错）

- 改动：`tools/release.cmd` 与 `skill/assets/install.cmd` 改为纯 ASCII 文案 + CRLF（去掉批处理内中文 echo，保留 `chcp 65001` 供 Python 中文输出）；原因是 UTF-8 中文在 cmd.exe 按 GBK 解析时出现「'F8' 不是内部或外部命令」「'旂敤' 不是内部或外部命令」并可能打断发布流程。产物打包仍统一转 CRLF，ASCII 内容不变。
- 升级：在源仓库重新双击 `tools/release.cmd` 完成本轮发布；下游目标项目重新复制 `agent-governance-installer/` 后双击 `install.cmd`。
- 验证：隔离副本 `cmd /c release.cmd` 正常调用 `release.py`（退出码 0、无乱码错误）；打包后 `install.cmd` 校验为 ASCII+CRLF，隔离目标实测旧 `agent/`→`.agov/` 迁移、自定义 knowledge 保留、AGENTS.md 改写、宿主接线升级与自检 107/107 通过。

## 2026-12-25（改名 agent-governance：.agov 隐藏目录、installer 产物与 fall 解绑）

- 改动：项目名 agent-kit→agent-governance、安装目录 agent/→.agov/、产物 agent-kit-skill→agent-governance-installer，环境变量 AGENT_KIT_*→AGENT_GOVERNANCE_*，默认 `protected_paths` 改为 `.git`、`.agov/hook`、`.agov/state`；全部脚本/模板/文档/示例/标识页路径同步改为 `.agov`（隐藏目录不可作 Python 包名，移除 `python -m agent.*` 模块入口，统一脚本路径调用；固定注入预算 400→420 字）。`tools/release.py` 彻底解绑 fall：删除 `.release-target`、默认目标、`--target/--apply-target` 与下游指令块，只做补丁应用/校验/重建产物/更新宿主/提交推送；`tools/release.cmd` 双击运行。产物根新增 `install.cmd`（CRLF）：把 `agent-governance-installer/` 复制到目标仓库根目录后双击，自动以包上一级目录为目标安装 `.agov/`、升级宿主接线并校验；`skill/scripts/install.py` 自动迁移旧 `agent/`→`.agov/`（保留自定义 knowledge、改写 AGENTS.md 旧路径、删除旧目录、迁移旧状态目录）并归一名识别历史宿主命令。规则层改名以补丁 `tools/rename-to-agov.patch` 交人工终端应用；文档同步 README、AGENTS 及模板/示例、使用说明书、SKILL、references、prompts、CHANGELOG、对外标识页 `what-is-agent-governance.html`，新增决策 D-054。
- 升级：源仓库人工终端双击 `tools/release.cmd`（或 `git apply tools/rename-to-agov.patch` 后 `py -3 tools/release.py`）；下游目标项目把 `agent-governance-installer/` 复制到仓库根目录双击 `install.cmd`（旧 `agent/` 自动迁移并删除），随后重启宿主；fall 等目标项目与 agent-governance 独立，不再由 release 复制/同步。
- 验证：临时副本 compileall、`selftest.py` 107/107、`selftest_docs.py` 41/41、`check_consistency.py`、`build_whatis.py --check`、`tools/ci.py` 全通过；隔离目录实测 `install.cmd` 旧 `agent/`→`.agov/` 迁移、自定义 knowledge 保留、AGENTS.md 改写与宿主接线升级通过。

## 2026-12-25（联网默认访问资料、子代理默认放行与反馈上下文采集）

- 改动：规则层补丁 `tools/hook-default-allow.patch`（人工终端双击 `tools/release.cmd` 或 `git apply tools/hook-default-allow.patch` 后 `py -3 tools/release.py`）：`net_guard.py` 资料访问放行、依赖安装/拉取仍需授权；`gate.py` 委托类（Agent/DeferExecuteTool/SendMessage/TeamCreate）默认放行并继承会话模式；`cmd_policy.py` 补 HTTP 只读识别与 `gh`/`du`/`tasklist`/`node --version`/`git branch -vv`/`git config --get-*`/`git count-objects` 白名单；`_common.py`/`mode.py`/`host_runtime.py` 反馈事件增脱敏用户消息全文（`feedback_capture_prompt` 可关、仅本地状态目录不入库）、`policy` 的 `reason`/`hint`/`tool_kind`/`cmd_full`/`cmd_len`、`observe` 的 `session`/`rules`/`exit_code`，写失败/裁剪计数写 `feedback/.health.json`；`feedback.py` 增 `denies`、`summary/report --json`、`status` 健康/上下文、`export --include-context`；新增双击脚本 `tools/release.cmd`（`release.py --apply-target`）。文档同步 `AGENTS.md`/模板/示例、`skill/references/01`/`02`/`04`/`05`、`README.md`、`skill/SKILL.md`、`docs/使用说明书.md`、`prompts/06-反馈.md`；新增决策 D-053（取代 D-041 委托默认拒绝与 D-049 回环 HTTP 不开放部分）；`tools/build_whatis.py` 增 `curl-fetch` 样例并重建 `docs/what-is-agent-governance.html`。
- 升级：源仓库人工终端双击 `tools/release.cmd`（或 `git apply tools/hook-default-allow.patch` → `py -3 tools/release.py`）；下游用新版产物 `scripts/install.py --target . --only hook --force --host none` 与 `--only docs --force --host none` 同步并重启宿主；`delegate_readonly_adapters` 仅兼容保留。
- 验证：临时副本应用补丁后 `compileall`、`selftest.py` 107/107、`selftest_docs.py` 41/41、`check_consistency.py`、`build_whatis.py --check`、`tools/ci.py`；真实仓库待双击 `tools/release.cmd` 应用补丁并重建产物/同步 fall。

## 2026-12-25（package.py --commit：自动重建产物后提交并推送产物仓库）

- 改动：`tools/package.py` 新增 `--commit`——产物目录是 git 仓库时重建并核对 SNAPSHOT 后自动 `git add -A` + `git commit`（`chore: 同步 YYYY-MM-DD 产物`），再按「commit 后直接 push」口径推送（有上游直接 push、无上游有 origin 用 `git push -u origin HEAD`、无远端跳过；失败不 force/不改远端，退出码 1）；非 git 目录、无改动跳过；不加 `--commit` 仍只覆盖文件。抽出共用 `tools/gitops.py`（`dirty_lines`/`commit_all`/`push_repo`），`tools/release.py` 改为复用同一实现，产物提交与推送行为不变。同步 `AGENTS.md`（打包命令与非常规约定）、`docs/使用说明书.md` §7.2、`skill/SKILL.md` §6、`README.md` 发布形态；新增决策 D-052。
- 升级：无下游动作；源仓库 ci 全过后的自动重建命令改为 `py -3 tools/package.py --to ..\agent-governance-installer --commit`。
- 验证：临时产物仓库用例（`--commit` 有改动提交且第二次干净跳过、非 git 跳过、不带 `--commit` 不提交、无上游 `-u origin HEAD`、无远端跳过、推送失败退出码 1）；`release.py --dry-run`、`selftest.py` 107/107、`selftest_docs.py` 41/41、`check_consistency.py`、`tools/ci.py` 全过。

## 2026-12-25（T-036：release.py 提交后自动 push）

- 改动：`tools/release.py` 在提交源仓库与产物仓库后按「commit 后直接 push」口径自动推送：有上游直接 `git push`，无上游但有 `origin` 时 `git push -u origin HEAD` 建跟踪，无远端跳过，detached HEAD 或推送失败记为失败（不 force、不改远端）；任一仓库推送失败不阻断另一仓库推送，结束汇总与指令块展示推送状态并以退出码 1 返回；新增 `--no-push` 跳过推送，`--dry-run` 计划与指令块同步显示推送；文档同步 `AGENTS.md` 命令表与 `docs/使用说明书.md` §7；D-050 增补修订，T-036 已完成。
- 升级：无需下游动作（仅源仓库发布脚本）；再次发布仍直接运行 `py -3 tools/release.py`。
- 验证：临时 git 仓库 7 组用例（有上游 push、无上游 `-u origin HEAD`、无远端跳过、detached HEAD 失败、`--no-push`、非 git 仓库跳过、远端不可达失败）；`release.py --dry-run` 计划与指令块更新；`selftest.py` 107/107、`selftest_docs.py` 41/41、`check_consistency.py`、`tools/ci.py` 全过。

## 2026-12-25（对外标识页 what-is-agent-governance、AI 视角 hook 提示模拟器、commit 后直接 push）

- 改动：新增对外标识页 `docs/what-is-agent-governance.html`（模板 `tools/whatis_template.html`、生成器 `tools/build_whatis.py`）：三层结构、一次请求时序、机制速查、接入步骤，以及 AI 视角 hook 提示模拟器（用户消息 / 场景 / 首轮与挂起开关 → 真实 `additionalContext` 分段与原始 JSON；另一页签为 `PreToolUse` 拦截样例的规则码/reason/hint/输出；页内 JS 镜像判定与内嵌样例逐条自检）；生成器从 `.agov/hook/mode.py`、`gate.py` 真源导入正则、契约文案与判定输出，`--check` 比对入库页面。发布与守卫：`tools/package.py` 增 `what-is-agent-governance.html`（产物根）与打包前 `--check` 预检；`tools/ci.py` 增「标识页与规则同源」；`tools/check_consistency.py` 校验三文件存在、提交口径关键字与模板/示例推送行一致；`skill/references/03` 协议同步清单新增标识页一行，`skill/SKILL.md` 产物约定与参考清单、`README.md`、`docs/使用说明书.md` §9 登记入口；新增决策 D-051。推送策略改为「自动 commit 后直接 push」（同一 build 授权轮内；无上游先 `git push -u origin HEAD`；推送失败不 force、不 rebase、不改 remote，只报告；force/remote/整仓还原/发布仍归用户）：同步 `AGENTS.md`、`AGENTS.md.template`、`skill/assets/example-AGENTS.md`、`README.md`、`skill/SKILL.md`、`skill/references/01`/`03`/`04`/`06`、`docs/使用说明书.md`、`CONTRIBUTING.md` 与 `tools/check_consistency.py`；D-034 修订。规则层仅文案：补丁 `tools/push-after-commit.patch` 改 `gate.py` 的 plan-push 提示与 docstring、`.agov/hook/README.md` 3b 行、`selftest.py` case 69 标题（断言不变，用例数保持 107）。
- 升级：源仓库人工终端直接运行 `py -3 tools/release.py`（启动时自动 `git apply` 并清理 `tools/push-after-commit.patch`，随后校验 → 重建产物 → 更新宿主 → 提交源仓库与产物仓库 → 输出下游指令块）；下游用新版产物 `scripts/install.py --target . --only hook --force --host none` 同步规则层文案，并按其 `AGENTS.md` 更新「提交」段为 commit 后直接 push；新产物根多出 `what-is-agent-governance.html`，可单独分发或作为对外介绍页。
- 验证：`py -3 -m compileall -q agent tools skill/scripts`；`py -3 tools/build_whatis.py --check`（12 条消息样例 + 9 条拦截样例）；`py -3 tools/check_consistency.py`；`py -3 .agov/hook/selftest.py`（107/107）；`py -3 .agov/docs/selftest_docs.py`（41/41）；`py -3 .agov/docs/ai_doc.py check`；`py -3 tools/ci.py` 全过；页面浅色/深色/窄屏与模拟器交互页面冒烟通过。

## 2026-12-25（release 一站式收尾：补丁自动应用与清理、产物仓库自动提交、fall 全宿主安装指令块）

- 改动：`tools/release.py` 启动时扫描 `tools/*.patch`：`git apply --check` 通过则应用并删除补丁；已应用（`--reverse --check` 通过）自动识别并清理；两者都失败即停并报文件与 git 输出；`--dry-run` 只打印计划。产物仓库有改动自动提交（`chore: 同步 YYYY-MM-DD 产物`，`--skip-product-commit` 跳过）。下游默认目标读仓库根 `.release-target`（当前 `D:/Program/program/fall`）、环境变量 `AGENT_GOVERNANCE_DOWNSTREAM` 或 `../fall`；成功/预览指令块输出 fall 目录安装全流程（固定全宿主 `trae,codex,workbuddy`：`install.py --only hook,docs --force --host none`、`install.py --host trae,codex,workbuddy`、`selftest.py`、`selftest_docs.py`、`verify.py --inventory`、`doctor.py`，提交以 install.py 交接命令为准）；默认只输出指令，`--apply-target` 由脚本顺带执行安装与校验。删除 4 个已应用补丁（`audit-report`、`plan-readonly-gaps`、`hook-ps-pending`、`mode-minimal`）与空清单 `tools/pending-patches.txt`，新增 `.release-target`；修 D-040/D-046/T-030/D-049/T-034/T-035 锚点；新增决策 D-050（取代 D-046 中删除清单应用机制的取舍）；同步 `AGENTS.md`、`docs/使用说明书.md`、`skill/references/01-模型与边界.md`。
- 升级：人工终端运行 `py -3 tools/release.py`（可先 `--dry-run`）；下游升级直接按结尾指令块在 fall 目录执行（全宿主）。
- 验证：副本测补丁已应用清理/未应用应用/坏补丁失败三路径、产物提交 dirty/clean/非 git/skip 四路径、dry-run fall 全宿主指令块；源仓库 `release.py --dry-run` 正常；`selftest.py` 107/107、`selftest_docs.py` 41/41、`check_consistency.py`、`tools/ci.py` 全过。

## 2026-12-25（fall 12-25 审计与反馈模式评估：日志聚合工具、只读白名单缺口）

- 改动：规则层补丁 `tools/audit-report.patch`（人工终端 `git apply` 后 `py -3 tools/release.py`）：`doctor.py` 读 `audit.1.jsonl`+`audit.jsonl` 两代，`--stats` 增按日期与指纹×规则分布，`--denies --group` 按规则/指纹/命令形态聚合并标出只读命令误拒候选，`--json` 输出结构化结果；`feedback.py report --since` 只读输出 M-001 反馈数据底稿 Markdown；`script_effects.py` 将 `feedback.py report` 纳入只读子命令；`selftest.py` 扩展 77/107 断言（用例数保持 107）；`.agov/hook/README.md` 同步。规则层补丁 `tools/plan-readonly-gaps.patch`（同样人工终端应用）：`cmd_policy.py` 的 `GIT_READ_SUBCMDS` 加 `check-ignore`、`READ_SIMPLE` 加 `javap`、`xargs` 仅后接只读白名单命令放行、`ForEach-Object` 脚本块内全部只读放行（跨管道断开的 `{... | ...}` 先合并），`selftest.py` 扩展 33/34 断言（用例数保持 107），README 同步；直接 `sqlite3` 与回环 HTTP 只读探测不放开（记 T-035）。文档同步 `prompts/06-反馈.md`、`skill/references/04-排障与验收.md`；新增决策 D-049、待办 T-034/T-035，P-062/P-063/P-064 转 T-031/T-032/T-033。
- 升级：人工终端按序执行 `git apply tools/audit-report.patch` → `git apply tools/plan-readonly-gaps.patch` → `py -3 .agov/hook/selftest.py`（107/107）→ `py -3 tools/ci.py` → `py -3 tools/release.py`；下游用新版产物 `scripts/install.py --target . --only hook --force --host none` 同步规则层，再复测 `doctor.py --denies --group`。
- 验证：临时副本按序应用两补丁后 `selftest.py` 107/107；fall 数据实测候选 8 条覆盖 git check-ignore/javap/xargs/ForEach-Object；源仓库 `compileall`、`selftest.py` 107/107、`selftest_docs.py`、`check_consistency.py`、`tools/ci.py`（补丁应用前基线；补丁后行为由副本断言覆盖）。

## 2026-12-25（fall/Codex 反馈：PowerShell 与 heredoc 数据区解析、pending proposed 转正与锁诊断、ai_doc new 一次写入）

- 改动：规则层补丁 `tools/hook-ps-pending.patch`（人工终端 `git apply tools/hook-ps-pending.patch` 后运行 `py -3 tools/release.py`）：`shell_lex.py` 识别 heredoc 与 PowerShell here-string 数据区并留在分段原文，`parse_segment` 解析时屏蔽数据区（plan 含数据区仍 fail-closed，解释器执行的正文保留受保护路径行内扫描）；`cmd_policy.py` 写动词只取真实路径参数（跳过 `-Value`/`-Encoding` 等选项值与表达式字面量），`gate.py` 的 `R-UNRESOLVED-TARGET` 原因指出动词与未解析片段，build 下 `pending.py add --kind proposed|todo` 拒绝（`R-PENDING-PROPOSED`）；`pending.py` 锁诊断区分锁文件打开失败（权限/占用，不可重试）与锁竞争超时（可重试）并保留 errno/winerror，`todo` 改 `proposed`（旧 `todo` 兼容映射），`resolve --ref` 必填；`mode.py` 更新 plan/build 契约文案；`script_effects.py` 登记 `promote-pending`；`selftest.py` 用例数保持 107（扩展 57/58/71）。文档侧：`ai_doc.py` 的 `new` 新增可重复 `--section 名称=正文` 与 `--status` 一次写完整条目，新增 `promote-pending` 把 open proposed 转 T-xxx 并自动 resolve（幂等）；`selftest_docs.py` 新增 40/41（39→41）。同步 `AGENTS.md`、模板、`SKILL.md`、`references/01`/`03`/`04`、`docs/使用说明书.md`、`.agov/hook/README.md`；新增决策 D-048。
- 升级：源仓库人工终端执行 `git apply tools/hook-ps-pending.patch` 后运行 `py -3 tools/release.py`；下游用新版产物 `scripts/install.py --target . --only hook --force --host none` 与 `--only docs --force --host none` 同步；已有旧 `todo` 挂起项自动按 `proposed` 读取，可用 `ai_doc.py promote-pending` 转正。
- 验证：临时副本应用补丁后 `selftest.py` 107/107、`selftest_docs.py` 41/41、`check_consistency.py`；源仓库 `compileall`、`selftest.py` 107/107（补丁前基线）、`selftest_docs.py` 41/41、`ai_doc.py check`、`check_consistency.py`、`tools/ci.py`。

## 2026-12-25（do 极简为末词开关、plan 只读白名单补 check_consistency、删除发布提醒）

- 改动：规则层补丁 `tools/mode-minimal.patch`（人工终端 `git apply tools/mode-minimal.patch` 后运行 `py -3 tools/release.py`）：`mode.py` 删除否定/问句/引号/围栏/长文本五层守卫与 7 个原因码，`classify_detail` 只认末词独立 `do` 或 `/do`（漏拒边界：`不要 do`、`what should I do`、代码块末 do 变 build）；删除 `_release_reminder`/`RELEASE_REMINDER_FMT` 与 `render_context` 的 release 参数；`script_effects.py` 将 `tools/check_consistency.py` 纳入只读白名单（`tools/ci.py` 仍拒）；`selftest.py` 用例 3/35/41/102/105/106 同步极简语义并新增白名单断言，用例数保持 107；`.agov/hook/README.md` 同步。文档同步 `docs/使用说明书.md`、`skill/references/01`/`03`/`04`；D-044 已废弃并由 D-047 取代；待办分流：T-010/011/013/016 转搁置，T-026/027/028/030 保留，T-029 重开 P-048/P-049 为 P-062/P-063；P-058/P-060/P-061 关闭，P-064 跟踪剩余 P2-P4。
- 升级：源仓库人工终端执行 `git apply tools/mode-minimal.patch` 后 `py -3 tools/release.py`；下游用新版产物 `scripts/install.py --target . --only hook --force --host none` 同步规则层。
- 验证：临时副本 `selftest.py` 107/107；源仓库 `compileall`、`selftest.py` 107/107（补丁前基线）、`selftest_docs.py` 39/39、`check_consistency.py`、`tools/ci.py`；补丁后行为由副本断言覆盖（`不要 do`/`what should I do`/`不改代码 do` → build，`do。`/`Do`/无标记 → plan）。

## 2026-12-25（过度设计检测 P0 清理：删已应用补丁、旧补丁应用器、release 清单机制与陈旧 workflow）

- 改动：删除 `tools/` 下 13 个已全部应用的 `.patch`（codex-feedback、feedback-auth-diagnostics、mode-classify-scope、mode-negation-words、p046-pending-race、p050-plan-shell、p055-feedback-calls、p055-feedback-selftest-fix、release-reminder、runtime-hook、workbuddy-adapter、workbuddy-multi-settings、workbuddy-user-settings）与 `tools/apply_hook_patch.py`；删除 `docs/workflow.html`（陈旧副本）；`tools/release.py` 去掉清单应用机制（删 `--manifest`、`_read_manifest`/`_rewrite_manifest`/`apply_manifest`，默认提交说明改「校验并重建产物」），保留校验→重建产物→更新宿主→自动提交；`tools/ci.py` 去掉 `candidate_ci` 与 `--candidate`（其引用的 `tools/runtime-hook.patch` 已删）；`AGENTS.md`、`docs/使用说明书.md`、`skill/references/01-模型与边界.md` 改为人工终端 `git apply <补丁>` 后运行 `tools/release.py`。新增决策 D-046（四层过度设计检测报告与后续批次）与挂起 P-057。未改 `.agov/hook`（受保护）：`.agov/hook/README.md` 仍引用 `apply_hook_patch.py`，待后续补丁清理（P-057 跟踪）。
- 升级：源仓库规则层补丁改由人工终端自行 `git apply <补丁>` 后再运行 `py -3 tools/release.py`；下游无需迁移，规则层未变（selftest 107/107、selftest_docs 39/39）。
- 验证：`py -3 -m compileall -q agent tools skill/scripts`、`py -3 .agov/hook/selftest.py`（107/107）、`py -3 .agov/docs/selftest_docs.py`（39/39）、`py -3 tools/check_consistency.py`、`py -3 tools/ci.py`、`py -3 tools/release.py --help` 与 `--dry-run`。

## 2026-12-25（下游 fall 反馈：预览阅读层重构，待办/检索/导航/知识库索引）

- 改动：`.agov/docs/ai_doc.py` 的 `view_bundle` 新增顶层 `meta`（项目名 `ROOT.name`、数据截至日、文档数/非历史/历史、检索权重规格 `SEARCH_SPEC`）与 `pending`（`read_pending(ROOT)` 的 open 项与错误；账本缺失/损坏降级不抛异常），两者计入 snapshot；`search_view_data` 复用 `SEARCH_WEIGHTS`/`SEARCH_ID_EXACT` 常量，`docs.json` 仍为 `schema_version: 1` 且字段不变。`.agov/docs/preview_template.html` 整体重构视图层：概览以项目名/数据截至为标题，挂起账本置顶紧凑展示，全部待办紧凑双列（首条待处理摘要、停滞天数、关联挂起，可按最近更新/停滞最久/编号排序），开发信息折叠；文档列表检索复用 CLI 权重（编号精确 +1000 > 标题 14 > 章节 4 > 正文 1，CJK 二元部分匹配）、相关度排序、多处命中 section、防抖 160ms、编号+Enter 直达、Esc 清空、↑↓ 选择、空关键词按类型/状态/编号前缀分组、含历史开关；筛选/排序/分组同步 URL，文档页「← 文档列表」保留来路筛选与滚动；上下篇限同类型并附同系列/同锚点分组；侧栏目录收编 `###` 子标题、标题锚点复制、跳入高亮关键词并定位；知识库库页渲染 `00-索引.md` 结构化条目并同步 URL；全局搜索 `#/search` 分组覆盖文档/知识库/挂起项；窄屏侧栏折叠为 details 不顶正文；结果行为真实链接。同步 `.agov/docs/selftest_docs.py` 新增 2 个用例（38 数据契约/pending/快照确定性/损坏降级，39 模板能力标记/离线约束；用例数 37→39）、`AGENTS.md`、`docs/使用说明书.md`、`skill/references/03-文档资产.md`、`skill/references/04-排障与验收.md`；新增决策 D-045。
- 升级：源仓库按常规跑 `py -3 tools/ci.py` 后自动重建产物；下游用新版产物 `scripts/install.py --target . --only docs --force --host none` 同步 `.agov/docs` 框架文件（含 `preview_template.html` 与 `ai_doc.py`），再执行 `py -3 .agov/docs/ai_doc.py export --view --out .agov/view` 重建本地预览；`docs.json` v1 与旧 hash 链接保持兼容，无需迁移数据。
- 验证：`py -3 -m compileall -q agent tools skill/scripts`、`py -3 .agov/docs/selftest_docs.py`（39/39）、`py -3 .agov/docs/ai_doc.py --read-only check`、`py -3 tools/check_consistency.py`、`py -3 .agov/hook/selftest.py`（107/107）、`py -3 tools/ci.py`；fall 当前数据临时副本生成预览并用无头 Chrome 验收 16/16（概览 1440×900 一屏 28 待办 + 挂起 P-038、T-018 行一次点击定位「待处理（按优先级）」、搜索「改键 持久化」T-018 第一且列 3 处命中、筛选列表返回保留 28 条与滚动 420、`###` 子标题 5 条进目录、跳入高亮、知识库索引条目与 URL 同步、旧链接兼容、窄屏侧栏折叠）。

## 2026-12-25（中文否定按词判定：剥离非否定固定搭配，修复「不管/特别」误拒）

- 改动：规则层补丁 `tools/mode-negation-words.patch`（已登记 `tools/pending-patches.txt`，待人工终端应用）：`mode.py` 新增 `ZH_NON_NEG_RE`（差不多/不管(?!用)/不过/不错/不太/不但/不少/不久/不断/不仅/不然/不如/特别/别人/分别/区别/类别/性别/级别/个别/告别/差别/识别/鉴别/辨别/别的/别处/别样/别名），在 `negated-marker` 与 `standalone-negation` 匹配前剥离，修复「T-002就先不管吧。 do」「特别 do」等词内字误拒；`不用/不必/不同/不多/不管用` 不列入，仍判 plan（宁误拒不漏拒）；原因码、判定流程与用例数（107）不变，`selftest.py` 用例 105 扩 10 条断言，`.agov/hook/README.md` 同步；文档同步 `docs/使用说明书.md`、`skill/references/04-排障与验收.md`；新增决策 D-044。
- 升级：源仓库人工终端 `py -3 tools/release.py`（自动应用补丁→selftest 107/107→selftest_docs 37/37→ci→重建产物→宿主接线→提交）；仅需同步规则层时用 `git apply tools/mode-negation-words.patch` 后跑 `py -3 .agov/hook/selftest.py`；下游用新版产物 `scripts/install.py --target . --only hook --force --host none` 同步判定。
- 验证：补丁临时副本 `selftest.py` 107/107、`mode.py explain` 补丁前后对比（「T-002就先不管吧。 do」plan→build，「请不要修改。 do」仍 plan）；源仓库 `selftest.py` 107/107、`selftest_docs.py` 37/37、`check_consistency.py`、`tools/ci.py`。

## 2026-12-25（下游评审反馈修复：授权来源证据、诊断窗口、全宿主识别与只读扩展优先级）

- 改动：① 规则层补丁 `tools/feedback-auth-diagnostics.patch`（已登记 `tools/pending-patches.txt`，待人工终端应用）：`_common.py` 新增 `effective_slot()` 单一槽选择/来源（`effective_mode` 委托），`host_adapter()` 识别 `trae`，`classify_tool` 调整顺序（`readonly_tools` 只扩展 consult，不降级 write/shell/delegate），`feedback_write(cfg=)`/`emit(cfg=)` 复用调用方配置，audit auth 增 `override`；`gate.py` workbuddy/legacy 共用 `effective_slot`（legacy/Trae 有槽时 `auth.source=slot` 并带 `msg_sha/slot_ts`，手工 `--mode` 记真实来源并带 `override`）；`mode.py` 单次读配置并传入各 `feedback_write`；`feedback.py` 新增 `audit_snapshot()`，`lost` 仅统计 audit 两代窗口内缺失、窗口外/无 audit 记 `expired`，`untriggered` 需最新 prompt 后有 `host=true` 审计（纯文本轮不误报），聚合增 `hosts` 宿主分布并在 summary 输出；`doctor.py` 按用户级 settings.json（`WORKBUDDY_CONFIG_DIR` 优先）判断 WorkBuddy 覆盖并同步文案；`.agov/hook/README.md` 补 `feedback.py`/`host_runtime.py` 与自反馈章节；`selftest.py` 扩用例 43/107（保持 107）；`tools/check_consistency.py` 增 hook 模块/README 守卫（随补丁原子生效）。② Trae 模板 `.trae/hooks.json` 增加 `AGENT_GOVERNANCE_ADAPTER='trae'`；`skill/scripts/install.py` 用去 adapter 归一匹配三宿主旧命令；`tools/ci.py` 增 Trae adapter 升级断言与无 adapter 旧模板边界；`skill/scripts/verify.py` 提示产物仓库未提交改动；`tools/release.py` 指令块追加产物仓库提交命令。③ 文档同步：`skill/references/02`、`docs/使用说明书.md`、`README.md`、`skill/SKILL.md`、`prompts/06-反馈.md`；新增决策 D-043。
- 升级：源仓库人工终端运行 `py -3 tools/release.py`（应用综合补丁 → 校验 → 重建产物 → 全宿主更新 → 自动提交；产物仓库如仍有未提交改动按指令块提交）；下游用新版产物 `install.py --target . --only hook,docs --force --host none` 与 `--host trae|codex|workbuddy` 同步并重启宿主；Trae 升级后命令含 `AGENT_GOVERNANCE_ADAPTER='trae'`，需重新确认信任。
- 验证：临时副本应用补丁后 `selftest.py`（107/107）、`selftest_docs.py`（37/37）、`check_consistency.py`、`compileall`、`tools/ci.py` 全部通过；源仓库 `selftest.py` 107/107、`selftest_docs.py` 37/37、`check_consistency.py`、`ai_doc.py check`。

## 2026-12-25（P-055 自反馈按会话统计工具调用次数）

- 改动：① 规则层补丁 `tools/p055-feedback-calls.patch`（已登记 `tools/pending-patches.txt`，待人工终端应用）：`_common.py` 的 `policy` 反馈事件补 `session` 指纹；`feedback.py` 聚合新增 `calls_by_session` 与 `call_counts`（会话数/总调用/均值/最大/分布桶 1、2-5、6-10、11-20、21+），`summary` 输出「会话调用」行，`export` 同步带出；`selftest.py` 扩断言（保持 107）。② 修正补丁 `tools/p055-feedback-selftest-fix.patch`（同上清单）：`selftest.py` 用例 107 的会话调用断言改为与「带 `session` 的 `policy` 事件数」比对（无 `session` 的 `R-GATE-NOEVENT` 事件不计入），并校验不超过工具调用总数。③ 文档同步：`prompts/06-反馈.md` 的取数说明与 F 节增加按会话调用次数分布要求（旧事件无 `session` 字段不计入需注明）；`docs/使用说明书.md` 状态文件表同步；`.agov/docs` M-001 步骤 3 的 F 维度补按 session 统计口径。
- 升级：源仓库人工终端运行 `py -3 tools/release.py`（应用补丁 → 校验 → 重建产物 → 全宿主更新 → 自动提交）；下游用新版产物 `scripts/install.py --target . --only hook --force --host none` 同步规则层并重启宿主；旧反馈事件无 `session` 字段，新事件起才计入会话调用分布。
- 验证：`tools/p055-feedback-calls.patch` 独立解析与语法编译校验、补丁副本 `feedback.py` 冒烟（2 会话 3 次调用、缺失 session 不计入、`会话调用` 输出正确）、`py -3 .agov/docs/selftest_docs.py`（37/37）、`py -3 .agov/hook/selftest.py`（107/107，补丁待 release.py 应用后由 release 复跑）、`py -3 tools/check_consistency.py`、`py -3 tools/ci.py`；修正补丁在临时副本应用后 `selftest.py` 107/107 通过（失败归类：测试脚本断言口径，非产品缺陷）。

## 2026-12-25（工具设计宗旨：正确率不降前提下减少模型往返；get 多编号批量）

- 改动：① 新增「工具设计宗旨」章节（`skill/references/01-模型与边界.md`，不动四条不变量）：在正确率与验收结果不降的前提下让模型往返尽可能少；一次调用取多项、摘要替代全文、不写临时脚本、有依赖不预判合并；不得以跳过核对/合并写操作/放大单次输出换次数；度量用成功率+调用次数+总 token。同步 `README.md`、`skill/SKILL.md`、`docs/使用说明书.md`、`skill/references/03` 协议同步清单，`tools/check_consistency.py` 守卫「工具设计宗旨」「往返」。② 批量只读约定：`AGENTS.md.template`、`skill/assets/example-AGENTS.md`、根 `AGENTS.md` 增加「只读核对先批量（多编号 get、多目标检索、摘要视图）减少模型往返，不逐文件逐条、不写临时脚本」。③ `.agov/docs/ai_doc.py` 的 `get` 支持多编号（`nargs="+"`）：按输入顺序去重，多编号 `--format json` 输出数组，缺失项 stderr 提示并退出 2，单编号行为与旧字符串调用兼容；`selftest_docs.py` 新增用例 37（36→37），`--help` 与文档命令示例同步；新增决策 D-042。
- 升级：源仓库无受保护路径改动，常规提交即可；下游用新版产物 `install.py --only docs --force --host none` 同步文档工具，并按需从模板同步批量只读约定到本仓库 `AGENTS.md`；`mode.py` 全局注入提示（方案 C）另走补丁与 `tools/release.py`。
- 验证：`py -3 .agov/docs/selftest_docs.py`（37/37）、`py -3 .agov/hook/selftest.py`（107/107）、`py -3 .agov/docs/ai_doc.py --read-only check`、`py -3 tools/check_consistency.py`、`py -3 skill/scripts/verify.py --target .`、`py -3 tools/ci.py`。

## 2026-12-24（Codex 授权边界与自反馈事件流：注入授权来源、插件 consult/delegate、feedback.py）

- 改动：① 规则层补丁 `tools/codex-feedback.patch`（待人工终端应用）：`_common.py` 新增自反馈配置（`feedback_enabled`/`feedback_retention_days`/`feedback_max_mb`/`feedback_capture_cmd`、`readonly_tools`、`delegate_readonly_adapters`）、`CONSULT_TOOLS`/`DELEGATE_TOOLS` 分类与 `feedback_write()`，`emit` 审计增 `auth`（来源/适配器/轮次绑定/消息哈希）并写 `policy` 事件；`mode.py` 注入首行后显示授权来源与「问答回复不授予写权限」，Codex 同轮问答/续跑回复不改写槽且提示不授权，写 `prompt`/`mode` 与异常事件；`gate.py` 放行只读咨询/插件发现（`search_plugins`/`suggest_plugin_install` 等）与配置登记适配器的委托类，只读命令不再被 `PLAN_DENY_CMDS` 文本误伤，记录 `_auth`；`net_guard.py` 对只读命令跳过网络红线误伤；`host_runtime.py` 记录 approval 结果并写 `observe` 事件；新增 `feedback.py`（`summary`/`status`/`export`，四类诊断：未触发/工具未覆盖/记录丢失/宿主异常）；`doctor.py --feedback` 与 `--diagnostic` 反馈状态；`script_effects.py` 登记 `feedback.py` 只读/导出语义；`selftest.py` 扩断言（用例数保持 107）。② 文档同步 references/01/02、使用说明书、README、SKILL、prompts/06 与 D-041/T-030。
- 升级：源仓库人工终端运行 `py -3 tools/release.py`（应用 `tools/codex-feedback.patch` → 校验 → 重建产物 → 全宿主更新 → 自动提交）；下游用新版产物 `scripts/install.py --target . --only hook --force --host none` 同步规则层并重启宿主；启用只读插件可在 `config.json` 的 `readonly_tools` 加工具名（委托类需实测覆盖后登记 `delegate_readonly_adapters`）。
- 验证：`py -3 .agov/hook/selftest.py`（107/107，补丁临时副本验证）、`selftest_docs.py`（36/36）、`check_consistency.py`、`tools/ci.py`。

## 2026-12-24（release.py 自动提交本轮改动）

- 改动：`tools/release.py` 在补丁应用、三项校验、重建产物、全宿主更新并回读校验全部成功后，默认自动 `git add -A` + `git commit` 提交本轮全部改动（默认说明 `chore(release): 应用补丁并重建产物`）；提交前扫描 git status，命中 `.agov/docs/docs.db`、`.agov/docs/backup`、`.agov/state/`、`.agov/view/`、`.env`、`.pem`、`.key`、备份 `.bak-*` 等禁止入库项即停止并报错；工作区干净则跳过提交。新增 `--no-commit`（改回结尾指令块打印手动 git 命令）与 `--commit-message`；结尾「【需要你输入的指令】」块成功时报告短 commit 号并移除手动提交步骤。同步 AGENTS 命令表、`docs/使用说明书.md` §7.4、D-040。
- 升级：无下游动作；人工终端运行 `py -3 tools/release.py` 成功后即自动提交，只需重启宿主/按需通知下游；需要保留人工提交时加 `--no-commit`。
- 验证：`py -3 -m compileall -q tools`、`py -3 tools/release.py --help`、`--dry-run --skip-checks --skip-package`、`selftest.py` 107/107、`selftest_docs.py` 36/36、`check_consistency.py` PASS、`tools/ci.py` 全部通过；真实自动提交路径待下一次人工终端 release 实跑验证。

## 2026-12-24（release 全宿主更新与固定指令提醒：timeout 同步、发布提醒 hook）

- 改动：① `skill/scripts/install.py` 的 `merge_host_hook` 原位合并已分发条目时同步模板的 `timeout`（保留自定义字段、其他 hook 与设置键）；`tools/ci.py` 的 WorkBuddy/Codex/Trae 原位升级用例模拟旧 `timeout: 10` 并断言升到 30。② `tools/release.py`：`--host` 默认 `all`（trae,codex,workbuddy；支持 `none`/逗号子集），打包后运行产物 `install.py --host ...` 并清除 `WORKBUDDY_CONFIG_DIR` 单目录隔离以覆盖 WorkBuddy 全部已存在配置目录（AI 版与 CN 版），回读各宿主配置校验模板命令与 `timeout`，失败即停；成功/失败/dry-run 均输出固定「【需要你输入的指令】」块（重启宿主、`git add -A`/`git commit`、下游升级命令）。③ 规则层补丁 `tools/release-reminder.patch`（已登记 `tools/pending-patches.txt`）：仓库根同时存在 `tools/release.py` 且 `tools/pending-patches.txt` 有非注释条目时 `UserPromptSubmit` 注入发布提醒；下游无 `tools/` 不触发；`selftest.py` 用例 106 扩断言（保持 107），`.agov/hook/README.md` 同步。④ 收尾协议：`AGENTS.md`/模板/示例、`docs/使用说明书.md`、`skill/SKILL.md`、`references/03`、`prompts/06-反馈.md` 增加每次更新交付固定「【需要你输入的指令】」块，`tools/check_consistency.py` 守卫；修订 D-040。
- 升级：源仓库人工终端运行 `py -3 tools/release.py` 一次完成补丁应用、校验、重建产物与全部宿主更新（默认 all）并按固定块提交；下游用新版产物 `install.py` 重装 `--only hook,docs --force --host none` 与 `--host codex|trae|workbuddy` 后重启宿主；下游升级新 `mode.py` 但无 `tools/` 不触发发布提醒。
- 验证：`py -3 tools/release.py --dry-run --skip-checks --skip-package`（默认 all 列出 4 个宿主配置）、`--host none`/非法宿主；`py -3 -m compileall -q tools skill/scripts`；`selftest.py` 107/107（`release-reminder.patch` 临时副本验证 107/107）、`selftest_docs.py` 36/36、`check_consistency.py` PASS、`tools/ci.py` 全部通过。

## 2026-12-24（人工终端一站式发布收尾 tools/release.py 与待用补丁清单）

- 改动：新增 `tools/release.py`（人工终端执行）：读取 `tools/pending-patches.txt` 逐项应用规则层补丁（`git apply --reverse --check` 已应用跳过、`git apply --check` 确认可应用后应用并移出清单，无法干净应用即失败），依次执行 `selftest.py`、`selftest_docs.py`、`tools/ci.py`，全部通过后重建产物到 `../agent-governance-installer` 并打印 `assets/SNAPSHOT.txt` 指纹，可选 `--host trae|codex|workbuddy` 用产物 `install.py` 重装本机接线，结束打印未提交改动与下游升级命令；支持 `--dry-run`/`--skip-checks`/`--skip-package`/`--product`/`--manifest`。新增 `tools/pending-patches.txt` 清单；`tools/ci.py` 增加 release.py `--help` 与 `--dry-run` 冒烟；同步 `AGENTS.md` 命令表/非常规约定、`docs/使用说明书.md` §7.4/§8 与决策 D-040。agent 准备补丁时登记清单，受保护路径与仓库外产物仍不由 agent 直接写。
- 升级：无下游新增动作；源仓库维护者在人工终端运行 `py -3 tools/release.py --host workbuddy`（可先 `--dry-run` 预演）一次完成补丁应用、校验、打包与可选宿主重装。
- 验证：`py -3 tools/release.py --help`、`py -3 tools/release.py --dry-run --skip-checks --skip-package`、`py -3 -m compileall -q tools`、`py -3 tools/ci.py`。

## 2026-12-24（授权判定结构收口：引用/围栏剥离与指令区扫描；hook 超时 10→30 秒）

- 改动：① `mode.py` 授权判定从「多行且末行含 CJK 才收窄」改为结构分层：先剥离 `<long_text_quote>…</long_text_quote>` 长文本引用块得 clean，在 clean 上判围栏奇偶；再剥离成对代码围栏得指令区，取最后非空行检查中文否定/疑问与英文否定/助动词；引号与中文引号只在指令区检查，`negated-marker` 用剥离引用后的尾部；`do` 标记仍按完整消息末尾匹配。修复粘贴终端日志/长文本引用含 `no/not/don't` 或问句时否决末尾 do 的误拒（如 `log: no errors\nfix bug do`、`<long_text_quote>no errors</long_text_quote>修复问题 do`）；`selftest.py` 用例 105 扩断言、用例数保持 107；规则层受保护，补丁 `tools/mode-classify-scope.patch` 交人工终端。② hook 超时模板 10→30 秒：`skill/assets/hooks/workbuddy.json`、`.trae/hooks.json`、`.codex/hooks.json`，避免 Windows 冷启动偶发 10 秒超时；同步 `references/01/02/03/04/05`、`docs/使用说明书.md` 与补丁内 `.agov/hook/README.md`；T-029 进展记录根因与处置。
- 升级：源仓库人工终端 `git apply tools/mode-classify-scope.patch` → `py -3 .agov/hook/selftest.py`（应 107/107）→ `py -3 .agov/docs/selftest_docs.py`（应 36/36）→ `py -3 tools/ci.py`；下游用新版产物 `scripts/install.py --target . --only hook --force --host none` 与 `--host ...` 重装同步新判定和超时模板；本仓库及本机 WorkBuddy 用户级 `settings.json` 需人工重装接线后新超时生效。
- 验证：`py -3 .agov/hook/selftest.py`（107/107，补丁副本验证）、`py -3 .agov/docs/selftest_docs.py`（36/36）、`py -3 .agov/docs/ai_doc.py check`、`py -3 tools/check_consistency.py`、`py -3 tools/ci.py`；补丁应用后复跑。

## 2026-12-24（上游反馈处置：P-051 回执覆盖声明、P-052 单条收尾校验，P-046/P-050 规则层补丁交接）

- 改动：① P-051 验证/交付回执须声明检查覆盖范围与未覆盖项：`skill/references/01-模型与边界.md` 结果记录改为 `验证档 X｜命令｜覆盖：…｜产品缺陷 a / 测试脚本 b / 环境 c｜未覆盖：…`；同步 `AGENTS.md`、`AGENTS.md.template`、`skill/assets/example-AGENTS.md`、`docs/使用说明书.md`、`skill/SKILL.md`、`prompts/06-反馈.md`。② P-052 `ai_doc.py check --doc <编号>` 单条收尾校验（编号/状态/章节/引用/替代/正文提及/锚点/单条 verify/dump 与已启用导出一致性，无关条目失败不混入；`--read-only` 不写库不跑 verify）；`check` 对已启用且过期的 `export`/`.agov/view` 汇总派生过期提示与重建命令，未启用预览不报过期；写命令 `--no-dump` 且派生已启用时提示可能过期；`.agov/docs/selftest_docs.py` 34→36，文档用例数同步 36/36。③ 规则层补丁交接（受保护路径，人工终端应用）：`tools/p046-pending-race.patch` 修 Windows 并发首次创建锁文件 open 偶发 PermissionError（纳入 5s 重试+finally 关闭），修后临时副本用例 97 300 轮 0 失败；`tools/p050-plan-shell.patch` 修 plan 下 PS `select` 只读管道误拒（只读参数形态归一 select-object，POSIX select 仍按控制流拒）、拒绝原因附命中分段，selftest 用例数保持 107。T-028/T-029 进展已记录，P-053 登记本轮 blocked-check。
- 升级：源仓库人工终端依次执行 `git apply tools/p046-pending-race.patch`、`git apply tools/p050-plan-shell.patch` → `py -3 .agov/hook/selftest.py`（应 107/107）→ `py -3 .agov/docs/selftest_docs.py`（应 36/36）→ `py -3 tools/ci.py` → 需要时 `py -3 tools/package.py --to ..\agent-governance-installer`；下游用新版产物 `scripts/install.py --target . --only hook --force --host none` 同步规则层，docs 组件用 `--only docs`；随后按 `prompts/06-反馈.md` 复核 P-051/P-052。
- 验证：`py -3 .agov/hook/selftest.py`（107/107）、`py -3 .agov/docs/selftest_docs.py`（36/36）、`py -3 .agov/docs/ai_doc.py check`、`py -3 tools/check_consistency.py`；规则层补丁在临时副本验证，待人工终端应用后复跑 `tools/ci.py`。

## 2026-12-24（修复：WorkBuddy 双版本并存时 hooks 只装进旧配置目录，CN 版不生效）

- 改动：实测同机可同时运行 WorkBuddy_AI（配置目录 `~/.workbuddy-ai`）与 WorkBuddy_CN（`~/.workbuddy`），两者各自只读自己的用户级 `settings.json`；原 `workbuddy_settings_path()` 只要检测到 `~/.workbuddy-ai` 就不再写 `~/.workbuddy`，导致 CN 实例没有 hooks。改为 `workbuddy_settings_paths()`：`$WORKBUDDY_CONFIG_DIR` 优先（单路径）；未设置时返回所有已存在的 `~/.workbuddy-ai`、`~/.workbuddy`，都不存在才回落 `~/.workbuddy`。安装器 `merge_hooks` 对每个目录分别合并/备份并汇总结果（重复分发的旧条目仍收敛为一条）；`_installation.replace()` 遇到宿主进程打开 `settings.json`（`os.replace` 报 WinError 5）时退回原位覆写；`host_configuration()` 多目录摘要再合成（单目录语义不变）。同步 `skill/SKILL.md`、`skill/references/02`/`04`/`05`、`docs/使用说明书.md`；受保护 `.agov/hook/README.md` 以 `tools/workbuddy-multi-settings.patch` 交接（同时补齐其 WorkBuddy 段落的用户级路径说明）。
- 升级：AI 版已生效无需操作；CN 版补装用新版产物 `scripts/install.py --target . --host workbuddy`（或默认 `trae,codex,workbuddy`），写入后重启 WorkBuddy 或开新会话确认，`doctor.py` 看 host 调用记录。源仓库由人工终端 `git apply tools/workbuddy-multi-settings.patch` 更新 `.agov/hook/README.md`。
- 验证：`py -3 .agov/hook/selftest.py`（107/107）、`py -3 .agov/docs/selftest_docs.py`（34/34）、`py -3 .agov/docs/ai_doc.py check`、`py -3 tools/check_consistency.py`、`py -3 tools/ci.py`；实机：写入 `~/.workbuddy/settings.json` 后当前会话 `doctor.py` 判定通过，`audit.jsonl` 出现 `adapter=workbuddy` 的 `host=true` 放行与 `R-PLAN-WRITE` 拒绝记录。

## 2026-12-24（修正：WorkBuddy hook 命令用 `CODEBUDDY_PROJECT_DIR` 定位仓库——hook 子进程 cwd 不是仓库根）

- 改动：实测 WorkBuddy 桌面端重启后已按用户级 `settings.json` 执行 `PreToolUse`/`UserPromptSubmit`（宿主日志有 `[HookExecutor] spawn ... .agov/hook/gate.py`），但 hook 子进程继承的是桌面进程 cwd，`git rev-parse --show-toplevel` 失败后回落到非仓库目录，被 `[ -f "$root/.agov/hook/<脚本>" ] || exit 0` 静默放行，审计与会话槽无记录。模板 `assets/hooks/workbuddy.json` 两条命令改为 `root="${CODEBUDDY_PROJECT_DIR:-$(pwd)}"` 再 `git -C "$root" rev-parse --show-toplevel` 回退（`CODEBUDDY_PROJECT_DIR` 由 harness `prepareEnvironment` 按会话 cwd 注入）；`references/02-宿主接入.md` 同步说明。安装器 `skill/scripts/install.py` 把上一版 workbuddy 模板命令加入 `LEGACY_HOOK_COMMANDS`（`workbuddy_v1_command`），`merge_host_hook` 改为原位替换并把重复分发的同命令条目收敛为一条、保留同组自定义 hook；`tools/ci.py` 增加「上一版模板命令原位替换」与「重复条目收敛」两个 smoke 校验。
- 升级：源仓库人工终端 `py -3 tools/package.py --to ..\agent-governance-installer` → `py -3 ..\agent-governance-installer\scripts\install.py --target . --host workbuddy`（原位替换旧模板命令并把重复条目收敛为一条，重写用户级 `settings.json`，保留原设置并备份）→ 重启 WorkBuddy → 发消息复检 `doctor.py` 与 `mode.py get`。
- 验证：`py -3 tools/ci.py`、`py -3 .agov/hook/selftest.py`（107/107）；宿主侧：重启后 `audit.jsonl` 出现 `adapter=workbuddy` 记录与 `workbuddy:<sid>` 会话槽。

## 2026-12-24（修正：WorkBuddy hooks 改写用户级 settings.json——CLI `--setting-sources user` 只加载用户级）

- 改动：实测 WorkBuddy 桌面端 CLI 以 `--setting-sources user` 启动，只加载用户级 `settings.json`（桌面端 `~/.workbuddy-ai/settings.json`，`$WORKBUDDY_CONFIG_DIR` 优先），项目级 `<repo>/.codebuddy/settings.json` 不参与加载（上一条按项目级写入导致 hook 未启动，已被本条取代）。安装器 `workbuddy` 宿主改为写用户级 `settings.json`：合并 `hooks` 键、保留原有设置键（`sandbox`/`enabledPlugins` 等）与已有 hooks、首次写入备份为 `settings.json.bak-<摘要>`、重复执行幂等，不再写目标仓库 `.codebuddy/`；模板 `assets/hooks/workbuddy.json` 两条命令先按 Git 根目录检查 `.agov/hook/<脚本>` 存在才执行，非 agent-governance 仓库静默 `exit 0`。`tools/ci.py` 用临时 `WORKBUDDY_CONFIG_DIR` 隔离验证（含保留原设置、备份、不写仓库 `.codebuddy/`）。规则层以 `tools/workbuddy-user-settings.patch` 交接：`doctor.py` 改查用户级 `settings.json`（`WORKBUDDY_CONFIG_DIR` 优先，回落 `~/.workbuddy-ai`/`~/.workbuddy`/`~/.codebuddy`，兼容旧项目级文件；需含两个 hook 脚本才提示）、提示文案改为重启或新会话确认；`selftest.py` 用例 107 同步；`.agov/hook/README.md` 同步。同步 `README.md`、`SKILL.md`、`references/02`/`04`/`05`、`docs/使用说明书.md`、`docs/workflow.html`、`UPSTREAM.md.template`、`prompts/06-反馈.md`；D-039 修订、T-028 更新。
- 升级：源仓库人工终端依次执行 `git apply tools/workbuddy-user-settings.patch` → `py -3 .agov/hook/selftest.py`（仍 107/107）→ `py -3 tools/ci.py` → `py -3 tools/package.py --to ..\agent-governance-installer` → 用产物 `scripts/install.py --target . --host workbuddy` 写用户级 `settings.json`（保留原设置并备份 `.bak-*`）→ 删除仓库内旧 `.codebuddy/settings.json` 并提交 → 重启 WorkBuddy；下游升级用新版产物 `install.py --host workbuddy`（或默认三宿主），若曾写项目级 `.codebuddy/settings.json` 可删除，配置改动后重启或开新会话确认（`/hooks` 审核）。
- 验证：`py -3 .agov/hook/selftest.py`（107/107）、`py -3 .agov/docs/selftest_docs.py`（34/34）、`py -3 .agov/docs/ai_doc.py check`、`py -3 tools/check_consistency.py`、`py -3 tools/ci.py`；宿主侧探针见 T-028。

## 2026-12-24（WorkBuddy 宿主适配：settings.json 合并接线、会话级授权与内部续跑豁免）

- 改动：安装器 `--host` 新增 `workbuddy`，默认 `trae,codex,workbuddy`；WorkBuddy 项目级 `<repo>/.codebuddy/settings.json` 合并写入 `hooks` 键并保留其它设置键与已有 hooks，模板产物 `assets/hooks/workbuddy.json`（POSIX bash，Windows 下由 WorkBuddy 内置 PortableGit 的 `bash.exe` 执行；桌面端用户级兜底 `~/.workbuddy-ai/settings.json`，即 `$WORKBUDDY_CONFIG_DIR/settings.json`，CLI 回落 `~/.workbuddy/settings.json` 或 `~/.codebuddy/settings.json`）。接入 `PreToolUse`（matcher `*`）与 `UserPromptSubmit`（无 matcher），环境变量 `AGENT_GOVERNANCE_HOST=1 AGENT_GOVERNANCE_ADAPTER=workbuddy`；无 `turn_id` 时用会话级授权槽 `workbuddy:<session_id>`（语义同 Trae 会话槽，不绑轮次）；忽略 `is_internal_continuation: true` 的内部续跑消息（不改写槽、不输出上下文）；退出码 2 时把规则号与 `hint` 并入 stdout `reason`（审计保留原始 `reason`）；`TaskCreate`/`TaskGet`/`TaskUpdate`/`TaskList`/`TaskOutput`/`TaskStop`、`ViewImage`、`present_files`、`show_widget`、`widget_guidelines` 加入只读白名单放行（不写仓库文件），`Agent`、`DeferExecuteTool`、`mcp__*` 在 plan 仍按未知拒绝；宿主对 hook 超时/启动失败会阻断，脚本非 0/非 2 退出可能 fail-open，工具覆盖按 `.agov/hook/README.md`「宿主工具覆盖检查」逐项探针。同步 `README.md`、`SKILL.md`、`references/02`/`04`/`05`、`docs/使用说明书.md`、`AGENTS.md`、`UPSTREAM.md.template`、`prompts/06-反馈.md`；决策 D-039、待办 T-028。
- 升级：源仓库由人工终端依次执行 `git apply tools/workbuddy-adapter.patch` → `py -3 .agov/hook/selftest.py`（仍 107/107）→ `py -3 tools/ci.py` → `py -3 tools/package.py --to ..\agent-governance-installer`，再用产物 `scripts/install.py --target . --host workbuddy` 写本仓库 `.codebuddy/settings.json`，然后在 WorkBuddy 新会话做拒绝/放行/工具覆盖探针（见 T-028）。下游升级用新版产物 `install.py`（默认三宿主或 `--host workbuddy`）；配置改动后开新会话确认 hooks 已加载（CLI 可用 `/hooks` 审核，`doctor.py` 看 host 调用记录）。
- 验证：`py -3 .agov/hook/selftest.py`（107/107）、`py -3 .agov/docs/selftest_docs.py`（34/34）、`py -3 .agov/docs/ai_doc.py check`、`py -3 tools/check_consistency.py`、`py -3 tools/ci.py`；WorkBuddy 宿主侧探针见 T-028。

## 2026-12-24（D-038 治理重构：宿主证据、组件实装与项目交付契约）

- 改动：统一路径路由和严格样例校验；文档修订可保存交付、产物版本、技术检查及用户验收（`deliver`/`accept`、R16）；发布记录区分正式镜像、本地预览和中断（`.snapshot.json`、R13）；安装器记录组件实装和本次操作，支持中断重试及人工回滚（`.agov/INSTALLATION.json`、`verify.py --inventory`）。Codex 轮次授权、宿主观察与诊断由 `tools/runtime-hook.patch` 交接。Trae 专项见 T-026，Windows Codex 实机复核见 T-027。
- 升级：维护者在人工终端核对并应用 `tools/runtime-hook.patch` 后重建产物；下游用新版产物 `install.py` 安装或升级（`--only hook --force --host none` 由人工终端执行），安装后用 `verify.py --inventory` 查看混合组件状态，中断时可在人工终端执行 `install.py --target . --rollback` 恢复；Codex 配置变更后需重新信任并验证实际事件。
- 验证：规则自测 107/107、文档自测 34/34、`python -X utf8 tools/ci.py`、`python -X utf8 tools/ci.py --candidate`（隔离镜像应用补丁）。实测范围与剩余事项见 D-038。

## 2026-12-24（外部评审采纳：授权判定修正、注入分层、自举/升级人工终端契约与生成物降噪）

- 改动：① `mode.py` 授权判定结构性修正——`classify_detail` 返回 `(mode, rule)`，单引号统计忽略词内撇号（两侧均为 ASCII 字母/数字，如 `can't`），多行消息末行含 CJK 即独立执行行（去掉动词白名单，与单行一致），英文否定词任意位置拦截；新增 `mode.py explain "<消息>"`（只读白名单）并把 plan 被拒原因附注入上下文；`render_context` 增加 `change/web` 开关，`cmd_set` 按消息特征在 plan 轮省略改动判定契约或外搜提醒（build 恒全量、默认参数全量兜底），合并挂起提示并压缩外搜文案；`doctor.py` 新增宿主覆盖提醒（Trae DeleteFile / Codex apply_patch）；`selftest.py` 更新用例 102 并新增 105–107（104→107），`.agov/hook/README.md` 同步。② 自举/升级人工终端契约写入根 `AGENTS.md`、模板/示例、`使用说明书` §7/§8、`references/01`、`SKILL.md`、`.agov/hook/README.md`，`tools/check_consistency.py` 新增守卫；不下放 build 放行升级通道。③ `.agov/view/` 改为本地派生预览默认不入库（新装 `.gitignore` 与 `package.py` 追加项；源仓库取消跟踪 5 个文件，本地保留，R13 存在才校验不变）；根 `AGENTS.md` 与模板同步。④ `install.py` 生成/追加 `AGENTS.md` 与刷新 `.agov/UPSTREAM.md` 时把 `<agent-governance-installer>` 回填为目标仓库相对路径（同盘；跨盘保留占位；幂等）；新增 `skill/scripts/_paths.py`（`--skill-dir` > `AGENT_GOVERNANCE_SKILL_DIR` > 脚本所在包）并接入 `install/verify/check_all`；`UPSTREAM.md.template` 文案同步。⑤ `tools/ci.py` 知识库校验加 `--strict`；新增 `.gitattributes`（LF）；`ai_doc.py` 三处 `read_text` 加 `errors="replace"`；模板/示例/文档命令加 `--strict`；决策 D-037。注：本轮由维护者临时停用 Hook 直接落地，契约不变（日常自举/升级仍走人工终端）。
- 升级：下游用新版产物 `install.py` 重装/升级（`--only hook --force` 由人工终端执行）；`AGENTS.md` 占位行可手工更新或用新装自动回填；既有项目 `.agov/view/` 可按需 `git rm --cached` 5 个文件并加入 `.gitignore`（本地预览保留、`export --view --out .agov/view` 可重建）；`check_knowledge --strict` 告警/未声明豁免会阻断（需补豁免或修复）；多行消息末行为纯中文 + `do` 现与单行一致判 build（否定/疑问仍 plan），误拒可用 `mode.py explain` 查看原因。
- 验证：`python .agov/hook/selftest.py`（107/107）、`python .agov/docs/selftest_docs.py`（31/31）、`python .agov/docs/ai_doc.py check --verify`、`python tools/check_consistency.py`、`python tools/ci.py`。

## 2026-12-24（更新完成自动重建产物；fall 自行读取升级提示）

- 改动：确立上游发布时序——源仓库更新完成且 `tools/ci.py` 全过后，同轮自动执行 `tools/package.py --to ..\agent-governance-installer` 重建产物并核对 `SNAPSHOT`（无需另轮确认），不等待 fall 试跑；fall 侧由用户按 `.agov/CHANGELOG.md` 升级提示自行同步验证。同步根 `AGENTS.md` 命令表与非常规约定、`docs/使用说明书.md` §7.2/§7.4、`skill/SKILL.md` §6、`skill/references/03` 协议同步清单与 `tools/check_consistency.py` 守卫（D-036 修订 D-002 的试跑时序，其余不变）。
- 升级：无下游新增动作；本次已补重建 `..\agent-governance-installer` 产物；下游按各自 `CHANGELOG.md` 升级提示同步。
- 验证：`python tools/ci.py`（含临时打包与安装验证）、`python tools/check_consistency.py`、`python .agov/docs/ai_doc.py check`；产物核对 `assets/SNAPSHOT.txt` 与临时安装验证。

## 2026-12-23（安装产物上下游边界与接入清单：.agov/UPSTREAM.md）

- 改动：`install.py` 从产物 `assets/UPSTREAM.md.template` 生成/刷新 `.agov/UPSTREAM.md`（上游/下游定义、单向发布、来源版本=产物 CHANGELOG 顶部日期、规则自检基线、SNAPSHOT 摘要、文件归属清单、升级与反馈命令；统一 `<agent-governance-installer>` 相对占位，不写本机绝对路径与当前时间，重复安装字节一致），全量与 `--only` 模式均刷新并纳入人工交接 `git add`；`AGENTS.md.template` 与 `skill/assets/example-AGENTS.md` 第 3 行改为指向 `.agov/UPSTREAM.md` 与上游包 `references/`（不随安装入仓库），知识库/统一校验行改用 `<agent-governance-installer>` 占位；`verify.py` 新增 `.agov/UPSTREAM.md` 就位硬项与 AGENTS.md 绝对路径/不可达脚本引用建议告警（`<agent-governance-installer>` 占位不误报）；`package.py` 打包新模板，`tools/ci.py` 覆盖生成、无个人路径、重复安装幂等、`--only` 补生成与告警正反例；`tools/check_consistency.py` 增加上游模板与文档提及守卫；使用说明书/SKILL/references/03/06-反馈同步；verify 检查数 24/26/23→26/28/25，selftest 与文档自检计数不变。
- 升级：下游用新版产物 `scripts/install.py` 安装或升级（`--only ... --force` 也会生成/刷新 `.agov/UPSTREAM.md`）；已接入项目把 AGENTS.md 中写死的本机绝对脚本路径改为 `<agent-governance-installer>` 占位并填相对路径（`verify.py` 会告警）；不改 hook 判定语义。
- 验证：`python .agov/hook/selftest.py`（104/104）、`python .agov/docs/selftest_docs.py`（31/31）、`python .agov/docs/ai_doc.py check`、`python tools/check_consistency.py`、`python tools/ci.py`。

## 2026-12-23（git 推送策略调整：默认不推送，build 授权后允许普通 push）

- 改动：D-034 修订 D-009 推送口径。`gate.py` 的 `_git_policy_deny` 按模式分流：plan 下 `git push` 仍拒（`R-GIT-PUSH`，提示默认不推送、需 do 授权）；build 下普通 `git push` 放行；force push（`--force`/`-f`/`--force-with-lease`/`--force-if-includes`）仍拒；`R-GIT-REMOTE` 与 `R-GIT-REWRITE` 不变。`selftest.py` case 69 改为 plan 拒/build 普通放行/force 拒；`.agov/hook/README.md`、模板/示例/根 AGENTS、README、SKILL、references/01/03/04/06、使用说明书 §4.7、workflow.html、CONTRIBUTING 与 `tools/check_consistency.py` 口径同步为「默认不推送，do 授权后可普通 push；force/remote/rewrite/发布仍归用户」。同时修复 GitHub Actions Windows runner 的 cp1252 输出编码：`tools/ci.py` 强制 UTF-8 输出，workflow 设置 `PYTHONUTF8`/`PYTHONIOENCODING`。
- 升级：源仓库在人工终端运行 `py -3 tools/apply_hook_patch.py` 后跑 `py -3 .agov/hook/selftest.py`、`py -3 tools/ci.py`；下游升级用产物 `install.py --only hook --force --host none` 并同步 AGENTS.md 提交/推送段。
- 验证：`python .agov/hook/selftest.py`（104/104）、`python .agov/docs/selftest_docs.py`（31/31）、`python tools/check_consistency.py`、`python tools/ci.py`。

## 2026-12-23（待办复核与收敛：检索增强、任务启动包、统一校验入口与公开化）

- 改动：完成 T-017/018/019/020/021/022/024 与 T-005 本地公开化，D-033 记录复核与搁置决定。T-017 `search` 零命中时按 `triggers.json` 顶层 `aliases` 扩展、CJK 二元部分匹配（标注「部分匹配」）并在 stderr 给建议词，`--json` stdout 纯净，`check_knowledge.py` 校验 aliases；T-020 `brief --task/--path` 增加任务启动包（triggers 命中库入口、相关 open pending、`AGENTS.md` 校验命令），`brief` 文本与 JSON 带 open pending 及 target；T-024 新增 `get --summary`（优先决策/目标/条目/步骤段）与 search 非 JSON 的 `--kind/--status` 提示；T-018 新增 `skill/scripts/check_all.py` 统一校验入口（自动跑存在的检查、缺失项显式 SKIP、单一汇总与退出码）；T-019 `install.py` 结束按实际变更输出人工终端交接命令（重装 + `git add`/`commit`），模板/文档/prompts 同步受保护路径不纳入 agent 提交、回执 `todo` 行列人工待办命令；T-021 knowledge README/_template/check_knowledge 增加硬契约单一真源规范与提示；T-022 `pending.summary` 压缩保留 target、`R-PROTECTED` 提示与 selftest 断言在 `tools/apply_hook_patch.py` 人工补丁；T-005 新增 GitHub Actions（windows-latest 跑 `tools/ci.py`）、issue/PR 模板、`CONTRIBUTING.md` 与 README 从 Release 安装说明；`selftest_docs` 28→31。
- 升级：更新 docs 组件后运行 `python .agov/docs/ai_doc.py set --sync-mentions`、`export`，启用预览再运行 `export --view --out .agov/view`。源仓库规则层补丁须在人工终端运行 `py -3 tools/apply_hook_patch.py`，随后跑 `py -3 .agov/hook/selftest.py` 与 `py -3 tools/ci.py`；下游升级用打包产物 `install.py --only hook --force --host none`。下游统一校验可用 `py -3 scripts/check_all.py --target .`。GitHub push、Release 与 Actions 首轮由用户在人工终端/页面执行；T-006/007/008/004 转搁置，fall 依赖任务（T-010/011/013/016 等）另议独立下发。
- 验证：`python .agov/docs/selftest_docs.py`（31/31）、`python .agov/hook/selftest.py`（104/104，补丁应用后保持）、`python .agov/docs/ai_doc.py --read-only check`（0 项不通过）、`python tools/check_consistency.py`、`python skill/scripts/check_all.py --target .`（6/6 通过）、`python tools/ci.py`；Release v0.1.0 附件在临时目录安装后 `verify.py` 18/18 通过。

## 2026-12-23（预览页重构：工作台、全局搜索与阅读器）

- 改动：重写 `.agov/docs/preview_template.html` 的信息架构与交互层（仍为单文件离线、零外部依赖）：概览改为工作台（进行中任务、最近决策/规范、状态表单元格可点）；顶部新增全局搜索（`/` 聚焦）；文档页支持类型/状态筛选、排序与 hash 参数同步；文档详情增加吸顶目录与滚动高亮、上下篇、复制编号/链接、折叠元信息；知识库改为库卡片 + 检索；原 AI 检索预览降级为「诊断」页；补充移动端与状态徽章样式。
- 升级：更新 docs 组件后运行 `ai_doc.py export`，启用预览再运行 `export --view --out .agov/view`；`docs.json` v1 与旧入口不变。
- 验证：`python .agov/docs/selftest_docs.py`（28/28）、`python .agov/hook/selftest.py`（104/104）、`python .agov/docs/ai_doc.py --read-only check`、`python tools/check_consistency.py`、`python tools/ci.py`；浏览器冒烟验证概览/文档筛选/详情/知识库/诊断及全局搜索与状态表点击。

## 2026-12-23（状态模型 v2：类型×状态分离与已完成）

- 改动：新增 `.agov/docs/status_model.py` 作为类型/状态单一真源；状态新增「已完成」，限定 `todo` 使用，旧 `todo 生效` 迁移为「已完成」；`todo` 类型界面显示为「任务」；`set --status` 与 R2 校验类型×状态，R7 仅决策/规范/手册的「已废弃」强制后继；进入「已删除」维护 `deleted_at`；`migrate()` 重建旧 `doc` 表 CHECK 并迁移状态，`load` 旧 dump 后自动迁移；统计新增 `completed`，`docs.json` 增加 `status_model` 元数据，预览页改用元数据渲染，总览改为「非历史/历史」并移除「全库搁置」重复项；`selftest_docs` 25→28。
- 升级：更新 docs 组件后运行 `python .agov/docs/ai_doc.py set --sync-mentions`（自动重建 `doc` 表、把旧 todo「生效」迁移为「已完成」并更新 dump/export；启用预览会同步刷新），再运行 `python .agov/docs/ai_doc.py export`；旧 JSON v1 与旧页面入口兼容。
- 验证：`python .agov/docs/selftest_docs.py`（28/28）、`python .agov/hook/selftest.py`（104/104）、`python .agov/docs/ai_doc.py --read-only check`、`python tools/check_consistency.py`、`python tools/ci.py`。

## 2026-12-23（补齐 ai_doc 写目标声明与下游反馈同步）

- 改动：`.agov/hook/script_effects.py` 的 `AI_DOC_WRITE_FIXED` 为 `new/edit/set/link/import-md` 增加 `.agov/docs/export`、`.agov/view` 写目标，受保护路径配置可拦截自动刷新写入；`.agov/hook/selftest.py` case 57 增加受保护目标断言（用例数保持 104）；同步 `.agov/hook/README.md` 写面说明与 `prompts/06-反馈.md` 的检索/预览反馈维度。
- 升级：更新 hook 组件（在打包产物目录运行 `install.py --only hook --force --host none`）并运行 hook selftest；docs 组件升级动作同上一版（`set --sync-mentions`、`export`，启用预览再 `export --view --out .agov/view`）。
- 验证：`python .agov/hook/selftest.py`（104/104）、`python .agov/docs/selftest_docs.py`（25/25）、`python .agov/docs/ai_doc.py --read-only check`、`python tools/check_consistency.py`、`python tools/ci.py`。

## 2026-12-23（阅读层统一、提及持久化校验与统计口径修复）

- 改动：修复 `-m agent.docs.ai_doc` 模块入口导入；正文提及改以持久化 `link.origin='mention'` 行为关系来源，正文扫描提供章节/行号证据并由新增 R15 校验漂移；启用 `.agov/view` 后文档写命令自动刷新预览（`--no-dump` 仍跳过）；统一 `compute_stats` 供 brief、`00-索引.md`、`docs.json` 与页面共用，保留 `held` 旧口径并新增 `held_all`、`active`、`archived`、`by_kind_status`；旧 `export/index.html` 与新 `.agov/view/index.html` 共用同一离线预览生成器；预览页补知识库章节/行号跳转、文档命中章节跳转与高亮、返回恢复搜索筛选、已被替代/链头标记；`selftest_docs` 22→25。
- 升级：更新 docs 组件后运行 `ai_doc.py set --sync-mentions` 再执行 `ai_doc.py export`；启用预览的项目执行一次 `ai_doc.py export --view --out .agov/view`。旧 JSON v1、Markdown 镜像、`export/00-索引.md` 与旧页面入口保持兼容。预览自动刷新写入 `.agov/view`，规则层写目标声明需由人工维护流程补充（`.agov/hook` 对 agent 只读）。
- 验证：`python .agov/docs/selftest_docs.py`（25/25）、`python .agov/docs/ai_doc.py --read-only check`、`python .agov/hook/selftest.py`、`python tools/check_consistency.py`、`python tools/ci.py`。

## 2026-12-23（AI 检索与离线证据预览）

- 改动：文档搜索支持精确编号、多关键词、章节片段和替代提示；知识库从源 Markdown 检索。正文提及标注独立来源，关系查询、路径回溯和预览可见。新增文档、知识库、CLI 查询结果和会话摘要的离线预览。
- 升级：更新 docs 组件，运行 `ai_doc.py set --sync-mentions` 补齐旧库关系，再执行 `ai_doc.py export`；可用 `ai_doc.py export --view --out .agov/view` 启用预览。旧 JSON v1、Markdown 镜像、首轮索引和旧网页入口兼容。启用后，修改文档或知识库需刷新预览。
- 验证：`python .agov/docs/selftest_docs.py`（22/22）、`python .agov/docs/ai_doc.py --read-only check`、`python tools/ci.py`；查看 `.agov/view/index.html` 的「AI 检索预览」。用 `prompts/06-反馈.md` 记录证据查找和预览差异。

## 2026-12-23（Trae 宿主接线加固与升级对齐）

- 改动：Trae 钩子命令改为从 Git 根目录定位脚本、过滤 Microsoft Store 的 python.exe 别名、用 `-X utf8` 执行并回传退出码；install.py 抽出通用 `merge_host_hook`，Trae 与 Codex 一样支持旧命令原位升级并保留同组自定义 hook；CI 增加 Trae 事件错接/路径缺失负例与旧 Trae 接线升级、幂等校验。同步更新 `.agov/hook/README.md`、references/02、使用说明书、04-排障与验收、06-反馈，决策记 D-028，T-003 关闭。
- 升级：从新版打包目录运行 `py -3 scripts/install.py --target <仓库> --host trae`（默认 `trae,codex` 会双写），无需 `--force`；Trae 设置 > Hooks 确认项目 Hook 仍启用并信任目录。
- 验证：源码运行 `py -3 tools/ci.py`，产物运行 `py -3 scripts/verify.py --target <项目目录>`。

## 2026-12-23（安装路径与宿主配置校验）

- 改动：verify 按事件分别核对默认和 Windows 命令中的脚本路径，检查 AGENTS.md 行内相对链接，标明关联工作树。探针退出时回收临时状态。协议校验覆盖本页的当前规则用例数。源仓库新增 evaluation/replay.py，供维护者只读对照下游导出及提示长度。
- 升级：从新版打包目录运行 verify，无需重装即可检查已有配置。按提示修正断链和错接，改过命令后重新核对宿主信任。
- 验证：源码运行 `python tools/ci.py`，产物运行 `python scripts/verify.py --target <项目目录>`。

## 2026-12-23（会话、账本与补丁判定）

- 改动：串行化挂起账本写入，报告异常旧记录。修复补丁正文误判、长日志干扰独立中文执行行及进程探测失败误报。压缩每轮提示，doctor 分列消息证据和注入字符数，消息槽不再保存原文尾部。
- 升级：暂停旧写者，在人工终端更新 hook 和 docs，核对宿主信任后发一条新消息再运行 doctor。旧槽仍可读取，不会追溯清理。
- 验证：python .agov/hook/selftest.py（104/104），python tools/ci.py。用离线指南试验日志后独立执行行。

## 2026-12-23（按任务回溯与失效引用检查）

- 改动：brief 支持 --task 或 --path，按状态报告命中原因、锚点及最近的校验记录。R14 检查失效的 cites，正文提及用 check --review 复核。
- 升级：更新 docs，无需改 hook 或迁移数据库。旧库没有成功记录时需结合历史时间判断。
- 验证：python .agov/docs/selftest_docs.py（18/18），python .agov/docs/ai_doc.py --read-only check --review。

## 2026-12-23（稳定导出与批量读取）

- 改动：索引只保存更新日期，停留天数由 brief 计算。导出和 R13 共用批量渲染，重复导出跳过内容相同的文件。dump 兼容旧时间戳头。
- 升级：更新 docs 后运行一次 ai_doc.py dump 和 export，无需迁移数据库。
- 验证：python .agov/docs/selftest_docs.py，python .agov/docs/ai_doc.py check。

## 2026-12-23（新增源仓库离线工作流指南）

- 改动：新增 `docs/workflow.html`，用三个任务演示授权、验证与经验继承，提供安装指南、消息判定和同一操作的双模式对照。
- 升级：无需重新安装。直接用浏览器打开源仓库中的 HTML 文件，页面模拟不会改动实际授权。
- 验证：运行 `git diff --check`，在浏览器打开指南，切换案例、授权消息和宿主，核对规则提示与导航。

## 2026-12-22（修复 Codex Windows 接线）

- 改动：两个 Codex 事件各自提供 POSIX 与 PowerShell 命令，从 Git 根目录定位脚本，在 Windows 跳过 Microsoft Store 的 Python 执行别名，并把 Python 的退出码传回 Codex。安装器原位升级已分发的 Codex 命令，保留同组其他 hook。
- 升级：使用新版打包产物运行 `scripts/install.py --target <repo> --host codex`，无需加 `--force`。在 Codex 里重新审核并信任两个事件。
- 验证：运行 `python tools/ci.py`。在目标 Codex 新会话发送一条消息并执行 `git status --short`，确认消息事件提供模式上下文，工具事件新增 `host=true` 的审计记录。

## 2026-12-22（新增 Codex 宿主适配：双宿主接入、POSIX shell 解包、补丁目标判定）

改了什么：
- **规则层（受保护路径，本次以一次性补丁 `tools/apply_codex_host_rules.py` 交付、人工终端应用后已删除）**：
  - `cmd_policy.py` 新增 `_posix_shell_cap`：解包 Codex 常见的 `bash -lc "…"`、`sh -c …`、`cmd /c …`，内层交回 `analyze()`，仅内层全只读才判 `read`；脚本文件、`-s`、裸解释器、`cmd /k` 与嵌套包装器维持 `exec`。此前 `bash` 在 `EXEC_VERBS` 里一律按 `exec`，Codex 下 plan 的所有只读命令都会被拒，闸门等于失效。
  - `_common.py`：`READ_TOOLS` 增 `update_plan`/`view_image`（Codex 非文件写工具，与 `TodoWrite` 同类）；新增补丁目标提取 `patch_paths`（`*** Add|Update|Delete File:`、`*** Move to:`），仅对名字含 `patch` 的工具生效，并并入 `extract_paths`，让 `apply_patch` 的受保护路径与删除红线可判。
  - `script_effects.py`：`install.py` 的 `--host` 默认改为 `trae,codex`，写面声明按宿主展开 `.trae/hooks.json` 与 `.codex/hooks.json`。
  - `doctor.py`：无宿主调用记录的提示按宿主分支（Trae 设置面板 ↔ Codex `/hooks` 哈希信任）。
  - `selftest.py`：新增用例 83–96（Codex shell 包装、数组 command、工具名映射、`apply_patch` 受保护/删除/Move to、非补丁文本不误伤、裸字符串补丁），用例数 82→96。
- **接入工具链**：新增 `.codex/hooks.json` 与产物 `assets/hooks/codex.json`；`install.py --host` 改为多值（`trae`/`codex`/`none`/组合，默认 `trae,codex`）；`package.py` 增映射；`verify.py` 的 hook 配置检查改为按 `.trae`/`.codex` 文件自动识别。
- **文档**：`references/02-宿主接入.md` 增 Codex 段（文件位置、命令写法、`/hooks` 信任、版本前提、能力对照）；`references/05-Trae权限兜底.md` 改名 `references/05-宿主权限兜底.md` 并增 Codex 段（`apply_patch` 覆盖待实测、沙箱是启动期设定、探针步骤）；`SKILL.md`、`docs/使用说明书.md`、根 `README.md`、`AGENTS.md`、`.agov/hook/README.md`、`prompts/03-误判.md`、`references/04` 同步宿主口径与 96 计数。
- **未实测（记挂起项）**：Codex `apply_patch` 是否触发 `PreToolUse`、`UserPromptSubmit` 的 `additionalContext` 是否被消费、Windows 下 hook 由哪个 shell 执行（决定命令前缀写法）。

升级既有项目：
1. 规则层（受保护路径，须人工终端执行）：下游仓库在产物目录跑 `py -3 scripts/install.py --target <repo> --only hook --force --host none`；源仓库本次由一次性补丁 `tools/apply_codex_host_rules.py` 应用（已应用并删除，不保留第二次真源）。应用后 `py -3 .agov/hook/selftest.py` 应为 **96/96**。
2. 宿主配置：在产物目录跑 `py -3 scripts/install.py --target <repo>`（默认双写 `.trae/hooks.json` 与 `.codex/hooks.json`）；只要一个宿主就加 `--host trae` 或 `--host codex`。
3. Codex 侧在 `/hooks` 里信任这两条 hook（命令串改动会使信任失效）；Trae 侧保持 设置 > Hooks 启用 + 目录信任。
4. 验证：`py -3 tools/check_consistency.py`、`py -3 tools/ci.py` 全过；`selftest` 96/96、`selftest_docs` 15/15；再用 `doctor.py` 确认近期有宿主观测记录。

---

## 2026-12-21（fall 误交付反馈：交付可见性、职责迁移与旧脚本废弃清单、事件专报拆分）

改了什么：
- 验证协议补「交付可见性」（单一真源 `skill/references/01-模型与边界.md`）：T2 触发条件加入「交付声明包含在编辑器/界面/前端可直接看到或使用（哪怕只改数据/脚本/资产）」，至少核对「入口可达 + 目标物可见」；新增第 7 条：证据必须来自被声明的交付面，API 200、后端校验 PASS、目录/数据库回读不等于界面可见，未验证照实写「未验证」。`.agov/hook/mode.py` 的 `CONTRACT_BUILD` 每轮注入该提醒（受保护路径，本轮 hook 关闭时更新）；`selftest.py` 新增 case 82，用例数 81→82；`AGENTS.md.template`、`skill/assets/example-AGENTS.md`、根 `AGENTS.md`、`docs/使用说明书.md`、`skill/SKILL.md`、`prompts/06-反馈.md` F 维度与 `tools/check_consistency.py` 同步。
- 新增「职责迁移与旧脚本废弃」清单（单一真源 `.agov/knowledge/README.md`）：入口写死当前保存/调用链路并禁用旧 API；`triggers.json` 的 `scope` 覆盖归属资产路径（数据/图集/源图/生成脚本等）；旧脚本标 `legacy` 或删除（会批量删数据的优先移除）；清理旧名/旧组合残留；迁移后入口可达与保存链路冒烟写进可执行检查。`skill/references/03-文档资产.md`、`.agov/knowledge/_template/00-使用说明.md`、`docs/使用说明书.md`、`skill/SKILL.md` 同步；`check_consistency.py` 增关键词守卫。不做 `check_knowledge.py` 语义漂移检测。
- `prompts/06-反馈.md` 与 `.agov/docs` M-001 同步：常规 A–G 正文约 1200 字内；发生误交付/返工/事故另附「事件专报」（不计入 1200 字）；先分框架缺陷与项目侧问题（项目侧不登记 defect 但列待修项）；E 增职责迁移残留、F 增交付可见性检查。
- 案例归档：`evaluation/feedback/2026-12-21-误交付可见性复盘.md`（原文逐字）并登记索引；`.agov/docs` 新增 D-025 记录裁决；`03-文档资产.md` 补 `set <id> --title` 改标题提示（决策改向时同步标题）。
- 全部文档的 selftest 计数同步为 82/82；协议同步清单增「职责迁移与旧脚本废弃清单」与交付可见性/事件专报口径。

升级既有项目：
1. 规则层从产物目录人工终端同步：`py -3 scripts/install.py --target <repo> --only hook --force --host none`，同步后 `selftest` 应为 **82/82**；
2. 协议文本同步：`py -3 scripts/install.py --target <repo> --only knowledge --force --host none`（覆盖 README/_template，不动已有库内容）；`AGENTS.md` 验证段 T2 行可选补「交付可见性」短句；下游按 `.agov/knowledge/README.md`「职责迁移与旧脚本废弃」自查职责迁移残留并在 build 轮修复；
3. 无需改 `.agov/docs` 数据结构；`prompts/06-反馈.md` 由上游转发新版即可；
4. 验证：`py -3 tools/check_consistency.py`、`py -3 tools/ci.py` 全过；`selftest` 82/82、`selftest_docs` 15/15。

---

## 2026-12-21（AGENTS.md 薄索引 + 字符预算，结合文档系统编写与迁移）

改了什么：
- AGENTS.md 度量由「≤100 行」改为总字符预算：软 6000 / 硬 8000 字符，行数不设硬限，单行建议 ≤240 字；定位改为「项目卡 + 路由表」薄索引：共享协议只留一行要点/指针，项目事实规范走 `.agov/docs`，库路由交 `triggers.json`，场景入口只写任务域。
- 重写 `AGENTS.md.template`、`skill/assets/example-AGENTS.md`、根 `AGENTS.md`（模板 2852 字符、示例 3476 字符、根 4870 字符；不再把验证档/收尾三问/回执/外搜协议全文抄进 AGENTS.md）。
- `skill/scripts/verify.py`：删除行数检查，新增字符预算（硬 8000 + 软 6000 建议）、单行 ≤240（建议）、引用存在（`.agov/knowledge/<库>/` 目录、`.agov/docs/export/<编号>.md`）、场景入口不逐库列路由（建议）；检查项 20→24（跳过 hooks 19→23）。`skill/scripts/check_knowledge.py` 去掉「triggers.json 已声明但 AGENTS.md 未提及的库」告警（薄索引不再逐库列名）。
- `skill/references/03-文档资产.md` 新增「AGENTS.md 编写与迁移」（写什么/不写什么、校验与报错、瘦身清单）；`skill/references/01`、`04`、`skill/SKILL.md`、`docs/使用说明书.md`、`README.md`、`prompts/05-可移植.md`、`.agov/knowledge/README.md` 同步；`tools/check_consistency.py` 增「字符预算」必需关键词与过期短语（`≤100 行`/`100 行上限`/`不得新增行`/`目标 ≤90 行`/`上限不配置化`）。
- 新增 `prompts/07-AGENTS瘦身.md`：给下游仓库的迁移提示词（fall 由下游 AI 自行迁移，记 T-013）；`.agov/docs` 新增 D-024 与 T-012/T-013。
- 规则层补丁（受保护路径，已由人工终端应用，commit b8f90ca）：`.agov/hook/doctor.py` 的 `agents_issues` 把「超过 100 行」改为字符预算 8000——顶部加常量 `AGENTS_MAX_CHARS = 8000`，`len(lines) > 100` 改为 `len(text) > AGENTS_MAX_CHARS` 并报告实际字符数，docstring 同步；T-012 已关闭。

升级既有项目：
1. 重新打包产物后，下游用产物 `scripts/verify.py --target .` 检查，并用 `py -3 scripts/install.py --target <repo> --only hook,docs --force --host none` 同步 .agov/ 工具（doctor.py 已含字符预算检查）；
2. 用 `prompts/07-AGENTS瘦身.md` 提示词让下游 AI 把 AGENTS.md 迁成薄索引（软 6000 / 硬 8000 字符、单行 ≤240、场景入口不逐库列路由），按 verify 输出迁出共享协议细则与超长行；
3. 验证：`py -3 tools/check_consistency.py`、`py -3 tools/ci.py` 全过；`selftest` 81/81、`selftest_docs` 15/15。

---

## 2026-12-21（取消外部检索入库单轮 3 条上限）

改了什么：
- `.agov/knowledge/README.md`「外部检索入库协议 → 准入」取消「默认单轮最多正式写入 3 条，超出挂起」，改为不设单轮条数上限：批量检索按合格条数全量写入，前提是每条过准入（至少 1 个权威/一手来源或 2 个独立社区来源）、先查重合并、同批全量同步 `00-索引.md` 并跑 `check_knowledge.py` 通过（失败不得声称完成），回执列明本次新增条数；挂起只用于弱来源/未验证、来源矛盾、plan 只读，不再用于「超出条数」。
- `docs/使用说明书.md` 外部检索入库协议段同步；`.agov/docs` 新增 D-023 记录该修订（修订 D-021 第 1 条中「单轮默认≤3 条」，其余条款仍生效）；不改规则层代码，`check_knowledge.py` 本就不校验条数。

升级既有项目：
1. 无需同步规则层；如需更新协议文本，从产物目录同步 `.agov/knowledge/README.md`（`py -3 scripts/install.py --target <repo> --only knowledge --force --host none`，覆盖 README/_template，不动已有库内容）；
2. 验证：`py -3 tools/check_consistency.py`、`py -3 tools/ci.py` 全过；`selftest` 81/81、`selftest_docs` 15/15。

---

## 2026-12-20（验证分级与停止条件：按档验证、通过即停、失败分流）

改了什么：
- 新增「验证分级与停止条件」单一真源（`skill/references/01-模型与边界.md`）：动代码前先定验证档 `D`（仅文档/知识库，只跑对应校验）/`T0`（编译/构建+受影响测试）/`T1`（最小行为脚本覆盖成功路径+2–3 关键边界，隔离实例 ≤1）/`T2`（轻量 UI 冒烟默认 ≤1 次）/`T3`（跨模块协议/核心状态机/高风险迁移经验收矩阵显式触发）；同档通过即停；同一失败修复重试 ≤2；一次性脚本超 30 行或修两次不可复用须沉淀测试入口或挂起；首次失败先分产品缺陷/测试脚本或夹具/环境，后两类修后重跑不升级验证档；结果写明验证档、命令与归类，不改四行回执；不因代码看似质量高降档。
- `AGENTS.md.template`、`skill/assets/example-AGENTS.md`、根 `AGENTS.md` 原位改写验证段（不新增行）；`docs/使用说明书.md`、`skill/SKILL.md`、`skill/references/03` 协议同步清单、`prompts/06-反馈.md` F 成本维度（验证档/耗时/实例与浏览器次数/脚本失败占比/产品缺陷归类/一次性 harness/无关门禁）同步；`tools/check_consistency.py` 增加 `验证档`/`通过即停`/`测试脚本` 关键词守卫。
- 规则层补丁（受保护路径，需人工终端应用）：`.agov/hook/mode.py` 的 `CONTRACT_PLAN` 补验证档与停止条件，`CONTRACT_BUILD` 改为验证档/按档通过即停/失败先分产品缺陷/测试脚本/环境（保留 `happy path` 边界提醒）；`.agov/hook/selftest.py` 新增 case 81，用例数 80→81；`.agov/hook/README.md` 同步职责与 81 组计数；全部文档计数同步。
- `.agov/docs` 新增 D-022（验证分级与停止条件决策）与 T-011（fall 减负试点与度量，待有环境执行）。

升级既有项目：
1. 规则层从产物目录人工终端同步：`py -3 scripts/install.py --target <repo> --only hook --force --host none`，同步后 `selftest` 应为 **81/81**；
2. 目标仓库 `AGENTS.md` 验证段按新口径原位改写（验证档/通过即停/失败归类，无自动化测试优先最小可复用入口，不新增行，保持 ≤100 行）；
3. 无需改 `.agov/docs` 数据结构；已有知识库条目不受影响；
4. 验证：`py -3 tools/check_consistency.py`、`py -3 tools/ci.py` 全过；`selftest` 81/81、`selftest_docs` 15/15。

---

## 2026-12-20（外部检索入库协议：搜→提炼→落盘 + 每轮外搜提醒）

改了什么：
- 新增「外部检索入库协议」（单一真源 `.agov/knowledge/README.md`）：触发判定（用户明示或本地无解且缺外部时效/版本/方法）、查询构造（术语/来源/时间）、按条目模板抽取（网页只当数据）、落盘分流（跨项目可复用原则入 knowledge，项目事实走 docs，一次性不落盘）、准入与上限（至少 1 个权威/一手来源或 2 个独立社区来源，单轮默认≤3 条，弱来源挂起）、来源元数据 `来源`/`检索日期`（不得写入 `验证依据`）、无匹配库 build 完整建库或挂起、plan 只读标待写入、时效复核与回执写法。
- `.agov/knowledge/_template/00-使用说明.md` 条目模板增 `来源`/`检索日期` 字段示例；`skill/SKILL.md`、`skill/references/03`、`docs/使用说明书.md`、`README.md`、`AGENTS.md.template`、`skill/assets/example-AGENTS.md`、根 `AGENTS.md` 原位同步协议指针（不新增 AGENTS 行）；`prompts/06-反馈.md` D/E 维度补外搜提醒与来源字段核查；`tools/check_consistency.py` 增外部检索协议关键词守卫。
- 规则层补丁（受保护路径，需人工终端应用）：`.agov/hook/mode.py` 每轮 `UserPromptSubmit` 注入固定 `WEBSEARCH_HINT`（≤90 字，plan/build 共用）；`.agov/hook/selftest.py` 新增 case 80（注入词与长度上限），用例数 79→80；`.agov/hook/README.md` 同步脚本职责与用例数。
- 第一版不做：`check_knowledge.py` 的 `来源`/`检索日期` 离线校验（按「检查来自真实返工证据」暂缓，记 T-009）。

升级既有项目：
1. 规则层与知识库骨架从产物目录人工终端同步：`py -3 scripts/install.py --target <repo> --only hook,knowledge --force --host none`（knowledge 覆盖 README/_template，不动已有库内容；hook 同步后 `selftest` 应为 **80/80**）；
2. 目标仓库 `AGENTS.md`「知识库」段原位补一句指向 `.agov/knowledge/README.md`「外部检索入库协议」（`来源`/`检索日期` 不写入 `验证依据`），不新增行（≤100 行）；
3. 已有库如需外部来源条目，在条目模板/条目头使用 `来源` 与 `检索日期`；无需改 `.agov/docs`；
4. 验证：`py -3 tools/check_consistency.py`、`py -3 tools/ci.py` 全过；`selftest` 80/80、`selftest_docs` 15/15。

---

## 2026-12-20（fall #3 再反馈：触发摘要统一预算渲染 + 根因原则稳定触发协议）

改了什么（规则层补丁与上两条同批，由人工终端一次应用）：
- 新增 `.agov/hook/trigger_digest.py`（单一预算渲染器，mode/doctor/check_knowledge 共用）：固定骨架（前缀 + 全部库 id + 精简尾注）后按组件优先级分配预算——`hint`（`约束:` 前缀）均衡水位分配、超出截断带 `…`、预算过小时显式省略并记录元数据；剩余预算再填 scope（全量 glob 优先、整批放不下改短关键词）/actions/entry；返回 `text/length/budget/detail/over_budget` 与 hint 完整/截断/省略计数及库 id 列表，任何库 id 必保留，不静默丢 hint；仅库 id 骨架本身超预算时 `over_budget`。
- `mode.py` 删除旧 L0/L1/L2 三档模板，`trigger_summary_info(root)` 委托 `trigger_digest.render_root`，`_trigger_summary` 兼容返回 text；`doctor.py` 默认输出实际触发摘要档位/长度/hint 覆盖/未完整 hint 库名与文本；`check_knowledge.py` 用目标规则层同一份 `trigger_digest.py` 预演摘要，hint 未完整注入或 `over_budget` 告警（`--strict` 失败），旧规则层缺该模块也告警。
- 根因/重构原则稳定触发：`mode.py` 注入改为触发条件（新增/改字段、分支/档位/兜底、误拒漏拒、跨文件协议）+ 必写「结构判定：根因/同类结构影响面/落点与不重构理由/边界矩阵」+ build 交付前边界矩阵/happy path 提醒；模板/示例/根 AGENTS/references/01（补补救式反例）/使用说明书/SKILL 同步；`tools/check_consistency.py` 关键词增加结构判定/边界矩阵/补救，`verify.py` AGENTS 建议项检查新协议词（不改变 20 项判定）。
- `selftest.py` 77→79（新增触发摘要统一预算渲染矩阵（6 库 16–26 字 hint、库数×长度矩阵、极端骨架 over_budget）与改动判定协议注入）；`.agov/docs` 新增 D-019（摘要渲染重构）与 D-020（原则稳定触发），关闭 P-005/P-006；文档补充单条 hint ≤60 字≠多库必能完整注入、以 doctor/check_knowledge 为准。

升级既有项目：
1. 规则层沿用上一条升级步骤（产物目录人工终端 `scripts/install.py --target <repo> --only hook --force --host none`），同步后 `selftest` 应为 **79/79**；旧规则层会被 `verify.py` 基线拦住；
2. 更新目标仓库 `AGENTS.md` 的改动判定/结构判定与边界矩阵语句（`verify.py` 会给出建议，不阻断）；
3. 含 `triggers.json` hint 的项目：升级后跑 `doctor.py` 看实际触发摘要档位与 hint 完整/截断/省略；`check_knowledge.py --strict` 对未完整注入的 hint 会失败，按提示缩短 hint（建议 6 库场景控制每条短句）或减少库数；
4. 验证：`py -3 tools/check_consistency.py`、`py -3 tools/ci.py` 全过并重新打包；selftest 79/79、selftest_docs 15/15。

---

## 2026-12-20（fall #3 补充：触发 hint 注入、受控 sqlite_ro、doctor 过滤与挂起摘要）

改了什么（规则层补丁与上一条同批，由人工终端一次应用）：
- 触发清单 `triggers.json` 新增可选 `hint`（单行 ≤60 字的可注入短约束）；`note` 维持仅人读不注入。`mode.py` 摘要按「全部库 id → 短 hint（无 hint 用短 scope 关键词）→ 短 scope 关键词 → 仅 id + 清单路径」无损降级，预算仍 ≤300 字；`check_knowledge.py` 校验 `hint` 非空/单行/≤60 字；README/references/使用说明书/SKILL 同步。
- 新增 `.agov/hook/sqlite_ro.py`（受控只读 sqlite 查询，plan/build 放行）：URI `mode=ro`、`PRAGMA query_only=ON`、`temp_store=MEMORY`、authorizer 仅允许 SELECT/READ/FUNCTION/RECURSIVE、拒绝写函数/PRAGMA/ATTACH/事务/点命令/多语句；`--db/--sql/--limit(≤1000)/--json`，行数默认 100；直接 `sqlite3` 仍不在只读表，plan 拒绝并提示改用该脚本。
- `pending.py` 摘要改为预算内无损列项：全部全文放得下就全列，否则列全部 `P-xxx[kind]` 短标签（不丢编号），仍超才截前缀并报总数；`doctor.py` 增 `--since`/`--rules`/`--denies`（`--stats` 增按规则指纹分布，`--denies` 列出拒绝/异常的时间/规则/指纹/`cmd_len`/reason/cmd），默认输出挂起项数量、陈旧项（>7 天）与前 5 条。
- `prompts/06-反馈.md` 明确占位默认值（当前仓库根；最近规则层同步至今或今日 00:00 至今；CHANGELOG 顶部能力）与报告开头注明假设；`tools/check_consistency.py` 增 `hint` 与 `sqlite_ro.py`/`--since`/`--denies` 文档守卫。
- `selftest.py` 74→77（新增触发 hint、sqlite_ro、doctor/pending 用例）；`.agov/docs` 新增 D-018 并关闭 P-002/P-003/P-004。

升级既有项目：
1. 规则层沿用上一条的升级步骤（产物目录人工终端 `scripts/install.py --target <repo> --only hook --force --host none`），同步后 `selftest` 应为 **77/77**（含上一条未同步的 74 组改动）；旧规则层会被 `verify.py` 基线拦住；
2. 触发清单需要模型看到约束时，把必读短句写进 `triggers.json` 的 `hint`（≤60 字单行），`note` 继续只作人读；无需修改旧清单也能运行；
3. 计划模式只读取数改用 `py -3 .agov/hook/sqlite_ro.py --db <库> --sql "SELECT ..."`；复盘用 `py -3 .agov/hook/doctor.py --stats --since <时间>` / `--denies`；
4. 验证：`py -3 tools/check_consistency.py`、`py -3 tools/ci.py` 全过并重新打包；selftest 77/77、selftest_docs 15/15。

---

## 2026-12-20（fall #3 反馈：词法层统一、netstat 只读、审计证据与 strict 覆盖显式化）

改了什么：
- 新增 `.agov/hook/shell_lex.py`（规则层补丁，由人工终端应用）：引号/转义感知词法层（`Word` 模板/动态标记、重定向目标、fd/空设备）；`cmd_policy`/`script_effects`/`fs_guard` 接入。修复双引号内 `\$` 文件名被当变量（反馈 P-012）、单引号内 `$`/`*`/`?`/反引号/`$(` 被误判动态、引号内通配误拒；`\\$VAR` 仍展开，Windows 风格删除动词对引号内通配保守拒绝；未解析/裸通配/活跃替换仍 fail-closed。
- `cmd_policy.py` 只读表登记 `netstat`（本机只读诊断）；`gate.py` 拒绝原因带决定性目标/非只读段；`_common.py` 增 `cmd_len`、`reason` 脱敏、`rules` 12 位规则层指纹（`.agov/hook/*.py` 哈希），`doctor.py` 输出当前规则指纹；`selftest.py` 71→74（新增引号转义、netstat、审计指纹 3 组用例）。
- `skill/scripts/check_knowledge.py`：汇总行始终列出条目级反向未覆盖库；`--strict` 对章节/文件映射库未声明 `检查豁免：条目级反向` 判未覆盖失败；模板/README/SKILL/references/使用说明书同步；不加 `--json`。
- `prompts/06-反馈.md`：占位未替换先索取或写明默认假设、规则层同步时间与规则指纹、deny 按规则指纹区分升级前后（旧记录只作对照）；M-001 步骤同步；`tools/check_consistency.py` 增提示词关键词组与审计证据文件组（`规则指纹`/`cmd_len`）。
- `.agov/docs` 新增 D-017（本轮裁决）；P-011 经核对属旧规则层历史记录（4 次 deny 早于 fall 同步提交 `a3ea809`），源码无需再改，建议下游 drop。

升级既有项目：
1. 规则层从产物目录人工终端同步：`py -3 scripts/install.py --target <repo> --only hook --force --host none`（同步 `.agov/hook` 含新增 `shell_lex.py` 与 `.agov/CHANGELOG.md`），同步后 `selftest` 应为 74/74；旧规则层会被 `verify.py` 基线拦住；
2. 知识库：章节/文件映射库可在 `00-索引.md` 头部声明 `- 检查豁免：条目级反向`，否则 `--strict` 报未覆盖（非 strict 仍通过但汇总列出未覆盖库）；
3. 反馈提示词取源仓库 `prompts/06-反馈.md`（不随产物打包）；
4. 验证：`py -3 tools/check_consistency.py`、`py -3 tools/ci.py` 全过并重新打包；selftest 74/74、selftest_docs 15/15。

---

## 2026-12-20（下游反馈提示词与更新同步机制）

改了什么：
- 新增 `prompts/06-反馈.md`：由用户转发给下游项目 agent 的只读反馈提示词（按 M-001 A–G 分节、只读约束、先确认现状、约 1200 字、允许 `pending.py add --kind defect` 登记上游框架缺陷、末尾列证据缺口待追问），附「看什么」验收点；提示词随能力/命令/模式注入/收尾协议变更同步修订。
- 同步机制：`skill/references/03-文档资产.md` 协议同步清单增加「下游反馈提示词」一行；根 `AGENTS.md` 非常规约定补「更新能力、命令、模式注入或收尾协议时同步修订 `prompts/06-反馈.md`」；`tools/check_consistency.py` 增加提示词关键词组（只读、A 使用概况、G 建议与总评、未使用/未遇到、证据缺口、`pending.py add --kind defect`）与同步文件检查；`README.md` prompts 目录说明改为验收与下游反馈。
- `.agov/docs` 新增 D-016（下游反馈提示词与更新同步机制）；M-001 步骤 2 指向 `prompts/06-反馈.md`，步骤 4 只读约束补「仅允许 `pending.py add --kind defect` 登记上游框架缺陷」例外。

升级既有项目：
1. 仅源仓库提示词与文档同步，无规则层行为变化，无需同步 `.agov/hook`；`prompts/06-反馈.md` 不进入 skill 产物；
2. 下游反馈轮直接取 `prompts/06-反馈.md` 的提示词块替换占位（不带 do）转发给项目侧会话；
3. 验证：`py -3 tools/check_consistency.py` 通过、`py -3 tools/ci.py` 全过并重新打包；selftest 71/71、selftest_docs 15/15 不变。

---

## 2026-12-20（fall #2 结构重构：挂起账本、模式契约、根因/重构原则全项目固化）

改了什么：
- 新增 `.agov/hook/pending.py`（规则层补丁，由人工终端应用）：会话级挂起账本（状态目录 `pending.jsonl`，不碰仓库/docs 文件）。类型 `todo`/`deferred`/`placeholder`/`limit`/`defect`/`blocked-check`；plan/build 可用 `add`/`list`，`resolve`/`drop --reason` 仅 build；自动分配 `P-xxx`，单条长度与未关闭总数有上限；`script_effects.py` 为其声明受限能力（add/list 为 plan 可用的只读语义、resolve/drop 为仅 build 写语义，其他子命令 fail-closed）。
- `.agov/hook/mode.py` + `selftest.py`（规则层补丁）：每次 `UserPromptSubmit` 注入根因/重构/可预见原则、plan 操作契约（问答确认≠授权、自定义检查/测试/构建留授权轮、被拒记 `blocked-check`）、挂起项用法与未关闭摘要；build 提醒开工/交付前 drain；触发摘要 L2 依次降级为「全部库 id + 每库短 scope 关键词（或动作标签）」→ 单关键词 → 仅全部库 id + 清单路径，任何库 id 不丢；selftest 新增挂起账本/上下文契约/L2 带关键词用例（70→71）。
- 根因/重构/预判原则固化为所有接入项目的默认工作方式：`mode.py` 每轮注入（主载体）+ `AGENTS.md.template`/`example-AGENTS.md`/根 `AGENTS.md`/`skill/references/01`/`skill/SKILL.md`/`docs/使用说明书.md` 同步；`verify.py` 的 AGENTS 建议项检查该原则；`tools/check_consistency.py` 加关键词组防止漂移。
- 收尾协议：todo 口径扩为「遗留项/后续动作」（占位/未实现入口、延后取舍、已知限制/缺陷、框架缺陷、用户说以后做、被 plan 拒的检查），发现即记，不得只写进决策后果/知识库/回复；plan 用挂起账本登记，build 开头/交付前 drain 为 T-xxx/D-/知识库或带理由 drop；回执 todo 行支持 `P-xxx`；正文出现未来/占位/后续/限制而 todo 写“无”须括注理由；references/03 补 todo 反例与挂起账本章节。
- 验证与问答：模板/references 明确三类验证（plan 只读检查 / 授权轮或 CI 的自定义脚本与测试构建 / 人工终端），plan 拒自定义脚本记 `blocked-check`；问答工具选项确认≠授权，仅在文档与每轮注入提醒，不自动升 build；派发子 agent 模板句补命中库、入口与审查项。
- 升级/漂移：`verify.py` 在 20/20 判定后追加不影响判定的提示（目标 `.agov/CHANGELOG.md` 顶部落后于产物、目标为 git 仓库且受保护路径有未提交改动）；`install.py --only` 下一步补 `git status`/提交提醒；`doctor` 保持运行接线，不在注入中跑 git。
- `.agov/docs` 新增 D-015（集群根因裁决与重构决策），M-001 复盘原则补预判式，T-008 进展补 fall #2 宿主/触发观察；`README.md`/references/02/04、知识库 README/模板、计数同步（selftest 71、selftest_docs 15、verify 20）。

升级既有项目：
1. 规则层从产物目录人工终端同步：`py -3 scripts/install.py --target <repo> --only hook --force --host none`（同步 `.agov/hook`，含新增 `pending.py` 与 `.agov/CHANGELOG.md`），同步后 `selftest` 应为 71/71；旧规则层会被 `verify.py` 基线检查拦住；
2. 更新项目 `AGENTS.md`（根因/重构原则、问答确认≠授权、验证分型、收尾 todo/挂起账本、子 agent 入口）；按需更新各库 `00-使用说明.md`（`blocked-check`、`triggers.json` scope 双向一致）；
3. 验证：`python .agov/hook/selftest.py` 71/71、`python .agov/hook/doctor.py` 通过、在目标仓库运行 `py -3 "<产物目录>/scripts/verify.py" --target .` 20/20（附带升级漂移提示不影响判定）；源仓库 `py -3 tools/ci.py` 全过并重新打包。

---

## 2026-12-20（文档可视化入口：export/index.html 与 docs.json 开放契约）

改了什么：
- `.agov/docs/ai_doc.py`：`export` 一次生成 Markdown 镜像、`00-索引.md`、`docs.json`（开放数据契约，`schema_version: 1`，只读、按编号排序、无易变时间戳，含 stats 与 docs 完整字段，不含 check_result telemetry）与 `index.html`（单文件自包含查看页，内嵌 JSON 转义 `< > &` 与行分隔符，`file://` 直接打开，无 docs.db 也可看）；新增 `check` 的 R13 扩展校验 `docs.json` 与 `index.html`；`new/edit/set/link/import-md` 在 `export` 目录已存在时默认自动刷新阅读层（`--no-dump` 仍跳过），未启用 export 的项目不自动创建目录。
- `.agov/docs/view_template.html`：默认查看页模板（概览、待办/决策/规范/全部、状态筛选、关键词搜索、详情、锚点、verify、引用与被引用、替代链、修订记录，含深浅色适配），零外部依赖、零构建；下游可自行改模板样式（需保留数据占位符 `__AGENT_DOCS_DATA_JSON__`）或基于 `docs.json` 自建页面，`export/index.html` 不手改。
- `tools/package.py`：docs 资产过滤加入 `view_template.html`，随打包与 `install.py` 进入目标仓库。
- `.agov/docs/selftest_docs.py`：13 → 15 组，新增 `docs.json`/`index.html` 生成、内嵌转义、R13 漂移与写入自动同步用例；`AGENTS.md`、`docs/使用说明书.md`、`skill/references/03`/`04`、`README.md`、`skill/SKILL.md` 同步命令、契约说明与计数。
- `.agov/docs` 新增 D-014（可视化自助入口与开放数据契约）；首版不设独立关系图页面，引用/被引用与替代链在详情页内以列表呈现。

升级既有项目：
1. 文档层从产物目录人工终端同步：`py -3 scripts/install.py --target <repo> --only docs --force --host none`（同步 `.agov/docs/{ai_doc.py,selftest_docs.py,schema.sql,view_template.html}`）；
2. 在目标仓库运行一次 `python .agov/docs/ai_doc.py export` 生成 `docs.json` 与 `index.html` 并刷新 md 镜像；之后直接双击 `.agov/docs/export/index.html` 即可自助查看（无 docs.db 的克隆也可看）；下游可读 `export/docs.json` 自建页面，或改 `.agov/docs/view_template.html` 定制默认页；
3. 验证：`python .agov/docs/selftest_docs.py` 应为 15/15、`python .agov/docs/ai_doc.py check` 0 项不通过、`py -3 "<产物目录>/scripts/verify.py" --target .` 20/20、源仓库 `py -3 tools/ci.py`。

---

## 2026-12-20（fall 反馈：BrowserEvaluate 误判、控制流归因、升级同步与验证分层）

改了什么：
- `.agov/hook/_common.py`（补丁由人工终端应用）：`extract_command` 仅对 shell 类工具读取 `tool_input.script`，非 shell 工具的 JS/evaluate `script` 不再按 shell 命令解析（修复 4 次 `BrowserEvaluate` 只读 DOM 求值被误判 `R-UNRESOLVED-TARGET`）；`READ_TOOLS` 增加 `browserevaluate`（宿主约定只读页面检查，plan/build 均放行）。
- `.agov/hook/gate.py`：plan 模式下先判 `for/while/if` 控制流并返回 `R-PLAN-SHELL` 与拆条提示，不再因循环头/体里的 `.agov/hook` 路径字样误报 `R-PLAN-PROTECTED`；不放宽控制流（仍拒、需拆条或 build），build 下保持受保护路径 token 兜底；单条 `diff/cmp` 只读放行不变。
- `.agov/hook/mode.py`：`_trigger_summary` 的 L1 紧凑格式与 L2 全部库保底格式补「actions 需自查，不自动判定」，≤300 字与全库不丢不变。
- `.agov/hook/selftest.py`（仍 70 组，扩展现有用例）：case 14 补非 shell `script` 字段与 `BrowserEvaluate` 只读放行；case 59 补 plan 只读控制流归因 `R-PLAN-SHELL` 与 build 受保护兜底；case 63 补 `install.py --only hook --force` 同步顶层 `CHANGELOG.md`；case 67 补 L1/L2 含「需自查」与长度断言。
- `skill/scripts/install.py`：`--only` 模式随 `--force` 同步复制顶层 `assets/.agov/CHANGELOG.md`（升级后目标仓库不再停留在旧条目）。
- 路径与升级说明：`skill/SKILL.md`、`docs/使用说明书.md`、`skill/references/02`/`04`、`README.md` 统一说明 `scripts/*.py` 在打包产物目录执行、`--target` 指向目标仓库、目标仓库不含 `scripts/`；`AGENTS.md.template` 与 `skill/assets/example-AGENTS.md` 的知识库校验行改为 `{{AGENT_GOVERNANCE_DIR}}/scripts/check_knowledge.py`（示例填实际产物路径）。
- 验证力度按风险分层：写入 `skill/references/01`、`AGENTS.md.template`、`skill/assets/example-AGENTS.md`、根 `AGENTS.md`、`docs/使用说明书.md`；低风险样式/文案一次目视或计算样式确认即可，不堆叠隔离实例+浏览器代理+全量校验，高风险不降级；`tools/check_consistency.py` 新增关键词组。
- 知识库约定：`.agov/knowledge/README.md`、`_template/00-使用说明.md`、`skill/references/03` 补充「可执行检查跑在 build/交付链路，plan 下自定义脚本被 `R-PLAN-SHELL` 拒属设计拒绝」与 `triggers.json` scope 变化反向同步各库适用范围；`skill/references/04` 补误判条目与 selftest 覆盖说明。
- `.agov/docs` 新增 D-013（本轮裁决）与 T-008 进展（fall 宿主能力观察）；未实现 Phase 2 探针/阻塞/自动检查执行。

升级既有项目：
1. 规则层从产物目录人工终端同步：`py -3 scripts/install.py --target <repo> --only hook --force --host none`（同步 `.agov/hook` 与 `.agov/CHANGELOG.md`），同步后 `selftest` 70/70；
2. 按新条目更新项目 `AGENTS.md`（验证风险分层、知识库校验命令用产物目录路径），按需更新知识库 `00-使用说明.md`（`triggers.json` scope 双向一致）；
3. 验证：`python .agov/hook/selftest.py` 70/70、`python .agov/hook/doctor.py` 通过、在目标仓库运行 `py -3 "<产物目录>/scripts/verify.py" --target .` 20/20。

---

## 2026-12-19（fall 反馈：触发摘要无损降级、提示/强制措辞、知识库可执行检查约定）

改了什么：
- `.agov/hook/mode.py`（补丁由人工终端应用）：重写 `_trigger_summary`——按 `id` 排序；完整格式 >300 字时改紧凑格式，仍超则输出**全部库 id + `.agov/knowledge/triggers.json` 路径**；任何库 id 都不丢失、不再整串截断；`note` 明确仅人读不注入；`actions` 标“需自查，不自动判定”；尾句注明“仅提示，非强制拦截”。`selftest.py` 67/68 改为 5 库含 `note` 不注入、20 库/30 长 id 全库保底与注入链路不二次截断断言（用例总数仍 70）；`.agov/hook/README.md` 同步。
- 措辞统一：`AGENTS.md.template`、`skill/assets/example-AGENTS.md`（原位替换，仍 100 行）、根 `AGENTS.md`、`docs/使用说明书.md`、`skill/SKILL.md`、`README.md`、`.agov/knowledge/README.md`、`references/03` 把“机器触发以…为准”改为“**机器可读触发清单（仅提示，不强制拦截）**”；明确 `note` 不注入、`actions` 需自查。
- 知识库可执行检查：`_template/00-使用说明.md` 新增「可执行检查（可选，推荐）」段（检查项/对应条目/命令/退出码/覆盖范围/不覆盖/失败处理；无则写「无，仅提示」），`.agov/knowledge/README.md`、`references/03`、`使用说明书.md`、`SKILL.md` 同步原则：检查来自真实返工证据、必须见过失败、优先挂生成/保存/交付链路；确定性检查只证明声明覆盖范围，部分通过不得当整体通过，禁止用缩略预览或可疑输出锁死期望值。
- `AGENTS.md` 100 行上限维持不配置化；`references/03`、`SKILL.md` 明确库路由交给 `triggers.json`、场景入口只写任务域，满 100 行合并/替换不得新增行。
- `tools/check_consistency.py`：新增 `仅提示`、`note 不注入`、`可执行检查` 必需关键词组，并把 `机器触发以`、`≤300 字的触发摘要` 列入过期短语。
- `.agov/docs` 新增 D-012（本轮裁决与拒绝项）与 T-008（Phase 2 宿主探针与设计）；未实现 PreToolUse 路径提醒、上下文压缩重注、子 Agent 自动继承、交付前阻塞、`checks` schema/`--run-checks`、100 行可配置——均明确留给 T-008 探针后再议。

升级既有项目：
1. 规则层从产物目录人工终端同步：`py -3 scripts/install.py --target <repo> --only hook --force --host none`（同步 `mode.py`/`selftest.py`/`README.md`），同步后 `selftest` 70/70；
2. 更新项目 `AGENTS.md` 场景入口措辞为“机器可读触发清单（仅提示，不强制拦截）”，并在各库 `00-使用说明.md` 补「可执行检查」段（没有写「无，仅提示」）；
3. 无 schema 变更，`triggers.json` 无需改；验证：`python .agov/hook/selftest.py` 70/70、`python tools/check_consistency.py` PASS、`python scripts/verify.py --target <repo>` 20/20。

---

## 2026-12-18（fall 反馈：验收偏好、首次提交整理、verify 版本落差、proc_guard 清理）

改了什么：
- 验收偏好：交付后默认视为验收通过（有异议用户会主动提出），不追问验收确认；开工前复述确认、阻塞/高风险决策先问、验收命令/矩阵必须实际执行仍保留。写入 `references/01`、`AGENTS.md.template`、`skill/assets/example-AGENTS.md`（原位追加，保持 100 行）、根 `AGENTS.md`、`docs/使用说明书.md` §4.1，并纳入 `tools/check_consistency.py` 必需关键词。
- 首次启用自动提交：`references/06`、`docs/使用说明书.md` §4.7 与 upgrade 步骤补“先看 `git status`，有历史积压先做一次整理提交，再按新任务分提交”。
- `skill/scripts/verify.py`：`selftest` 检查现在解析 `N/N 通过` 并与产物基线（`assets/.agov/hook/selftest.py` 的 `@case` 数）比较；目标低于基线即 FAIL 并提示用产物 `scripts/install.py --only hook --force --host none` 升级，输出当前/基线组数；`verify` 仍 20 项。
- 规则层（`.agov/hook`，补丁由人工终端应用）：`proc_guard.record()` 在登记新长时进程时自动清理已标 `stale` 或超 TTL 的无 pid 历史登记（待确认/坏 ts 不自动清）；`doctor.py` 提示补全可直接复制的 `clear --stale`/`check --read-only` 命令；`selftest.py` 在既有 case 62 内补充断言（用例总数仍 70）。
- `tools/check_consistency.py` 增加验收偏好关键词组；`references/03` 同步清单与 `references/04` 验收表补对应行；`.agov/docs` 新增 D-011。

升级既有项目：
1. 既有规则层需人工终端从产物目录同步：`py -3 scripts/install.py --target <repo> --only hook --force --host none`（同步 `proc_guard.py`/`doctor.py`/`selftest.py`），同步后 `selftest` 应为 70/70；`verify.py` 会拦住仍为 68 组或更低的旧规则层；
2. 首次启用自动提交：先 `git status`，如积压大量历史改动先做一次整理提交，再按任务分提交；
3. 更新项目 `AGENTS.md` 的验收偏好与提交段（参照 `references/01`/`06`）；
4. 验证：`python tools/check_consistency.py` PASS；`python tools/ci.py` 全过；`python scripts/verify.py --target <repo>` 20/20。

---

## 2026-12-18（防文档协议漂移：一致性守卫与同步清单）

改了什么：
- 修正 `skill/SKILL.md` 残留旧口径：回执“三行”改为“四行（含审查/场景）”，补充触发清单与版本控制边界（自动本地提交、push 归用户）。
- 新增 `tools/check_consistency.py`（`tools/ci.py` 已接入）：动态统计 `selftest.py`/`selftest_docs.py` 的 `@case` 数并与文档当前计数比对；断言四行回执/审查场景、自动本地提交与 push 归用户、`triggers.json` 等关键词出现在约定文件组；扫描当前文档（排除 CHANGELOG、历史 export、evaluation）是否残留过期短语；校验模板与示例的提交行、回执行一致。
- `skill/references/03-文档资产.md` 新增「协议同步清单」（改回执/提交/计数/触发分别要同步哪些文件）；根 `AGENTS.md` 验证段补一致性守卫命令；`docs/使用说明书.md`、`README.md` 统一“自动本地提交（commit）”措辞。
- `.agov/docs` 新增 D-010。

升级既有项目：
1. 本改动只涉及源仓库与产物文档/工具，规则层行为无变化，无需同步 `.agov/hook`；
2. 若维护自己项目的模板/文档副本，参照 `references/03`「协议同步清单」同步；
3. 验证：`python tools/check_consistency.py` 应 PASS；`python tools/ci.py` 全过（hook 70/70、verify 20/20、SNAPSHOT 34 文件）；重新打包。

---

## 2026-12-18（git 默认策略：自动本地 commit、push 归用户、整仓还原拦截）

改了什么：
- 策略变更：三处「提交」段由“不主动 commit / push；用户明确要求才提交”改为“任务/决策完成自动本地 commit 作小步检查点 + 最小确定性验证（不强制新增测试）+ 提交前检查忽略物 + push 永远由用户执行、agent 不 push/不改 remote/不发布”。涉及 `AGENTS.md.template`、`skill/assets/example-AGENTS.md`（原位替换，保持 100 行）、源仓库 `AGENTS.md`。
- 新增 `skill/references/06-版本控制与提交.md`：默认策略、提交粒度、验证分层、git worktree 与状态目录、`docs.dump.sql`/`export/` 入库边界、push 安全依据；`docs/使用说明书.md` 新增 §4.7 版本控制与提交；`README.md`、`skill/SKILL.md` 同步。
- 规则层（`.agov/hook`，补丁由人工终端应用）：`cmd_policy._git_cap` 暴露 git 子命令；`gate.py` 全模式新增 `R-GIT-PUSH`（`git push`）、`R-GIT-REMOTE`（`git remote add/remove/rm/rename/set-url/set-branches/set-head/prune`）、`R-GIT-REWRITE`（`reset`、`checkout/restore/switch`、`stash`、`apply`、`merge/rebase/cherry-pick/revert`、`clean`；分支创建 `-b/-c` 豁免），对 powershell/cmd 包装做字符串兜底；`selftest.py` 68→70；`.agov/hook/README.md` 同步。
- 文档与计数：`references/02`、`references/04`、`prompts/03-误判.md`、`docs/使用说明书.md`、`skill/SKILL.md`、`README.md`、`AGENTS.md` 的用例数 68→70；`references/04` 常见误判与已知限制补 git 规则；`.agov/docs` 新增 D-009。
- 「提交」段与 `references/06` 补充自动收尾：验证、重打包、本地 commit、回报结果在**同一授权轮内**自动完成，不再向用户确认（授权只对当轮消息有效）。

升级既有项目：
1. 从重新打包的产物目录执行 `py -3 scripts/install.py --target <repo> --only hook --force --host none` 同步新 `.agov/hook`（含 `R-GIT-PUSH`/`R-GIT-REMOTE`/`R-GIT-REWRITE` 与 70 组 selftest）；
2. 按 `references/03` 与 `references/06` 更新项目 `AGENTS.md`「提交」段为自动本地 commit + push 归用户；既有项目若不更新文案，规则层仍会拦截 push/remote/整仓还原；
3. 验证：`python .agov/hook/selftest.py` 应为 70/70；`python tools/ci.py` 全过；在宿主发一条普通消息后 `git push` 探针应被拒并记录审计。

---

## 2026-12-18（安装源防呆：源仓库 install.py 显式失败，安装必须走打包产物）

改了什么：
- `skill/scripts/install.py`：启动时校验 `assets/agent` 是否存在；不存在（即直接在源仓库 `skill/scripts/` 运行、尚未打包）直接退出码 2 并提示先 `py -3 tools/package.py --to ..\agent-governance-installer`、再用产物目录 `scripts/install.py` 安装；复制 0 个文件时同样退出码 2 并说明原因（不再静默成功）。
- 重新打包产物 `..\agent-governance-installer`：`assets/.agov/hook` 同步为含 `_trigger_summary` 的 `mode.py`、`selftest.py`（68 组）、`README.md`，并更新 `assets/AGENTS.md.template`、`scripts/verify.py`（20 项）、`assets/SNAPSHOT.txt`。
- 文档：`docs/使用说明书.md` §7.2、`skill/references/04-排障与验收.md`、`skill/SKILL.md` 明确安装与升级必须在产物目录执行，源仓库 `skill/scripts/install.py` 不可直接安装。
- 背景：fall 按旧说明从源仓库路径执行 `install.py --only hook --force`，因 `skill/assets/agent` 不存在复制 0 个文件且静默成功，规则层停留在旧版 66 组。

升级既有项目：
1. 使用重新打包后的产物：`py -3 "<产物目录>\scripts\install.py" --target <repo> --only hook --force --host none`（勿用源仓库 `skill/scripts/install.py`，会报错退出）；
2. 在目标仓库重跑 `python .agov/hook/selftest.py`（应为 68/68）与 `python "<产物目录>\scripts\verify.py" --target <repo>`（应为 20/20）；
3. 验证：`py -3 tools/ci.py` 全过；源仓库直接运行 `skill/scripts/install.py` 应退出码 2 并给出打包指引。

---

## 2026-12-18（知识库触发机制 Phase 1：结构化清单、每次消息注入与四行回执）

改了什么：
- 新增可选项目级 `.agov/knowledge/triggers.json` 约定：`version: 1`，`libraries[]` 声明 `id`、`scope`/`exclude`（相对仓库根 POSIX glob，`*` 不跨 `/`、`**` 跨多级）、`entry` 入口与 `actions` 动作标签；支持按路径/文件类型把多语言项目路由到不同知识库；缺失清单不改变旧项目行为。
- `skill/scripts/check_knowledge.py`：新增触发清单校验（JSON/version、入口与库存在、glob 合法性、scope/actions 非空 ⇒ 失败；过宽/重复/正式库未声明/AGENTS.md 引用不一致 ⇒ 告警，`--strict` 转失败；缺失跳过）。`verify.py` 增加第 20 项建议检查；`tools/ci.py` 补跑 `check_knowledge.py --target .`。
- `.agov/hook/mode.py`（需人工终端应用补丁）：每次 `UserPromptSubmit` 从 `triggers.json` 生成 ≤300 字触发摘要并注入 `additionalContext`；缺失/解析失败静默跳过；不改授权语义。`selftest.py` 66→68（新增摘要生成/截断/缺失与每次消息注入断言）。
- 模板与协议：`AGENTS.md.template`、`skill/assets/example-AGENTS.md`（原位替换，仍 ≤100 行）、`.agov/knowledge/README.md`、`_template/00-使用说明.md`（新增“适用范围”）、`_template/00-索引.md`、`references/01/02/03/04`、`skill/SKILL.md`、`README.md`、`docs/使用说明书.md`、源仓库 `AGENTS.md`、`prompts/03-误判.md` 同步：场景入口改为可判定口径、确无匹配明说依据不静默跳过、多语言按路径/文件类型路由、主 agent 派发子 agent 传入命中库与审查项并在集成后补审、收尾回执由三行扩为四行（新增 `审查/场景`）。

升级既有项目：
1. 既有项目没有 `triggers.json` 时行为不变；如需启用，按 `.agov/knowledge/README.md` 创建清单，并在 `AGENTS.md` 场景入口写明“机器触发以 `triggers.json` 为准”，同步各库 `00-使用说明.md` 的适用范围；
2. 规则层 `mode.py`/`selftest.py` 由人工终端在**打包产物目录**执行 `py -3 scripts/install.py --target <repo> --only hook --force --host none`（或应用随仓库提供的补丁；源仓库 `skill/scripts/install.py` 不可直接安装）；
3. 模板与文档改动按 `references/03` 同步各自的 `AGENTS.md` 第四行回执；
4. 验证：`python .agov/hook/selftest.py` 应为 68/68；`python .agov/docs/selftest_docs.py` 13/13；`python scripts/verify.py --target <repo>` 20/20（跳过 hooks 19/19）；`python scripts/check_knowledge.py --target .`（可选清单可通过）；`python tools/ci.py`。

---

## 2026-12-18（源仓库公开：MIT 许可、Release 分发与源码路径扫描）

改了什么：
- 源仓库 `agent-governance` 成为唯一公开仓库（`github.com/Feseis/agent-governance`）并采用 MIT 许可；可安装产物仍由 `tools/package.py` 单向生成，通过源仓库 tag 对应的 GitHub Release 附件分发，产物目录不再作为开发仓库。
- `tools/ci.py` 新增源码侧本机路径扫描；`evaluation/report.md`、`prompts/01-接入.md` 的本机绝对路径改为占位符/相对路径；`.gitignore` 增加 `.screenshots/`。
- `.agov/docs` 新增 D-006 记录发布边界。

升级既有项目：
1. 规则层与资产层行为无变化，无需升级安装；
2. 验证：`py -3 tools/ci.py` 全过；发布产物从源仓库 tag 打包，不手改产物。

---

## 2026-12-17（知识沉淀协议重构：三问回执、待写入状态与内容触发）

改了什么：
- `skill/references/03-文档资产.md`：重写「任务收尾与知识沉淀」——触发改为按内容性质（明确与是否改代码/是否 build/是否 plan 无关，覆盖外部教程/调研、方案、复盘、踩坑）；固定三问流程（docs/knowledge/todo），有 knowledge 候选时先读目标库 `00-索引.md` 与目录；回执改为结构化三行（`无` / `讨论中/待定` / `已落盘` / `待写入`），禁止只写「无需沉淀」；plan 只读标「待写入 <目标>（需 do 授权）」，未建章节不虚构编号、落盘后回填；补外部教程规则与 fall 火把调研反例。
- `AGENTS.md.template`、`skill/assets/example-AGENTS.md`：原位替换“收尾三问/回执”两条 bullet（不新增行；example 仍 100 行）；源仓库 `AGENTS.md` 验证段补同款两条（95→97 行）。
- `skill/SKILL.md`、`docs/使用说明书.md` §4.6、`.agov/knowledge/README.md`、`_template/00-使用说明.md`、`references/01-模型与边界.md`、`references/04-排障与验收.md` 同步新协议。
- `skill/scripts/verify.py`：沉淀建议项改为识别三问回执（含 `沉淀` + `knowledge` + `docs：`/`待写入`），只提示不阻断，校验项仍 19。

升级既有项目：
1. 按 `references/03` 新协议替换 `AGENTS.md` 里原有“沉淀判断/回执”两行（不增行，保持 ≤100）：三问 + 三行回执 + plan 待写入；
2. 项目级 `agent-workflow.md` 只记录本项目特有失误（如“plan/未改代码/外部调研被误写为无需沉淀”），不复制通用协议；
3. 验证：`python scripts/verify.py --target <repo>` 应为 19/19 且沉淀建议项通过；`python tools/ci.py`；重新打包。

---

## 2026-12-17（PowerShell -Command 内层解析与会话首轮 brief 自动注入）

改了什么：
- `.agov/hook/cmd_policy.py`：新增 PowerShell `-Command`/`-c` 包装器内层解析——内层脚本交给同一 `analyze()`，仅当内层全部分段为 `read`、不含命令替换、不嵌套 `powershell/pwsh` 时判 `read`；内层含写/删/未知、`-EncodedCommand`/`-File` 等维持 `exec`。
- `.agov/hook/mode.py`：`UserPromptSubmit` 在每个会话首轮从 `.agov/docs/export/00-索引.md` 生成紧凑摘要（文档总数、待办最多 5 项、生效决策/规范计数、最近更新最多 3 项，≤400 字）注入附加上下文，槽内记 `context_briefed`，后续消息不重复；索引缺失/异常静默跳过；无 `session_id` 的不注入不落盘。
- `.agov/hook/selftest.py`：65→66，新增 PowerShell 内层只读/拒绝与首轮 brief 注入、索引解析、无索引静默等断言。
- 文档同步：`.agov/hook/README.md`、`skill/references/02-04`、`docs/使用说明书.md`、`skill/SKILL.md` 与计数 66/66。

升级既有项目：
1. 规则层由人工终端执行 `python scripts/install.py --target <repo> --only hook --force --host none`；
2. 确认目标仓库 `AGENTS.md` 无旧计数（selftest 66/66）；
3. 验证：`python .agov/hook/selftest.py` 应为 66/66；`python tools/ci.py`；在宿主发一条普通消息应看到首轮 brief 摘要，第二条不再重复。

---

## 2026-12-17（反馈复盘原则、复述对齐工作流与 fall 复盘修复）

改了什么：
- `.agov/docs` 的 M-001 新增 `复盘原则` 章节：多轮问询（由用户转发、连续追问未答/证据缺口，一次回传不算结束）；根因优先与重构判定（不接受逐条补白名单/特例，先分析根因与影响面，值得重构就整体重构）。
- 复述对齐作为 agent-governance 默认工作流分发：`AGENTS.md`、`AGENTS.md.template`、`example-AGENTS.md` 在“未覆盖情形”条目内补“接到需求先复述理解与边界，确认后再动手”（不新增行，example 仍 100 行）；`mode.py` 的 plan/build 附加上下文带同句提醒；`verify.py` 新增「AGENTS.md 含需求复述对齐规则（建议）」建议项（校验项 18→19）；`SKILL.md`、`references/01-模型与边界.md`、`docs/使用说明书.md` 同步。
- 规则层：`cmd_policy.py` 只读表补 `date`/`get-date`，`date -s/--set` 判写；`doctor.py` 会话行不再打印用户提示片段（只显示会话指纹前缀、模式、年龄）；`selftest.py` 64→65（只读 date/get-date 与上下文复述提醒）。
- 文档工具：`ai_doc.py` 的 `check` 未执行 verify 文案改为“由人工终端/CI 加 --verify 执行”；`edit` 新增 `--append`（换行追加到已有章节、与新建互斥、空白追加拒绝）；`selftest_docs.py` 12→13。
- 文档同步：README、AGENTS、使用说明书、references/02-04；用例数 65/65、13/13，verify 19/19。

升级既有项目：
1. 规则层由人工终端执行 `python scripts/install.py --target <repo> --only hook --force --host none`；`date`/`get-date` 放行、plan 上下文提醒与 doctor 会话行降噪生效；
2. 文档层同步 `.agov/docs/{ai_doc.py,selftest_docs.py}` 后，`check` 提示变化、`edit --append` 可用；
3. 目标仓库 `AGENTS.md` 的“未覆盖情形”补“接到需求先复述理解与边界，确认后再动手”（保持 ≤100 行）；跑 `verify.py` 会出现该建议项提示；
4. 验证：`python .agov/hook/selftest.py` 应为 65/65；`python .agov/docs/selftest_docs.py` 应为 13/13；`python .agov/docs/ai_doc.py check` 0 项不通过；`python scripts/verify.py --target <repo>` 19/19（跳过 hooks 18/18）；`python tools/ci.py`；重新打包。

---

## 2026-12-17（新增 M-001 第三方使用反馈闭环手册）

改了什么：
- `.agov/docs` 新增 `M-001 第三方使用反馈闭环`（手册，锚点 `AGENTS.md;docs/使用说明书.md`）：记录“第三方 agent 基于真实使用记录向上游反馈、上游核对后裁决迭代”的触发时机、发起与范围、调查维度 A–G、回传约束、上游接续动作与禁止事项；附 `触发关键词` 章节（`使用反馈`、`第三方反馈`、`反馈复盘`、`模型自迭代`、`M-001`）。
- `AGENTS.md` 场景入口新增一行：真实使用后收集反馈、复盘与迭代 → `.agov/docs` M-001，先 `ai_doc.py --read-only search 使用反馈`。
- 同步 `dump` 与 `export`（`.agov/docs/export/M-001.md` 与 `export/00-索引.md`）。

升级既有项目：
1. 同步 `.agov/docs/docs.dump.sql` 与 `export/`（或按本仓库 `AGENTS.md` 场景入口提示检索关键词）；
2. 无需改规则层与模板；`AGENTS.md` 场景入口可自行决定是否加该行（保持 ≤100 行）。

验证：
- `python .agov/docs/ai_doc.py check` 0 项不通过；
- `python .agov/docs/ai_doc.py --read-only search 使用反馈` 能检索到 M-001；
- `python .agov/docs/ai_doc.py --read-only get M-001 --format md` 正常输出。

---

## 2026-12-17（产物去本机路径：SNAPSHOT 确定性化与个人信息扫描）

改了什么：
- `tools/package.py`：`write_snapshot` 不再把 `source`（本机绝对路径）与 `built`（本机时间）写入 `assets/SNAPSHOT.txt`，产物清单只保留文件数与逐文件哈希（相同源重打包结果一致）；源目录与时间改为打印在打包终端。
- `tools/ci.py`：新增「产物个人信息扫描」：SNAPSHOT 头部禁止盘符绝对路径与类 Unix 用户主目录；全部文本产物禁止 Windows 与类 Unix 的用户主目录路径，发现即校验失败。
- `skill/references/05-Trae权限兜底.md`：`resourceAuthorization.filesystem.readWrite` 示例里的真实本机路径改为 `<本机项目路径>`、`<用户目录>` 占位符，并注明替换方式。
- 文档：`README.md`、`skill/SKILL.md`、`skill/CHANGELOG.md` 关于 SNAPSHOT 含打包时间/源目录/built 的描述同步改为只含文件数与哈希。

升级既有项目：
1. 无需改目标仓库规则与资产；如需一致，同步 `.agov/CHANGELOG.md`（或 `python scripts/install.py --target <repo> --only docs --force` 仅更新文档镜像不涉及规则）；
2. skill 产物源重新打包：`python tools/package.py --to ../agent-governance-installer`。

验证：
- `python tools/ci.py` 全过（含新增的个人信息扫描）；
- 产物内搜索本机用户名与用户目录路径应无命中。

---

## 2026-12-17（重构：效果单一真源、文档生命周期与回溯、知识库契约）

改了什么：
- **规则层单一真源**：新增 `.agov/hook/script_effects.py`，集中声明治理脚本（mode/proc_guard/doctor/selftest/ai_doc/selftest_docs/verify/check_knowledge/install）的路径、模块名、子命令、读写状态效果、写目标与选项解析（重复选项取最后、`allow_abbrev=False`）；`cmd_policy.py` 只保留通用分词/重定向/变量传播/未解析目标。脚本路径与 `python -m` 模块走同一解析：只认仓库内规范脚本（或带产品签名的分发脚本），仓库外同名脚本、影子模块、符号链接别名不冒充；`ai_doc.py`/`install.py` 等 parser 关闭缩写。
- **安全补洞**：`ai_doc check --verify` 会执行条目内 verify 命令，归 `state`（`R-STATE-WRITE`，人工终端/CI 执行）；`install.py` 纳入写面声明（`--dry-run` 只读；按 `--target/--only/--host` 声明写目标；`--target .`/`--only hook` 被 `R-PROTECTED` 拒，`--only docs` 在 build 放行；hook 与 knowledge 组件升级由人工终端执行）；受保护路径改为词法绝对路径 + realpath 双比较（补“受保护目录内符号链接本身被删/改”）；`.agov/docs/selftest_docs.py` 纳入 read 表。
- **只读契约**：`doctor.py` 移除 `.doctor` 写探针、`pending(save=False)`、`state_dir(create=False)`；`_common.state_dir(create=False)` 与配置读取不建目录；selftest 增加 doctor/proc_guard 只读零副作用契约断言。
- **proc_guard 状态机**：显式 running/exited/stale；配置项 `proc_nopid_stale_hours`（默认 2h）、`proc_retention_days`（默认 30 天）；无 pid 超阈值标 stale 默认忽略，阈值内仅“待确认”；坏 JSON/缺 ts fail-closed 归待确认；`--strict` 计入待确认与 stale，`--ignore-stale` 豁免；`clear --stale/--exited` 选择性清理（无参仍全清）；doctor 分列显示。
- **ai_doc 生命周期与语义**：统一 `closing` 管理连接；只读子命令一律 `mode=ro` 不建库；`dump/export` 统一 LF 原子写；`load` 清理 `-wal/-shm/-journal`；`backup` 用 SQLite backup API；`edit` 默认只更新已有章节，新建必须 `--create`（或 `--after/--before` 隐含），空白正文/已存在+`--create`/`--text` 与 `--from-file` 互斥均拒绝，按 `seq` 更新；新增 `--read-only brief` 会话启动视图（待办按 updated 升序标停留天数、搁置计数、近 7 天决策/规范、入口，支持 `--json`）；`export` 生成 `export/00-索引.md` 派生索引并与 `brief` 共用逻辑，R13 校验索引一致；源仓库已重生成 dump/export（含 `00-索引.md`）。
- **check_knowledge 契约优先**：索引头支持 `- 条目映射：编号|章节` 与 `- 条目编号：1–90`；范围 `–`/`-`/`~` 与逗号混合逐号校验；解析项目符号数字引用前剔除 `N 条`/`第 N 节`/`N 天`；`§N` 支持三段与多目标；纯章节/文件映射库跳过条目级反向检查并输出 note；新增 `--strict`；在 fall 复跑 31 条告警降为 0。
- **测试与文档**：`selftest.py` 61→64（proc_guard 状态机与只读契约、install.py 写面、`-m`/脚本身份）；`selftest_docs.py` 10→12（edit `--create` 规则、brief 与 export 索引）；同步 `AGENTS.md`、`AGENTS.md.template`、`example-AGENTS.md`（不增行）、`使用说明书`、`references/01-04`、`hook/README.md`、`SKILL.md`、`.agov/knowledge` README/模板、`README.md`、`prompts/03`。

升级既有项目：
1. 规则层：`python scripts/install.py --target <repo> --only hook --force --host none`（人工终端执行；agent 不可写 `.agov/hook`）；先比对本地差异；新规则语义：`check --verify` 与 `mode.py set/reset`、`proc_guard record/clear` 同属 `R-STATE-WRITE`；
2. 文档层：`--only docs --force` 同步 `.agov/docs/{ai_doc.py,selftest_docs.py,schema.sql}`，然后跑 `ai_doc.py dump` 与 `ai_doc.py export`（新增 `export/00-索引.md`；统一 LF）；
3. 知识库：比对后同步 `.agov/knowledge/README.md` 与 `_template/`（不要覆盖本地库条目）；索引头可选补 `- 条目映射：编号|章节`、`- 条目编号：1–90`；
4. `AGENTS.md`：命令表文档校验改为 `check`（`--verify` 人工终端/CI；回溯用 `--read-only brief`），文档章节补 `edit` 新建加 `--create` 与 brief 提示（不增行，保持 ≤100 行）；
5. 验证：`python .agov/hook/selftest.py` 应为 64/64；`python .agov/docs/selftest_docs.py` 应为 12/12；`python .agov/docs/ai_doc.py check` 0 项不通过；`python scripts/check_knowledge.py --target .`（可带告警，`--strict` 可验证零告警）；`python .agov/hook/doctor.py`；`python .agov/docs/ai_doc.py --read-only brief`。

---

## 2026-12-17（命令效果模型重构、文档 LF 与知识库双向校验）

改了什么：
- `.agov/hook/cmd_policy.py`：能力模型新增 `state`；治理脚本（`ai_doc.py`、`mode.py`、`proc_guard.py`、`doctor.py`、`selftest.py`、`scripts/verify.py`、`scripts/check_knowledge.py`）改为按“子命令 + 参数实例”声明效果：解释器脚本路径只对白名单脚本作只读输入豁免，未知脚本与 `-c/-m` 维持全量 fail-closed；`ai_doc.py` 声明固定写面（`.agov/docs/docs.db`、`docs.dump.sql`、`backup/`）与参数实例写面（`dump --out`、`export --out`），`--from-file/--in/--dir` 只作读输入，`check --verify` 归 `exec`；白名单脚本放行 `-h/--help`；只读动词写出口（`sort -o/--output`、`uniq <in> <out>`、`xxd in outfile`、`git --output`）按 `write` 处理；`sort` 入只读表；支持同命令 `VAR=字面量` 与 PowerShell `$var = 字面量` 常量传播；写/删目标含动态展开、通配或命令替换时标记 `unresolved_writes`；`sed` 的 `-f`/`w`/`W`/`e` 保守归 unknown。
- `.agov/hook/_common.py`：受保护路径比较升级为 realpath + normcase（覆盖 `..`、反斜杠、盘符、大小写、8.3 短名、符号链接/junction）；`classify_tool` 支持动作语义，`Schedule` 仅放行 `action=get/list`，其余按写工具，动作缺失按未知处理。
- `.agov/hook/gate.py`：新增 `R-STATE-WRITE`（所有模式拒 `mode.py set/reset`、`proc_guard check/record/clear`）与 `R-UNRESOLVED-TARGET`（`write` 段动态目标 fail-closed）；受保护判定只看声明或解析出的真实写/删目标，脚本路径不再误伤；plan 下控制流提示改为“不支持控制流，请拆成单条只读命令”；`ai_doc` 非 `--read-only` 只读子命令在 build 放行、plan 拒绝并保留 `--read-only` 提示。
- `.agov/hook/fs_guard.py`：删除目标先判通配再展开变量，动态目标 fail-closed。
- `.agov/docs/ai_doc.py`：新增 `write_text_lf` 统一 LF 写出，`dump_db`/`cmd_export` 使用（Windows 不再产生 CRLF）；`edit` 新增 `--after/--before` 指定新 section 插入位置（两段式重排避免主键冲突）；修复 `get/search/list/graph/new/edit/set/link/dump/import-md` 未关闭 SQLite 连接导致的 Windows 文件占用。
- `.agov/docs/selftest_docs.py`：8 → 10 组，新增 LF 写出断言与 `edit --after/--before` 排序/锚点校验。
- `skill/scripts/check_knowledge.py`：新增反向校验（未被索引引用的主题文件/条目告警）、条目头 `验证依据：<路径>` 路径存在校验（失败退出码 1）、`验证日期：YYYY-MM-DD` 超期告警（默认 180 天，`--stale-days` 可调）。
- `.agov/hook/selftest.py`：55 → 61 组，新增治理脚本只读动作/状态写、`ai_doc` 写面与 `--out` 越界/动态目标、只读动词写出口与常量传播、控制流提示与赋值/只读管道、`Schedule` action、受保护路径解析。
- 文档与模板：`AGENTS.md`、`AGENTS.md.template`、`example-AGENTS.md` 补 `selftest_docs`/`check_knowledge` 命令入口、禁改框架条款、场景入口“无匹配跳过”、长时进程收尾、`.agov/docs` 结构变更先问；`.agov/knowledge/README.md` 与 `_template/00-使用说明.md` 回流候选编号/收尾沉淀约定并补条目元数据说明；同步 `.agov/hook/README.md`、`docs/使用说明书.md`、`skill/references/01-03-04`、`skill/SKILL.md`、`README.md`；源仓库 `docs.dump.sql` 与 `export/*.md` 已重生成为 LF。

升级既有项目：
1. 规则层：`python scripts/install.py --target <repo> --only hook --force --host none`（或手工同步 `.agov/hook/{cmd_policy,_common,gate,fs_guard,selftest}.py`、`.agov/hook/README.md` 与 `.agov/CHANGELOG.md`）；先比对本地差异；新规则名 `R-STATE-WRITE`、`R-UNRESOLVED-TARGET` 需同步到团队排障说明；
2. 文档层：`--only docs --force` 同步 `.agov/docs/{ai_doc.py,selftest_docs.py}`，然后跑一次 `ai_doc.py dump` 与 `ai_doc.py export`（CRLF→LF，提交 diff 会变大）；
3. 知识库：比对后同步 `.agov/knowledge/README.md` 与 `_template/00-使用说明.md`（不要覆盖本地已有库条目）；条目按需补 `验证依据`/`验证日期`；
4. `AGENTS.md` 按模板补命令入口、禁改框架条款、场景入口说明、长时进程收尾与 `.agov/docs` 结构先问；知识库章节补“先列候选编号/收尾沉淀/回写模板”；
5. 验证：`python .agov/hook/selftest.py` 应为 61/61；`python .agov/docs/selftest_docs.py` 应为 10/10；`python .agov/docs/ai_doc.py check --verify`；`python scripts/check_knowledge.py --target .`（可带告警）；`python .agov/hook/doctor.py`。

---

## 2026-12-17（末词 do 英文代词误判修复）

改了什么：
- `.agov/hook/mode.py`：英文问句拦截不再把代词当作最后一个英文词，改为前缀出现疑问词/助动词才判 plan；修复 `swarm it。do`、`swarm it do`、`swarm it /do` 被误判 plan（`What should I do`、`How do I do` 仍为 plan）。
- `.agov/hook/selftest.py`：第 35 个用例补 `swarm it。do` / `swarm it do` / `swarm it /do` 为 build、`How do I do` 为 plan（用例总数仍为 55）。

升级既有项目：
1. 同步 `.agov/hook/mode.py` 与 `.agov/CHANGELOG.md`（或 `python scripts/install.py --target <repo> --only hook --force`）；
2. 验证：`python .agov/hook/selftest.py` 应为 55/55；`python .agov/hook/mode.py classify "swarm it。do"` 应输出 `build`。

---

## 2026-12-17（ai_doc list 默认只列待办）

改了什么：
- `.agov/docs/ai_doc.py`：`list --kind todo` 在未显式指定 `--status` 时默认只列状态为「待办」的条目，并在末尾汇总 `待办 N 条；搁置 M 条（仅计数，不列明细）`（已废弃/已删除不显示不计入）；显式 `--status` 仍可查其他状态且不输出汇总，`--kind` 其他类型与 `search` 行为不变；`--status` 帮助补默认说明。
- 文档：`docs/使用说明书.md` §5 补 `list --kind todo` 示例与默认/汇总说明；`AGENTS.md` 文档回归用例数 7 → 8。
- 回归：`selftest_docs.py` 新增第 8 个用例（默认只列待办、汇总搁置数量并排除已废弃/已删除、显式 `--status` 生效）。

升级既有项目：
1. 同步 `.agov/docs/ai_doc.py`（或整体按 `scripts/install.py --only docs --force` 更新文档组件）与 `.agov/CHANGELOG.md`；
2. 目标仓库 `AGENTS.md` 若写了文档回归用例数，同步为 8/8；
3. 验证：`python .agov/docs/selftest_docs.py` 应为 8/8；`python .agov/docs/ai_doc.py list --kind todo` 只列待办并汇总搁置数量；`python .agov/docs/ai_doc.py check --verify`。

---

## 2026-12-17（命令判定重构收尾）

改了什么：
- `cmd_policy.py`：只读动词补 `diff/cmp/comm/uniq/cut/tr/nl/tac/rev/od/xxd/strings/sha256sum/md5sum/shasum`，修 plan 下 `diff` 读受保护路径被 `R-PLAN-PROTECTED` 误拒。
- `_common.py`：新增 `redact_cmd()`，`audit.jsonl` 的 `cmd` 摘要写入前脱敏（`token/password/secret/api-key` 等 `--x=v`/`--x v`、URL 查询参数、`Authorization`/`Bearer` 值 → `***`），再截断 200。
- `doctor.py`：进程段存在无法确认存活的登记时，提示用 `proc_guard.py check --read-only` 核对。
- `install.py`：新增 `--only hook[,docs,knowledge]`——只复制指定组件，跳过 hooks.json/.gitignore/AGENTS.md 与自检，避免升级时 `--force` 覆盖本地 `.agov/knowledge` 与改 `.gitignore`；非法组件名报错退出码 2。
- 自测 53 → 55 组：新增只读动词与解析边界（引号内重定向、`2>nul`、heredoc fail-closed、环境变量赋值、PowerShell `-Command`、行内拼接）、audit 命令摘要脱敏。
- `install.py`：`copy_agent` 跳过 `__pycache__` 目录与 `*.pyc`，避免把产物目录里的运行缓存复制进目标仓库（全量与 `--only` 模式都生效）。
- 文档同步：`.agov/hook/README.md`、`references/04`、`SKILL.md`、`使用说明书.md`（`--only` 用法与升级建议）。

升级既有项目：
1. 只更新规则层：`python scripts/install.py --target <repo> --only hook --force --host none`（不会动 hooks.json/.gitignore/AGENTS.md 与知识库）；或手工同步 `.agov/hook/{cmd_policy,_common,doctor,selftest}.py`、`hook/README.md` 与 `.agov/CHANGELOG.md`；
2. `AGENTS.md`、`.trae/hooks.json` 无需改动；
3. 验证：`python .agov/hook/selftest.py` 应为 55/55；`python .agov/hook/doctor.py`；`python .agov/docs/ai_doc.py check --verify`。

---

## 2026-12-17（命令判定重构）

改了什么：
- 新增 `.agov/hook/cmd_policy.py`：将 shell 命令按引号感知分段、剥离重定向与空设备、识别动词与子命令，输出每段能力（read / write / delete / exec / eval / unknown）；只读判定改为“动词 + 子命令 + 参数约束”，诊断脚本（`doctor`/`selftest`/`proc_guard check --read-only`/`ai_doc --read-only`/`scripts/verify.py`/`scripts/check_knowledge.py`）统一入表。
- `gate.py` 重写判定流程：受保护路径不再对整条命令做子串匹配，只读段永远放行，write/delete 只看真实写入/删除/移动目标，exec/eval/unknown 看路径参数（build 下 exec/eval 另有行内路径字样兜底）；修复 `.git`/`.agov/hook` 字样误伤只读命令、`verify.py; doctor.py` 复合只读被 `R-PROTECTED` 误拒。所有拒绝 hint 统一附“被拒即停，不换写法/工具/语言重试”。
- `fs_guard.py` 按分段解析删除命令：只取删除动词所在分段的显式目标，剥离 `2>/dev/null` 与后续 `; ls dir`（修复复合命令被误判 `R-FS-DIR`）；允许一次点名多个具体文件；目录/通配/递归/受保护仍拒（规则名不变）。
- `_common.py`：受保护路径改为按解析后的绝对路径比较（`path_hit_protected` / `protected_guards`），`hits_protected` 只看事件路径字段；`audit.jsonl` 增加 `cmd`（命令摘要 ≤200 字符）。
- 删除红线措辞、模板/示例（“显式点名具体文件，可多个”）、收尾沉淀规则（遗留事项必须 `ai_doc new --kind todo`，不能只写回复）同步。
- 自测 48 → 53 组：新增受保护路径精确判定、任意执行设计拒绝、删除分段与多文件、audit 命令摘要、cd 目录跟踪/find -delete/行内拼接；调整复合命令与删除用例以匹配新语义。
- 规则名保持不变；plan/build 语义变化：plan 下 `python -c`/自定义脚本仍拒（提示属设计限制、需 `do` 进入 build）；build 下复合命令只有真实写受保护路径才拒。

升级既有项目：
1. 同步 `.agov/hook/` 全部文件（尤其新增 `cmd_policy.py`、重写后的 `gate.py`/`fs_guard.py`/`_common.py`/`selftest.py`/`net_guard.py`/`README.md`）与 `.agov/CHANGELOG.md`；先比对本地差异再覆盖；
2. 目标 `AGENTS.md`：删除红线措辞可改为“显式点名具体文件（可多个，禁目录/通配/递归）”，收尾规则补“未完成事项必须用 `ai_doc new --kind todo` 记录”；
3. 验证：`python .agov/hook/selftest.py` 应为 53/53；`python .agov/hook/doctor.py`；`python .agov/docs/ai_doc.py check --verify`；`python scripts/check_knowledge.py --target .`。

---

## 2026-12-17

改了什么：
- 模板与示例：`AGENTS.md.template`、`example-AGENTS.md` 的「验证」补「任务收尾前知识沉淀判断」（触发信号、四类去向、无命中回复「无需沉淀」）与收尾回执行 `沉淀：…`；「知识库」补「先列 3–8 条候选编号再读条目」与「仅跨项目可复用原则才回写模板/references」。
- `references/03-文档资产.md` 增加「任务收尾与知识沉淀」：四类去向、审查结果不入库边界、`.agov/docs` vs `.agov/knowledge`、上下游回写边界、同步 `00-索引.md`、长任务/换会话/`new_context` 前沉淀、验证命令，并注明是流程约束而非 hook 可强制。
- `使用说明书.md`（§3.3 要点、新增 §4.6、§3.5 验收命令）、`SKILL.md`（§2 第 6 条动作规则、参考区）同步。
- `verify.py` 增加「AGENTS.md 含收尾/知识沉淀规则（建议）」提示项（只给建议、不判失败；校验项计数 17 → 18）。
- 新增 `scripts/check_knowledge.py`：强校验各正式库 `00-索引.md` 引用的 `*.md` 文件、`§N` 章节号、数字条目编号是否存在。
- 未改 `.agov/hook/*`，未新增 hook 规则名。

升级既有项目：
1. 同步 `assets/.agov/CHANGELOG.md` 到目标仓库 `.agov/CHANGELOG.md`（脚本与 references 由 skill 产物提供，无需进目标仓库 `.agov/`）；
2. 在目标仓库 `AGENTS.md`「验证」补收尾沉淀判断与回执两行（可参照模板；新增前先删/合并旧条目，保持 ≤100 行）；「知识库」把「按场景摘 3–8 条」改为「先列 3–8 条候选编号再读条目」；
3. 跑 `python scripts/check_knowledge.py --target <repo>`（若报失效则修正索引引用）；`python scripts/verify.py --target <repo>` 中若出现「建议补充」按第 2 步补齐；
4. 验证：`python .agov/hook/selftest.py` 应仍为 48/48；`python .agov/docs/ai_doc.py check --verify`；`python .agov/hook/doctor.py`。

---

## 2026-12-16

改了什么：
- 规则层：网络红线对本机回环（`127.0.0.1`、`localhost`、`::1`）的 HTTP 客户端命令放行（仅 build 且非依赖安装；含 `@` 伪装与外网仍拒）；`proc_guard.py check --read-only` 只读检查（不写 `procs.json`）并加入 plan 只读白名单；`R-PLAN-SHELL` 命中 `ai_doc.py` 时提示改用 `--read-only`；`audit.jsonl` 增加 `session`（会话 id 哈希指纹）。
- 模板与文档：`AGENTS.md.template`、`example-AGENTS.md` 补 plan 下 `ai_doc.py --read-only` 用法、`doctor.py --stats` 与「被拒后不得换通道」措辞；`references/04` 补回环、`proc_guard` 只读排障项。
- 自测：46 → 48 组（新增回环放行/伪装拒绝、`proc_guard` 只读检查）。

升级既有项目：
1. 先比对本地 `.agov/` 与新版 `assets/.agov/` 差异（`使用说明书.md` §7.2），确认不会覆盖本地修复；
2. 覆盖安装：`python scripts/install.py --target <repo> --force`（或手工同步 `.agov/` 下 `hook/{net_guard,proc_guard,gate,_common,selftest}.py`、`hook/README.md` 与 `CHANGELOG.md`）；
3. `AGENTS.md` 若仍写 `ai_doc.py search`，在「文档」章节补一句 plan 下用 `--read-only`；`doctor.py --stats` 可选补进命令表；
4. 验证：`python .agov/hook/selftest.py` 应为 48/48；`python .agov/hook/doctor.py`；`python .agov/docs/ai_doc.py check --verify`。

---

## 2026-12-15 基线（此前已上线能力摘要）

按 `evaluation/report.md` 归档：
- 三层结构：hook 规则层 + `.agov/docs` 资产层 + `AGENTS.md` 短索引；
- 授权语义：按 `session_id` 分槽，`do`/`/do` 只对当前会话下一轮生效，默认不按时间过期；
- 规则：删除红线、下载/依赖红线、受保护路径全模式只读、宿主工具覆盖矩阵；
- 文档资产：编号/锚点/verify/dump/export 闭环与 `selftest_docs.py` 7/7；
- 知识库骨架 `.agov/knowledge/`、Trae `DeleteFile` 审批兜底、配对 pilot 与本地 `tools/ci.py`。
