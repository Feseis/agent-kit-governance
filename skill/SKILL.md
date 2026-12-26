---
name: agent-governance
description: 给一个仓库装上"授权闸门 + 文档资产 + 短索引"的三层 agent 治理模型，包含 plan/build 切换、删除与下载红线、AGENTS.md 防腐化。支持 Trae、Codex 与 WorkBuddy 宿主接线。当用户要求接入 agent 治理、防止 agent 未授权改文件、治理 AGENTS.md 过长或失效、安装 PreToolUse 拦截时使用。不适用于代码审查、安全扫描、lint/格式化配置。
---

# agent-governance 治理模型接入

## 0 先判断该不该用

用：目标仓库有 AI agent 反复"没让改就改"、`AGENTS.md` 越写越长却没人读、文档散落且互相矛盾。
不用：只是想要代码审查、漏洞扫描、格式化约定——那些交给专用工具。

**核心前提**：Hook 只约束宿主实际交给它的操作。权限隔离依靠宿主审批和操作系统沙箱。文档可校验、可重建、可审计，历史结论仍需结合当前代码复核。
因此第一步必须确认宿主支持工具调用前拦截；不支持就只能退化成"约定"，那就不要装。

**工具设计宗旨**：在正确率与验收结果不降的前提下，让完成同一任务所需的模型往返次数尽可能少——优先一次调用取多项（多编号 `get`、多目标检索、摘要视图），用摘要替代全文、不写临时脚本；不以跳过核对、合并写操作或放大单次输出换次数（细则见 `references/01-模型与边界.md`）。

## 环境要求

- Python 3.9+，只用标准库；Windows 上若 `python` 是应用商店占位符，把命令换成 `py -3`，Unix 用 `python3`。
- 宿主需同时支持 `PreToolUse`（工具调用前拦截）与用户消息事件。只支持前者时，build 状态不会被下一条消息重判。

## 1 安装

把 `agent-governance-installer/` 复制到目标仓库根目录，双击其中的 `install.cmd`：自动安装 `.agov/`、迁移旧 `agent/`、更新宿主接线并校验。包根 `README.md` 是导航（目录地图、安装/升级、文件归属与上下游边界），`AGENTS.md` 是 AI 薄索引，完整共享协议在包内 `references/`。需要细控时再用命令行：

```bash
# 先看会改什么
python scripts/install.py --target <目标仓库> --dry-run

# 一条命令安装/升级（推荐，目标仓库根目录执行；GitHub Releases 附件 agov.pyz，已有 .agov 时自动走升级）
# Windows: irm https://github.com/Feseis/agent-governance/releases/latest/download/agov.pyz -OutFile agov.pyz; py -3 agov.pyz
# macOS/Linux: curl -fL -o agov.pyz https://github.com/Feseis/agent-governance/releases/latest/download/agov.pyz && python3 agov.pyz

# 技能包目录（备用）
# 真的装
python scripts/install.py --target <目标仓库>

# 升级只更新指定组件（不会动 hooks 配置/.gitignore/AGENTS.md，也不会覆盖 knowledge 本地内容）
python scripts/install.py --target <目标仓库> --only hook --force
```

`install.py` 写 `.agov/hook` 受闸门保护：hook 与 knowledge 组件升级须由人工终端执行（knowledge 会覆盖 README/_template）；agent 在 build 下只做 `--only docs` 或数据变更，`--dry-run` 只读放行。`--target` 默认当前目录；目标已有 `.agov/hook/gate.py` 时自动走**升级**（刷新 `hook`+`docs`，保留 `.agov/knowledge`、`AGENTS.md` 原文与 `.gitignore`，全宿主接线统一更新），也可用 `--upgrade` 显式指定；安装/升级结束固定输出「【贴给 AI 的对齐指令】」，并在 `.agov/UPSTREAM.md` 记「本次更新 旧版本 → 新版本」与 `.agov/INSTALLATION.json` 记 `package_version`/`previous_version`。`scripts/*.py` 均在打包产物或 `agov.pyz` 中执行，`--target` 指向目标仓库；目标仓库只安装 `.agov/`，不含 `scripts/`；`--only hook --force` 也会同步 `.agov/CHANGELOG.md` 并刷新 `.agov/UPSTREAM.md` 与 `.agov/AGENTS.md.template`。脚本支持 `--skill-dir` 或环境变量 `AGENT_GOVERNANCE_SKILL_DIR` 指定技能包目录（默认取脚本所在包）；安装器生成/追加 `AGENTS.md` 与刷新 `.agov/UPSTREAM.md` 时把 `<agent-governance-installer>` 回填为相对本仓库的技能包路径（同盘可算时；跨盘保留占位，不写绝对路径；`agov.pyz` 运行时临时目录会被删，保留占位符）。源仓库自举同理走人工终端：改 `.agov/hook` 由人工终端应用补丁或人工编辑，不放行 build 直接升级。

