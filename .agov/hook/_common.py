""".agov/hook 各脚本共用的基础能力。

只用标准库。所有脚本通过 `import _common as C` 使用。
退出码约定：0 放行 / 2 拒绝或出错（宿主只把 2 当作阻塞）。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
from contextlib import contextmanager
from pathlib import Path

ALLOW = 0
DENY = 2
ERROR = 2          # 不能是 1：Claude Code 里 1 是非阻塞错误，工具照跑

MODE_NAME = "mode.json"      # 旧单槽状态，只用于兼容清理，不再读取
MODES_DIR = "modes"          # 每会话一槽：manual.json + s-<hash>.json
MANUAL_SESSION = "*"
MODE_RETENTION_DAYS = 30     # 休眠会话槽保留天数
CONFIG_NAME = "config.json"
AUDIT_NAME = "audit.jsonl"
PROCS_NAME = "procs.json"
STATE_ENV = "AGENT_GOVERNANCE_STATE"

# 限制单一真源（T-047）：各模块上限统一引用这里；均允许 config.json 的
# limits.<key> 以正数覆盖，非数字/非正数回退默认。
LIMITS = {
    "cmd_audit_max": 200,
    "reason_audit_max": 300,
    "reason_hint_max": 500,
    "feedback_cmd_max": 4000,
    "brief_max": 400,
    "pending_max_open": 100,
    "pending_max_text": 2000,
    "pending_max_target": 300,
    "mode_max_slots": 100,
    "audit_max_bytes": 2 * 1024 * 1024,
    "max_code": 12000,
    "sql_max": 4000,
    "sql_limit_max": 1000,
    "sql_default_limit": 100,
    "approval_result_max": 40,
    "cmd_digest_max": 120,
    "error_detail_max": 200,
    "agents_max_chars": 8000,
    "hook_timeout_ms": 30000,
    "knowledge_max_range_span": 1000,
}

DEFAULT_CONFIG = {
    "mode_ttl_min": 0,        # 0 = 不做时间过期；>0 才启用绝对上限（可选兜底）
    "allow_network": False,
    "protected_paths": [".git", ".agov/hook", ".agov/state"],
    "proc_nopid_stale_hours": 2,   # 无 pid 进程登记超过该时长视为 stale（默认忽略）
    "proc_retention_days": 30,     # exited/stale 记录保留天数，超过后保存时清理
    # 自反馈事件流（本地、静默、可关）：默认记录脱敏摘要与用户消息上下文
    "feedback_enabled": True,
    "feedback_retention_days": 30,
    "feedback_max_mb": 20,
    "feedback_capture_cmd": True,
    "feedback_capture_prompt": True,   # 用户消息全文（本地状态目录，脱敏，不入库）
    # 人工终端维护的只读工具扩展白名单（插件/咨询类）；plan 下放行并记审计
    "readonly_tools": [],
    # 兼容保留：委托类（Agent/DeferExecuteTool/SendMessage）现默认放行并继承会话模式，
    # 该配置不再参与判定（旧配置字段保留避免升级报错）
    "delegate_readonly_adapters": [],
    # 限制覆盖（limits 键对应 _common.LIMITS 的 key；非法值回退默认）
    "limits": {},
}

# ---------------------------------------------------------------- 路径与状态

def repo_root() -> Path:
    """.agov/hook/_common.py -> .agov/hook -> agent -> <repo root>"""
    return Path(__file__).resolve().parents[2]


def governed_root(cwd: str = None) -> Path:
    """从 cwd 向上找含 .agov/hook/gate.py 的受治理仓库根；找不到回退本 hook 的仓库根。

    用于下游仓库场景（命令已 cd 到另一个已装治理的仓库）：build/ 白名单与下游
    ai_doc.py 身份判定都按“那段命令自己的仓库根”算，而不是本 hook 所在仓库。
    """
    start = Path(cwd) if cwd else repo_root()
    try:
        cur = start.expanduser().resolve()
    except OSError:
        return repo_root()
    for cand in [cur, *cur.parents]:
        if (cand / ".agov" / "hook" / "gate.py").is_file():
            return cand
    return repo_root()


def _git_state_dir(root: Path):
    """优先放进 git 目录：不进版本库，且每个 worktree 各自独立。"""
    dot = root / ".git"
    if dot.is_dir():
        return dot / "agent-governance"
    if dot.is_file():
        try:
            line = dot.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            return None
        if line.lower().startswith("gitdir:"):
            p = Path(line.split(":", 1)[1].strip())
            return (p if p.is_absolute() else root / p) / "agent-governance"
    return None


def state_location(root=None) -> tuple:
    """同一工作区的状态路径及来源，诊断只读取而不创建。"""
    root = Path(root or repo_root()).resolve()
    configured = os.environ.get(STATE_ENV)
    if configured:
        path = Path(configured)
        return (path if path.is_absolute() else root / path).resolve(), "environment"
    git_path = _git_state_dir(root)
    if git_path is not None:
        return git_path.resolve(), "git"
    if (root / ".git").is_file():
        raise OSError("无法读取工作树的 gitdir")
    return root / ".agov" / "state", "repository"


def state_dir(create: bool = True) -> Path:
    path, _source = state_location()
    if create:
        path.mkdir(parents=True, exist_ok=True)
    return path


def event_id(event, field):
    value = event.get(field)
    return value if isinstance(value, str) and value.strip() and len(value) <= 512 else ""


def host_adapter():
    """当前宿主适配器：manual（非宿主）/ codex / workbuddy / trae / pi / legacy（未声明或未知）。"""
    if os.environ.get("AGENT_GOVERNANCE_HOST") != "1":
        return "manual"
    adapter = os.environ.get("AGENT_GOVERNANCE_ADAPTER")
    if adapter in ("codex", "workbuddy", "trae", "pi"):
        return adapter
    return "legacy"


def codex_active():
    return host_adapter() == "codex"


def workbuddy_active():
    return host_adapter() == "workbuddy"


def codex_scope(event, expected):
    """身份字段从对应的宿主事件读取，空身份降级为 plan。"""
    if event_id(event, "hook_event_name") != expected:
        return "", ""
    sid, turn = event_id(event, "session_id"), event_id(event, "turn_id")
    return ("codex:" + sid, turn) if sid and turn else ("", "")


def workbuddy_scope(event, expected):
    """WorkBuddy 事件没有 turn_id：只绑定会话，空会话或事件名不符降级 plan。"""
    if event_id(event, "hook_event_name") != expected:
        return "", ""
    sid = event_id(event, "session_id")
    return ("workbuddy:" + sid, "") if sid else ("", "")


def event_metadata(event, phase):
    kind = host_adapter()
    sid = event_id(event, "session_id")
    turn = event_id(event, "turn_id")
    tool = event_id(event, "tool_use_id") or event_id(event, "call_id")
    permission = event_id(event, "permission_mode")
    agent_id = event_id(event, "agent_id")
    agent_type = event_id(event, "agent_type")
    hook_event = event_id(event, "hook_event_name") or event_id(event, "hook_event")
    parent = event_id(event, "parent_session_id")
    known_permissions = {"default", "acceptEdits", "plan", "dontAsk", "bypassPermissions"}
    # 各宿主的调用标识：字段缺失时 call 保持空（不猜测、不误报）。
    linked = ((kind == "codex" and sid and turn and tool) or
              (kind in ("workbuddy", "trae", "pi") and sid and tool))
    return {"version": 1, "adapter": kind, "phase": phase,
            "turn": sha12(turn) if turn else None,
            "call": sha12(json.dumps([sid, turn, tool])) if linked else None,
            "linked": bool(linked),
            "session": sha12(sid) if sid else None,
            "session_id": sid or None,
            "tool_use_id": tool if tool else None,
            "agent_id": agent_id or None,
            "agent_type": agent_type or None,
            "hook_event": hook_event or None,
            "parent_session": sha12(parent) if parent else None,
            "permission_mode": permission if permission in known_permissions else None,
            "python": sys.executable, "python_version": list(sys.version_info[:3]),
            "state_source": state_location()[1]}


def load_json(path: Path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return default


def save_json(path: Path, data) -> None:
    """原子写：先写同目录临时文件再替换，避免并发读到半截 JSON。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp.%d" % os.getpid())
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    cfg.update(load_json(state_dir(create=False) / CONFIG_NAME, {}) or {})
    return cfg


