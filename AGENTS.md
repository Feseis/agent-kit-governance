# AGENTS.md

> 薄索引：项目卡 + 路由；共享协议在 `skill/references/01-模型与边界.md`、`03-文档资产.md`。字符预算：软 6000 / 硬 8000。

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
| 文档回归 | `py -3 .agov/docs/selftest_docs.py` | 期望 52/52 通过 |
| 全量校验 | `py -3 tools/ci.py`（`--timings` 打印每步耗时） | 自检 + AGENTS 形态 + 打包哈希 + 临时安装验证 |
| 打包 | `py -3 tools/package.py --to ..\agent-governance-installer --commit` | ci.py 全过后自动重建产物并提交/推送产物仓库 |
| 单文件安装器 | `py -3 tools/build_zipapp.py` | 产出 `dist/agov.pyz`（GitHub Release 附件；推送 `v*` tag 后 Actions 自动构建） |
| 人工发布收尾 | `py -3 tools/release.py` 或 `release.cmd` | 人工终端：应用/清理补丁→校验→重建产物→全宿主更新→提交推送→打 tag 出 `agov.pyz`（详见 `--help`） |
| 接线/审计 | `py -3 .agov/hook/doctor.py` | 确认 hook 被宿主调用；`--stats`/`--denies`/`--feedback` 审计 |
| 文档校验 | `py -3 .agov/docs/ai_doc.py check` | 改文档资产后必跑；单条收尾 `check --doc <编号>`；`--verify` 人工终端/CI |
| 文档回溯 | `py -3 .agov/docs/ai_doc.py --read-only brief` | 新会话查看待办，按需加 `--path 路径` 或 `--task "关键词"` |
| 标识页 | `py -3 tools/build_whatis.py` / `--check` | 规则文案/正则/契约变化后重建；`ci.py` 与 `package.py` 已含校验 |
| 知识库校验 | `py -3 skill/scripts/check_knowledge.py --target . --strict` | 索引引用、反向孤儿与条目时效 |

## 模块

| 路径 | 职责 |
|---|---|
| `.agov/hook/` | 规则层：模式闸门、守卫、自反馈与自检 |
| `.agov/docs/` | 资产层：`ai_doc.py`、`retrieval.py`、模板与 schema、文档库与 export 阅读层 |
| `.agov/knowledge/` | 通用知识库骨架：`README.md` 与 `_template/` |
| `skill/` | 分发的 SKILL.md、references、安装/校验脚本与模板素材 |
| `tools/` | `package.py` 打包、`ci.py` 本地全量校验 |
| `evaluation/` | 评估报告、路线图、pilot 实验 |
| `docs/` | 使用说明书源（随 skill 分发） |

## 非常规约定

- 联网默认允许资料访问，依赖安装/拉取仍需授权；`Agent`/`subagent` 等子代理默认放行并**继承当前会话 plan/build 模式**，子任务文本不授权；受保护路径（`.agov/hook`、`.agov/state`）仍只读。
- 只用 Python 标准库 + SQLite；治理文件（`.agov/hook`、`.agov/state`）对 agent 只读；源仓库自举与升级同样走人工终端：改 `.agov/hook` 放补丁到 `tools/*.patch` 后运行 `tools/release.py`，`install.py --only hook|knowledge` 与全量安装同样；build 只做 `--only docs` 与文档数据。
- 发布产物单向生成：`tools/ci.py` 全过后自动 `tools/package.py --to ..\agent-governance-installer --commit` 重建并提交/推送产物仓库，不反向同步；目标项目独立，复制产物到根目录双击 `install.cmd` 安装/升级。
- 修改规则后必须同步更新 `selftest.py` 与文档中的用例数（当前 107；文档回归 52）；任何更新都统一更新全宿主（含 pi），新增宿主直接进全宿主清单。
- 每次改动规则层、模板或文档后在 `skill/CHANGELOG.md` 顶部补条目（改动/升级/验证）；改能力/命令/注入/收尾协议同步修订 `prompts/06-反馈.md`；改规则文案/契约后运行 `tools/build_whatis.py` 重建标识页。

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

