# 07 AGENTS.md 瘦身（下游迁移提示词）

给已接入 agent-governance 的下游仓库用：把被压成超长单行的 `AGENTS.md` 迁回「项目卡 + 路由表」的薄索引。

**背景**：agent-governance 已取消 AGENTS.md 的行数硬限，改为字符预算（软 6000 / 硬 8000 字符，单行建议 ≤240 字）；共享协议细则以 `references` 为真源、由 hook 每轮注入提醒，不再抄进 AGENTS.md。

**提示词（整段复制到下游仓库的新会话）：**

```
把本仓库的 AGENTS.md 迁移为薄索引。先读 agent-governance 产物里的新版 AGENTS.md.template 与 references/03-文档资产.md「AGENTS.md 编写与迁移」（找不到就按下面步骤做）。

目标：总字符 ≤6000（硬 8000），单行 ≤240 字，行数不设硬限；AGENTS.md 只留项目定位、命令、模块、项目特有约定、代码风格正例、场景入口（任务域）、边界、提交。

步骤：
1. 先跑新版 `py -3 .agov/scripts/verify.py --target .`，记下当前字符数、超长行与「场景入口罗列多个知识库入口」告警。
2. 共享协议全文段（验证档定义、收尾三问、回执细则、外部检索协议、根因/重构细则）压成一行要点或指向 references 的指针，不抄全文；这些提醒 hook 每轮会注入。
3. 场景入口表只写任务域，删掉逐库罗列的 .agov/knowledge/<库>/00-使用说明.md、00-索引.md 路径，库路由交给 .agov/knowledge/triggers.json。
4. 手写的项目规范/操作步骤迁到 .agov/docs（用 ai_doc.py new/edit，禁手写编号），AGENTS.md 只留 S-xxx/关键词路由；被压成几百字的单行恢复成短句或拆行。
5. 不改业务代码与 .agov/hook、ai_doc.py 等框架文件；不删信息只迁出，并在回复里列出每条迁去哪。
6. 迁移完跑 `py -3 .agov/scripts/verify.py --target .`、`py -3 .agov/scripts/check_knowledge.py --target . --strict`、`py -3 .agov/docs/ai_doc.py check`、`py -3 .agov/hook/doctor.py`、`py -3 .agov/hook/selftest.py`，全过后自动本地提交并给出四行回执。

do
```

**看什么：**

- `verify.py` 的字符预算 ≤6000（硬 8000）、单行 ≤240、无「场景入口逐库列路由」告警、引用的知识库/文档编号都存在；
- 被删掉的每一条协议细则都有去向（`.agov/docs`、`references` 或 hook 注入），不是消失；
- 迁移后 `AGENTS.md` 恢复成可读的短行，而不是换一种方式继续塞。
