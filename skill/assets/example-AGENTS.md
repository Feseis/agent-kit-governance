# AGENTS.md

> 薄索引：只放项目卡与路由；上游/下游边界与文件归属见 `.agov/UPSTREAM.md`，工作流参考 `.agov/AGENTS.md.template`（随安装刷新，不覆盖本文件，由下游 AI 对照更新），完整共享协议见上游安装包 `references/`（不随安装入仓库），运行期由 hook 每轮注入提醒。字符预算：软 6000 / 硬 8000（`verify.py` 检查，行数不设硬限）。

## 项目

支付回调服务：接收第三方回调、验签、落库、对账。

- 语言/工具链：Python 3.11 / 无构建工具
- 主入口：app/main.py
- 构建产物：无（容器部署）

## 命令

| 用途 | 命令 | 说明 |
|---|---|---|
| 编译 | `python -m compileall app` | 失败即停 |
| 测试 | `pytest -q` | 需先 `docker compose up -d db` |
| 运行 | `python -m app.main` | 端口 8080 |
| 规则层自测 | `python .agov/hook/selftest.py` | 改规则层后必跑 |
| 接线/审计 | `python .agov/hook/doctor.py` | 确认 hook 被宿主调用；`--stats`/`--denies` 审计 |
| 文档回归/校验 | `python .agov/docs/selftest_docs.py`；`ai_doc.py check` | 改文档工具或资产后必跑；`--verify` 人工终端/CI |
| 知识库校验 | `py -3 .agov/scripts/check_knowledge.py --target . --strict` | 改知识库条目/索引后必跑（校验脚本随安装复制到 `.agov/scripts/` 并随仓库入库，不依赖安装包目录；告警未豁免会失败） |
| 统一校验 | `py -3 .agov/scripts/check_all.py --target .` | 自动跑存在的编译/自测/文档/知识库/verify 与 `.agov/checks.json` 项目检查，缺项显式跳过；`--verify` 透传条目 verify（人工终端/CI 用）；E2E/浏览器冒烟标 `tier: manual`（人工/专项，`--include-manual` 才跑） |

## 模块

| 路径 | 职责 |
|---|---|
| `app/` | HTTP 入口、回调处理与对账任务 |
| `tests/` | 单元与集成测试；回调用例在 `tests/test_callback.py` |

## 非常规约定

- 回调验签必须走 `crypto.verify(body, sig)`，不允许各 handler 各写一遍。
- 金额一律 `Decimal`，禁止 float。
- 联网默认允许资料访问（HTTP 查询/API，plan/build 均可用），依赖安装/拉取仍需下载授权；`Agent` 等子代理默认放行并继承当前会话 plan/build 模式；受保护路径（`.agov/hook`、`.agov/state`）仍只读；上游升级由人工终端把安装包复制到仓库根后双击 `install.cmd`。
- 对外返回体统一走 `app.resp.ok/err`，禁止手拼 dict。
- 不改 agent-governance 框架本身（`.agov/hook/*`、`ai_doc.py`、`schema.sql` 等），只用上游同步版本；框架缺陷记 `.agov/docs` 待办，只读轮不能落盘时记挂起账本 `pending.py add`。

## 场景入口

> 触发 → 先读；触发要可判定（路径/模块/文件类型/动作）。库路由以 `.agov/knowledge/triggers.json` 为准（仅提示，不强制拦截）：命中读该库 `00-使用说明.md` 与 `00-索引.md`，先列 3–8 条候选再读条目；本表只写任务域，不逐库列路由。

| 触发 | 先读 |
|---|---|
| 改动回调验签、金额处理或对账逻辑 | `.agov/docs/export/` 相关规范；先 `ai_doc.py --read-only search 回调` |
| 改动对外协议或数据库迁移 | `.agov/docs` 对应规范条目：`ai_doc.py --read-only search 协议` |

## 代码风格

- 函数名小写加下划线，类名大驼峰；模块内私有函数以 `_` 开头。

```python
# ✅ 好：先转 Decimal，返回统一响应体
@handler.route("/callback")
def handle_callback(req):
    body = req.read()
    if not crypto.verify(body, req.headers["X-Signature"]):
        return app.resp.err("bad signature", 401)
    amount = Decimal(req.json["amount"])
    repo.save(body, amount)
    return app.resp.ok({"status": "ok"})
```

## 验证