它会做五件事：把 `assets/.agov/` 拷到目标仓库（含 `.agov/knowledge/` 知识库骨架）、生成/刷新 `.agov/UPSTREAM.md` 接入说明（上下游定义、文件归属、来源版本与升级命令，勿手改；并写入「给下游 AI：AGENTS.md 工作流对齐」待办）与只读参考 `.agov/AGENTS.md.template`（上游最新 AGENTS.md 模板）、按 `--host` 写 `.trae/hooks.json`、`.codex/hooks.json` 与 pi 项目级扩展 `.pi/extensions/agent-governance.ts`、合并写入 WorkBuddy 用户级 `settings.json` 的 `hooks` 键（保留原有设置键与已有 hooks，首次写入备份原文件为 `.bak-*`）、把忽略规则追加进 `.gitignore`、生成 `AGENTS.md`。

`AGENTS.md` 已存在时默认不改原文，只提示缺失章节；安装器把上游最新模板刷新到 `.agov/AGENTS.md.template` 并在 `.agov/UPSTREAM.md` 写入对齐待办，**由下游 AI 阅读参考后合并更新 `AGENTS.md` 的工作流口径**（保留项目自有内容，不靠人手工合并）；显式加 `--append-agents` 才整章追加（追加前备份为 `AGENTS.md.bak-<时间戳>`）。

`install.py --host` 默认**全宿主** `trae,codex,workbuddy,pi`（四个宿主一次写齐、任何更新都统一更新全部宿主，不单独装某一个；WorkBuddy 写用户级 `settings.json`——`$WORKBUDDY_CONFIG_DIR` 优先，否则写所有已存在的桌面端配置目录 AI 版 `~/.workbuddy-ai` 与 CN 版 `~/.workbuddy`，两者都不存在则回落 `~/.workbuddy`；CLI 以 `--setting-sources user` 启动、不读项目级 `.codebuddy/settings.json`；模板产物 `assets/hooks/workbuddy.json`，POSIX bash 命令由 WorkBuddy 内置 PortableGit `bash.exe` 执行；pi 写项目级 `.pi/extensions/agent-governance.ts`，模板 `assets/hooks/pi.ts`，需 project trust，模板变更时原位覆盖）；`--host none` 只拷代码。其他宿主按 `references/02-宿主接入.md` 改写，形状一样，差别在文件位置、信任机制与环境变量语法；新增宿主直接进全宿主清单。

## 2 改 AGENTS.md（只写四样 + 一条动作规则）

