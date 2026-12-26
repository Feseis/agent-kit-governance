"""治理脚本效果单一真源。

把“哪个脚本、哪个子命令、是读/写/状态写、写哪些目标、选项怎么解析”集中在这里；
`cmd_policy.py` 只保留通用分词/重定向/变量传播/未解析目标，脚本判定全部委托本模块。

约定：
- 效果表与脚本 argparse 必须一致：各治理脚本关闭 argparse 缩写（allow_abbrev=False），
  重复选项取最后值；selftest 做一致性互测；
- 脚本路径/模块只认仓库内规范路径（或带产品签名目录里的分发脚本），
  仓库外同名脚本、影子模块、符号链接别名都不能冒充治理脚本；
- 写目标统一做静态变量展开；动态展开/通配/命令替换无法解析 → unresolved，由 gate fail-closed。
"""
from __future__ import annotations

import os
import re

import _common as C
import shell_lex as L

HELP_FLAGS = ("-h", "--help")
VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)")
ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")

AI_DOC_SUBCMDS = {
    "new", "get", "edit", "set", "link", "search", "list", "graph",
    "check", "dump", "load", "backup", "export", "import-md", "brief", "deliver",
    "promote-pending", "sync", "remap-anchor",
}

# plan 阶段允许的账本写入例外：单一真源，mode.py 注入文案由它派生（防文案与门禁漂移）
PLAN_WRITE_EXCEPTIONS = (
    {
        "script": ".agov/hook/pending.py",
        "subcmd": "add",
        "command": "py -3 .agov/hook/pending.py add --kind proposed --text x",
        "brief": "pending.py add --kind proposed 记挂起项（仅写状态目录账本）",
    },
)


def plan_exception_brief() -> str:
    """plan 注入用例外摘要（与门禁能力表同源）。"""
    return "；".join(item["brief"] for item in PLAN_WRITE_EXCEPTIONS)
AI_DOC_RO = {"search", "get", "list", "graph", "check", "brief"}
AI_DOC_WRITE_FIXED = {
    "new": [".agov/docs/docs.db", ".agov/docs/docs.dump.sql", ".agov/docs/export", ".agov/view"],
    "promote-pending": [".agov/docs/docs.db", ".agov/docs/docs.dump.sql", ".agov/docs/export", ".agov/view"],
    "remap-anchor": [".agov/docs/docs.db", ".agov/docs/docs.dump.sql", ".agov/docs/export", ".agov/view"],
    "edit": [".agov/docs/docs.db", ".agov/docs/docs.dump.sql", ".agov/docs/export", ".agov/view"],
    "set": [".agov/docs/docs.db", ".agov/docs/docs.dump.sql", ".agov/docs/export", ".agov/view"],
    "link": [".agov/docs/docs.db", ".agov/docs/docs.dump.sql", ".agov/docs/export", ".agov/view"],
    "import-md": [".agov/docs/docs.db", ".agov/docs/docs.dump.sql", ".agov/docs/export", ".agov/view"],
    "deliver": [".agov/docs/docs.db", ".agov/docs/docs.dump.sql", ".agov/docs/export", ".agov/view"],
    "sync": [".agov/docs/docs.dump.sql", ".agov/docs/export", ".agov/view"],
    "load": [".agov/docs/docs.db"],
    "backup": [".agov/docs/backup"],
    "search": [".agov/docs/docs.db"],
    "get": [".agov/docs/docs.db"],
    "list": [".agov/docs/docs.db"],
    "graph": [".agov/docs/docs.db"],
    "brief": [".agov/docs/docs.db"],
}

# 仓库内规范路径 → 效果处理器
CANONICAL = {
    ".agov/hook/mode.py": "_mode_spec",
    ".agov/hook/pending.py": "_pending_spec",
    ".agov/hook/proc_guard.py": "_proc_guard_spec",
    ".agov/hook/doctor.py": "_plain_read",
    ".agov/hook/feedback.py": "_feedback_spec",
    ".agov/hook/sqlite_ro.py": "_plain_read",
    ".agov/hook/selftest.py": "_plain_read",
    ".agov/docs/ai_doc.py": "_ai_doc_spec",
    ".agov/docs/selftest_docs.py": "_plain_read",
    # 随安装复制到目标仓库的校验脚本（T-037/T-062）：仓库内规范路径，与安装包 scripts/ 同口径
    ".agov/scripts/verify.py": "_plain_read",
    ".agov/scripts/check_knowledge.py": "_plain_read",
    ".agov/scripts/check_all.py": "_check_all_spec",
    "tools/check_consistency.py": "_plain_read",
    "scripts/verify.py": "_plain_read",
    "scripts/check_knowledge.py": "_plain_read",
    "scripts/check_all.py": "_check_all_spec",
    "scripts/install.py": "_install_spec",
    "skill/scripts/verify.py": "_plain_read",
    "skill/scripts/check_knowledge.py": "_plain_read",
    "skill/scripts/check_all.py": "_check_all_spec",
    "skill/scripts/install.py": "_install_spec",
}
# 仓库外分发产物脚本：只有位于带产品签名的目录时才认
PRODUCT_RELS = ("scripts/verify.py", "scripts/check_knowledge.py",
                "scripts/check_all.py", "scripts/install.py")
