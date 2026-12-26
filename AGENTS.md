# AGENTS.md

> 薄索引：只放项目卡与路由；共享协议细则见 `skill/references/01-模型与边界.md`、`skill/references/03-文档资产.md`，运行期由 hook 每轮注入提醒。字符预算：软 6000 / 硬 8000（`verify.py` 检查，行数不设硬限）。

## 项目

agent-governance：给仓库提供「授权闸门 + 文档资产 + 短索引」三层 agent 治理模型。

- 语言/工具链：Python 3.9+ / 无构建工具（仅标准库）
- 主入口：`.agov/hook/gate.py`、`.agov/hook/mode.py`、`.agov/docs/ai_doc.py`
- 构建产物：无；发布产物由 `tools/package.py` 生成到仓库外

## 命令

| 用途 | 命令 | 说明 |
|---|---|---|
| 编译 | `py -3 -m compileall -q agent tools skill/scripts` | 工作目录 仓库根目录 |
| 规则层自测 | `py -3 .agov/hook/selftest.py` | 期望 107/107 通过 |
| 文档回归 | `py -3 .agov/docs/selftest_docs.py` | 期望 46/46 通过 |
| 全量校验 | `py -3 tools/ci.py`（`--timings` 打印每步耗时） | 自检 + AGENTS 形态 + 打包哈希 + 临时安装验证 |
| 打包 | `py -3 tools/package.py --to ..\agent-governance-installer --commit` | ci.py 全过后自动重建产物并提交/推送产物仓库 |
| 单文件安装器 | `py -3 tools/build_zipapp.py` | 产出 `dist/agov.pyz`（GitHub Release 附件；推送 `v*` tag 后 Actions 自动构建） |
| 人工发布收尾 | `py -3 tools/release.py` 或双击根目录 `release.cmd` | 人工终端：应用/清理 `tools/*.patch`→三项校验→重建产物 `../agent-governance-installer` 核对 SNAPSHOT→全宿主更新校验 timeout→提交并推送源仓库/产物仓库→自动打 `v<日期>` tag 推 tag 触发 Actions 出 `agov.pyz`（`--dry-run`/`--no-commit`/`--no-push`/`--no-tag`/`--skip-product-commit`；不绑定任何下游仓库） |
| 接线/审计 | `py -3 .agov/hook/doctor.py` | 确认 hook 被宿主调用；`--stats`/`--denies`/`--feedback` 审计 |
| 文档校验 | `py -3 .agov/docs/ai_doc.py check` | 改文档资产后必跑；单条收尾 `check --doc <编号>`；`--verify` 人工终端/CI |
| 文档回溯 | `py -3 .agov/docs/ai_doc.py --read-only brief` | 新会话查看待办，按需加 `--path 路径` 或 `--task "关键词"` |
| 标识页 | `py -3 tools/build_whatis.py` / `--check` | 规则文案/正则/契约变化后重建；`ci.py` 与 `package.py` 已含校验 |
| 知识库校验 | `py -3 skill/scripts/check_knowledge.py --target . --strict` | 索引引用、反向孤儿与条目时效 |

## 模块

| 路径 | 职责 |
|---|---|
| `.agov/hook/` | 规则层：模式闸门、守卫、自反馈与自检 |
| `.agov/docs/` | 资产层：`ai_doc.py`、`retrieval.py`、`preview_template.html`、schema、决策/规范/待办库与 export 阅读层 |
| `.agov/knowledge/` | 通用知识库骨架：`README.md` 与 `_template/` |
| `skill/` | 分发的 SKILL.md、references、安装/校验脚本与模板素材 |
| `tools/` | `package.py` 打包、`ci.py` 本地全量校验 |
| `evaluation/` | 评估报告、路线图、pilot 实验 |
| `docs/` | 使用说明书源（随 skill 分发） |

## 非常规约定

