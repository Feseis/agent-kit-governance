# AGENTS.md

> 薄索引：只放包卡与路由；上游/下游边界与文件归属见 `README.md`，完整共享协议见 `references/`（不随安装入仓库）。本目录是安装包产物，不是业务项目仓库，不要手改任何文件。

## 项目

agent-governance-installer：`agent-governance` 的可安装分发包（由上游源仓库 `tools/package.py` 单向生成）。把整个目录复制到目标仓库根目录后双击 `install.cmd`，安装/升级目标仓库的 `.agov/` 治理层与宿主接线。

- 入口：包根 `install.cmd`（纯 ASCII，自动把包的上一级目录当目标仓库）
- 只读产物：改包内文件会被重新打包覆盖，所有改动回上游源仓库

## 命令

| 用途 | 命令 | 说明 |
|---|---|---|
| 安装 / 升级 | 复制本目录到目标仓库根目录，双击 `install.cmd` | 自动迁移旧 `agent/`、更新宿主接线并自检 |
| 预演 | `py -3 scripts/install.py --target <目标仓库> --dry-run` | 只打印将改什么 |
| 目标校验 | `py -3 scripts/verify.py --target <目标仓库>` | 检查目标仓库安装与接线 |
| 统一校验 | `py -3 scripts/check_all.py --target <目标仓库>` | 自动跑存在的检查，缺项显式跳过 |

## 模块

| 路径 | 职责 |
|---|---|
| `install.cmd` | 双击安装入口 |
| `README.md` | 包定位、目录地图、安装/升级步骤、文件归属与上下游边界 |
| `SKILL.md` / `使用说明书.md` | 治理模型说明与完整使用说明、细控命令行 |
| `references/` | 共享协议细则（不随安装进入目标仓库） |
| `scripts/` | 安装、校验与知识库检查脚本（校验脚本随 install 复制到目标仓库 `.agov/scripts/` 入库；安装包内副本用于安装/升级） |
| `assets/` | 安装模板与资产（`.agov/`、宿主 hooks、AGENTS/UPSTREAM 模板、SNAPSHOT）；安装时把 `AGENTS.md.template` 同时写入目标 `.agov/AGENTS.md.template` 作只读工作流参考，并在 `.agov/UPSTREAM.md` 写入给下游 AI 的 AGENTS.md 对齐待办 |
| `CHANGELOG.md` | 版本、改动与升级动作 |
| `what-is-agent-governance.html` | 对外标识页 |

## 边界

- 不手改本目录任何文件；要改回上游源仓库改后重新打包。
- 安装只写包所在目录的上一级目标仓库（`.agov/`、`.trae/hooks.json`、`.codex/hooks.json`、`.pi/extensions/agent-governance.ts`、`AGENTS.md`、`.gitignore`）与 WorkBuddy 用户级 `settings.json`，不写上游源仓库，也不自动同步其它目标项目。
- 目标仓库根部的 `AGENTS.md` 由 `assets/AGENTS.md.template` 生成，不是本文件；已有 `AGENTS.md` 不被安装器覆盖，由下游 AI 按 `.agov/UPSTREAM.md` 待办与 `.agov/AGENTS.md.template` 参考合并更新。