# python -m 模块名 → 规范路径（显式清单，不做通配）
MODULES = {
    # `.agov` 隐藏目录不能作为 Python 包名，`-m agent.*` 模块入口已随目录改名废弃；统一用脚本路径调用
    "scripts.verify": "scripts/verify.py",
    "scripts.check_knowledge": "scripts/check_knowledge.py",
    "scripts.install": "scripts/install.py",
    "skill.scripts.verify": "skill/scripts/verify.py",
    "skill.scripts.check_knowledge": "skill/scripts/check_knowledge.py",
    "skill.scripts.install": "skill/scripts/install.py",
}


# ---------------------------------------------------------------- 通用工具

def strip_quotes(token: str) -> str:
    """兼容入口：Word 已由 shell_lex 解码，原样返回（保留动态标记）；普通字符串维持旧行为。"""
    if isinstance(token, L.Word):
        return token
    t = str(token or "").strip()
    if len(t) >= 2 and t[0] == t[-1] and t[0] in ("'", '"'):
        t = t[1:-1]
    return t.replace('"', "").replace("'", "")


def literal_value(text: str) -> bool:
    """同命令赋值只有纯字面量才参与静态传播；含动态展开/通配的不算。"""
    if isinstance(text, L.Word):
        if text.is_dynamic():
            return False
    s = str(text or "")
    return bool(s) and not re.search(r"[`*?$()<>]", s)


def expand_target(text: str, env: dict = None) -> tuple:
    """展开写/删目标里的静态变量；返回 (value, unresolved)。

    Word 按词法层记录的模板/动态标记处理（引号内 `\\$`、单引号等是字面量，
    不误判为变量；未转义变量/通配/命令替换仍 unresolved）；普通字符串走兼容扫描。
    """
    if isinstance(text, L.Word):
        return text.expand(env)
    s = str(text or "")
    if not s:
        return s, False
    if any(x in s for x in ("`", "$(", "<(", ">(")) or "*" in s or "?" in s:
        return s, True
    env = env or {}

    def repl(m):
        name = m.group(1) or m.group(2)
        if name in env:
            return env[name]
        if name.lower() in env:
            return env[name.lower()]
        return m.group(0)

    out = VAR_RE.sub(repl, s)
    if "$" in out:
        return out, True
    return out, False


def resolve_targets(targets: list, env: dict = None) -> tuple:
    out, unresolved = [], False
    for t in targets or []:
        val, u = expand_target(t, env or {})
        if u:
            unresolved = True
        out.append(val)
    return out, unresolved


def _norm_fs(path: str) -> str:
    return os.path.normpath(path).replace("\\", "/")


def _lower(path: str) -> str:
    return _norm_fs(path).lower()


def _repo_root_norm() -> str:
    return _lower(str(C.repo_root()))


def _governed_roots(cwd: str = None) -> list:
    """cwd 向上找到的受治理仓库根（含 .agov/hook/gate.py，且非本 hook 自身仓库）。"""
    out = []
    cur = cwd or str(C.repo_root())
    try:
        cur = os.path.abspath(cur)
    except Exception:
        return out
    own = _repo_root_norm()
    for _ in range(12):
        if os.path.isfile(os.path.join(cur, ".agov", "hook", "gate.py")):
            if _lower(cur) != own:
                out.append(_lower(cur))
            break
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    return out


def _product_signature(path: str) -> bool:
    """同产品签名：脚本文本含 agent-governance 标记（防同名影子脚本冒充）。"""
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except OSError:
        return False
    return "agent-governance" in text and "ai_doc" in text.lower()