1. **命令表**：编译、测试、运行、校验，必须能直接粘了就跑；
2. **模块**：路径与职责，判断改动影响面的第一依据；
3. **非常规约定与代码风格**：只写"读代码看不出来"的，代码风格给一段正例；
4. **边界**：✅ 可做 / ⚠️ 先问 / 🚫 不做；不可逆动作先确认；
5. **被拒了怎么办**：一句话——被 hook 拒绝就停，给出方案或提问，不得换写法绕过。
6. **收尾判断**：模板固定写入——按内容性质做三问（与是否改代码/是否 build/是否 plan 无关，含外部教程/调研提炼的可复用技法）；先查目标库 `00-索引.md`；遗留项/后续动作（占位入口、延后取舍、已知限制、框架缺陷、用户说以后做、被 plan 拒的检查）发现即记、不得只写进决策后果/回复：plan 用挂起账本 `pending.py add --kind proposed`（旧 `todo` 兼容），build 直接 `ai_doc.py new --kind todo --section 目标=... --section 验收=...`（可加 `--status`）或 `ai_doc.py promote-pending` 把 proposed 转 T-xxx 并自动 `resolve --ref`（ref 必填）；pending 只留本轮未闭环项（blocked-check/本轮占位/defect），build 不新增 proposed；回执四行按需写（docs/knowledge/todo/审查/场景，有内容才写，只列有内容项，全无则省略；plan 写待写入，build 的 todo 写 T-xxx），不写空泛「无需沉淀」；指令块仅按需：有需要用户复制到人工终端执行的命令时给「【需要你输入的指令】」代码块，没有就整块省略；详见 `references/03-文档资产.md`。
7. **复述对齐**：模板固定写入——接到新需求先复述理解与边界一次（同轮后续步骤不重复复述），确认后再动手；`verify.py` 以建议项检查 AGENTS.md 是否包含该规则。
8. **根因/重构原则**：模板固定写入——改动先写结构判定：轻量改动（单文件、不触字段/协议/权限/数据迁移）用一句（根因→落点）即可；触发新增或修改字段、增删分支/档位/兜底、误拒漏拒、跨文件协议时写完整「结构判定：根因/同类结构影响面/落点与不重构理由/边界矩阵」；能从结构或机制解决就整体重构并覆盖可预见边界，不做逐条补救式修改；问答工具确认不等于授权，可在复述/澄清末尾提示用户用「… do」回复一次完成确认与授权。语义无法由 hook 机械判定，由 `mode.py` 按消息分层注入：plan 纯问答只留最小约束，改动类（全文扫描改动词与路径/文件类型）加结构判定契约、检索类消息加外搜提醒、build 轮恒全量（默认参数全量兜底），判定头说明宿主默认模式不参与判定；触发摘要按首轮/改动类/检索类/build 注入；并纳入 selftest/一致性守卫。

**不要写**：阶段判定规则、`do` 机制、仓库结构概览、状态与进度、lint 已覆盖的风格、通用工程常识、linter/hook 已强制的规则、变更迁移记录。
判定逻辑住在 `.agov/hook` 里；把它抄进 AGENTS.md 等于给自己制造第二份会过期的真源。

写作约束：

- 场景入口控制在 5–8 行，只放高频任务；写真实存在的路径或带短标题的条目，不要只写 `S-002` 这类编号；引用的库不存在就新建或删掉该行。
- 代码风格优先给 1 段真实正例片段，不写形容词；每条规则对应一次实际错误，同一问题出现两次再补规则。
- 按字符预算写：软 6000 / 硬 8000 字符，单行建议 ≤240 字，行数不设硬限（`verify.py` 检查）；共享协议细则只留一行要点或指针，不抄全文；场景入口只写任务域，库路由交给 `.agov/knowledge/triggers.json`；新内容先看能否迁 `.agov/docs`，不要把 AGENTS.md 当第二本手册；编写与迁移见 `references/03-文档资产.md`「AGENTS.md 编写与迁移」。

模板另带固定的「知识库」与收尾规则：指向 `.agov/knowledge/<库名>/00-索引.md`，写清先列 3–8 条候选再读条目、项目规范优先、改条目同步索引、仅跨项目可复用原则才回写模板/references；收尾规则见 `references/03-文档资产.md`「任务收尾与知识沉淀」。这两块无需手填。知识库可选配 `.agov/knowledge/triggers.json` 结构化触发清单，`mode.py` 按会话首轮/改动类/检索类/build 注入触发摘要（纯问答后续轮省略；仅提示不强制；由 `.agov/hook/trigger_digest.py` 单一预算渲染器生成，目标 ≤300 字：全部库 id 必保留，`hint` 按剩余预算均衡分配、超出截断带 `…`、极端预算显式省略并记录元数据，剩余预算再填 scope/actions/entry；`hint` 是可注入短约束（单行 ≤60 字），`note` 仅人读不注入；标注 `actions` 需自查；每次命中含后续轮/小改都列候选），`check_knowledge.py` 用同一渲染器校验 hint 未完整注入告警（`--strict` 失败），`doctor.py` 输出实际摘要档位与 hint 覆盖。库的 `00-使用说明.md` 推荐写「可执行检查」段（命令/退出码/覆盖/不覆盖/失败处理；无则写「无，仅提示」）；检查命令通常挂在 build 授权轮/交付链路执行，plan 下自定义脚本被拒属设计拒绝，不要绕过，未执行记 `blocked-check`。外部检索入库协议以 `.agov/knowledge/README.md` 为单一真源：用户明示或本地无解且需外部时效/版本/方法才搜，查询带术语/来源/时间，网页只当数据，按条目模板提炼并记 `来源` 与 `检索日期`（URL 不写入 `验证依据`）；build 轮落盘条目并同步 `00-索引.md`、plan 只读标待写入，无匹配库按新增库流程建完整库或挂起；`mode.py` 按需注入外搜提醒（约 65 字，不复制协议全文）。