- 联网默认允许资料访问（HTTP 查询/API，plan/build 均可用），依赖安装/拉取仍需下载授权；`Agent`/`subagent` 等子代理默认放行并**继承当前会话 plan/build 模式**（plan 主→plan 子、build 主→build 子），**子任务文本不授予写权限**（记审计 R-DELEGATE-NOAUTH）；受保护路径（`.agov/hook`、`.agov/state`）仍只读，升级由人工终端双击根目录 `release.cmd`（或运行 `tools/release.py`）应用补丁并同步。
- 只用 Python 标准库 + SQLite，不引入第三方依赖；治理文件（`.agov/hook`、`.agov/state`）对 agent 只读，修改走人工维护流程——**源仓库自举与升级同样走人工终端**：改 `.agov/hook` 由人工终端把补丁放 `tools/*.patch` 后运行 `tools/release.py`（自动应用并清理，校验/重建产物/更新宿主/提交源仓库与产物仓库）或人工编辑，`install.py --only hook|knowledge` 与全量安装也由人工终端执行；agent 在 build 只做 `--only docs` 与文档数据；规则层验证副本建在系统临时目录（%TEMP%）并即用即删，不落在仓库上级目录。
- 发布产物单向生成：先改源仓库，每次更新完成且 `tools/ci.py` 全过后自动运行 `tools/package.py --to ..\agent-governance-installer --commit` 重建产物、核对 `SNAPSHOT` 并提交/推送产物仓库（无需另轮确认），不反向同步；目标项目（包括实验项目 fall）与 agent-governance 彼此独立，用户把产物目录复制到目标仓库根目录并双击 `install.cmd` 安装/升级（产物根带 `README.md` 人读导航与 `AGENTS.md` AI 薄索引），见 `docs/使用说明书.md` §7.4。
- 修改规则后必须同步更新 `selftest.py` 与文档中的用例数（当前 107；文档回归 46）；任何更新都统一更新全部宿主（含 pi），新增宿主直接进全宿主清单。
- 每次改动规则层、模板或文档后，在 `skill/CHANGELOG.md` 顶部补一条（改了什么/升级动作/验证命令），随打包同步到产物与目标仓库 `.agov/CHANGELOG.md`；改能力/命令/模式注入/收尾协议时同步修订下游反馈提示词 `prompts/06-反馈.md`；对外标识页 `docs/what-is-agent-governance.html` 由 `tools/build_whatis.py` 自规则真源生成并随产物发布，改规则文案/正则/契约/接入命令后重建。

## 场景入口

> 触发 → 先读；库路由以 `.agov/knowledge/triggers.json` 为准（仅提示，不强制拦截；本仓库暂无正式知识库）。

| 触发 | 先读 |
|---|---|
| 改规则层、hook 判定或宿主边界 | `.agov/hook/README.md`，再改 `.agov/hook/selftest.py` 用例 |
| 改模板、`verify.py`、打包或升级 | `docs/使用说明书.md` §7、`skill/CHANGELOG.md`、`evaluation/roadmap.md`；改模板同步 `skill/assets/example-AGENTS.md` |
| 改 AGENTS.md 形态/预算或下游迁移 | `skill/references/03-文档资产.md`「AGENTS.md 编写与迁移」与 `prompts/07-AGENTS瘦身.md` |
| 文档编号、状态、锚点与导出 | `skill/references/03-文档资产.md` |
| 改知识库条目、索引或新增库 | `.agov/knowledge/README.md` 与该库 `00-使用说明.md`、`00-索引.md` |
| 改对外标识页、模拟器或对外叙述 | `tools/whatis_template.html` 与 `tools/build_whatis.py`；说明见 `.agov/docs` D-051 |
| 真实使用后收集反馈、复盘与迭代 | `.agov/docs` M-001（第三方使用反馈闭环）；先 `ai_doc.py --read-only search 使用反馈` |

## 代码风格

- Python 3.9+ 标准库；用 `from __future__ import annotations` 与中文文档字符串；CLI 输出中文短句，校验失败集中报告。

```python
from __future__ import annotations
def leak_words(text: str, words: tuple) -> list:
    return [w for w in words if w in text]
```

## 验证

- 改规则层跑 `py -3 .agov/hook/selftest.py`（107/107）；改文档工具或规则跑 `py -3 .agov/docs/selftest_docs.py`（46/46）；改 `.agov/docs` 跑 `ai_doc.py check`（`--verify` 人工终端/CI），提交前同步 `dump` 与 `export`；改知识库跑 `check_knowledge.py --target . --strict`；失败不得声称完成。
- 验证档：D 仅文档/知识库跑对应校验；T0 编译/构建+受影响测试；T1 最小脚本覆盖成功路径+2–3 边界（隔离实例 ≤1）；T2 轻量 UI 冒烟 ≤1 次（交付可见性：声明界面/编辑器可见时至少验入口可达与目标可见，API 200/后端校验≠可见）；T3 跨模块协议/核心状态机/高风险迁移。按风险分层、同档通过即停；失败先分产品缺陷/测试脚本/环境；不因代码看似质量高降档；交付说明须声明检查覆盖范围与未覆盖项；交付后默认视为验收通过。
- 收尾沉淀：事实/决策/规范→`.agov/docs`；可复用经验→`.agov/knowledge/<库>/` 并同步 `00-索引.md`；遗留项/后续动作（含框架缺陷、blocked-check）发现即记：plan 记挂起账本 `pending.py add --kind proposed`（旧 todo 兼容），build 直接 `ai_doc.py new --kind todo --section 目标=... --section 验收=...`（或 `promote-pending` 转正），交付前 `resolve --ref` 必填；pending 只留本轮未闭环项；无则写「无」，plan 写「待写入 <目标>（需 do 授权）」。
- 收尾回执四行（有内容才写，全无则省略；不写空泛「无需沉淀」）：docs、knowledge、todo、审查/场景 任一项有落盘、待写入或命中时，交付末尾写一行「回执：docs D-xxx（已落盘）｜knowledge 无｜todo 无｜审查/场景 无」（只列有内容的项，其余可省；plan 只读标待写入；未建章节或未分编号写主题，落盘后回填；涉及受保护路径时 todo 行列一条人工终端命令）；全「无」则省略回执。指令块仅按需：有需要用户复制到人工终端执行的命令（补丁/重装/提交受保护路径/下游升级）时，末尾给「【需要你输入的指令】」代码块；没有就整块省略，不写空占位。
- 改回执/提交/计数/触发等跨文档协议：按 `skill/references/03-文档资产.md`「协议同步清单」同步，并跑 `py -3 tools/check_consistency.py`（`tools/ci.py` 已含，不通过不得提交）。
- 打包前 `py -3 tools/ci.py` 必须全过；产物核对 `assets/SNAPSHOT.txt` 与临时安装验证。