def resolve_script(script_path: str, cwd: str = None) -> str:
    """把解释器脚本路径解析为规范相对路径；认不出返回空串。

    存在文件：必须 realpath 命中仓库内规范路径，或命中带产品签名的分发目录；
    不存在文件：按规范后缀匹配（兼容文档示例/测试里的占位路径，执行时脚本自身会报错）。
    """
    raw = strip_quotes(script_path).replace("\\", "/").strip()
    if not raw:
        return ""
    if not (os.path.isabs(raw) or re.match(r"^[A-Za-z]:/", raw)):
        base = cwd or str(C.repo_root())
        raw = os.path.join(base, raw).replace("\\", "/")
    abs_path = os.path.normpath(raw)
    low = _lower(abs_path)
    if os.path.exists(abs_path):
        real = os.path.realpath(abs_path)
        real_low = _lower(real)
        root = _repo_root_norm()
        prefix = root.rstrip("/") + "/"
        if real_low.startswith(prefix):
            rel = real_low[len(prefix):]
            if rel in CANONICAL:
                return rel
        for g in _governed_roots(cwd):
            if real_low.startswith(g.rstrip("/") + "/"):
                rel = real_low[len(g) + 1:]
                if rel == ".agov/docs/ai_doc.py" and _product_signature(real):
                    return rel          # 下游受治理仓库的同产品 ai_doc.py（按产品签名认）
                break
        for rel in PRODUCT_RELS:
            if real_low == rel or real_low.endswith("/" + rel):
                product = os.path.dirname(os.path.dirname(real))
                if (os.path.isfile(os.path.join(product, "assets", ".agov", "hook", "gate.py"))
                        or os.path.isfile(os.path.join(product, "SKILL.md"))):
                    return rel
        return ""
    for rel in CANONICAL:
        if low == rel or low.endswith("/" + rel):
            return rel
    return ""


def resolve_module(module: str, cwd: str = None) -> str:
    """把 `python -m` 模块名解析为仓库内规范相对路径；影子模块/未知模块返回空串。"""
    mod = strip_quotes(module).replace("\\", "/").strip().lower()
    rel = MODULES.get(mod)
    if not rel:
        return ""
    base = cwd or str(C.repo_root())
    cand = os.path.join(base, *rel.split("/"))
    if not os.path.isfile(cand):
        return ""
    real = _lower(os.path.realpath(cand))
    expected = _lower(os.path.join(str(C.repo_root()), *rel.split("/")))
    if real != expected:
        return ""                              # 影子模块（cwd 下同名但非仓库规范文件）
    return rel


# ---------------------------------------------------------------- 选项解析

def parse_cli(args: list, value_flags: tuple = (), bool_flags: tuple = ()) -> tuple:
    """顺序解析选项，模拟 argparse 且关闭缩写：

    - 值选项：`--x v` / `--x=v`，重复出现取最后值；缺值记为 None；
    - 布尔选项：独立出现即为真，任意位置；
    - `--` 之后全部视为位置参数，不再识别选项；
    - 未知选项忽略（脚本 argparse 会自行报错，不产生写入）。
    返回 (vals, flags)，vals 只包含出现过的值选项。
    """
    vals, flags = {}, {f: False for f in bool_flags}
    i, n = 0, len(args)
    while i < n:
        a = args[i]
        if a == "--":
            break
        matched = False
        for f in value_flags:
            if a == f:
                if i + 1 < n and args[i + 1] != "--":
                    vals[f] = args[i + 1]
                    i += 2
                else:
                    vals[f] = None
                    i += 1
                matched = True
                break
            if a.startswith(f + "="):
                vals[f] = a[len(f) + 1:]
                i += 1
                matched = True
                break
        if matched:
            continue
        if a in bool_flags:
            flags[a] = True
        i += 1
    return vals, flags


def first_positional(args: list, value_flags: tuple = ()) -> str:
    """取第一个位置参数（跳过选项与其值）。"""
    i, n = 0, len(args)
    while i < n:
        a = args[i]
        if a == "--":
            return args[i + 1] if i + 1 < n else ""
        if a in value_flags:
            i += 2
            continue
        if a.startswith("-"):
            i += 1
            continue
        return a
    return ""


# ---------------------------------------------------------------- 各脚本效果

def _plain_read(args: list, env: dict) -> dict:
    return {"cap": "read"}


def _help_first(args: list) -> bool:
    if args and args[0] in HELP_FLAGS:
        return True
    if len(args) >= 2 and args[0] == "--read-only" and args[1] in HELP_FLAGS:
        return True
    return False