- 改规则层跑 `py -3 .agov/hook/selftest.py`（107/107）；文档回归 `py -3 .agov/docs/selftest_docs.py`（52/52）；文档库跑 `ai_doc.py check`（提交前 `dump`+`export`）；知识库跑 `check_knowledge.py --target . --strict`；失败不得声称完成。
- 验证档与停止条件真源为 `references/01`「验证分级与停止条件」：按风险分层，动代码前先定档，同档通过即停；失败先分产品缺陷/测试脚本/环境；交付说明声明检查覆盖范围与未覆盖项，交付可见性按声明面核对（API 200≠界面可见）；交付后默认视为验收通过；plan 被拒的自定义检查记 `blocked-check`。
- 收尾沉淀/挂起账本/回执真源为 `references/03`「任务收尾与知识沉淀」：遗留项/后续动作（含框架缺陷、blocked-check）发现即记：plan 用挂起账本 `pending.py add --kind proposed`，build 用 `ai_doc.py new --kind todo` 或 `promote-pending` 转正（`resolve --ref` 必填）；T 条目自解释、不复述 P 原文。
- 收尾回执四行：docs、knowledge、todo、审查/场景 有内容才写、全无则整块省略（不写空泛「无需沉淀」）；只列有内容项，plan 标待写入，未编号写主题、落盘回填，todo 涉及受保护路径/人工终端时列一条人工命令；指令块仅按需：有需人工终端执行的命令给「【需要你输入的指令】」代码块，没有就整块省略。
- 改回执/提交/计数/触发等跨文档协议：按 `references/03`「协议同步清单」同步，并跑 `py -3 tools/check_consistency.py`（`tools/ci.py` 已含，不通过不得提交）。
- 打包前 `py -3 tools/ci.py` 必须全过；产物核对 `assets/SNAPSHOT.txt` 与临时安装验证。

## 边界

- ✅ 可做：改 `.agov/docs`、`.agov/knowledge`、`skill/`、`tools/`、`docs/`、`evaluation/`；`.agov/hook` 只读（可准备补丁交人工终端），自举/升级走人工终端。
- ⚠️ 先问：改受保护路径的判定逻辑、改打包产物结构或闸门默认语义、跨模块重构；删除、发布等不可逆动作先确认。
- 🚫 不做：手改发布产物 `..\agent-governance-installer`；提交 `docs.db`、`.agov/state` 与本地数据。

## 提交

- 自动本地提交：任务/决策完成后自动 commit 作检查点；提交前跑最小确定性验证并确认 git status 不含密钥、docs.db、.agov/state、备份；失败不提交；受保护路径不纳入 agent 提交，由人工终端提交；回执 todo 行列一条人工命令。
- 推送：自动 commit 后直接 push（同一 build 授权轮内；当前分支无上游时先 `git push -u origin HEAD`）；推送失败不 force、不 rebase、不改 remote，回报未推送 commit 与原因；force、改 remote、整仓还原与发布仍由用户人工终端执行。

## 文档

- 真源为 `.agov/docs`，用 `ai_doc.py` 读写（编号只由 `new` 分配；新会话先 `--read-only brief`；plan 用 `--read-only`）；提交前 `dump`+`export`；`.agov/view/` 不入库可重建；删库用 `load --in .agov/docs/docs.dump.sql` 重建。
- 只读核对按工具设计宗旨先批量（多编号 `get`、多目标检索、摘要视图）减少模型往返、不写临时脚本；`search` 查文档，`--scope knowledge` 查知识库。

## 知识库

- 通用/可复用原则库在 `.agov/knowledge/<库名>/`；项目事实、决策、规范在 `.agov/docs/`，两者不混放；硬契约只引用 D/T 编号，不复制项目数值或协议字段。
- 使用前对照 `triggers.json`（仅提示，不强制拦截），命中读该库 `00-使用说明.md` 与 `00-索引.md` 并先列 3–8 条候选再读条目；无匹配明说依据；改条目同步索引；外部检索协议见 `.agov/knowledge/README.md`（`来源`/`检索日期` 不写入 `验证依据`）；子 agent 须传入命中库、入口与审查项。

## 未覆盖情形

- 规则未覆盖/有歧义/被拒：先停下提问或给方案，不得绕过或扩大授权；新需求先复述理解与边界一次，确认后再动手；问答工具确认≠授权；宿主默认模式不参与判定，以 hook 注入为准；改动先写结构判定（轻量改动用一句：根因→落点；触发新增/改字段、分支/档位/兜底、误拒漏拒、跨文件协议写完整：根因/影响面/落点与不重构理由/边界矩阵）；能从结构解决就整体重构（含可预见边界），不做逐条补救。
- 未触发 hook 的删除工具（如 Trae `DeleteFile`）与 WorkBuddy 未覆盖/异常场景不受保护：删除只走 Shell 点名具体文件（禁目录/通配/递归）；WorkBuddy 覆盖按 `.agov/hook/README.md`「宿主工具覆盖检查」探针，模板在受治理仓库脚本/解释器缺失时 `exit 2`，hook 未加载/宿主异常仍 fail-open。