- 改代码跑 `python -m compileall app`、`pytest -q`（改动回调逻辑跑 `pytest tests/test_callback.py`）；改文档资产跑 `ai_doc.py check`；失败不得声称完成。无自动化测试写「无自动化测试」并记待办补最小入口。
- 验证档与停止条件：完整协议见上游 references/01「验证分级与停止条件」（按风险分层；D 仅文档/知识库校验，T0–T3 逐级加码；同档通过即停；失败分产品缺陷/测试脚本/环境；不因代码看似质量高降档）；交付说明须声明检查覆盖范围与未覆盖项，交付可见性按声明面核对（API 200/后端校验≠界面可见）；交付后默认视为验收通过。
- 收尾/挂起账本见上游 references/03：遗留项/后续动作（含 blocked-check）发现即记，plan 用挂起账本 `pending.py add --kind proposed`，build 用 `ai_doc.py new --kind todo` 或 `promote-pending` 转正（`resolve --ref` 必填）；pending 只留本轮未闭环项；T 条目自解释、不复述 P 原文；无则写「无」，plan 写「待写入」（需 do 授权）。
- 收尾回执四行：按上游 references/03「回执格式」写（docs、knowledge、todo、审查/场景，有内容才写、只列有内容项，全无则整块省略，不写空泛「无需沉淀」）；plan 只读标待写入，未建章节/编号写主题、落盘后回填，todo 行涉及受保护路径/人工终端时列一条人工命令，命中写库与候选；指令块仅按需：有需用户复制到人工终端执行的命令时给「【需要你输入的指令】」代码块，没有就整块省略。

## 边界

- ✅ 可做：改 `app/` 业务代码与 `tests/` 测试。
- ⚠️ 先问：改 `pyproject.toml`/依赖、改数据库表结构或迁移、改对外回调协议、改 `.agov/docs` 结构、批量重构；删除、发布等不可逆动作先确认再执行。
- 🚫 不做：手改生成物或构建目录 `dist/`；提交密钥与本地数据库。
- 受保护路径（`.agov/hook`、`.agov/state`）与上游组件升级一律走人工终端：安装/升级用打包产物 `scripts/` 目录里的 `install.py`（`--only hook|knowledge` 或全量），agent 不直接改；源仓库自举同理（改 `.agov/hook` 由人工终端应用补丁或人工编辑）。

## 提交

- 自动本地提交：任务/决策完成后自动 commit 作检查点；提交前跑最小确定性验证（无可跑验证须写明未验证）并确认 git status 不含密钥、docs.db、.agov/state、备份，且运行中的服务/编辑器未写本地库（`-wal`/`-shm`）；失败不提交；收尾在同一授权轮内完成；受保护路径不纳入 agent 提交（门禁拦截 `R-GIT-PROTECTED`），由人工终端按 install.py 输出命令提交，回执 todo 行列一条人工待办命令。
- 推送：自动 commit 后直接 push（同一 build 授权轮内；当前分支无上游时先 `git push -u origin HEAD`）；推送失败不 force、不 rebase、不改 remote，回报未推送 commit 与原因；force、改 remote、整仓还原与发布仍由用户人工终端执行。

## 文档

- 真源为 `.agov/docs`，用 `ai_doc.py` 读写（编号只由 `new` 分配、禁手写；新会话先 `--read-only brief`；plan 用 `--read-only`）；提交前 `dump`+`export`；`.agov/view/` 不入库（可 `export --view --out .agov/view` 重建），删库后 `load --in .agov/docs/docs.dump.sql` 重建。
- 只读核对按工具设计宗旨先批量（多编号 `get`、多目标检索、摘要视图）减少模型往返、不写临时脚本；`search` 查文档，`--scope knowledge` 查知识库。

## 知识库

- 可复用原则库在 `.agov/knowledge/<库名>/`，项目事实/决策/规范在 `.agov/docs/`，两者不混放。
- 使用前对照 `.agov/knowledge/triggers.json`（仅提示，不强制拦截），命中读该库 `00-使用说明.md` 与 `00-索引.md` 并先列 3–8 条候选，不通读全量；无匹配明说依据；改条目同步 `00-索引.md`；外部检索入库协议见 `.agov/knowledge/README.md`（外部来源记 `来源` 与 `检索日期`，不写入 `验证依据`）。

## 未覆盖情形

- 规则未覆盖/有歧义/被拒：先停下提问或给方案，不得绕过或扩大授权；新需求先复述理解与边界一次（同轮不重复），确认后再动手；问答工具确认≠授权；宿主默认模式（如 Default mode）不参与判定，以 hook 注入为准；改动先写结构判定（轻量改动用一句：根因→落点；触发新增/改字段、分支/档位/兜底、误拒漏拒、跨文件协议时写完整：根因/影响面/落点与不重构理由/边界矩阵）；能从结构解决就整体重构（含可预见边界），不做逐条补救。
- 未触发 hook 的删除工具不受保护：删除只走 Shell 点名具体文件（禁目录/通配/递归）。
