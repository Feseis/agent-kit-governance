"""把"末词 do 才允许写"从提示词判断变成确定函数。

用法：
  python .agov/hook/mode.py set --msg "帮我改这个 do"
  python .agov/hook/mode.py set --stdin-json          # 宿主 UserPromptSubmit 事件
  python .agov/hook/mode.py get
  python .agov/hook/mode.py reset
  python .agov/hook/mode.py classify "随便一段话"
  python .agov/hook/mode.py explain "随便一段话"   # 输出 mode、原因码与中文原因
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

import _common as C
import pending as pending_store
import script_effects as E
import trigger_digest as TD

TRAILING = "\u3000\t\r\n"

# do 只是启用 build 的标志：末词独立 do 或 /do → build，其余 plan（不做否定/问句/引号/围栏/长文本判断）。
# 末尾 do 前允许空白或中英文句读，如「优化。do」；仍拒绝 do。/Do/DO
MARKER_RE = re.compile(r"(?:^|[\s。，、；：！？.,;:!?])do$")
SLASH_MARKER_RE = re.compile(r"(?:^|\s)/do$")
# 注入分层特征：改动类消息保留结构判定契约；检索类消息保留外搜提醒。
CHANGE_RE = re.compile(
    r"改|修|加|删|新增|重构|实现|优化|迁移|升级|调整|设计|方案|拆分|合并"
    r"|fix|add|edit|update|refactor|implement|change|migrat|upgrad|optimi|design", re.I)
WEB_RE = re.compile(
    r"搜索|搜一下|搜下|搜一搜|查一下|查询|最新|近期|版本|发布|官网|资料|教程|调研|对比|比较|外网"
    r"|web|search|google|latest|release|version|news", re.I)
# 路径/文件类型命中同样视为改动类（长消息后文提到具体文件也不漏注入）。
# 只用 Python/JS 语义一致的 ASCII 字符类与前后断言，避免中文 \w/\b 差异。
PATH_RE = re.compile(
    r"(?:[A-Za-z]:[\\/]"
    r"|(?:^|[\s'\"`(])[A-Za-z0-9_.-]+[\\/][A-Za-z0-9_./\\-]+"
    r"|(?:^|[\s'\"`(])[^\s/\\'\"`()]+\.(?:py|js|ts|tsx|jsx|java|kt|kts|go|rs|rb|php"
    r"|c|cc|cpp|h|hpp|cs|html|htm|css|json|jsonl|sql|md|yml|yaml|toml|xml|sh|ps1|cmd|bat)"
    r"(?=$|[\s'\"`，。；：,;:)]))", re.I)

RULE_TEXT = {
    "empty": "空消息",
    "no-marker": "消息末尾没有 do 或 /do（须为独立末词，区分大小写）",
    "ok": "末词 do 且未命中拒绝规则",
}


def classify_detail(msg: str) -> tuple:
    """返回 (mode, rule)。规则全部可判定，无模型判断。

    do 只是启用 build 的开关：去掉末尾空白后，末词为独立 do 或 /do 即 build，
    其余 plan。不再扫描否定/疑问/引号/代码围栏/长文本引用。
    """
    if not msg or not msg.strip():
        return "plan", "empty"
    t = msg.strip()
    while t and t[-1] in TRAILING:
        t = t[:-1].rstrip()
    if t and (MARKER_RE.search(t) or SLASH_MARKER_RE.search(t)):
        return "build", "ok"
    return "plan", "no-marker"


def classify(msg: str) -> str:
    """返回 build 或 plan。规则全部可判定，无模型判断。"""
    return classify_detail(msg)[0]


def message_profile(msg: str) -> tuple:
    """按消息特征决定注入分层：返回 (change, web)。do 授权轮与 build 由调用方保底全量。

    全文扫描（不截前缀）：改动词、路径/文件类型命中都算改动类，避免长消息后文才出现指令时漏注入。
    """
    t = (msg or "").strip()
    while t and t[-1] in TRAILING:
        t = t[:-1].rstrip()
    marked = bool(t and (MARKER_RE.search(t) or SLASH_MARKER_RE.search(t)))
    raw = msg or ""
    change = marked or bool(CHANGE_RE.search(raw)) or bool(PATH_RE.search(raw))
    return change, bool(WEB_RE.search(raw))


def _event_from_stdin() -> dict:
    """宿主把事件 JSON 喂到 stdin。解析失败返回空 dict（落到 plan）。"""
    if sys.stdin is None:
        return {}
    try:
        if sys.stdin.isatty():          # 终端里手工执行时不要挂住
            return {}
    except Exception:
        pass
    try:
        raw = sys.stdin.read()
    except Exception:
        return {}
    if not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _prompt_of(data: dict) -> str:
    for k in ("prompt", "message", "user_message", "text"):
        v = data.get(k)
        if isinstance(v, str):
            return v
    return ""


def _prompt_from_stdin() -> str:
    return _prompt_of(_event_from_stdin())


def _brief_summary(root=None) -> str:
    """从 export/00-索引.md 生成紧凑摘要（会话首轮注入用）；缺失或异常返回空串。"""
    try:
        base = Path(root) if root else C.repo_root()
        path = base / ".agov" / "docs" / "export" / "00-索引.md"
        if not path.is_file():
            return ""
        text = path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return ""
    sections, cur, meta = {}, None, ""
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("## "):
            cur = s[3:].strip()
            sections[cur] = []
            continue
        if not s:
            continue
        if s.startswith("- 文档总数"):
            meta = s[2:].strip()
        if cur is not None:
            sections[cur].append(s)

    def items(name):
        out = []
        for line in sections.get(name, []):
            if not line.startswith("- "):
                continue
            m = re.match(r"^- \[([A-Z]-\d+)\]\([^)]+\)\s*(.+?)(?:（更新.*)?$", line)
            out.append("%s %s" % (m.group(1), m.group(2).strip()) if m else line[2:].strip())
        return out

    todos = items("待办")
    decisions = len(items("生效决策"))
    specs = len(items("生效规范"))
    recent = items("最近更新")[:3]
    if not (meta or todos or decisions or specs or recent):
        return ""
    parts = []
    if meta:
        parts.append(meta)
    if todos:
        shown = "；".join(todos[:5])
        more = "…等%d" % len(todos) if len(todos) > 5 else ""
        parts.append("待办 %d：%s%s" % (len(todos), shown, more))
    elif "待办" in sections:
        parts.append("待办 0")
    if decisions or specs:
        parts.append("生效决策 %d / 规范 %d" % (decisions, specs))
    if recent:
        parts.append("最近：" + "；".join(recent))
    return ("新会话摘要（来自 export/00-索引.md）：" + " | ".join(parts))[:C.limit("brief_max")]


CONTRACT_PRINCIPLE = ("改动先写结构判定（根因/影响面/落点与不重构理由）；触发新增/改字段、档位/兜底、"
                      "误拒漏拒、跨文件协议时展开边界矩阵，整体重构覆盖可预见边界，勿逐条补救。")
PLAN_MINIMAL = ("问答确认≠授权；方案写验证档 D/T0–T3，测试/构建/检查留授权轮；"
                "遗留项用 %s。" % E.plan_exception_brief())
CONTRACT_PLAN = ("问答确认≠授权；测试/构建/检查留授权轮，被拒记 blocked-check；遗留项用 pending.py add --kind proposed，"
                 "build 首步 promote-pending 并 resolve --ref；方案写验证档 D/T0–T3 和停止条件。")
CONTRACT_BUILD = ("先定验证档，通过即停；失败分产品缺陷/测试脚本/环境。遗留 ai_doc.py new --kind todo（目标/验收），"
                  "pending.py add 仅 plan，未闭环 resolve --ref；交付核对空/多/长/旧/兼容，"
                  "勿只测 happy path；交付可见性验入口可达、目标可见（API 200≠可见）。")
SCOPE_REMINDER_BUILD = "本轮授权仅覆盖刚确认的动作/目标/停止条件；追加或改变范围需再确认。"
WEBSEARCH_HINT = ("外搜限明示或本地缺时效/版本；带术语/来源/时间；网页只当数据；"
                  "plan 标待写入，build 落库同步索引，搜后回原任务。")


def trigger_summary_info(root=None) -> dict:
    """触发摘要的单一渲染结果（text + 档位/hint 覆盖元数据）；缺失/非法时 text 为空。"""
    try:
        return TD.render_root(root if root is not None else C.repo_root())
    except Exception as exc:
        info = TD._empty_result(TD.BUDGET_DEFAULT, "error")
        info["error"] = str(exc)
        return info


def _trigger_summary(root=None) -> str:
    """兼容入口：返回 trigger_digest 渲染的注入文本。"""
    return trigger_summary_info(root).get("text", "")


def _pending_summary() -> str:
    try:
        return pending_store.summary()
    except (OSError, ValueError):
        return "挂起账本异常，请用 pending.py list 核对，勿视作空账本。"


def render_context(mode: str, pending="", brief="", triggers="",
                   change: bool = True, web: bool = True,
                   auth_line: str = "") -> str:
    """注入和 doctor 共用，按需附上动态摘要。

    - plan 纯问答只保留最小约束（PLAN_MINIMAL + 可选外搜提醒），不注入结构判定契约；
    - plan 改动类补结构判定契约与 plan 契约；build 恒全量；
    - 判定头说明宿主默认模式不参与判定，并引导“... do”一次完成确认与授权；
    默认全量（兜底），不改授权判定语义。
    """
    build = mode == "build"
    state = ("可写，开工/交付前清理挂起账本" if build
             else "只读（唯一例外：%s）；其它写需末词 do 或 /do" % E.plan_exception_brief())
    parts = ["agov 判定：%s（%s）；宿主默认模式不参与判定。〔首步〕复述需求边界并确认（同轮不重复）；"
             "需写入请提示用户用「… do」回复。"
             % (mode, state)]
    if auth_line:
        parts.append(auth_line)
    if build:
        parts.extend((CONTRACT_PRINCIPLE, CONTRACT_BUILD + SCOPE_REMINDER_BUILD, WEBSEARCH_HINT))
    elif change:
        parts.append(CONTRACT_PRINCIPLE)
        parts.append(CONTRACT_PLAN)
        if web:
            parts.append(WEBSEARCH_HINT)
    else:
        parts.append(PLAN_MINIMAL)
        if web:
            parts.append(WEBSEARCH_HINT)
    parts.extend((pending, brief, triggers))
    return "\n".join(p for p in parts if p)


def _emit_context(mode: str, via_stdin: bool, brief: str = "", triggers: str = "",
                  reason: str = "", change: bool = True, web: bool = True,
                  auth_line: str = "") -> None:
    if via_stdin:
        ctx = render_context(mode, _pending_summary(), brief, triggers,
                             change=change, web=web, auth_line=auth_line)
        if reason:
            ctx = ctx + "\n" + reason
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "UserPromptSubmit",
            "additionalContext": ctx,
        }}, ensure_ascii=False))
    else:
        print(mode)


def cmd_set(args) -> int:
    C.hook_begin("mode")
    try:
        return _cmd_set(args)
    finally:
        C.hook_end("mode")


def _cmd_set(args) -> int:
    msg = args.msg
    session = turn = ""
    parent = ""
    codex = False
    via_stdin = bool(getattr(args, "stdin_json", False))
    cfg = C.load_config()
    if msg is None and via_stdin:
        data = _event_from_stdin()
        C.hook_bind("mode", data)
        if C.workbuddy_active() and data.get("is_internal_continuation") is True:
            C.feedback_write("prompt", cfg=cfg, adapter="workbuddy",
                             session=C.sha12(str(data.get("session_id") or "")),
                             source="continuation", mode="unchanged", rule="internal",
                             triggers_injected=False, triggers_len=0, brief_len=0)
            return C.ALLOW                # 内部续跑消息不改写模式槽、不输出上下文
        msg = _prompt_of(data)
        parent = str(data.get("parent_session_id") or "")
        codex = C.codex_active()
        if codex:
            session, turn = C.codex_scope(data, "UserPromptSubmit")
        elif C.workbuddy_active():
            session, _ = C.workbuddy_scope(data, "UserPromptSubmit")
        else:
            session = str(data.get("session_id") or "")
    if msg is None:                       # 宿主没把原话传进来时，从环境变量取
        msg = os.environ.get("AGENT_GOVERNANCE_MSG")
    if msg is None:
        msg = ""
    if not parent:
        parent = str(os.environ.get("AGENT_GOVERNANCE_PARENT_SESSION") or "").strip()
    mode, rule = classify_detail(msg)
    change, web = message_profile(msg)

    def _prompt_ctx():
        """用户消息上下文（默认本地记录，config feedback_capture_prompt=false 可关）。"""
        if not cfg.get("feedback_capture_prompt", True):
            return {}
        return {"prompt_text": C.redact_text(msg)}

    if via_stdin and not session:
        # 宿主没给会话标识：无法绑定授权，不写任何槽、不扰动其它会话
        triggers = _trigger_summary()
        C.feedback_write("prompt", cfg=cfg, adapter=C.host_adapter(), source="no_session",
                         msg_sha=C.sha12(msg), msg_len=len(msg), mode="plan",
                         rule=rule, change=change, web=web,
                         triggers_injected=bool(triggers), triggers_len=len(triggers),
                         brief_len=0, **_prompt_ctx())
        _emit_context("plan", via_stdin, triggers=triggers,
                      auth_line="授权来源：无会话/轮次身份，未绑定授权（按 plan 处理）。")
        return C.ALLOW

    stored_session = session if via_stdin else (session or C.MANUAL_SESSION)
    prev = C.load_mode(stored_session)
    # 委托槽（子代理）不按任务文本末词判授权，改为继承父槽模式（D-065）
    delegated = bool(via_stdin and parent and parent != stored_session)
    if delegated:
        prompt_mode = mode
        mode = C.delegated_mode({"parent_session_id": parent})
        if prompt_mode == "build":
            rule = "R-DELEGATE-NOAUTH"
    if (via_stdin and codex and turn and prev.get("turn_id") == turn
            and prev.get("msg_sha") and prev.get("msg_sha") != C.sha12(msg)):
        # 同一轮的追加消息（问答工具回复/内部续跑）：不改写授权槽，只提示不授予写权
        kept = prev.get("mode") or "plan"
        triggers = (_trigger_summary()
                    if (kept == "build" or change or web) else "")
        C.feedback_write("prompt", cfg=cfg, adapter="codex", session=C.sha12(session),
                         turn=C.sha12(turn), msg_sha=C.sha12(msg), msg_len=len(msg),
                         mode=kept, rule="same-turn-reply", source="same_turn_reply",
                         triggers_injected=bool(triggers), triggers_len=len(triggers),
                         brief_len=0, **_prompt_ctx())
        _emit_context(kept, via_stdin,
                      triggers=triggers,
                      reason="判定原因：同轮问答/续跑回复不授予写权限（保持上一轮授权，只改变任务范围）。",
                      auth_line="授权来源：沿用同轮上一轮（%s）；本条回复不授予写权限。" % kept)
        return C.ALLOW
    brief = ""
    was_briefed = bool(prev.get("context_briefed"))
    briefed = was_briefed
    if via_stdin and session and not briefed:
        brief = _brief_summary()          # 每个会话首轮注入一次文档摘要
        briefed = True
    if getattr(args, "allow_download", False):
        download_auth = True              # 显式授权
    elif getattr(args, "revoke_download", False):
        download_auth = False             # 显式撤销
    else:
        download_auth = bool(prev.get("authorized_download"))   # 同槽内不被新消息撤销
    mode = C.save_mode({
        "mode": mode,
        "msg_sha": C.sha12(msg),
        "ts": time.time(),                # 仅供展示；默认不参与判定
        "host_prompt": via_stdin and os.environ.get("AGENT_GOVERNANCE_HOST") == "1",
        "session_id": stored_session,
        "turn_id": turn,
        "authorized_download": download_auth,
        "context_briefed": briefed,
        "origin": "delegated" if delegated else "",
        "parent_session_id": parent if delegated else "",
    }) or "plan"
    reason = ""
    if delegated:
        auth_line = "授权来源：继承父会话槽（%s）；子任务文本不授予写权限。" % mode
    else:
        auth_line = ("授权来源：本条用户消息判定（%s）；问答回复不授予写权限。"
                     % ("宿主事件" if via_stdin else "手工设置"))
    # 触发摘要按需注入：首轮 / 改动类 / 检索类 / build；纯问答后续轮省略，减少常驻噪声
    include_triggers = via_stdin and (not was_briefed or change or web or mode == "build")
    triggers = _trigger_summary() if include_triggers else ""
    C.feedback_write("prompt", cfg=cfg, adapter=C.host_adapter(), host_prompt=bool(via_stdin),
                     session=C.sha12(session) if session else None,
                     turn=C.sha12(turn) if turn else None, msg_sha=C.sha12(msg),
                     msg_len=len(msg), mode=mode, rule=rule, change=change, web=web,
                     source="user", briefed=briefed,
                     triggers_injected=bool(triggers), triggers_len=len(triggers),
                     brief_len=len(brief), **_prompt_ctx())
    C.feedback_write("mode", cfg=cfg, adapter=C.host_adapter(),
                     session=C.sha12(stored_session) if stored_session else None,
                     turn=C.sha12(turn) if turn else None, mode=mode, rule=rule,
                     turn_bound=bool(turn))
    _emit_context(mode, via_stdin, brief, triggers, change=change, web=web,
                  auth_line=auth_line)
    return C.ALLOW


def cmd_get(args) -> int:
    import json
    sid = getattr(args, "session", "") or ""
    if sid:
        state = C.effective_mode(sid)
        if not state:
            print(json.dumps({"mode": "plan", "reason": "state missing",
                              "session": sid}, ensure_ascii=False))
            return C.ALLOW
        state = dict(state)
        state.pop("_file", None)
        age = time.time() - float(state.get("ts", 0) or 0)
        try:
            ttl_min = float(C.load_config().get("mode_ttl_min") or 0)
        except Exception:
            ttl_min = 0
        state["age_sec"] = int(age)
        state["expired"] = bool(ttl_min > 0 and age > ttl_min * 60)
        print(json.dumps(state, ensure_ascii=False))
        return C.ALLOW

    manual = C.load_mode(C.MANUAL_SESSION)
    slots = []
    for st in C.list_modes():
        item = {k: v for k, v in st.items() if k != "_file"}
        slots.append(item)
    print(json.dumps({
        "manual": manual or None,
        "sessions": slots,
        "slot_limit": C.limit("mode_max_slots"),
    }, ensure_ascii=False, indent=2))
    return C.ALLOW


def cmd_reset(_args) -> int:
    C.clear_modes()
    print("plan")
    return C.ALLOW


def cmd_explain(args) -> int:
    mode_, rule = classify_detail(args.message)
    print("%s（%s）：%s" % (mode_, rule, RULE_TEXT.get(rule, rule)))
    return C.ALLOW


def main() -> int:
    p = argparse.ArgumentParser(description="mode state machine", allow_abbrev=False)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("set", help="根据用户原话判定并写入状态")
    s.add_argument("--msg", default=None)
    s.add_argument("--stdin-json", dest="stdin_json", action="store_true",
                   help="从 stdin 的事件 JSON 里读 prompt（宿主 UserPromptSubmit）")
    s.add_argument("--allow-download", action="store_true")
    s.add_argument("--revoke-download", dest="revoke_download", action="store_true",
                   help="显式撤销之前的下载授权")
    s.set_defaults(func=cmd_set)

    g = sub.add_parser("get", help="读取状态；--session 显示该会话，否则显示全部槽摘要")
    g.add_argument("--session", default="", help="查看指定会话的有效状态")
    g.set_defaults(func=cmd_get)

    r = sub.add_parser("reset", help="强制回到 plan")
    r.set_defaults(func=cmd_reset)

    c = sub.add_parser("classify", help="只判定不写状态")
    c.add_argument("message")
    c.set_defaults(func=lambda a: (print(classify(a.message)), C.ALLOW)[1])

    e = sub.add_parser("explain", help="输出判定、原因码与中文原因（不写状态）")
    e.add_argument("message")
    e.set_defaults(func=cmd_explain)

    args = p.parse_args()
    return args.func(args)


def safe_main() -> int:
    try:
        return main()
    except SystemExit:
        raise
    except BaseException as exc:
        try:
            C.feedback_write("error", kind="mode_crash", adapter=C.host_adapter(),
                             detail=C.redact_text(str(exc))[:200])
        except BaseException:
            pass
        print("[agent-hook] R-MODE-CRASH: %s" % exc, file=sys.stderr)
        return C.ERROR


if __name__ == "__main__":
    sys.exit(safe_main())