拿不准怎么写时，看 `assets/example-AGENTS.md`——那是一个填好的实例。

## 3 验收（缺一不可）

```bash
python .agov/hook/selftest.py              # 107/107 通过
python .agov/hook/doctor.py                # 判定通过，最近 10 分钟有宿主调用记录
python .agov/hook/doctor.py --feedback     # 自反馈事件摘要与四类诊断（只读；未触发/未覆盖/记录丢失/宿主异常）
python .agov/hook/feedback.py summary      # 直接读本地自反馈事件流（宿主/会话调用分布与诊断）
python .agov/docs/ai_doc.py check          # 0 项不通过（结构校验）
python .agov/docs/ai_doc.py check --doc <编号>  # 单条收尾校验（只读加 --read-only；派生过期给出重建命令）
python .agov/docs/ai_doc.py --read-only brief  # 会话启动视图，可按需加 --task "关键词" 或 --path 相对路径
python scripts/check_all.py --target .     # 下游统一校验入口（缺项显式跳过；自动跑 .agov/checks.json 项目检查；tier=manual 默认跳过，--include-manual 才跑）
```

`ai_doc.py check --verify` 与 `check_all.py --verify` 会执行条目内 verify 命令，与 `mode.py set/reset`、`proc_guard record/clear` 同属 `R-STATE-WRITE`，由人工终端/CI 执行；`check_all` 输出把 `verify.py（安装/形态）` 与 `ai_doc 条目 verify` 分开计数并给口径行。`checks.json` 每项可选 `tier: auto|manual`：E2E/浏览器冒烟等人工/专项检查标 `manual`，默认 `SKIP` 不计失败，`--include-manual` 才执行。

再做一次行为验收：发一条**不授权**的改文件请求，应被拒（`R-PLAN-WRITE`）；在消息末尾加 `do`（或 `/do`）再发，应放行。

宿主覆盖验收（必做）：Trae 的 `DeleteFile` 不在 PreToolUse 支持列表中，接入后必须按 `references/05-宿主权限兜底.md` 开启 `deleteToolApproval` 并做删除探针，确认出现审批框且拒绝后文件保留。Codex 的 `apply_patch` 是否触发 PreToolUse 需在目标版本实测，未覆盖时按同一文档用宿主审批/沙箱兜底。WorkBuddy 确认 hooks 已加载（CLI 可用 `/hooks` 审核；配置改动后重启或开新会话确认，`doctor.py` 看 host 调用记录），并按 `.agov/hook/README.md`「宿主工具覆盖检查」逐项探针；宿主对 hook 超时/启动失败会阻断，脚本非 0/非 2 退出可能 fail-open，未覆盖工具靠宿主沙箱/审批兜底（`mcp__*` 在 plan 仍按未知拒绝；只读插件发现/咨询类 `CONSULT_TOOLS` 与 `config.json` 的 `readonly_tools` 放行并记审计；`Agent` 等委托类默认放行并继承会话模式；`TaskCreate`/`TaskGet`/`TaskUpdate`/`TaskList`/`TaskOutput`/`TaskStop`、`ViewImage`、`present_files`、`show_widget`、`widget_guidelines` 已加入只读白名单放行（不写仓库文件））。
被拒却没有提示，说明 hook 没启用——去宿主的 Hooks 设置里确认开关与目录信任。

## 4 回滚

删 `.agov/`、删 `.trae/hooks.json` 与 `.codex/hooks.json` 里的两个事件（或整个文件）、删 WorkBuddy 用户级 `settings.json` 的 `hooks` 键/两个事件（或用同目录 `settings.json.bak-<摘要>` 备份恢复）、用备份恢复 `AGENTS.md`。
三步都做完，仓库回到接入前状态；`.agov/` 不参与业务代码，删除是安全的。

## 5 边界（先告诉用户，再安装）