def _coerce_limit(value):
    """正数覆盖值归一为 int；非数字/非正数/布尔/非整数返回 None（回退默认）。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")) or not value.is_integer():
            return None
        value = int(value)
    return value if value > 0 else None


def limit(name: str, cfg: dict = None) -> int:
    """返回生效限制：LIMITS 默认值 + config.json 的 limits.<name> 合法覆盖。"""
    if name not in LIMITS:
        raise KeyError("未知限制：%s" % name)
    if cfg is None:
        try:
            cfg = load_config()
        except Exception:
            cfg = {}
    overrides = cfg.get("limits") if isinstance(cfg, dict) else None
    if isinstance(overrides, dict):
        value = _coerce_limit(overrides.get(name))
        if value is not None:
            return value
    return LIMITS[name]


MODE_MAX_SLOTS = limit("mode_max_slots")
AUDIT_MAX_BYTES = limit("audit_max_bytes")


# ---------------------------------------------------------------- 模式状态（按会话分槽）

def _mode_slot_name(session_id: str) -> str:
    if session_id == MANUAL_SESSION:
        return "manual"
    return "s-" + hashlib.sha256(session_id.encode("utf-8")).hexdigest()[:24]


def mode_path(session_id: str) -> Path:
    return state_dir(create=False) / MODES_DIR / (_mode_slot_name(session_id) + ".json")


def load_mode(session_id: str = MANUAL_SESSION) -> dict:
    """读单个槽；默认读 manual 通配槽。空 session 返回 {}。"""
    if not session_id:
        return {}
    data = load_json(mode_path(session_id), {})
    return data if isinstance(data, dict) else {}


def save_mode(data: dict, session_id: str = None):
    """按 data['session_id'] 写对应槽；空会话不落盘，写完做有界清理。"""
    sid = str((data.get("session_id") if session_id is None else session_id) or "")
    if not sid:
        return
    path = mode_path(sid)
    path.parent.mkdir(parents=True, exist_ok=True)
    with file_lock(path.parent / ".write.lock"):
        previous = load_mode(sid)
        if data.get("turn_id") and previous.get("turn_id") == data["turn_id"] and (
                previous.get("msg_sha") != data.get("msg_sha") or previous.get("conflict")):
            data = {**data, "mode": "plan", "conflict": True}
        save_json(path, data)
        prune_modes(keep=path)
    return data.get("mode", "plan")


def delegated_mode(state: dict, _depth: int = 0) -> str:
    """委托槽实时跟随父槽：父槽 build 才 build；缺父/父 plan/循环一律 plan。"""
    if _depth > 4 or not isinstance(state, dict):
        return "plan"
    parent = str(state.get("parent_session_id") or "")
    if not parent:
        return "plan"
    pst = load_mode(parent)
    if not pst:
        return "plan"
    if pst.get("origin") == "delegated":
        return delegated_mode(pst, _depth + 1)
    return "build" if pst.get("mode") == "build" else "plan"


def effective_slot(session_id: str = "") -> tuple:
    """本会话槽 vs manual 槽的选择与来源单一真源：返回 (state, source)。

    source 取 slot / manual / none；同 ts 会话槽优先；ts 异常按会话槽处理。
    """
    manual = load_mode(MANUAL_SESSION)
    sess = load_mode(session_id) if session_id and session_id != MANUAL_SESSION else {}
    if sess.get("origin") == "delegated":       # 委托槽不能自授权，实时跟随父槽
        sess = dict(sess, mode=delegated_mode(sess))
    if not sess:
        return (manual, "manual") if manual else ({}, "none")
    if not manual:
        return sess, "slot"
    try:
        if float(sess.get("ts") or 0) >= float(manual.get("ts") or 0):
            return sess, "slot"
        return manual, "manual"
    except Exception:
        return sess, "slot"


def effective_mode(session_id: str = "") -> dict:
    """本会话槽 vs manual 槽，取 ts 较新者；同 ts 会话槽优先。事件无会话只看 manual。"""
    return effective_slot(session_id)[0]


def download_allowed(session_id: str = "") -> bool:
    """下载授权按槽检查：本会话槽或 manual 槽，且槽内绑定与事件会话一致。"""
    for sid in (session_id, MANUAL_SESSION):
        if not sid:
            continue
        st = load_mode(sid)
        if not st.get("authorized_download"):
            continue
        bound = str(st.get("session_id") or "")
        if bound == MANUAL_SESSION:
            return True
        if bound and session_id and bound == session_id:
            return True
    return False


def list_modes() -> list:
    """列出全部会话槽（不含 manual），按 ts 倒序。"""
    d = state_dir(create=False) / MODES_DIR
    out = []
    if not d.is_dir():
        return out
    for f in d.glob("*.json"):
        if f.name == "manual.json":
            continue
        st = load_json(f, {})
        if not isinstance(st, dict) or not st:
            continue
        item = dict(st)
        item["_file"] = f.name
        out.append(item)
    out.sort(key=lambda s: float(s.get("ts") or 0), reverse=True)
    return out


def prune_modes(keep: Path = None) -> None:
    """清理休眠/超限会话槽与残留临时文件；绝不删 keep 与 manual。"""
    d = state_dir(create=False) / MODES_DIR
    if not d.is_dir():
        return
    now = time.time()
    keep_name = Path(keep).name if keep else ""
    slots = []
    for f in d.iterdir():
        if not f.is_file():
            continue
        name = f.name
        if ".tmp." in name:
            try:
                if now - f.stat().st_mtime > 3600:
                    f.unlink()
            except OSError:
                pass
            continue
        if f.suffix != ".json" or name in (keep_name, "manual.json"):
            continue
        try:
            mtime = f.stat().st_mtime
        except OSError:
            continue
        if now - mtime > MODE_RETENTION_DAYS * 86400:
            try:
                f.unlink()
            except OSError:
                pass
            continue
        st = load_json(f, {}) or {}
        slots.append((float(st.get("ts") or mtime), f))
    slot_limit = limit("mode_max_slots") - (1 if keep_name else 0)
    excess = len(slots) - slot_limit
    if excess > 0:
        slots.sort(key=lambda x: x[0])
        for _, f in slots[:excess]:
            try:
                f.unlink()
            except OSError:
                pass


def clear_modes() -> None:
    """清空全部模式状态（人工 reset 用），含旧格式 mode.json。"""
    d = state_dir(create=False) / MODES_DIR
    if d.is_dir():
        for f in d.iterdir():
            if f.is_file():
                try:
                    f.unlink()
                except OSError:
                    pass
    legacy = state_dir(create=False) / MODE_NAME
    if legacy.exists():
        try:
            legacy.unlink()
        except OSError:
            pass


# ---------------------------------------------------------------- 事件解析

TOOL_KEYS = ("tool", "tool_name", "name", "action")
INPUT_KEYS = ("tool_input", "input", "arguments", "args", "params")
CMD_KEYS = ("command", "cmd", "shell")
CMD_SCRIPT_KEYS = ("script",)       # 仅 shell 类工具读取；浏览器 evaluate 的 JS 不是命令
MSG_KEYS = ("message", "user_message", "prompt", "text")


def flatten(data: dict) -> dict:
    """宿主事件格式不统一，这里做一次宽松归一。"""
    out = dict(data)
    for wrapper in ("payload", "data", "event_data"):
        inner = data.get(wrapper)
        if isinstance(inner, dict):
            merged = dict(inner)
            merged.update({k: v for k, v in out.items() if k != wrapper})
            out = merged
            break
    return out


def read_event() -> dict:
    stdin = sys.stdin
    if stdin is None:
        return {}
    try:
        if stdin.isatty():
            return {}
    except Exception:
        pass
    try:
        raw = stdin.read()
    except Exception:
        return {}
    if not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except Exception:
        return {}
    return flatten(data) if isinstance(data, dict) else {}


def pick(event: dict, keys) -> str:
    for k in keys:
        v = event.get(k)
        if isinstance(v, str) and v.strip():
            return v
    return ""


def tool_name(event: dict) -> str:
    return pick(event, TOOL_KEYS).strip()


def tool_input(event: dict) -> dict:
    for k in INPUT_KEYS:
        v = event.get(k)
        if isinstance(v, dict):
            return v
    return {}


def extract_command(event: dict) -> str:
    inp = tool_input(event)
    tool = tool_name(event)
    keys = list(CMD_KEYS)
    if is_shell_tool(tool) or "script" in tool.lower():
        keys += list(CMD_SCRIPT_KEYS)
    for k in keys:
        for src in (inp, event):
            v = src.get(k) if isinstance(src, dict) else None
            if isinstance(v, str) and v.strip():
                # Codex 也会用 command 传补丁。只识别专用工具的完整补丁，
                # shell 中的同名文本仍必须走完整命令分析。
                if tool.lower() == "apply_patch" and is_patch_text(v):
                    continue
                return v
            if isinstance(v, list) and v:
                return " ".join(str(x) for x in v)
    return ""


def extract_message(event: dict) -> str:
    return pick(event, MSG_KEYS)


def extract_paths(event: dict) -> list:
    """从 input 里收集疑似路径字段。"""
    inp = tool_input(event)
    found = []
    for k, v in inp.items():
        kl = k.lower()
        if not any(t in kl for t in ("path", "file", "target", "dest", "source", "dir")):
            continue
        if isinstance(v, str) and v.strip():
            found.append(v.strip())
        elif isinstance(v, list):
            found.extend(str(x).strip() for x in v if str(x).strip())
    for p in patch_paths(event):          # 补丁文本里的目标同样是显式路径
        if p not in found:
            found.append(p)
    return found


# ---------------------------------------------------------------- 补丁式写工具

PATCH_BEGIN = "*** Begin Patch"
PATCH_FILE_RE = re.compile(r"^\*\*\* (?:Add|Update|Delete) File:\s*(.+?)\s*$", re.M)
PATCH_MOVE_RE = re.compile(r"^\*\*\* Move to:\s*(.+?)\s*$", re.M)
PATCH_DELETE_RE = re.compile(r"^\*\*\* Delete File:[ \t]*(.+?)[ \t]*\r?$", re.M)


def is_patch_text(text: str) -> bool:
    lines = text.strip().splitlines()
    return len(lines) >= 3 and lines[0] == PATCH_BEGIN and lines[-1] == "*** End Patch"


def patch_deletes(event: dict) -> list:
    if "patch" not in tool_name(event).lower():
        return []
    return [m.group(1).strip() for text in _patch_texts(event)
            for m in PATCH_DELETE_RE.finditer(text)]


def _patch_texts(event: dict) -> list:
    """收集补丁式写工具的自由文本（Codex `apply_patch`）。

    宿主把补丁放在 `tool_input` 的某个字符串字段里（key 名不固定，也有直接给字符串的），
    因此按“值里含 `*** Begin Patch`”识别，避免把普通参数误当补丁。
    """
    out = []
    sources = []
    raw_input = event.get("tool_input") if isinstance(event, dict) else None
    if isinstance(raw_input, str):
        sources.append(raw_input)
    for src in (tool_input(event), event):
        if not isinstance(src, dict):
            continue
        for v in src.values():
            if isinstance(v, str):
                sources.append(v)
    for text in sources:
        if PATCH_BEGIN in text and text not in out:
            out.append(text)
    return out


def patch_paths(event: dict) -> list:
    """补丁里声明的写/删目标（`*** Add|Update|Delete File:` 与 `*** Move to:`）。

    只对名字里带 patch 的工具生效（如 Codex `apply_patch`）：Write/Edit 一类自带显式
    路径字段，正文里出现补丁文本不算目标，否则“写一个补丁文件”会被误判成改目标文件。
    """
    if "patch" not in tool_name(event).lower():
        return []
    paths = []
    for text in _patch_texts(event):
        for m in list(PATCH_FILE_RE.finditer(text)) + list(PATCH_MOVE_RE.finditer(text)):
            p = m.group(1).strip().strip('"').strip("'")
            if p and p not in paths:
                paths.append(p)
    return paths


# ---------------------------------------------------------------- 工具分类

READ_TOOLS = {
    "read", "read_file", "view", "view_file", "cat", "open_file",
    "grep", "search", "search_files", "glob", "list", "list_dir", "ls",
    "find", "stat", "diff", "get_file", "read_multiple_files",
    "websearch", "web_search", "webfetch", "web_fetch",
    "browserevaluate", "browser_evaluate",   # 宿主约定只读页面检查
    "skill", "load_skill",
    # 非文件写类的安全工具：不碰仓库内容，plan 模式也应放行
    "askuserquestion", "new_context", "todowrite", "toolsearch", "tool_search",
    # Codex 的非文件写工具（更新计划 / 看图）：与 TodoWrite 同类，不碰文件系统
    "update_plan", "view_image",
    # WorkBuddy 的非文件系统只读/展示工具：不碰仓库内容，plan 模式也应放行
    "taskcreate", "taskget", "taskupdate", "tasklist", "taskoutput", "taskstop",
    "viewimage", "present_files", "show_widget", "widget_guidelines",
}

# 带动作语义的宿主工具：只放行明确列出的只读 action，其余按写工具处理
ACTION_READ_TOOLS = {
    "schedule": {"get", "list"},
}
ACTION_KEYS = ("action", "operation", "op")

WRITE_HINTS = (
    "write", "edit", "create", "delete", "remove", "move", "rename",
    "patch", "apply", "insert", "replace", "append", "mkdir", "touch",
    "save", "upload",
)

SHELL_HINTS = (
    "bash", "shell", "command", "cmd", "exec", "terminal",
    "powershell", "pwsh", "zsh", "sandbox",
)
# 名字含 exec 但属于委托/未知工具，不能按 shell 白名单放行
NON_SHELL_TOOLS = {"deferexecutetool"}

# 只读咨询/插件发现类工具：不碰文件系统，plan 下放行并记审计。
# 只认显式清单（或 config.readonly_tools 人工扩展），不按 mcp__* 前缀/名字模糊匹配。
CONSULT_TOOLS = {
    "search_plugins", "suggest_plugin_install", "list_plugins",
    "list_installed_plugins",
}
# 委托执行类工具：plan 默认拒绝；仅当 config.delegate_readonly_adapters 含当前适配器
# （宿主已实测委托内部工具仍触发 PreToolUse）时才放行。
DELEGATE_TOOLS = {"agent", "subagent", "deferexecutetool", "sendmessage", "teamcreate"}


def is_read_tool(name: str) -> bool:
    """只认精确白名单：不再按 read*/get_* 前缀放行，避免误把写工具当只读。"""
    return (name or "").strip().lower() in READ_TOOLS


def is_write_tool(name: str) -> bool:
    n = (name or "").strip().lower()
    if not n:
        return False
    if is_read_tool(n):
        return False
    return any(h in n for h in WRITE_HINTS)


def is_shell_tool(name: str) -> bool:
    n = (name or "").strip().lower()
    if n in NON_SHELL_TOOLS:
        return False
    return bool(n) and any(h in n for h in SHELL_HINTS)


def extract_action(event: dict) -> str:
    """从工具参数里取动作名（如 Schedule 的 action），取不到返回空串。"""
    inp = tool_input(event or {})
    for k in ACTION_KEYS:
        v = inp.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip().lower()
    return ""


def classify_tool(name: str, event: dict = None, config: dict = None) -> str:
    """read / consult / delegate / write / shell / unknown / ''（空名）。

    只有白名单类工具在 plan 放行；consult（只读咨询/插件发现）与 config.readonly_tools
    是显式放行面，不按前缀猜测。带动作语义的宿主工具（如 Schedule）只放行明确列出的
    只读 action，动作缺失按未知处理。
    """
    n = (name or "").strip().lower()
    if not n:
        return ""
    if is_read_tool(n):
        return "read"
    if n in ACTION_READ_TOOLS:
        action = extract_action(event or {})
        if action in ACTION_READ_TOOLS[n]:
            return "read"
        if action:
            return "write"
        return "unknown"
    if n in CONSULT_TOOLS:
        return "consult"
    if is_write_tool(n):
        return "write"
    if is_shell_tool(n):
        return "shell"
    if n in DELEGATE_TOOLS:
        return "delegate"
    readonly = {str(t).strip().lower() for t in ((config or {}).get("readonly_tools") or [])}
    if n in readonly:
        return "consult"
    return "unknown"


# ---------------------------------------------------------------- 命令匹配

def norm_cmd(cmd: str) -> str:
    return re.sub(r"\s+", " ", (cmd or "").strip().lower())


def matches_any(cmd: str, patterns) -> bool:
    c = norm_cmd(cmd)
    if not c:
        return False
    return any(re.search(p, c) for p in patterns)


# ---------------------------------------------------------------- 受保护路径

def _abs_cmp(path: str) -> str:
    """比较用绝对路径：realpath 解析符号链接/junction 与 8.3 短名，再按平台归一大小写。"""
    s = str(path or "").replace("\\", "/").strip()
    if not s:
        return ""
    try:
        ap = os.path.abspath(s)
        rp = os.path.realpath(ap)
    except Exception:
        return ""
    return os.path.normcase(os.path.normpath(rp))


def protected_guards(config: dict = None) -> list:
    """配置项 + 实际状态目录（绝对与相对仓库根两种写法）。"""
    config = config or load_config()
    guards = [g for g in (config.get("protected_paths") or []) if str(g).strip()]
    try:
        sd = state_dir(create=False)
        guards.append(str(sd))
        root = repo_root()
        try:
            guards.append(str(sd.relative_to(root)))
        except Exception:
            pass
    except Exception:
        pass
    return guards


def _path_variants(path: str) -> tuple:
    """返回 (词法绝对路径, realpath) 两种归一写法；只用于比较，不要求存在。"""
    try:
        ap = os.path.abspath(path)
    except Exception:
        return "", ""
    lex = os.path.normcase(os.path.normpath(ap))
    try:
        rp = os.path.realpath(ap)
    except Exception:
        rp = ap
    real = os.path.normcase(os.path.normpath(rp))
    return lex, real


def _hits_guard(candidates: tuple, guard_variants: tuple) -> bool:
    for t in candidates:
        if not t:
            continue
        for g in guard_variants:
            if not g:
                continue
            if t == g or t.startswith(g + os.sep):
                return True
    return False


def path_hit_protected(raw_path: str, guards: list = None, base: str = None) -> str:
    """单条路径是否落在受保护范围内：词法绝对路径与 realpath 双比较。

    - 词法比较捕获“受保护目录内的符号链接本身被删/改”；
    - realpath 比较捕获“符号链接/junction 指向受保护目录”。
    base 用于解析相对路径（默认仓库根；Shell 分段会传入 `cd` 后的有效工作目录）。
    """
    gs = guards if guards is not None else protected_guards()
    raw = str(raw_path or "").strip().strip('"').strip("'")
    if not raw or raw.startswith("-"):
        return ""
    candidates = [raw]
    if "=" in raw:
        candidates.append(raw.split("=", 1)[1])
    for item in list(candidates):
        if "," in item and ("\\" in item or "/" in item or "." in item):
            candidates.extend(x for x in item.split(",") if x.strip())
    root_base = str(repo_root())
    work_base = base or root_base
    guard_variants = {}
    for g in gs:
        gs_str = str(g)
        gp_raw = gs_str if os.path.isabs(gs_str) else os.path.join(root_base, gs_str)
        guard_variants[gs_str] = _path_variants(gp_raw)
    for cand in candidates:
        c = cand.strip().strip('"').strip("'")
        if not c or c.startswith("-"):
            continue
        if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://", c):
            continue
        target = c if os.path.isabs(c) else os.path.join(work_base, c)
        tv = _path_variants(target)
        if not tv[0] and not tv[1]:
            continue
        for gs_str, gv in guard_variants.items():
            if _hits_guard(tv, gv):
                return gs_str
    return ""


def hits_protected(event: dict, config: dict = None) -> str:
    """事件里的路径字段是否命中受保护路径（不看命令文本）。

    Shell 命令的受保护判定由 cmd_policy 按分段目标分析，避免整串子串误伤。
    """
    guards = protected_guards(config)
    for raw in extract_paths(event):
        hit = path_hit_protected(raw, guards)
        if hit:
            return hit
    return ""


# ---------------------------------------------------------------- 输出与审计

def sha12(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()[:12]


_SECRET_KEYS = (r"token|password|passwd|secret|api[-_]?key|access[-_]?token|"
                r"sig|signature|key")
_REDACT_RULES = [
    # Authorization: Bearer xxx / Authorization: xxx
    (re.compile(r"(?i)(authorization\s*[:=]\s*)(?:bearer\s+)?[^\s'\"]+"), r"\1***"),
    (re.compile(r"(?i)(\bbearer\s+)[A-Za-z0-9._~+/=-]+"), r"\1***"),
    # --token=xxx / --password xxx
    (re.compile(r"(?i)(?<![\w-])(--?(?:%s))\s*=\s*(\"[^\"]*\"|'[^']*'|\S+)"
                % _SECRET_KEYS), r"\1=***"),
    (re.compile(r"(?i)(?<![\w-])(--?(?:%s))\s+(\"[^\"]*\"|'[^']*'|\S+)"
                % _SECRET_KEYS), r"\1 ***"),
    # key=value / key: value（含 URL 查询参数）
    (re.compile(r"(?i)(?<![\w-])((?:%s)\s*[:=]\s*)(\"[^\"]*\"|'[^']*'|[^\s&]+)"
                % _SECRET_KEYS), r"\1***"),
]

CMD_AUDIT_MAX = limit("cmd_audit_max")
REASON_AUDIT_MAX = limit("reason_audit_max")
REASON_HINT_MAX = limit("reason_hint_max")
FEEDBACK_CMD_MAX = limit("feedback_cmd_max")
_RULES_REV = None


def redact_text(text: str) -> str:
    """审计用脱敏：token/密码/Auth 等敏感值替换为 ***。"""
    text = str(text or "")
    for pattern, repl in _REDACT_RULES:
        text = pattern.sub(repl, text)
    return text


def redact_cmd(cmd: str, max_len: int = None) -> str:
    """审计用命令摘要：先脱敏 token/密码/Auth 等敏感值，再按上限截断。"""
    if max_len is None:
        max_len = limit("cmd_audit_max")
    return redact_text(cmd)[:max_len]


def rules_rev() -> str:
    """当前规则层指纹：.agov/hook/*.py（不含 selftest.py）内容哈希前 12 位。

    audit 每条记录写入该指纹，用于区分升级前旧规则层历史记录与当前规则层缺陷。
    """
    global _RULES_REV
    if _RULES_REV is not None:
        return _RULES_REV
    here = Path(__file__).resolve().parent
    h = hashlib.sha256()
    try:
        files = sorted(p for p in here.glob("*.py") if p.name != "selftest.py")
        for p in files:
            h.update(p.name.encode("utf-8"))
            h.update(b"\0")
            h.update(p.read_bytes())
            h.update(b"\0")
    except Exception:
        return ""
    _RULES_REV = h.hexdigest()[:12]
    return _RULES_REV


@contextmanager
def file_lock(path):
    """并发写者与旋转使用同一持久锁文件。"""
    with path.open("a+b") as handle:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            acquire = lambda: msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            acquire = lambda: fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        deadline = time.monotonic() + 5
        while True:
            try:
                acquire()
                break
            except (BlockingIOError, PermissionError):
                if time.monotonic() >= deadline:
                    raise OSError("状态文件锁超时")
                time.sleep(0.01)
        yield


AUDIT_ARCHIVE_PREFIX = "audit-"
AUDIT_ROLLUP_NAME = "audit-rollup.json"


def _audit_records_of(path: Path):
    try:
        for line in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except Exception:
                continue
            if isinstance(rec, dict):
                yield rec
    except OSError:
        return


def _audit_rollup_add(base: Path, records) -> None:
    """把刚轮转出的 active 文件记录并入按天/规则指纹滚动摘要（每段只入一次）。"""
    path = base / AUDIT_ROLLUP_NAME
    data = load_json(path, {})
    if not isinstance(data, dict) or data.get("version") != 1:
        data = {}
    by_day = data.get("by_day") if isinstance(data.get("by_day"), dict) else {}
    by_day_rules = data.get("by_day_rules") if isinstance(data.get("by_day_rules"), dict) else {}
    by_rules = data.get("by_rules") if isinstance(data.get("by_rules"), dict) else {}
    for rec in records:
        day = str(rec.get("ts") or "")[:10] or "(无时间)"
        rev = str(rec.get("rules") or "(无指纹/旧规则层)")
        bucket = by_day.setdefault(day, {"total": 0, "allow": 0, "deny": 0, "error": 0})
        bucket["total"] = int(bucket.get("total") or 0) + 1
        decision = rec.get("decision") or "unknown"
        if decision in ("allow", "deny", "error"):
            bucket[decision] = int(bucket.get(decision) or 0) + 1
        rules_day = by_day_rules.setdefault(day, {})
        rules_day[rev] = int(rules_day.get(rev) or 0) + 1
        by_rules[rev] = int(by_rules.get(rev) or 0) + 1
    data.update({"version": 1, "updated": time.strftime("%Y-%m-%dT%H:%M:%S"),
                 "by_day": by_day, "by_day_rules": by_day_rules, "by_rules": by_rules})
    save_json(path, data)


def _audit_archive_name(base: Path, mtime: float) -> Path:
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(mtime))
    cand = base / ("%s%s.jsonl" % (AUDIT_ARCHIVE_PREFIX, stamp))
    n = 1
    while cand.exists():
        cand = base / ("%s%s-%d.jsonl" % (AUDIT_ARCHIVE_PREFIX, stamp, n))
        n += 1
    return cand


def _audit_rotate(path: Path, cfg: dict) -> None:
    """轮转：active 记录并入滚动摘要；旧 audit.1 归档为 audit-<时间>.jsonl；active → audit.1。"""
    base = path.parent
    try:
        _audit_rollup_add(base, list(_audit_records_of(path)))
    except Exception:
        pass
    legacy = base / "audit.1.jsonl"
    if legacy.is_file():
        try:
            dest = _audit_archive_name(base, legacy.stat().st_mtime)
            os.replace(legacy, dest)
        except OSError:
            pass
    os.replace(path, legacy)
    _audit_prune_archives(base, cfg)


def _audit_prune_archives(base: Path, cfg: dict) -> None:
    """归档保留窗口与反馈事件一致（feedback_retention_days，默认 30 天）。"""
    try:
        days = int(cfg.get("audit_retention_days") or cfg.get("feedback_retention_days") or 30)
    except Exception:
        days = 30
    if days <= 0:
        return
    cutoff = time.time() - days * 86400
    for f in base.glob("%s*.jsonl" % AUDIT_ARCHIVE_PREFIX):
        try:
            if f.is_file() and f.stat().st_mtime < cutoff:
                f.unlink()
        except OSError:
            pass


def audit_rollup(sd=None) -> dict:
    """只读读取审计滚动摘要（按天/规则指纹）。"""
    base = Path(sd) if sd is not None else state_dir(create=False)
    data = load_json(base / AUDIT_ROLLUP_NAME, {})
    return data if isinstance(data, dict) else {}


def audit(record: dict) -> str:
    try:
        cfg = load_config()
        path = state_dir() / AUDIT_NAME
        line = json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), **record}, ensure_ascii=False)
        with file_lock(path.with_suffix(".lock")):
            if path.exists() and path.stat().st_size > limit("audit_max_bytes", cfg):
                _audit_rotate(path, cfg)
            with path.open("a", encoding="utf-8", newline="\n") as stream:
                stream.write(line + "\n")
        return ""
    except (OSError, ValueError, TypeError) as exc:
        return "审计不可写（%s）" % (getattr(exc, "errno", None) or type(exc).__name__)


FEEDBACK_DIR = "feedback"
FEEDBACK_HEALTH_NAME = ".health.json"


def feedback_dir():
    """反馈事件目录（只读定位，不创建）。"""
    return state_dir(create=False) / FEEDBACK_DIR


def _feedback_health_update(base: Path, **fields) -> None:
    """更新反馈事件流健康计数（best-effort，失败静默，不影响判定）。"""
    try:
        base.mkdir(parents=True, exist_ok=True)
        path = base / FEEDBACK_HEALTH_NAME
        data = {}
        if path.is_file():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data = loaded
            except Exception:
                data = {}
        for key, value in fields.items():
            if key in ("pruned_files", "write_errors") and isinstance(value, int):
                data[key] = int(data.get(key) or 0) + value
            else:
                data[key] = value
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def _prune_feedback(base: Path, cfg: dict) -> None:
    """按保留天数与总量上限清理旧事件文件；当天文件永不删。"""
    try:
        days = int(cfg.get("feedback_retention_days") or 30)
        max_bytes = float(cfg.get("feedback_max_mb") or 20) * 1024 * 1024
    except Exception:
        return
    now = time.time()
    today = "events-%s.jsonl" % time.strftime("%Y-%m-%d")
    files = sorted(base.glob("events-*.jsonl"))
    keep, total = [], 0
    pruned_files, pruned_bytes = 0, 0
    for f in sorted(files, key=lambda p: p.name, reverse=True):
        try:
            size = f.stat().st_size
            fresh = now - f.stat().st_mtime <= days * 86400
        except OSError:
            continue
        if f.name != today and (not fresh or total + size > max_bytes):
            try:
                f.unlink()
                pruned_files += 1
                pruned_bytes += size
            except OSError:
                pass
            continue
        keep.append(f)
        total += size
    for f in files:
        if f not in keep and f.name != today:
            try:
                size = f.stat().st_size
                f.unlink()
                pruned_files += 1
                pruned_bytes += size
            except OSError:
                pass
    if pruned_files:
        _feedback_health_update(base, pruned_files=pruned_files,
                                pruned_bytes=pruned_bytes,
                                last_pruned=time.strftime("%Y-%m-%dT%H:%M:%S"))


def feedback_write(kind: str, cfg: dict = None, **fields) -> str:
    """静默写一条自反馈事件；任何失败都不影响判定与退出码。cfg 可由调用方传入避免重复读配置。"""
    try:
        cfg = cfg if isinstance(cfg, dict) else load_config()
        if cfg.get("feedback_enabled") is False:
            return ""
        base = state_dir() / FEEDBACK_DIR
        base.mkdir(parents=True, exist_ok=True)
        path = base / ("events-%s.jsonl" % time.strftime("%Y-%m-%d"))
        record = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "kind": kind}
        if "rules" not in fields:
            record["rules"] = rules_rev()
        record.update({k: v for k, v in fields.items() if v is not None})
        line = json.dumps(record, ensure_ascii=False)
        with file_lock(base / ".lock"):
            with path.open("a", encoding="utf-8", newline="\n") as stream:
                stream.write(line + "\n")
            _prune_feedback(base, cfg)
        return ""
    except Exception as exc:
        try:
            base = state_dir(create=False) / FEEDBACK_DIR
            _feedback_health_update(
                base, write_errors=1, last_error_ts=time.strftime("%Y-%m-%dT%H:%M:%S"),
                last_error=type(exc).__name__)
        except Exception:
            pass
        return "反馈记录不可写（%s）" % type(exc).__name__


_HOOK_TIMERS = {}


def _iso_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def hook_begin(name: str, event: dict = None, cfg: dict = None) -> dict:
    """记录 hook 开始（feedback 事件；进程被 30s 超时杀掉时留下未配对 start）。"""
    started_at = time.time()
    timer = {"hook_id": "%s-%d-%d" % (name, os.getpid(), time.time_ns()),
             "hook_started_at": _iso_now(), "started_wall": started_at,
             "started_mono": time.monotonic(), "session": None, "adapter": host_adapter()}
    _HOOK_TIMERS[name] = timer
    if event:
        hook_bind(name, event)
    try:
        timeout = limit("hook_timeout_ms", cfg)
    except Exception:
        timeout = LIMITS["hook_timeout_ms"]
    feedback_write("hook", cfg=cfg, hook=name, hook_id=timer["hook_id"],
                   hook_phase="start", hook_started_at=timer["hook_started_at"],
                   hook_finished_at=None, hook_elapsed_ms=None,
                   hook_timeout_ms=timeout, hook_over_timeout=None,
                   session=timer["session"], adapter=timer["adapter"], pid=os.getpid())
    return timer


def hook_bind(name: str, event: dict) -> None:
    """绑定事件里的会话指纹/适配器，供完成事件与审计记录复用。"""
    timer = _HOOK_TIMERS.get(name)
    if not timer or not isinstance(event, dict):
        return
    sid = event_id(event, "session_id")
    if sid:
        timer["session"] = sha12(sid)
    if event_id(event, "hook_event_name") or event_id(event, "hook_event"):
        timer["hook_event"] = event_id(event, "hook_event_name") or event_id(event, "hook_event")


def hook_fields(name: str = "gate") -> dict:
    """当前活跃 hook 的开始/耗时字段；无计时（测试直接调 emit）返回空 dict。"""
    timer = _HOOK_TIMERS.get(name)
    if not timer:
        return {}
    elapsed = max(0, int(round((time.monotonic() - timer["started_mono"]) * 1000)))
    return {"hook_id": timer["hook_id"],
            "hook_started_at": timer["hook_started_at"],
            "hook_elapsed_ms": elapsed}


def hook_end(name: str = "gate", event: dict = None, cfg: dict = None,
             status: str = "done") -> int:
    """记录 hook 完成与总耗时（毫秒）；与开始事件同名 hook_id 配对。"""
    timer = _HOOK_TIMERS.pop(name, None)
    if not timer:
        return 0
    if event:
        sid = event_id(event, "session_id")
        if sid:
            timer["session"] = sha12(sid)
    elapsed = max(0, int(round((time.monotonic() - timer["started_mono"]) * 1000)))
    try:
        timeout = limit("hook_timeout_ms", cfg)
    except Exception:
        timeout = LIMITS["hook_timeout_ms"]
    feedback_write(
        "hook", cfg=cfg, hook=name, hook_id=timer["hook_id"], hook_phase="finish",
        hook_started_at=timer["hook_started_at"], hook_finished_at=_iso_now(),
        hook_elapsed_ms=elapsed, hook_timeout_ms=timeout,
        hook_over_timeout=bool(elapsed >= timeout), hook_status=status,
        session=timer["session"], adapter=timer["adapter"], pid=os.getpid(),
        hook_event=timer.get("hook_event"))
    return elapsed


def emit(code: int, rule: str = "", reason: str = "", hint: str = "",
         event: dict = None, explain: bool = False, mode: str = "",
         fmt: str = "exit", cfg: dict = None) -> None:
    """记录判定结果；fmt=claude 时按 Claude Code 的 stdout 协议输出并以 0 退出。

    放行也写审计：否则 doctor 无法区分"Hook 正常工作"和"Hook 没接"。
    """
    sid = str((event or {}).get("session_id") or "")
    cmd = extract_command(event or {})
    decision = "deny" if code == DENY else ("allow" if code == ALLOW else "error")
    redacted_reason = redact_text(reason)
    redacted_hint = redact_text(hint)
    redacted_cmd = redact_text(cmd) if cmd else ""
    reason_max = limit("reason_audit_max")
    record = {
        "tool": (event or {}).get("_tool", tool_name(event or {})),
        "mode": mode,
        "decision": decision,
        "rule": rule,
        "reason": redacted_reason[:reason_max],
        "reason_len": len(reason),
        "host": os.environ.get("AGENT_GOVERNANCE_HOST") == "1",   # 区分宿主调用与手工调用
        "session": sha12(sid) if sid else "",              # 会话指纹，便于按会话复盘
        "rules": rules_rev(),                              # 规则层指纹，区分升级前后记录
    }
    if cmd:
        record["cmd"] = redacted_cmd[:limit("cmd_audit_max")]  # 脱敏后的命令摘要（≤cmd_audit_max）
        record["cmd_len"] = len(cmd)                       # 原始长度，判断是否截断
    record["runtime"] = event_metadata(event or {}, "policy")
    auth = (event or {}).get("_auth")
    if isinstance(auth, dict) and auth:
        record["auth"] = {k: auth.get(k) for k in
                          ("source", "adapter", "turn_bound", "msg_sha", "turn", "slot_ts", "override")
                          if auth.get(k) is not None}
    hook = hook_fields("gate")
    if hook:
        record.update(hook)
    failure = audit(record)
    if failure:
        if codex_active() and code == ALLOW:
            print(json.dumps({"systemMessage": failure}, ensure_ascii=False))
        else:
            print("[agent-hook] " + failure, file=sys.stderr)
    cfg = cfg if isinstance(cfg, dict) else load_config()
    try:
        tool_kind = classify_tool(record["tool"], event or {}, cfg)
    except Exception:
        tool_kind = ""
    capture_cmd = bool(cfg.get("feedback_capture_cmd", True))
    cmd_full_len = len(cmd) if cmd else None
    feedback_write(
        "policy",
        cfg=cfg,
        adapter=host_adapter(),
        tool=record["tool"],
        tool_kind=tool_kind or None,
        mode=mode,
        decision=decision,
        rule=rule or None,
        reason=(redacted_reason[:limit("reason_hint_max")] if reason else None),
        reason_len=(len(reason) if reason else None),
        hint=(redacted_hint[:limit("reason_hint_max")] if hint else None),
        hint_len=(len(hint) if hint else None),
        auth_source=(auth or {}).get("source") if isinstance(auth, dict) else None,
        turn_bound=(auth or {}).get("turn_bound") if isinstance(auth, dict) else None,
        call=record["runtime"].get("call"),
        session=record["session"] or None,
        cmd_digest=(redacted_cmd[:limit("cmd_digest_max")] if (cmd and capture_cmd) else None),
        cmd_digest_len=(len(cmd) if (cmd and capture_cmd) else None),
        cmd_full=(redacted_cmd[:limit("feedback_cmd_max")] if (cmd and capture_cmd) else None),
        cmd_full_len=(cmd_full_len if (cmd and capture_cmd) else None),
        cmd_len=(len(cmd) if cmd else None),
        rules=record["rules"],
        **hook,
    )

    if code == ALLOW and not explain:
        sys.exit(ALLOW)

    if fmt == "claude":
        print(json.dumps({
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "allow" if code == ALLOW else "deny",
                "permissionDecisionReason": reason or rule or "blocked by agent-governance",
            }
        }, ensure_ascii=False))
        sys.exit(ALLOW)
        return

    payload = {"ok": code == ALLOW, "rule": rule, "reason": reason}
    if hint:
        payload["hint"] = hint
    if host_adapter() == "workbuddy" and code != ALLOW:
        # WorkBuddy 退出码 2 时优先取 stdout JSON 的 reason；把规则号与可操作提示并入，
        # 审计记录仍保留原始 reason，hint 字段也照常输出。
        head = "%s: %s" % (rule, reason) if rule and reason else (rule or reason)
        payload["reason"] = "；".join(p for p in (head, hint) if p)
    print(json.dumps(payload, ensure_ascii=False))
    if code != ALLOW:
        print("[agent-hook] %s: %s%s" % (
            rule or "DENY", reason or "blocked", ("\n  hint: " + hint) if hint else ""),
            file=sys.stderr)
    sys.exit(code)