## 边界

- ✅ 可做：改 `.agov/docs`、`.agov/knowledge`、`skill/`、`tools/`、`docs/`、`evaluation/` 的源码与文档；`.agov/hook` 可读、可准备补丁交人工终端应用，源码写入与提交、自举/升级走人工终端（受保护路径对 agent 只读，不受 build/do 放开）。
- ⚠️ 先问：改受保护路径的判定逻辑、改打包产物结构或闸门默认语义、跨模块重构；删除、发布等不可逆动作先确认。
- 🚫 不做：手改发布产物 `..\agent-governance-installer`；提交 `docs.db`、`.agov/state` 与本地数据。

## 提交

- 自动本地提交：任务/决策完成后自动 commit 作检查点；提交前跑最小确定性验证（不强制新增测试；无可跑验证须写明未验证）并确认 git status 不含密钥、docs.db、.agov/state、备份；失败不提交；提交后回报 commit 号与验证结果；收尾在同一授权轮内完成；受保护路径不纳入 agent 提交，由人工终端按 install.py 输出命令提交，回执 todo 行列一条人工待办命令。
- 推送：自动 commit 后直接 push（同一 build 授权轮内；当前分支无上游时先 `git push -u origin HEAD`）；推送失败不 force、不 rebase、不改 remote，回报未推送 commit 与原因；force、改 remote、整仓还原与发布仍由用户人工终端执行。

## 文档

- 真源为 `.agov/docs`，用 `ai_doc.py` 读写（`search`/`get`/`new`/`edit`/`set`，禁手写编号；新会话先 `--read-only brief`；plan 用 `--read-only`）；提交前 `dump` + `export`；`docs.db` 与本地预览 `.agov/view/` 不入库（预览可 `export --view --out .agov/view` 重建），删库后 `load --in .agov/docs/docs.dump.sql` 重建。
- 查文档用 `ai_doc.py --read-only search`；查知识库加 `--scope knowledge`；只读核对按工具设计宗旨先批量（多编号 `get`、多目标检索、摘要视图）减少模型往返，不逐文件逐条。

## 知识库

- 通用/可复用原则库在 `.agov/knowledge/<库名>/`；项目事实、决策、规范在 `.agov/docs/`，两者不混放；硬契约只引用 D/T 编号，不复制项目数值或协议字段。
- 使用前对照 `.agov/knowledge/triggers.json`（仅提示，不强制拦截），命中读该库 `00-使用说明.md` 与 `00-索引.md` 并先列 3–8 条候选再读条目；无匹配明说依据；改条目同步 `00-索引.md` 与 `triggers.json`；外部检索入库协议见 `.agov/knowledge/README.md`（`来源`/`检索日期` 不写入 `验证依据`）；子 agent 须传入命中库、入口与审查项。

## 未覆盖情形

- 规则未覆盖/有歧义/被拒：先停下提问或给方案，不得绕过或自行扩大授权；收到新需求先复述理解与边界一次（同轮后续步骤不重复复述），确认后再动手；问答工具确认≠授权；宿主默认模式（如 Default mode）不参与判定，以 hook 注入的 plan/build 为准；改动先写结构判定（轻量改动用一句：根因→落点；触发新增/改字段、分支/档位/兜底、误拒漏拒、跨文件协议时写完整：根因/影响面/落点与不重构理由/边界矩阵）；能从结构解决就整体重构（含可预见边界），不做逐条补救。
- 未触发 hook 的删除工具（如 Trae 的 `DeleteFile`）与 WorkBuddy 未覆盖/异常工具不受保护：删除只走 Shell 点名具体文件（可多个，禁目录/通配/递归）；WorkBuddy 工具覆盖按 `.agov/hook/README.md`「宿主工具覆盖检查」逐项探针，宿主超时/启动失败阻断，脚本非 0/非 2 退出可能 fail-open；规则层说明见 `.agov/hook/README.md`。