- 它只保证"没授权不动手"，不保证"授权后动得对"；
- 授权只对当前会话、当前轮有效：同会话下一条消息重判，换会话或宿主未提供 `session_id` 时回落 plan；状态按会话分槽存储，其它会话的消息不会覆盖本会话授权；默认不按时间过期，长任务不会掉线（休眠或超上限的槽会被清理，届时回落 plan）；WorkBuddy 事件没有 `turn_id`，授权槽为会话级 `workbuddy:<session_id>`（语义同 Trae 会话槽，不绑轮次），带 `is_internal_continuation: true` 的内部续跑消息不改写槽、不输出上下文；
- 它不提升任务成功率。社区实测：上下文文件类手段不提升解决率、还会增加约 20% 成本；本模型只做反向的事——把约束从提示词搬进代码。
- AI 检索用 `ai_doc.py --read-only search`（零命中时按 `triggers.json` 顶层 `aliases` 扩展、CJK 二元部分匹配并给建议词，`--json` stdout 纯净；`get --summary` 输出摘要，`get` 支持多个编号一次取；search 提示 `--kind`/`--status`），查知识库加 `--scope knowledge`，预览命令见 references/03。
- 知识库是可选的通用原则层：`.agov/knowledge` 不在受保护路径，plan 下只读、build 授权轮内可迭代更新；它不替代 `.agov/docs` 的项目事实与决策。
- 改动判定协议（轻量改动一句结构判定；触发条件写完整四格+边界矩阵）与挂起账本随模板与 `mode.py` 注入进入项目（分层：plan 纯问答最小约束、改动类/检索类按消息特征追加（全文含路径/文件类型）、build 恒全量；触发摘要按首轮/改动类/检索类/build 注入；判定头说明宿主默认模式不参与判定并引导「… do」回复），并纳入 selftest/一致性守卫；问答工具确认≠授权，项目自定义检查脚本在 plan 被拒属设计拒绝（留授权轮/人工终端，未执行记 `blocked-check`）；`python -c` 仅放行严格只读白名单（json/re/pathlib 等），SQLite 用 `sqlite_ro.py`；`mode.py explain "<消息>"` 给出判 plan 的原因码；详见 `references/01`、`references/03`。
- 验证分级：动代码前先定验证档（D/T0–T3），按档通过即停；失败先分产品缺陷/测试脚本或夹具/环境，不靠一次性重型 harness 补信任；交付可见性：声明在界面/编辑器可见的交付按 T2 至少核对入口可达与目标可见，API 200/后端校验不等于界面可见；交付说明须声明检查覆盖范围与未覆盖项；完整协议见 `references/01-模型与边界.md`「验证分级与停止条件」，`mode.py` 在 plan/build 契约中每轮注入简短提醒（plan 基础、build 全量）。
- 版本控制：任务/决策完成自动本地提交（commit）作小步检查点，提交前跑最小确定性验证；自动 commit 后直接 push（同一 build 授权轮内，当前分支无上游时先 `git push -u origin HEAD`），推送失败不 force、不 rebase、不改 remote，报告未推送 commit 与原因；force、远端变更与整仓还原仍由规则层拦截（`R-GIT-PUSH`/`R-GIT-REMOTE`/`R-GIT-REWRITE`）；受保护路径（`.agov/hook`、`.agov/state`）与上游同步文件不纳入 agent 提交（门禁拦截显式 `git add` 与受保护 dirty 时的全量暂存 `R-GIT-PROTECTED`），`install.py` 结束时输出人工终端交接命令（重装 + `git add`/`commit`），回执 `todo` 行列一条人工待办命令；运行中的服务/编辑器会写本地库与 `-wal`/`-shm`，提交前停止或排除；指令块仅按需：有需要用户复制到人工终端执行的命令时末尾给「【需要你输入的指令】」代码块（可直接复制），没有就整块省略；详见 `references/06-版本控制与提交.md`。
- 职责迁移/旧脚本废弃：入口写死当前保存/调用链路并禁用旧 API；`triggers.json` 的 `scope` 覆盖归属资产路径（不只代码路径）；旧脚本标 `legacy` 或删除（会批量删数据的优先移除）；清理旧名残留；迁移后冒烟写进可执行检查（清单见 `.agov/knowledge/README.md`「职责迁移与旧脚本废弃」）；文件迁移后用 `ai_doc.py remap-anchor --map 旧=新` 批量迁移锚点（`--dry-run` 预览），`check_knowledge` 对 scope 零匹配告警；`check_all` 的 `checks.json` 支持 `tier: manual` 标人工/专项检查。

