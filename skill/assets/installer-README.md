# agent-governance-installer

> 这是 **agent-governance** 的可安装分发包（不是业务项目仓库）。把整个目录复制到目标仓库根目录，双击 `install.cmd` 即可安装或升级 `.agov/` 治理层。

## 包定位

- 上游源仓库：`agent-governance`（唯一真源；本包由 `tools/package.py` 单向生成，**不要手改本目录任何文件**）。
- 下游目标：任意需要接入 agent 治理的项目仓库（`fall` 等只是独立目标之一，与本包互不自动同步）。
- 本目录自身不是业务代码仓库；安装后目标仓库只多出 `.agov/`、宿主接线与必要模板。

## 目录地图

| 路径 | 作用 | 是否进入目标仓库 |
|---|---|---|
| `install.cmd` | 双击安装入口（自动把包所在目录的上一级当目标仓库） | 否 |
| `README.md` / `AGENTS.md` | 本导航（人读 / AI 薄索引） | 否 |
| `SKILL.md` | 治理模型说明与使用入口 | 否 |
| `使用说明书.md` | 完整使用说明、细控命令与排障 | 否 |
| `feedback-prompt.md` | 下游反馈提示词（按 M-001 做只读回溯，向上游回传 A–G 反馈） | 否 |
| `references/` | 共享协议细则（安装、宿主接入、文档资产、排障验收等） | 否（目标仓库通过 `.agov/UPSTREAM.md` 引用） |
| `scripts/` | 安装、校验与知识库检查脚本 | 否 |
| `assets/.agov/` | 要装进目标仓库的 `.agov/` 内容（hook、docs 工具、knowledge 骨架） | 是 → `.agov/` |
| `assets/hooks/` | Trae / Codex / WorkBuddy / pi 宿主接线模板（pi 为项目级扩展 `.pi/extensions/agent-governance.ts`） | 写入宿主配置 |
| `assets/AGENTS.md.template`、`assets/UPSTREAM.md.template`、`assets/example-AGENTS.md`、`assets/gitignore.append` | 目标仓库的 `AGENTS.md` / `.agov/UPSTREAM.md` 模板与 `.gitignore` 追加项；安装时把 `AGENTS.md.template` 同时写入 `.agov/AGENTS.md.template` 作为只读工作流参考 | 按需生成/追加 |
| `assets/SNAPSHOT.txt` | 包内文件哈希清单（核对版本用） | 否 |
| `CHANGELOG.md` | 版本、改动与升级动作 | 是 → `.agov/CHANGELOG.md` |
| `what-is-agent-governance.html` | 对外标识页 | 否 |

## 安装 / 升级

**推荐：一条命令（`agov.pyz` 单文件安装器，GitHub Releases 附件）** —— 在目标仓库根目录执行，安装/升级自动判断：

```powershell
irm https://github.com/Feseis/agent-governance/releases/latest/download/agov.pyz -OutFile agov.pyz; py -3 agov.pyz
```

```bash
curl -fL -o agov.pyz https://github.com/Feseis/agent-governance/releases/latest/download/agov.pyz && python3 agov.pyz
```

升级就是重跑同一条命令（目标已有 `.agov` 时自动刷新 hook+docs，保留 knowledge/AGENTS.md/.gitignore）；安装器末尾会输出「【贴给 AI 的对齐指令】」，复制给目标项目的 AI 读 `.agov/CHANGELOG.md` 顶部条目完成对齐。

**备用：本目录方式**

1. 把整个 `agent-governance-installer/` 目录复制到目标仓库根目录（与 `AGENTS.md`、`.git/` 同级）。
2. 双击包内 `install.cmd`：自动复制 `.agov/`、刷新 `.agov/UPSTREAM.md`（含「给下游 AI：AGENTS.md 工作流对齐」待办与「本次更新」）与只读工作流参考 `.agov/AGENTS.md.template`、统一更新全宿主接线（Trae/Codex 仓库内 hooks、WorkBuddy 用户级 `settings.json`、pi 项目级 `.pi/extensions/agent-governance.ts`）、按需生成/追加 `AGENTS.md` 与 `.gitignore`，并跑规则自检。
3. 按输出提示重启宿主（或开新会话）使接线生效，并按安装器给出的 git 交接命令提交目标仓库改动。已有 `AGENTS.md` 的项目不改原文：**由下游 AI 阅读 `.agov/CHANGELOG.md` 顶部条目与 `.agov/UPSTREAM.md` 待办，对照 `.agov/AGENTS.md.template` 合并更新工作流口径**（保留项目自有内容）。

需要细控时可在包目录或目标仓库用命令行（先 `--dry-run` 看将改什么）：

```powershell
py -3 "<agent-governance-installer>\scripts\install.py" --target <目标仓库> --dry-run
py -3 "<agent-governance-installer>\scripts\install.py" --target <目标仓库>
```

升级：用新版 `agent-governance-installer/` 覆盖目标仓库里的旧包目录后，再双击 `install.cmd`。旧版 `agent/` 布局会自动迁移为 `.agov/`（保留自定义 knowledge、改写目标 `AGENTS.md` 旧路径、迁移旧状态目录、删除旧目录）。

回滚 / 卸载：目标仓库用 git 回退安装提交即可；宿主配置写入前会保留 `.bak-*` 备份；包目录本身可直接删除。

## 上下游边界与文件归属

- **上游**：`agent-governance` 源仓库。所有规则、脚本、模板、协议与文档在源仓库修改，`tools/ci.py` 通过后由 `tools/package.py` 单向重建本包；改本包内文件不会回流，重打包即被覆盖。
- **下游**：目标项目仓库（如 `fall`）。安装器只写包所在目录的上一级（目标仓库内 `.agov/`、`.trae/hooks.json`、`.codex/hooks.json`、`.pi/extensions/agent-governance.ts`、`AGENTS.md`、`.gitignore`）与 WorkBuddy 用户级 `settings.json`，不写上游源仓库，也不会自动复制或同步到其它目标项目。
- 完整共享协议看 `references/`（不随安装进目标仓库）；目标仓库的接入清单与文件归属见其 `.agov/UPSTREAM.md`。

## 校验

在包目录或目标仓库执行（`<包>` 为本目录）：

```powershell
py -3 "<包>\scripts\verify.py" --target <目标仓库>
py -3 "<包>\scripts\check_all.py" --target <目标仓库>
```

安装后也可在目标仓库跑 `py -3 .agov/hook/selftest.py` 与 `py -3 .agov/docs/selftest_docs.py`；校验脚本（`verify.py`、`check_knowledge.py`、`check_all.py` 及依赖）会随 install 复制到目标仓库 `.agov/scripts/`，安装包目录缺失时也能运行统一校验。
