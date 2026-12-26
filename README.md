# agent-governance

![CI](https://github.com/Feseis/agent-governance/actions/workflows/ci.yml/badge.svg)

一套可复用的 agent 治理模型。它不包含任何具体项目的内容，只提供三层结构和可执行的校验。

先看一页式介绍与 **AI 视角的 hook 提示模拟器**：[在线预览](https://feseis.github.io/agent-governance/what-is-agent-governance.html)（GitHub Pages 直接渲染；源码 [`docs/what-is-agent-governance.html`](docs/what-is-agent-governance.html)，GitHub 网页只显示源码不渲染 HTML）。单文件离线；随发布产物根目录分发为 `what-is-agent-governance.html`。

Hook 只约束宿主实际交给它的操作。权限隔离依靠宿主审批和操作系统沙箱。文档可校验、可重建、可审计，历史结论仍需结合当前代码复核。

## 三层

| 层 | 载体 | 强制方式 | 解决的问题 |
|---|---|---|---|
| 规则层 | `.agov/hook/*.py` | 宿主 hook 拦截，退出码决定放行 | 散文规则被忽略 |
| 资产层 | `.agov/docs/*.db` + `ai_doc.py` | 唯一写入口 + 15 条 check | 文档腐化、编号重复 |
| 索引层 | `AGENTS.md` | 人读，薄索引（软 6000 / 硬 8000 字符） | 上下文被规则挤爆 |

## 工具设计宗旨

在正确率与验收结果不降的前提下，让完成同一任务所需的模型往返次数尽可能少：优先一次调用取多项（多编号 `get`、多目标检索、摘要视图），用摘要替代全文、不写临时脚本；不以跳过核对、合并写操作或放大单次输出换次数。细则见 `skill/references/01-模型与边界.md`。

## 四条不变量

1. **fail-closed**：状态缺失、会话不匹配、事件不可解析、工具未知，一律按最严格处理；脚本自身出错也以退出码 2 结束（宿主只把 2 当阻塞）。
2. **可判定性分层**：能写成布尔判断的进 hook；需要理解语义的进 check 或人审；设计取舍只留在文档里。
3. **派生可生成，语义必须人写**：编号、骨架、索引、dump 由脚本产出；决策理由、规范条文必须人写。
4. **零第三方依赖**：Python 标准库 + SQLite，拷过去就能跑。

## 三步接入

**一条命令安装/升级（推荐）**：在目标仓库根目录执行（GitHub Releases 附件 `agov.pyz`，零依赖单文件；已有 `.agov` 时自动走升级）：

```powershell
# Windows（PowerShell）
irm https://github.com/Feseis/agent-governance/releases/latest/download/agov.pyz -OutFile agov.pyz; py -3 agov.pyz
```

```bash
# macOS / Linux
curl -fL -o agov.pyz https://github.com/Feseis/agent-governance/releases/latest/download/agov.pyz && python3 agov.pyz
```

1. （备用）把 `agent-governance-installer/` 整个目录复制到目标仓库根目录，双击其中的 `install.cmd`（自动写入 `.agov/` 并迁移旧 `agent/` 目录，也可用包内 `scripts/install.py --target <仓库>` 手动安装）。包根 `README.md` 是包导航，`AGENTS.md` 是 AI 薄索引，完整协议在包内 `references/`。
2. 确认 hook 已写入宿主配置（模板见 `.agov/hook/README.md` 与安装清单），把 `gate.py` / `mode.py` 配进宿主的 hook 事件（Trae 用项目级 `.trae/hooks.json`，Codex 用 `.codex/hooks.json`，WorkBuddy 用**用户级** `settings.json` 合并写入 `hooks` 键并保留其它设置——桌面端 `~/.workbuddy-ai/settings.json`，`$WORKBUDDY_CONFIG_DIR` 优先，CLI 以 `--setting-sources user` 启动、不读项目级 `.codebuddy/settings.json`；pi 用项目级扩展 `.pi/extensions/agent-governance.ts`，模板 `assets/hooks/pi.ts`，需 project trust；本仓库已带 Trae/Codex 两份、WorkBuddy 与 pi 模板见产物 `assets/hooks/`；安装器 `--host` 默认**全宿主** `trae,codex,workbuddy,pi` 一次写齐全部宿主，也可单独写 `--host trae` 等或 `--host none`）。**只接工具事件不够**：没有用户消息事件时，上一轮的 build 会一直沿用，直到状态被覆盖。
3. 复制 `AGENTS.md.template` 为目标仓库的 `AGENTS.md`，替换其中的 `{{占位符}}`（新装由安装器生成）；安装器同时把最新模板写入 `.agov/AGENTS.md.template` 并在 `.agov/UPSTREAM.md` 写入对齐待办与「本次更新 旧→新」，已有 `AGENTS.md` 的项目由下游 AI 阅读参考后合并更新工作流口径（不整篇覆盖）。
4. 安装/升级结束后把安装器输出的「【贴给 AI 的对齐指令】」贴给项目 AI：它读 `.agov/CHANGELOG.md` 顶部条目与 `.agov/UPSTREAM.md`「给下游 AI」完成对齐，跑 `py -3 .agov/hook/doctor.py` 后回报。

四个宿主（全宿主统一更新）都要同时接工具调用前与用户消息事件：Trae 在 设置 → Hooks 里启用并信任目录；Codex 在 `/hooks` 里浏览并信任这些命令，命令串（哈希）一改信任即失效、hook 会被跳过，升级后要重新信任（`codex --dangerously-bypass-hook-trust` 仅 CI 临时环境考虑，谨慎使用）；WorkBuddy 确认 hooks 已加载（CLI 可用 `/hooks` 审核；配置改动后重启或开新会话确认，`doctor.py` 看 host 调用记录）；pi 需 project trust 才会加载 `.pi/extensions/agent-governance.ts`（未信任则不加载、无审计）。版本前提：只支持带 hooks 的 Codex 版本，更老的版本装了也不会执行，此时只有 `AGENTS.md` 约定、不构成强制。WorkBuddy 与 pi 事件无 `turn_id`，授权槽为会话级（WorkBuddy `workbuddy:<session_id>`，语义同 Trae，不绑轮次；pi 用其 `session_id` 原样入槽），`is_internal_continuation: true` 的内部续跑消息（WorkBuddy）与扩展注入消息（pi）不改写槽、不输出上下文；WorkBuddy Windows 下命令由内置 PortableGit 的 `bash.exe` 执行，模板为 POSIX bash；pi 没有外部命令 hook，扩展是薄传输层（`input` → `mode.py set --stdin-json`、`context` → 临时注入当轮判定说明、`tool_call` → `gate.py`），脚本/解释器缺失、超时（30 秒）与异常一律 fail-closed 阻断；用户级配置为 `$WORKBUDDY_CONFIG_DIR/settings.json`，未设置时取桌面端 `~/.workbuddy-ai/settings.json`（CLI 回落 `~/.workbuddy` 或 `~/.codebuddy`）。

环境要求：Python 3.9+（只用标准库）。Windows 上若 `python` 不可用，把命令里的 `python` 换成 `py -3`。

### 从 Release 安装

1. 在 GitHub Release 页面下载 `agent-governance-installer-vX.Y.Z.zip` 并解压，得到 `agent-governance-installer/` 目录；
2. 把 `agent-governance-installer/` 整个复制到目标仓库根目录，双击其中的 `install.cmd`（自动安装并迁移旧 `agent/`）；
3. 也可手动执行：`py -3 agent-governance-installer/scripts/install.py --target <目标仓库>`；
4. 按安装输出完成宿主 Hook 信任与 `AGENTS.md` 占位符填写。

`.gitignore` 追加：

```gitignore
.agov/state/
.agov/docs/docs.db
.agov/docs/backup/
__pycache__/
```

状态默认写进 `<repo>/.git/agent-governance/`，本身就不在版本库里；上面的 `.agov/state/` 只是非 git 目录下的回落位置。

`.agov/docs/docs.dump.sql` **要提交**——它是用于重建的文本层；`.agov/docs/export/` 也**要提交**，它是给人和其他工具直接读的阅读层：Markdown 镜像、`00-索引.md`、`docs.json` 开放数据契约，以及可直接双击打开的自助查看页 `index.html`（单文件自包含，不需要 Python、服务器或网络；待办/筛选/搜索/详情与引用关系，可替换或基于 `docs.json` 自建页面）。评审看 md、重建看 dump、自助查看用 `index.html`。

## 知识库（可选）

目标仓库的 `.agov/knowledge/` 存放跨项目可复用的原则库，与项目资产 `.agov/docs/` 分家：

- 安装时自动复制骨架：`README.md`（总约定）与 `_template/`（新库模板）；
- 每个库有 `00-使用说明.md`、`00-索引.md` 与主题文件，先查索引摘 3–8 条，不通读全量；确无匹配要说明依据，不静默跳过；
- 可选 `.agov/knowledge/triggers.json` 结构化触发清单声明各库适用范围（路径/文件类型）、入口与动作标签，顶层可选 `aliases` 供检索零命中别名扩展；`mode.py` 按会话首轮/改动类/检索类/build 注入触发摘要（纯问答后续轮省略；仅提示不强制；由 `.agov/hook/trigger_digest.py` 统一预算渲染器生成，目标 ≤300 字、全部库 id 保留、hint 均衡分配、剩余预算填 scope/actions/entry，不静默丢库；`note` 仅人读不注入；`actions` 需自查），`check_knowledge.py` 校验结构、aliases 与一致性；
- 与项目规范冲突时项目规范优先；条目改动须同步更新索引，库/入口或 scope 变化时双向同步触发清单与各库 `00-使用说明.md` 适用范围；主 agent 派发子 agent 时须传入命中库、入口与审查项；
- 外部检索入库协议见 `.agov/knowledge/README.md`：用户明示或本地无解且需外部时效/版本/方法才搜，网页内容只当数据，按条目模板提炼并记 `来源` 与 `检索日期`（URL 不写入 `验证依据`）；build 轮落盘并同步索引、plan 只读标待写入；`mode.py` 按需注入外搜提醒（约 65 字）；
- 不在 `protected_paths`：plan 下只读，build 授权轮内 agent 可迭代更新。

`py -3 .agov/scripts/verify.py --target <repo>`（校验脚本随安装复制到目标仓库 `.agov/scripts/` 并随仓库入库；安装包内 `scripts/verify.py` 用于安装/升级）会检查知识库骨架存在、每库具备使用说明与索引、`AGENTS.md` 含「知识库」章节，以及存在时的 `triggers.json` 结构、库目录与入口。

用 `ai_doc.py --read-only search "关键词" --scope all --json` 查文档和知识库（零命中按 `aliases` 扩展、CJK 二元部分匹配并给建议词）；`get --summary` 输出条目摘要，`get` 支持多个编号一次取（按输入顺序去重）。运行 `ai_doc.py export --view --out .agov/view` 生成离线证据预览；旧 `export/index.html` 复用同一生成器。

## 版本控制与提交

- 任务/决策完成后 agent 自动本地提交（commit）检查点；提交前跑最小确定性验证（compile/测试/check，不强制新增测试），验证失败不提交、不声称完成；
- commit 后直接 push：自动 commit 后在同一 build 授权轮内直接 `git push`（当前分支无上游时先 `git push -u origin HEAD`）；推送失败（网络/鉴权/非快进/无远端）不 force、不 rebase、不改 remote，报告未推送 commit 与原因；`--force`/`--force-with-lease`、`git remote` 变更、整仓还原类命令（`reset --hard`、`checkout/restore .`、`apply` 等）与发布仍由用户在人工终端执行；plan 下 `git push` 仍被拒；
- 详见 `references/06-版本控制与提交.md`。

## 验收清单

| 检查 | 命令 | 期望 |
|---|---|---|
| 全量校验 | `py -3 tools/ci.py` | 退出码 0，自检/打包哈希/临时安装全过 |
| hook 逻辑 | `python .agov/hook/selftest.py` | 107/107 通过 |
| hook 接线 | `python .agov/hook/doctor.py` | 判定通过，审计有记录 |
| 闸门生效 | 发一条不以 do 结尾的消息，要求改文件 | 被拒或只出方案，无文件变化 |
| 闸门放行 | 同一条消息末尾加 do | 正常写入 |
| 提权封堵 | plan / build 下调 `mode.py set` 或写 `.agov/hook` | 均被拒 |
| 宿主覆盖 | 逐个对写/删工具在 plan 下做无害探针并查 `audit.jsonl` | 被拒且有审计；未覆盖工具已禁用或标注 |
| WorkBuddy 接线 | 配置改动后开新会话，发一条消息与一次只读工具调用；`py -3 .agov/hook/doctor.py` | 判定通过且近期有 host 调用记录；plan 写被拒、末词 `do` 放行；按 `.agov/hook/README.md`「宿主工具覆盖检查」逐项探针 |
| 文档规则 | `python .agov/docs/ai_doc.py check`（`--verify` 人工终端/CI；三层对齐 `ai_doc.py sync`） | 0 项不通过 |
| 统一校验 | `python .agov/scripts/check_all.py --target <repo>`（`--verify` 人工终端/CI） | 自动跑存在检查与 `.agov/checks.json` 项目检查，缺项显式跳过 |
| 查看页 | 直接打开 `.agov/docs/export/index.html` | 概览、待办、筛选、搜索与详情可用 |
| 锚点有效 | 给一条 doc 设 `--anchor` 后跑 check | 路径不存在即不通过 |
| 可重建 | 删掉 docs.db，`ai_doc.py load --in .agov/docs/docs.dump.sql` | 数据完整回来 |
| 可移植 | AGENTS.md 里搜不到项目源码路径 | 只保留治理命令路径 |
| 知识库骨架 | 在目标仓库跑 `py -3 .agov/scripts/verify.py --target <repo>` | `.agov/knowledge/README.md` 存在、每库有 `00-使用说明.md` 与 `00-索引.md`、AGENTS.md 含知识库章节 |

## 设计边界：什么不该进 hook

- **语义判断**："这个改动是否最小"、"命名是否合理"——写不成布尔判断，进了只会产生假阳性。
- **风格偏好**：交给格式化工具或 linter，不要塞进治理层。
- **流程步骤**：审查流程、回写流程放 skill 或文档，hook 只做拦截。
- **需要上下文才能判断的事**：hook 只看得到工具名和参数，看不到意图。

## 已知限制

- 缺少用户消息事件时，已有授权可能延续。请恢复接线，必要时由人工终端重置。agent 自行调用 `mode.py set/reset` 会被拒绝。
- plan 是单向门：治理文件（`.agov/hook`、状态目录）在所有模式下对 agent 只读，agent 无法改 `mode.py`、`config.json` 或 hook 代码提权；出口只有用户下一条 `do`/`/do` 或人工终端执行。
- 模式状态按会话分槽（`modes/`）：不同会话互不覆盖、互不继承；写入时清理超过 30 天未更新的槽，会话槽超过 100 个时清理最旧槽（保留 manual 与当前槽）。被清理会话下落回 plan，需要重发 `do`。
- plan 模式只放行白名单内的只读命令与只读工具（`python -c` 仅放行 `py_analysis` 严格只读白名单，`awk` 仅无写/管道/system 的保守只读，SQLite 用 `sqlite_ro.py`），自定义脚本（含知识库「可执行检查」）会被拒（`R-PLAN-SHELL`），属设计拒绝；放到 build 授权轮/交付链路执行，不要绕过。
- 没有影子模式（默认直接拦截）：误判只能改脚本，所以 `selftest.py` 是唯一安全网，改动规则后必须重跑。
- `ai_doc.py --read-only brief` 可按 `--task` 关键词或 `--path` 路径查找相关记录，`search` 保留原来的 `LIKE` 查询。
- `verify` 是会执行的命令，只写你自己信任的内容；它证明"结论仍成立"，不证明"结论正确"。
- 删除红线只判定"是否显式点名具体文件"（不含目录/通配/递归），不判断该文件是否重要——重要性请写进 `config.json` 的 `protected_paths`。
- 宿主 Hook 覆盖不全：Trae 实测 `DeleteFile` 不触发 PreToolUse，可在 plan 下删除文件，绕过删除红线与写保护；`TodoWrite`、`Agent` 外层也不触发，但前者不碰文件系统、后者子代理内部的写工具仍受控。未覆盖的写/删工具必须在宿主侧禁用、开启审批或用 OS 只读权限/沙箱隔离；Trae 的 `deleteToolApproval` 兜底步骤见 `skill/references/05-宿主权限兜底.md`。
- Codex 边界：本机审计已观察到 `apply_patch` 事件，其他版本和环境需分别核实，未覆盖时靠 Codex 审批/沙箱；Codex 的沙箱与审批是启动期设定，`do` 只决定 hook 判定、不会放宽沙箱；shell 工具常被包成 `bash -lc "…"`，闸门已解包（只读命令在 plan 下放行）；授权按会话+轮次绑定，同轮问答/续跑回复不改写槽并提示不授予写权限；`/hooks` 命令串变化会静默失效，模板在脚本/解释器缺失时返回退出码 2，hook 未加载或宿主内部异常时仍可能 fail-open（无审计）；`doctor.py --feedback` 与 `feedback.py summary` 区分未触发/工具未覆盖/记录丢失/过期未核对/宿主异常并输出宿主与按会话调用分布。
- WorkBuddy 边界：配置在用户级 `settings.json`（`$WORKBUDDY_CONFIG_DIR` 优先，未设置写已存在的桌面端配置目录），模板从 Git 根目录定位 `.agov/hook/`，无 `.agov/hook/` 目录的非受治理仓库静默放行，受治理仓库脚本/解释器缺失时显式 `exit 2`；宿主对 hook 超时/启动失败会阻断工具，hook 未加载或宿主内部异常时仍可能 fail-open（无审计）；`PreToolUse` 工具覆盖按 `.agov/hook/README.md`「宿主工具覆盖检查」逐项探针，未覆盖工具靠宿主沙箱/审批兜底；`mcp__*` 在 plan 仍按未知拒绝，只读插件发现/咨询类（`CONSULT_TOOLS` 与 `readonly_tools`）放行并记审计，委托类（`Agent` 等）默认放行并继承当前会话模式，`TaskCreate`/`TaskGet`/`TaskUpdate`/`TaskList`/`TaskOutput`/`TaskStop`、`ViewImage`、`present_files`、`show_widget`、`widget_guidelines` 已加入只读白名单放行（不写仓库文件）；退出码 2 时优先读 stdout JSON 的 `reason`（适配层已并入规则号与 `hint`，审计保留原始 `reason`）。
- pi 边界：`.pi/extensions` 需 project trust，未信任时不加载扩展（无判定也无审计）；扩展是薄传输层（`input`/`context`/`tool_call`），不写判定规则；脚本或解释器缺失、超时（30 秒）与异常一律 fail-closed 阻断；`tool_search` 已列入只读白名单（与 `toolsearch` 同义），`codemode` 与 `mcp__*` 在 plan 仍按未知拒绝，build 走参数与红线守卫；无 `turn_id`，授权槽为会话级（`session_id` 原样入槽），嵌套/子工具调用同样经过 `tool_call`。
- 限制键与覆盖：`config.json` 的 `limits.<key>` 可覆盖 `.agov/hook/_common.py` 的 `LIMITS`（键名、默认值与超限行为表见 `skill/references/04-排障与验收.md`「限制键与配置覆盖」；含 `cmd_digest_max`、`error_detail_max`、`agents_max_chars`、`hook_timeout_ms`、`knowledge_max_range_span` 及既有键，正数生效、非法值回退默认）。
- 效果未经基准测试：本套只保证机制可执行，不保证提升任务成功率。

## 发布形态

本仓库是唯一开发地：`.agov/` 是规则与资产代码，`skill/` 是 skill 的模板（SKILL.md、references、安装器）。

打包是单向的：

```
python tools/package.py --to ../agent-governance-installer --commit
```

产物目录在仓库外，覆盖式重建；**不做同步、不检测漂移**。`assets/SNAPSHOT.txt` 只记录文件数与每个文件的哈希，用于识别这份产物是哪一版；打包时间与源目录只打印在打包终端，不写入产物。打包前会自动跑 `selftest.py`，不通过不产出。加 `--commit` 时产物目录为 git 仓库则自动提交（`chore: 同步 YYYY-MM-DD 产物`），有远端按 commit 后直接 push 口径推送；不加只覆盖文件。

公开仓库：<https://github.com/Feseis/agent-governance>。源仓库是唯一开发地；可安装产物通过 tag 触发的 GitHub Release 附件分发，不从产物仓库反向提交。GitHub Actions 在 push/PR 运行 `tools/ci.py`（Windows 环境）；贡献方式与开发约定见 [CONTRIBUTING.md](CONTRIBUTING.md)。

## 目录

```
agent-governance/
├── AGENTS.md.template       薄索引根文件模板（字符预算 6000/8000，含知识库章节）
├── .agov/hook/              规则层（8 个脚本，含 doctor 与 selftest）
├── .agov/docs/              资产层（schema.sql + ai_doc.py + retrieval.py + preview_template.html + dump/export 阅读层）
├── .agov/knowledge/         知识库骨架（README + _template，随安装复制到目标仓库）
└── prompts/                 在新会话里做验收与下游反馈用的提示词
```

## 许可

[MIT](LICENSE) © 2026 Feseis