def _docs_db_present(env: dict = None) -> bool:
    root = C.governed_root((env or {}).get("_cwd")) if (env or {}).get("_cwd") else C.repo_root()
    return (root / ".agov" / "docs" / "docs.db").is_file()


def _ai_doc_spec(args: list, env: dict) -> dict:
    if _help_first(args):
        return {"cap": "read"}
    ro = False
    rest = list(args)
    if rest and rest[0] == "--read-only":
        ro = True
        rest = rest[1:]
    if not rest:
        return {"cap": "exec"}
    if rest[0] in HELP_FLAGS:
        return {"cap": "read"}
    sub, sub_args = rest[0], rest[1:]
    if sub_args and sub_args[0] in HELP_FLAGS:
        return {"cap": "read", "subcmd": sub}
    if sub not in AI_DOC_SUBCMDS:
        return {"cap": "exec", "subcmd": sub}
    if sub == "remap-anchor":
        _vals, flags = parse_cli(sub_args, bool_flags=("--dry-run", "--no-dump"))
        if flags["--dry-run"]:
            return {"cap": "read", "subcmd": sub}
        if ro:
            return {"cap": "exec", "subcmd": sub}
        return {"cap": "write", "targets": list(AI_DOC_WRITE_FIXED[sub]), "subcmd": sub}
    if ro:
        return {"cap": "read" if sub in AI_DOC_RO else "exec", "subcmd": sub}
    if sub == "check":
        _vals, flags = parse_cli(sub_args, bool_flags=("--verify",))
        if flags["--verify"]:
            return {"cap": "state", "subcmd": sub}   # 执行条目内命令，仅人工终端/CI
        if _docs_db_present(env):
            return {"cap": "read", "subcmd": sub}    # 库已存在：不建库，可按只读放行
        return {"cap": "write", "targets": [".agov/docs/docs.db"], "subcmd": sub}
    if sub in AI_DOC_WRITE_FIXED:
        return {"cap": "write", "targets": list(AI_DOC_WRITE_FIXED[sub]), "subcmd": sub}
    if sub in ("dump", "export"):
        default = ".agov/docs/docs.dump.sql" if sub == "dump" else ".agov/docs/export"
        vals, _flags = parse_cli(sub_args, value_flags=("--out",))
        if "--out" in vals:
            raw = vals["--out"]
            if raw is None or not str(raw).strip():
                return {"cap": "write", "targets": [default], "unresolved": True, "subcmd": sub}
            val, unres = expand_target(raw, env or {})
            return {"cap": "write", "targets": [val], "unresolved": unres, "subcmd": sub}
        return {"cap": "write", "targets": [default], "subcmd": sub}
    return {"cap": "exec", "subcmd": sub}


def _mode_spec(args: list, env: dict) -> dict:
    if _help_first(args):
        return {"cap": "read"}
    sub = first_positional(args, value_flags=("--msg", "--session"))
    if not sub:
        return {"cap": "exec"}
    if sub in ("get", "classify", "explain"):
        return {"cap": "read", "subcmd": sub}
    if sub in ("set", "reset"):
        return {"cap": "state", "subcmd": sub}
    return {"cap": "exec", "subcmd": sub}


def _proc_guard_spec(args: list, env: dict) -> dict:
    if _help_first(args):
        return {"cap": "read"}
    sub = first_positional(args, value_flags=("--cmd", "--pid"))
    if not sub:
        return {"cap": "exec"}
    if sub == "check":
        _vals, flags = parse_cli(args[1:], bool_flags=("--read-only",))
        return {"cap": "read" if flags["--read-only"] else "state", "subcmd": sub}
    if sub in ("record", "clear"):
        return {"cap": "state", "subcmd": sub}
    return {"cap": "exec", "subcmd": sub}


def _pending_spec(args: list, env: dict) -> dict:
    """会话挂起账本：add/list 为 plan 可用的受限只读语义（只写状态目录账本）；resolve/drop 仅 build。"""
    if _help_first(args):
        return {"cap": "read"}
    sub = first_positional(args, value_flags=("--kind", "--text", "--target", "--ref", "--reason"))
    if not sub:
        return {"cap": "exec"}
    if sub in ("add", "list"):
        return {"cap": "read", "subcmd": sub}
    if sub in ("resolve", "drop"):
        return {"cap": "write", "targets": [], "subcmd": sub}
    return {"cap": "exec", "subcmd": sub}


