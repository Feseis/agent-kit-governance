# UPSTREAM.md（agent-governance 接入说明）

> 本文件由安装包 `scripts/install.py` 自动生成与刷新，请勿手改；重装或升级会覆盖。

## 上游与下游

- **上游**：agent-governance 源仓库及其单向打包产物 `agent-governance-installer`（框架、协议与模板的真源）。
- **下游**：当前接入仓库（本仓库）。
- 发布单向：上游源仓库 → `tools/package.py` → `agent-governance-installer` → `scripts/install.py` → 本仓库 `.agov/`；不反向同步，不手改上游产物。

## 接入记录

- 来源包：`../agent-governance-installer`（打包产物，安装时按目标仓库自动回填相对路径；移动安装包后重装刷新或手工替换）
- 来源版本（产物 CHANGELOG 顶部日期）：2026-12-27
- 本次更新：2026-12-26 → 2026-12-27（读 `.agov/CHANGELOG.md` 顶部条目完成对齐）
- 规则自检基线：107/107
- 产物指纹：assets/SNAPSHOT.txt sha256=52730dcb00cf
- 说明：本页记录最近使用的来源包。组件来源、实际摘要与结果见 `.agov/INSTALLATION.json`，可用目标仓库 `.agov/scripts/verify.py --target . --inventory`（安装包目录缺失时也可运行）复核。宿主接线定义变更后由人工重新核对信任。

## 给下游 AI：AGENTS.md 工作流对齐

> 安装器不覆盖项目自有的 `AGENTS.md`；工作流口径以只读参考 `.agov/AGENTS.md.template`（上游 `AGENTS.md.template`，随安装/升级刷新）为准。**由下游 AI 阅读参考并更新 `AGENTS.md`，不靠人手工合并。**

已对齐，无需处理（新装按最新模板生成；若手工改过 AGENTS.md，升级后以 `.agov/AGENTS.md.template` 为准复查）。

## 文件归属

| 归属 | 内容 | 规则 |
|---|---|---|
| 上游框架（只读同步） | `.agov/hook/*`、`.agov/docs/` 框架文件（`ai_doc.py`、`retrieval.py`、`status_model.py`、`schema.sql`、`selftest_docs.py`、`view_template.html`、`preview_template.html`）、`.agov/scripts/`（`verify.py`、`check_knowledge.py`、`check_all.py`、`_paths.py`、`_installation.py`，随安装复制并随仓库入库）、`.agov/knowledge/README.md`、`.agov/knowledge/_template/`、`.agov/CHANGELOG.md`、`.agov/UPSTREAM.md`（本文件）、`.agov/AGENTS.md.template`（AGENTS.md 工作流参考） | 下游不手改；升级由安装包 `scripts/install.py` 覆盖同步；`.agov/hook` 属受保护路径，须在人工终端执行 |
| 安装器维护 | `.trae/hooks.json`、`.codex/hooks.json`、WorkBuddy 用户级 `settings.json`（仓库外）、`.gitignore` 追加项、`.agov/INSTALLATION.json` | 原位合并，保留自定义 hook、其它设置键与项目自己的行；安装清单由安装器写入 |
| 项目自有 | `AGENTS.md`（下游维护，工作流口径对照 `.agov/AGENTS.md.template` 由下游 AI 合并更新，不整篇覆盖）、`.agov/docs` 数据（`docs.db`、`docs.dump.sql`、`export/`、`.agov/view/` 本地预览默认不入库可重建）、`.agov/knowledge/<库名>/`、`.agov/knowledge/triggers.json`、业务代码 | 下游维护；文档数据经 `.agov/docs/ai_doc.py` 读写 |
| 仅上游持有（不入仓库） | `references/`、`使用说明书.md`、安装包内 `scripts/*.py`（其中校验脚本随 install 复制到 `.agov/scripts/` 入库）、`prompts/`、`tools/`、`evaluation/` | 在本机安装包目录查看 |

## 升级与反馈

- 升级命令（推荐单文件安装器：把 GitHub Release 附件 `agov.pyz` 放到任意位置，在仓库根执行 `py -3 agov.pyz`，已有 `.agov` 时自动升级；以下为来源包方式，`../agent-governance-installer` 为安装包目录，安装时已自动回填相对路径，移动后重装刷新或手工替换；勿写本机绝对路径；升级与源仓库自举涉及受保护路径须在人工终端执行）：
  - 全量安装/升级：`py -3 "../agent-governance-installer/scripts/install.py" --target <repo>`
  - 只升级组件：`py -3 "../agent-governance-installer/scripts/install.py" --target <repo> --only hook --force --host none`
- 升级后必做：由下游 AI 读 `.agov/CHANGELOG.md` 顶部条目（本次更新）与 `.agov/UPSTREAM.md`「给下游 AI」，按「升级」动作对齐 `AGENTS.md` 与本仓库配置。
- 验收：`py -3 .agov/hook/selftest.py`、`py -3 .agov/docs/selftest_docs.py`、`py -3 .agov/docs/ai_doc.py check`、`py -3 .agov/scripts/verify.py --target .`
- 恢复未完成的安装：在人工终端按相同来源和参数重试，或执行 `py -3 "../agent-governance-installer/scripts/install.py" --target . --rollback`。
- 反馈：下游不直接改上游；按上游包 `prompts/06-反馈.md` 收集证据并经用户转发给上游，或用 `py -3 .agov/hook/pending.py add --kind defect --text "..."` 登记框架缺陷。

## 相关文档

- 完整共享协议：上游安装包 `references/01-模型与边界.md`、`references/03-文档资产.md`（不随安装入仓库）。
- AGENTS.md 工作流参考：`.agov/AGENTS.md.template`（随安装刷新；项目自有 `AGENTS.md` 不被覆盖，由下游 AI 对照更新）。
- 本仓库入口：`AGENTS.md`；版本变更：`.agov/CHANGELOG.md`。