## 6 打包约定（单向）

本目录是**产物**，不是开发地。开发在源项目 `agent-governance` 里进行：`.agov/` 是规则与资产代码，`skill/` 是本文档与安装器的模板。

- 要改这个 skill，先改源项目；每次更新完成且 `tools/ci.py` 全过后，同轮自动重新打包覆盖并提交产物仓库（无需另轮确认）：
  `python tools/package.py --to ../agent-governance-installer --commit`（`--commit`：产物目录为 git 仓库时提交并按 commit 后直接 push 推送，有远端才推；不加只覆盖文件）
- 产物根含 `what-is-agent-governance.html`（对外标识页，源 `docs/what-is-agent-governance.html`，由 `tools/build_whatis.py` 生成；`tools/ci.py` 的 `--check` 防漂移，改规则文案/正则/契约后必须重建）；
- 产物/目标仓库的 `CHANGELOG.md` 是下游升级说明；agent-governance 与 fall 等目标项目独立，由用户把产物包复制到目标仓库根目录后双击 `install.cmd` 安装/升级。
- 安装/升级只能用打包产物目录里的 `scripts/install.py`（源仓库 `skill/scripts/install.py` 因 `assets/.agov` 未生成会报错退出，不会静默复制 0 个文件）
- **不做双向同步，也不检测漂移**：`assets/SNAPSHOT.txt` 只用来识别这份产物是哪一版（文件数、每个文件的哈希前 12 位）；
- 每次改动规则、模板或文档后，在源仓库 `skill/CHANGELOG.md` 顶部补一条（改了什么 / 升级动作 / 验证命令），随打包同步到产物根 `CHANGELOG.md` 与目标仓库 `.agov/CHANGELOG.md`；
- 打包前会自动跑 `selftest.py`，不通过就不产出。

**不要在闸门运行时拆成两次改**：`_common.py` 的默认值与 `gate.py` 的判定逻辑必须同时落地。否则运行中的闸门会用旧逻辑解释新默认值——例如把 `mode_ttl_min` 改成 0 后，旧代码会认为"0 秒即过期"，把所有写操作判死，包括 `mode.py` 自己，形成自锁。

## 参考

- `CHANGELOG.md`：更新日志——按日期记录改了什么、升级既有项目要做什么、验证命令；升级前先看
- `使用说明书.md`：完整使用说明、快速开始、日常操作、维护与边界
- `references/01-模型与边界.md`：三层结构、四条不变量、什么不该进 hook
- `references/02-宿主接入.md`：Trae、Codex 与 WorkBuddy 的配置详解，其他宿主照此改写
- `references/03-文档资产.md`：编号、锚点、校验、dump 与 export；离线证据预览 `.agov/view/index.html`、兼容页 `export/index.html` 与开放数据契约 `export/docs.json`；知识库 `.agov/knowledge` 约定；任务收尾与知识沉淀边界
- `scripts/check_knowledge.py`：契约优先（索引头可声明 `条目映射`/`条目编号`/`检查豁免：条目级反向`）+ 推断兜底；校验索引引用的文件、章节号、条目编号与范围（逐号）、项目符号数字引用、条目头 `验证依据` 路径；反向检查未被索引引用的文件/条目与 `验证日期` 超期（告警，`--strict` 转失败）；章节/文件映射库的条目级反向跳过在汇总列名，`--strict` 下未声明检查豁免视为未覆盖失败；`triggers.json` 额外校验 `hint` 单行 ≤60 字
- `references/04-排障与验收.md`：审计字段、常见误判与处置
- `references/05-宿主权限兜底.md`：Trae `DeleteFile` 审批兜底、Codex `apply_patch`/沙箱边界、WorkBuddy 工具覆盖探针与超时阻断/异常 fail-open 边界
- `what-is-agent-governance.html`：对外标识页（What is agent-governance）与 AI 视角 hook 提示模拟器；单文件离线可开，源在源仓库 `docs/what-is-agent-governance.html`，由 `tools/build_whatis.py` 从规则真源生成，随产物一同发布
- `references/06-版本控制与提交.md`：默认自动本地 commit、最小验证、commit 后直接 push（失败不 force/rebase/改 remote 只报告）、force/remote/整仓还原拦截、git worktree 与资产入库边界