def _feedback_spec(args: list, env: dict) -> dict:
    """自反馈事件流：summary/status 只读；export 写文件（plan 需 build 或人工终端）。"""
    if _help_first(args):
        return {"cap": "read"}
    sub = first_positional(args, value_flags=("--since", "--out"))
    if not sub:
        return {"cap": "exec"}
    if sub in ("summary", "status", "report", "denies"):
        return {"cap": "read", "subcmd": sub}
    if sub == "export":
        vals, _flags = parse_cli(args[1:], value_flags=("--out",),
                                 bool_flags=("--include-cmd", "--include-context"))
        raw = vals.get("--out")
        if not raw:
            return {"cap": "write", "targets": [""], "unresolved": True, "subcmd": sub}
        val, unres = expand_target(raw, env or {})
        return {"cap": "write", "targets": [val], "unresolved": unres, "subcmd": sub}
    return {"cap": "exec", "subcmd": sub}


def _check_all_spec(args: list, env: dict) -> dict:
    """统一校验入口：--verify 会执行条目 verify，仅人工终端/CI；其余按 exec 处理（plan 拒绝）。"""
    if _help_first(args):
        return {"cap": "read"}
    _vals, flags = parse_cli(args, value_flags=("--target", "--skill-dir"),
                             bool_flags=("--verify",))
    if flags.get("--verify"):
        return {"cap": "state", "subcmd": "verify"}
    return {"cap": "exec"}


def _install_spec(args: list, env: dict) -> dict:
    vals, flags = parse_cli(
        args,
        value_flags=("--target", "--only", "--host"),
        bool_flags=("-h", "--help", "--dry-run", "--append-agents", "--force", "--no-verify", "--rollback"),
    )
    if flags.get("--rollback"):
        return {"cap": "state", "subcmd": "rollback"}
    if flags.get("-h") or flags.get("--help") or flags.get("--dry-run"):
        return {"cap": "read"}
    if "--target" not in vals or vals["--target"] in (None, ""):
        return {"cap": "write", "targets": [""], "unresolved": True}
    tval, unres = expand_target(vals["--target"], env or {})
    host = vals.get("--host", "trae,codex")
    only = None
    if "--only" in vals:
        raw = vals["--only"]
        if raw is None:
            return {"cap": "write", "targets": [""], "unresolved": True}
        comps = {x.strip().lower() for x in raw.split(",") if x.strip()}
        only = comps or None               # 空串/纯逗号：install.py 视为全量
    base = str(tval).rstrip("/\\")
    targets = [tval, *(base + "/.agov/" + name for name in (
        "UPSTREAM.md", "CHANGELOG.md", "INSTALLATION.json", ".install-journal.json",
        ".install-lock.db", "scripts"))]
    if only is None:
        targets += [base + "/.agov/hook", base + "/.agov/docs", base + "/.agov/knowledge",
                    base + "/.gitignore", base + "/AGENTS.md"]
        hosts = {h.strip().lower() for h in str(host or "").split(",") if h.strip()}
        for item in ("trae", "codex"):
            if item in hosts:
                targets.append(base + "/.%s/hooks.json" % item)
    else:
        if "hook" in only:
            targets.append(base + "/.agov/hook")
        if "docs" in only:
            targets.append(base + "/.agov/docs")
        if "knowledge" in only:
            targets.append(base + "/.agov/knowledge")
        if only - {"hook", "docs", "knowledge"}:
            targets += [base + "/.agov/hook", base + "/.agov/docs", base + "/.agov/knowledge"]
    return {"cap": "write", "targets": targets, "unresolved": unres}


HANDLERS = {
    "_plain_read": _plain_read,
    "_ai_doc_spec": _ai_doc_spec,
    "_mode_spec": _mode_spec,
    "_pending_spec": _pending_spec,
    "_proc_guard_spec": _proc_guard_spec,
    "_feedback_spec": _feedback_spec,
    "_check_all_spec": _check_all_spec,
    "_install_spec": _install_spec,
}


def dispatch(rel: str, args: list, env: dict = None) -> dict:
    """按规范路径执行对应效果处理器；未识别返回 None。"""
    key = CANONICAL.get(rel)
    if not key:
        return None
    spec = HANDLERS[key](args, env or {})
    spec = dict(spec)
    spec["script"] = rel.rsplit("/", 1)[-1]
    return spec
