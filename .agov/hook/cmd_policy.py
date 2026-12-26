"""命令行能力分析：把 shell 命令拆成段、识别动词、能力与真实写入目标。

供 gate / fs_guard 共用，替代原先“整条命令正则白名单 + 整串子串匹配受保护路径”。

设计：
- 判定按结构化解析（分段 → 去引号与重定向 → 动词 + 参数），不再靠单个大正则；
- 每段给出能力：read / write / delete / state / exec / eval / unknown；
- 只读按“动词 + 子命令 + 参数约束”判定；只读动词若带写出口
  （`sort -o`、`uniq <in> <out>`、`xxd in outfile`、`git --output`）按 write 处理；
- 已知治理脚本按“子命令 + 参数实例”声明效果：读输入 / 真实写目标 / 状态写 / 未知；
  解释器脚本路径只对白名单脚本作只读输入豁免，未知脚本与 `-c/-m` 维持全量 fail-closed；
- 写目标统一做静态变量展开：同命令内 `VAR=字面量`（含 PowerShell `$var = 字面量`）可传播；
  动态展开、通配、命令替换无法静态解析 → `unresolved_writes`，由 gate / fs_guard fail-closed；
- 宿主 shell 包装器统一解包：PowerShell `-Command`/`-c` 与 POSIX `bash/sh/zsh -c`（含 `-lc`）、
  `cmd /c` 都交回同一 `analyze()`，仅当内层全只读才判 read，嵌套包装器直接 exec；
- 解析失败（引号未闭合）返回 ok=False，调用方按非只读、fail-closed 处理。
"""
from __future__ import annotations

import os
import re

import _common as C
import py_analysis as PA
import script_effects as E
import shell_lex as L
from script_effects import expand_target, literal_value, resolve_targets, strip_quotes

READ_SIMPLE = {
    "ls", "dir", "pwd", "tree", "where", "which", "whoami", "hostname",
    "cd", "set-location", "sl", "pushd", "popd", "chdir",
    "cat", "type", "head", "tail", "more", "less", "wc", "file", "stat",
    "grep", "rg", "findstr", "select-string",
    "diff", "cmp", "comm", "cut", "tr", "nl", "tac", "rev",
    "od", "strings", "sha256sum", "md5sum", "shasum",
    "echo", "printf", "write-output", "out-string", "out-null",
    "get-childitem", "gci", "get-content", "gc", "get-item", "get-location",
    "test-path", "resolve-path", "get-filehash", "get-command", "get-process",
    "select-object", "sort-object", "where-object", "measure-object",
    "format-table", "format-list", "convertto-json",
    "date", "get-date", "netstat", "javap", "du", "tasklist",
    "true", "false", ":",
}

HTTP_READ_VERBS = {"curl", "wget", "invoke-webrequest", "iwr",
                   "invoke-restmethod", "irm"}

DELETE_VERBS = {"rm", "rmdir", "rd", "del", "erase", "remove-item", "ri",
                "unlink", "trash-put"}

WRITE_VERBS = {
    "mv", "move", "move-item", "cp", "copy", "copy-item", "robocopy", "xcopy",
    "rename-item", "ren", "touch", "mkdir", "md", "new-item", "ln",
    "tee", "tee-object", "set-content", "out-file", "add-content", "clear-content",
    "chmod", "chown", "truncate", "mknod",
}

EXEC_VERBS = {"python", "python3", "py", "node", "ruby", "perl", "php",
              "bash", "sh", "zsh", "pwsh", "powershell", "cmd",
              "invoke-expression", "iex"}

# POSIX shell / cmd 包装器：Codex 等宿主的 shell 工具常见形态是 `bash -lc "…"`、`cmd /c …`
POSIX_SHELL_VERBS = {"bash", "sh", "zsh", "dash", "cmd"}

GIT_READ_SUBCMDS = {"status", "log", "diff", "show", "describe", "rev-parse",
                    "ls-files", "blame", "check-ignore", "count-objects"}

# xargs 的带值选项：解析被调命令前先跳过选项与其值（-0/-r/-t/-p 无值）。
XARGS_VALUE_FLAGS = {"-I", "-n", "-L", "-P", "-s", "-d", "-E", "-a",
                     "--max-args", "--max-procs", "--replace", "--delimiter",
                     "--eof", "--max-lines", "--max-chars", "--arg-file"}

CONTROL_FLOW_WORDS = {
    "for", "while", "until", "if", "case", "select", "function",
    "do", "done", "then", "fi", "elif", "else", "esac",
}

# PowerShell Select-Object 的管道别名 `select`：仅当参数明确是只读属性名/Select-Object
# 参数时才归一为 select-object；POSIX `select x in ...; do ... done` 仍留在控制流表拒绝。
PS_SELECT_SWITCHES = {"unique", "wait"}
PS_SELECT_NUM_PARAMS = {"first", "last", "skip", "skiplast", "index"}
PS_SELECT_NAME_PARAMS = {"property", "expandproperty", "excludeproperty"}
PS_SELECT_POSIX_WORDS = CONTROL_FLOW_WORDS | {"in"}
PS_SELECT_NAME_RE = re.compile(r"^(?:\*|[A-Za-z_][A-Za-z0-9_.]*)$")
PS_SELECT_NUM_RE = re.compile(r"^\d+(?:\s*,\s*\d+)*$")


def _ps_select_name(value: str) -> bool:
    parts = [p.strip() for p in str(value).split(",")]
    return bool(parts) and all(PS_SELECT_NAME_RE.match(p) for p in parts)


def _ps_select_alias(args: list) -> bool:
    """`select` 是否明确为 PowerShell Select-Object 只读别名（fail-closed）。"""
    if not args:
        return False
    i = 0
    while i < len(args):
        raw = args[i]
        if not isinstance(raw, str):
            return False
        if getattr(raw, "is_dynamic", lambda: False)():
            return False
        a = strip_quotes(raw).strip()
        low = a.lower()
        if not a or low in PS_SELECT_POSIX_WORDS:
            return False
        if a.startswith("-"):
            param = low.lstrip("-")
            if param in PS_SELECT_SWITCHES:
                i += 1
                continue
            if param not in PS_SELECT_NUM_PARAMS and param not in PS_SELECT_NAME_PARAMS:
                return False
            if i + 1 >= len(args):
                return False
            val = args[i + 1]
            if not isinstance(val, str):
                return False
            if getattr(val, "is_dynamic", lambda: False)():
                return False
            v = strip_quotes(val).strip()
            if param in PS_SELECT_NUM_PARAMS:
                if not PS_SELECT_NUM_RE.match(v):
                    return False
            elif not _ps_select_name(v):
                return False
            i += 2
            continue
        if not _ps_select_name(a):
            return False
        i += 1
    return True

PS_GROUP_RE = re.compile(r"^@?\(")
PROP_CHAIN_RE = re.compile(r"^(?:\s*(?:\.[A-Za-z_][A-Za-z0-9_]*|\[\d+\]))*\s*$")
VAR_PROP_RE = re.compile(r"^\$[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*|\[\d+\])*$")
ASSIGN_PREFIX_RE = re.compile(r"^\$?[A-Za-z_][A-Za-z0-9_]*\s*=\s*")


def _strip_leading_assignments(text: str) -> str:
    """剥去段首静态赋值前缀，供括号表达式判定（赋值本身只影响 env 传播）。"""
    rest = (text or "").strip()
    while True:
        m = ASSIGN_PREFIX_RE.match(rest)
        if not m:
            return rest
        rest = rest[m.end():].strip()


def _matching_paren(text: str, open_index: int) -> int:
    """从 open_index 的 '(' 找到配对 ')'（引号/转义感知）；找不到返回 -1。"""
    depth, quote, i, n = 0, None, open_index, len(text)
    while i < n:
        ch = text[i]
        if quote:
            if quote == "'":
                if ch == "'":
                    quote = None
            elif ch == "\\" and i + 1 < n:
                i += 2
                continue
            elif ch == '"':
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _grouped_expr(seg: str):
    """识别 `(...)` / `@(...)` 加属性/索引链：返回内层文本；其它形态返回 None（走常规 fail-closed）。"""
    text = _strip_leading_assignments(seg)
    m = PS_GROUP_RE.match(text)
    if not m:
        return None
    open_index = m.end() - 1
    close = _matching_paren(text, open_index)
    if close < 0:
        return None
    if not PROP_CHAIN_RE.match(text[close + 1:]):
        return None
    inner = text[open_index + 1:close].strip()
    return inner or None


NULL_TARGETS = {"/dev/null", "nul", "$null", "nul:", "con"}

ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
PY_FLAG_RE = re.compile(r"^-?3(\.\d+)?$")


def _is_null_target(path: str) -> bool:
    t = strip_quotes(path).replace("\\", "/").lower()
    return t in NULL_TARGETS or t.endswith("/dev/null")


def split_segments(cmd: str):
    """兼容入口：委托 shell_lex（引号/转义感知分段）；引号未闭合返回 None。"""
    return L.split_segments(cmd)


def tokenize(seg: str) -> tuple:
    """兼容入口：返回 (tokens, writes)；词为 shell_lex.Word（str 子类，带动态标记）。"""
    parsed = L.parse_segment(seg)
    return parsed["tokens"], parsed["writes"]


def verb_of(token: str) -> str:
    t = strip_quotes(token).replace("\\", "/").strip()
    t = t.rsplit("/", 1)[-1].lower()
    for suf in (".exe", ".bat", ".cmd", ".ps1"):
        if t.endswith(suf):
            t = t[:-len(suf)]
    return t


# ---------------------------------------------------------------- 变量展开

def _extract_assignments(tokens: list) -> tuple:
    """剥离开头的赋值语句，返回 (剩余 tokens, 字面量赋值表, 动态赋值表)。

    支持 shell `NAME=value`、`NAME="a b"` 与 PowerShell `$name=value` / `$name = value`。
    Word 词携带引号/转义语义；字面量进入静态传播表，动态赋值只保留前缀供 build 白名单
    判定使用（展开仍标记 unresolved，不因传播而变成可信字面量）。
    """
    toks = list(tokens)
    assigns = {}
    dyn_assigns = {}
    while toks:
        t = toks[0]
        if isinstance(t, L.Word):
            res = t.assignment()
            if res is not None:
                name, value, literal = res
                if literal:
                    assigns[name] = value
                else:
                    dyn_assigns[name] = value
                toks.pop(0)
                continue
            break
        if ASSIGN_RE.match(t) and "=" in t:
            name, value = t.split("=", 1)
            if literal_value(value):
                assigns[name] = value
            else:
                dyn_assigns[name] = value
            toks.pop(0)
            continue
        m = re.match(r"^\$([A-Za-z_][A-Za-z0-9_]*)=(.*)$", t)
        if m:
            if literal_value(m.group(2)):
                assigns[m.group(1).lower()] = m.group(2)
            else:
                dyn_assigns[m.group(1).lower()] = m.group(2)
            toks.pop(0)
            continue
        break
    if (len(toks) >= 3
            and re.match(r"^\$[A-Za-z_][A-Za-z0-9_]*$", str(toks[0]))
            and toks[1] == "="):
        name, value = str(toks[0])[1:], toks[2]
        if literal_value(value):
            assigns[name.lower()] = str(value)
        else:
            dyn_assigns[name.lower()] = str(value)
        toks = toks[3:]
    return toks, assigns, dyn_assigns


# ---------------------------------------------------------------- 脚本效果表

HEREDOC_RE = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")


def _heredoc_body(raw: str) -> str:
    """从分段原文提取第一个 heredoc 的正文（供 Python 内联脚本静态分析）。"""
    text = raw or ""
    m = HEREDOC_RE.search(text)
    if not m:
        return ""
    delim = m.group(2)
    lines = text.splitlines()
    start = None
    for idx, line in enumerate(lines):
        if m.group(0) in line:
            start = idx + 1
            break
    if start is None:
        return ""
    body = []
    for line in lines[start:]:
        if line.strip() == delim:
            break
        body.append(line)
    return "\n".join(body)


def _python_exec_spec(args: list, cwd: str = None, env: dict = None,
                      raw_seg: str = "") -> dict:
    """解释器调用：脚本路径与 `python -m` 模块都解析到 script_effects 单一真源。

    `python -c` 与 `python -`（heredoc 正文）交 py_analysis 做静态分析：
    严格只读白名单放行；其余维持 exec，并带上脚本文本供 build 受保护路径分析。
    """
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("-V", "--version"):
            return {"cap": "read"}
        if a == "-X" and i + 1 < len(args) and args[i + 1] == "utf8":
            i += 2
            continue
        if a == "-Xutf8":
            i += 1
            continue
        if PY_FLAG_RE.match(a):
            i += 1
            continue
        if a == "-m":
            if i + 1 >= len(args):
                return {"cap": "exec"}
            rel = E.resolve_module(args[i + 1], cwd)
            if not rel:
                return {"cap": "exec"}
            rest = [strip_quotes(x) for x in args[i + 2:]]
            return E.dispatch(rel, rest, env or {}) or {"cap": "exec"}
        if a == "-c":
            if i + 1 >= len(args):
                return {"cap": "exec"}
            code = args[i + 1]
            if getattr(code, "is_dynamic", lambda: False)():
                return {"cap": "exec"}
            text = str(code)
            return {"cap": "read" if PA.readonly_expr(text) else "exec", "code": text}
        if a == "-":
            code = _heredoc_body(raw_seg)
            cap = "read" if (code and PA.readonly_expr(code)) else "exec"
            return {"cap": cap, "code": code, "heredoc": True}
        if a in ("-c", "-e") or a.startswith("-"):
            return {"cap": "exec"}
        break
    if i >= len(args):
        return {"cap": "exec"}                  # 裸解释器进 REPL
    script = args[i]
    rest = [strip_quotes(x) for x in args[i + 1:]]
    rel = E.resolve_script(script, cwd)
    if not rel:
        return {"cap": "exec"}
    env2 = dict(env or {})
    if cwd and not env2.get("_cwd"):
        env2["_cwd"] = cwd
    return E.dispatch(rel, rest, env2) or {"cap": "exec"}


AWK_VALUE_FLAGS = {"-v", "--assign", "-F", "--field-separator"}
AWK_UNSAFE_RE = re.compile(r"\b(system|close|fflush|nextfile)\s*\(")
AWK_PRINT_REDIR_RE = re.compile(r"\bprint(?:f)?\b[^;\n]*>>?")
AWK_PIPE_RE = re.compile(r"\|\s*getline\b|\|\s*\"|\"\s*\|\s*getline")


def _awk_spec(args: list, env: dict = None) -> dict:
    """awk 保守只读：合并所有 -e/--source 程序后扫描；未知选项与扩展加载一律拒绝。

    白名单选项：-F/--field-separator、-v/--assign、-e/--source（可多个，含贴写与 = 形式）、
    --、-i inplace（按 write）；-f/--file、-l/--load、非 inplace 的 -i 与其它未知 - 选项 → unknown。
    """
    raw = [strip_quotes(a) for a in args]
    programs, operands = [], []
    inplace = False
    saw_source = False
    end_opts = False
    i = 0

    def take_value(pos):
        return raw[pos + 1] if pos + 1 < len(raw) else None

    while i < len(raw):
        a = raw[i]
        low = a.lower()
        if end_opts:
            if not saw_source and not programs:
                programs.append(a)
            else:
                operands.append(a)
            i += 1
            continue
        if a == "--":
            end_opts = True
            i += 1
            continue
        if low in ("-f", "--file") or low.startswith("--file="):
            return {"cap": "unknown"}          # 程序来自文件，无法静态判定
        if low in ("-l", "--load") or low.startswith("--load="):
            return {"cap": "unknown"}          # 扩展加载
        if low in ("-i", "--include"):
            if i + 1 < len(raw) and raw[i + 1].lower() == "inplace":
                inplace = True
                i += 2
                continue
            return {"cap": "unknown"}
        if low == "--in-place" or low.startswith("--include=inplace"):
            inplace = True
            i += 1
            continue
        if low in ("-e", "--source"):
            val = take_value(i)
            if val is None:
                return {"cap": "unknown"}
            programs.append(val)
            saw_source = True
            i += 2
            continue
        if low.startswith("--source="):
            programs.append(a.split("=", 1)[1])
            saw_source = True
            i += 1
            continue
        if a.startswith("-e") and len(a) > 2:
            programs.append(a[2:])
            saw_source = True
            i += 1
            continue
        if low in AWK_VALUE_FLAGS:
            if take_value(i) is None:
                return {"cap": "unknown"}
            i += 2
            continue
        if low.startswith("--assign=") or low.startswith("--field-separator="):
            i += 1
            continue
        if (a.startswith("-v") and len(a) > 2) or (a.startswith("-F") and len(a) > 2):
            i += 1
            continue
        if low.startswith("-"):
            return {"cap": "unknown"}          # 未知选项（含 -W/-M/-b 等）一律拒绝
        if not saw_source and not programs:
            programs.append(a)
        else:
            operands.append(a)
        i += 1
    if not programs:
        return {"cap": "unknown"}
    text = "\n".join(str(p) for p in programs)
    if (AWK_UNSAFE_RE.search(text) or AWK_PRINT_REDIR_RE.search(text)
            or ">>" in text or AWK_PIPE_RE.search(text)):
        return {"cap": "unknown"}
    if inplace:
        targets, unresolved = [], False
        for item in operands:
            val, unres = expand_target(item, env or {})
            targets.append(val)
            unresolved = unresolved or unres
        return {"cap": "write", "targets": targets, "unresolved": unresolved}
    return {"cap": "read"}


def _is_python(verb: str) -> bool:
    return verb in ("python", "python3", "py") or bool(
        re.match(r"^python\d+(?:\.\d+)?$", verb))


def _powershell_cap(args: list, cwd: str = None, env: dict = None) -> str:
    """PowerShell `-Command` 包装器：仅当内层脚本全为只读时才判 read。

    - 只认 `-Command` / `-c`，其余（-EncodedCommand/-File 等）维持 exec；
    - 内层含嵌套 powershell/pwsh 时不递归，直接 exec（fail-closed）；
    - 内层含写/删/未知命令/命令替换 → analyze 不会给 all_read，仍为 exec。
    """
    lowered = [strip_quotes(a).lower() for a in args]
    script = None
    for i, a in enumerate(lowered):
        if a in ("-command", "-c"):
            script = " ".join(strip_quotes(x) for x in args[i + 1:])
            break
        if a.startswith("-encodedcommand") or a in ("-ec", "-e", "-file", "-f"):
            return "exec"
    if not script or not script.strip():
        return "exec"
    low = script.lower()
    if "powershell" in low or "pwsh" in low:
        return "exec"
    inner = analyze(script)
    if inner.get("ok") and inner.get("all_read"):
        return "read"
    return "exec"


def _posix_shell_cap(verb: str, args: list, cwd: str = None, env: dict = None) -> str:
    """POSIX shell / cmd 包装器：仅当内层脚本全为只读时才判 read。

    Codex 等宿主的 shell 工具会把命令包成 `bash -lc "…"`、`sh -c …`、`cmd /c …`；
    不解包会让 plan 下所有只读命令落进 exec 被拒，闸门等于失效。

    - 只认 `-c`（含 `-lc`/`-ec` 这类组合）与 cmd 的 `/c`；
      其余形态（`bash script.sh`、`-s` 从 stdin 读、裸解释器、cmd `/k`）维持 exec；
    - 内层再出现 shell 包装器时不递归，直接 exec（fail-closed）；
    - 内层含写/删/未知命令或命令替换时 analyze 不会给 all_read，仍为 exec。
    """
    raw = [strip_quotes(a) for a in args]
    script = None
    for i, a in enumerate(raw):
        low = a.lower()
        if verb == "cmd":
            if low == "/c":
                script = " ".join(raw[i + 1:])
                break
            if low == "/k":
                return "exec"                      # /k 保留交互命令行，按 exec
            continue
        if a == "--":
            break
        if re.match(r"^-[a-z]*c[a-z]*$", low):
            script = " ".join(raw[i + 1:])
            break
        if low.startswith("-"):
            continue
        return "exec"                              # `bash script.sh` 走脚本文件，不静态判定
    if not script or not script.strip():
        return "exec"
    if re.search(r"(?<![\w-])(bash|sh|zsh|dash|cmd|powershell|pwsh)(?![\w-])",
                 script.lower()):
        return "exec"                              # 嵌套包装器不递归
    inner = analyze(script)
    if inner.get("ok") and inner.get("all_read"):
        return "read"
    return "exec"


# ---------------------------------------------------------------- 动词细节

def _git_cap(args: list, env: dict) -> dict:
    for i, a in enumerate(args):
        if a == "--output" or a.startswith("--output="):
            if "=" in a:
                raw = a.split("=", 1)[1]
            else:
                raw = args[i + 1] if i + 1 < len(args) else ""
            if not str(raw).strip():
                return {"cap": "write", "targets": [""], "unresolved": True}
            val, unres = expand_target(raw, env or {})
            return {"cap": "write", "targets": [val], "unresolved": unres}
    rest = []
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("-C", "-c", "--git-dir", "--work-tree"):
            i += 2
            continue
        if a.startswith("-"):
            i += 1
            continue
        rest = args[i:]
        break
    if not rest:
        return {"cap": "unknown", "subcmd": ""}
    sub, tail = rest[0], rest[1:]
    low = sub.lower()
    if sub in GIT_READ_SUBCMDS:
        return {"cap": "read", "subcmd": low}
    if sub == "stash":
        action = ""
        for t in tail:
            if not str(t).startswith("-"):
                action = str(t).lower()
                break
        if action in ("list", "show"):
            return {"cap": "read", "subcmd": "stash " + action}
        return {"cap": "unknown", "subcmd": "stash"}
    if sub == "branch":
        if not tail:
            return {"cap": "read", "subcmd": low}
        allowed = {"-a", "-r", "-v", "-vv", "--all", "--list", "--show-current",
                   "--verbose", "-av", "-rv", "-avv"}
        return {"cap": "read" if all(x in allowed for x in tail) else "unknown",
                "subcmd": low}
    if sub == "remote":
        action = ""
        for t in tail:
            if not str(t).startswith("-"):
                action = str(t).lower()
                break
        subcmd = ("remote " + action) if action else "remote"
        if not tail:
            return {"cap": "read", "subcmd": subcmd}
        if tail[0] in ("-v", "--verbose", "show", "get-url"):
            return {"cap": "read", "subcmd": subcmd}
        return {"cap": "unknown", "subcmd": subcmd}
    if sub == "config":
        if any(a in ("--add", "--replace-all", "--unset", "--unset-all",
                     "--remove-section", "--rename-section", "--edit", "-e")
               for a in tail):
            return {"cap": "unknown", "subcmd": low}
        readonly = ("--get", "--get-all", "--get-regexp", "--get-urlmatch",
                    "--list", "-l")
        if tail and (tail[0] in readonly or tail[0].startswith("--get=")
                     or tail[0].startswith("--get-regexp=")):
            return {"cap": "read", "subcmd": low}
        return {"cap": "unknown", "subcmd": low}
    return {"cap": "unknown", "subcmd": low}


def _gh_cap(args: list) -> str:
    """gh 只读子命令白名单；其余（issue create、pr merge 等）仍未知。”"""
    toks = [str(a) for a in args if not str(a).startswith("-")]
    if not toks:
        return "read" if any(str(a) in ("--version", "-h", "--help") for a in args) else "unknown"
    pairs = {("auth", "status"), ("repo", "view"), ("repo", "list"),
             ("pr", "view"), ("pr", "list"), ("pr", "status"),
             ("issue", "view"), ("issue", "list"), ("release", "view"),
             ("release", "list"), ("run", "view"), ("run", "list")}
    if len(toks) >= 2 and (toks[0].lower(), toks[1].lower()) in pairs:
        return "read"
    return "unknown"


def _node_cap(args: list) -> str:
    """仅 node --version / -v 视为只读；执行脚本走 exec。”
    """
    if args and all(str(a) in ("--version", "-v") for a in args):
        return "read"
    return "exec"


def _http_cap(verb: str, args: list, env: dict) -> dict:
    """网络访问资料默认按只读；写盘/上传/POST 等按写操作处理。”

    - curl 默认只读；-o/--output 等写文件目标作为显式写目标，-O 目标动态 unresolved；
    - wget 默认下载到当前目录按写处理；--spider / -O - 为只读；
    - Invoke-WebRequest / iwr / Invoke-RestMethod / irm 无 -OutFile/写方法时只读。
    """
    raw = [str(a) for a in args]
    low = [a.lower() for a in raw]
    write_flags = {"-o", "--output", "-T", "--upload-file", "-d", "--data",
                   "--data-raw", "--data-binary", "--data-urlencode", "-F", "--form",
                   "--cookie-jar", "-c", "--dump-header", "-D", "--trace",
                   "--trace-ascii", "--stderr", "-K", "--config"}
    if verb == "curl":
        if any(a in write_flags for a in low):
            targets, unresolved = [], False
            i = 0
            while i < len(args):
                a = low[i]
                if a in ("-o", "--output"):
                    if i + 1 < len(args):
                        val, unres = expand_target(args[i + 1], env or {})
                        targets.append(val)
                        unresolved = unresolved or unres
                    else:
                        unresolved = True
                    i += 2
                    continue
                if a.startswith("--output="):
                    val, unres = expand_target(raw[i].split("=", 1)[1], env or {})
                    targets.append(val)
                    unresolved = unresolved or unres
                i += 1
            if "-O" in [str(x) for x in args] or "--remote-name" in low:
                unresolved = True
            return {"cap": "write", "targets": targets, "unresolved": unresolved}
        for i, a in enumerate(low):
            if a in ("-x", "--request"):
                method = low[i + 1] if i + 1 < len(low) else ""
                if method not in ("get", "head", "options", ""):
                    return {"cap": "write", "targets": []}
            if a.startswith("--request="):
                method = a.split("=", 1)[1]
                if method not in ("get", "head", "options", ""):
                    return {"cap": "write", "targets": []}
        return {"cap": "read"}
    if verb == "wget":
        if "--spider" in low:
            return {"cap": "read"}
        for i, a in enumerate(low):
            if a in ("-o", "--output-document") and i + 1 < len(low):
                dest = raw[i + 1].strip().strip('"').strip("'")
                if dest in ("-", "/dev/stdout"):
                    return {"cap": "read"}
                val, unres = expand_target(args[i + 1], env or {})
                return {"cap": "write", "targets": [val], "unresolved": unres}
        return {"cap": "write", "targets": []}
    # PowerShell HTTP 客户端
    if any(a in ("-outfile", "-infile", "-body", "--outfile") for a in low):
        targets, unresolved = [], False
        for i, a in enumerate(low):
            if a in ("-outfile", "--outfile") and i + 1 < len(args):
                val, unres = expand_target(args[i + 1], env or {})
                targets.append(val)
                unresolved = unresolved or unres
        return {"cap": "write", "targets": targets, "unresolved": unresolved}
    for i, a in enumerate(low):
        if a == "-method" and i + 1 < len(low):
            if low[i + 1] not in ("get", "head", "options"):
                return {"cap": "write", "targets": []}
        if a.startswith("-method="):
            if a.split("=", 1)[1] not in ("get", "head", "options"):
                return {"cap": "write", "targets": []}
    return {"cap": "read"}


def _sed_cap(args: list) -> str:
    if any(a in ("-i", "--in-place") or a.startswith("--in-place=")
           or re.match(r"^-[A-Za-z]*i", a) for a in args):
        return "write"
    if any(a in ("-f", "--file") or a.startswith("--file=")
           or re.match(r"^-[A-Za-z]*f", a) for a in args):
        return "unknown"                        # 脚本内容来自文件，无法静态判定
    scripts = []
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("-e", "--expression"):
            if i + 1 < len(args):
                scripts.append(args[i + 1])
            i += 2
            continue
        if a.startswith("--expression="):
            scripts.append(a.split("=", 1)[1])
            i += 1
            continue
        if a.startswith("-"):
            i += 1
            continue
        scripts.append(a)
        break
    for s in scripts:
        if re.search(r"(?:^|[;\n}])\s*(?:[0-9$,]+!?)?\s*[wWe](?:\s|$|/)", s):
            return "unknown"
        if re.search(r"s(.).*?\1[^\s;]*[wWe](?:\s|$)", s):
            return "unknown"
    return "read"


def _split_operands(args: list, value_flags: tuple = ()) -> list:
    ops = []
    i = 0
    while i < len(args):
        a = args[i]
        if a in value_flags:
            i += 2
            continue
        if a.startswith("-"):
            i += 1
            continue
        ops.append(a)
        i += 1
    return ops


def _sort_spec(args: list, env: dict) -> dict:
    raw, found, missing = None, False, False
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("-o", "--output"):
            found = True
            if i + 1 < len(args):
                raw = args[i + 1]
            else:
                missing = True
            break
        if a.startswith("--output="):
            found = True
            raw = a.split("=", 1)[1]
            break
        if a.startswith("-o") and len(a) > 2:
            found = True
            raw = a[2:]
            break
        i += 1
    if not found:
        return {"cap": "read"}
    if missing or not str(raw or "").strip():
        return {"cap": "write", "targets": [""], "unresolved": True}
    val, unres = expand_target(raw, env or {})
    return {"cap": "write", "targets": [val], "unresolved": unres}


def find_mutating(args: list) -> bool:
    return any(
        a in ("-delete", "-exec", "-execdir", "-ok", "-okdir",
              "-fprint", "-fprint0", "-fprintf", "-fls")
        for a in args
    )


CD_VERBS = ("cd", "set-location", "sl", "chdir", "pushd")
POPD_VERBS = ("popd",)


def _cd_dest(verb: str, args: list, cwd: str) -> str:
    targets = [a for a in args if not a.startswith("-") and not a.startswith("/")]
    targets = [a for a in targets if a not in ("/d",)]
    if not targets:
        return cwd
    dest = strip_quotes(targets[-1]).replace("\\", "/")
    if os.path.isabs(dest):
        return os.path.normpath(dest)
    return os.path.normpath(os.path.join(cwd, dest))


PS_VALUE_FLAGS = {
    "-value", "-encoding", "-itemtype", "-type", "-language", "-inputobject",
    "-property", "-stream", "-delimiter", "-width", "-erroraction",
    "-warningaction", "-informationaction", "-verbose", "-debug", "-whatif", "-confirm",
}
PS_PATH_FLAGS = {"-path", "-literalpath", "-filepath", "-destination", "-outfile"}
PS_CONTENT_VERBS = {"set-content", "add-content", "out-file", "clear-content", "tee-object"}


def _ps_expr_like(token) -> bool:
    """PowerShell 表达式/脚本块/类型字面量不是文件路径，不作为写目标。"""
    s = strip_quotes(token).strip()
    if not s:
        return False
    if s.startswith(("{", "@(", "@{", "}", "$(", "<(")):
        return True
    return bool(re.match(r"^\[[A-Za-z_][A-Za-z0-9_.]*\]::", s))


def _write_operands(verb: str, args: list) -> list:
    """写动词的目标参数：跳过 PowerShell 选项值与内容值（如 -Value），只留路径。"""
    targets, positionals = [], []
    i = 0
    while i < len(args):
        a = args[i]
        low = a.lower() if isinstance(a, str) else ""
        if low in PS_PATH_FLAGS:
            if i + 1 < len(args):
                targets.append(args[i + 1])
            i += 2
            continue
        if low in PS_VALUE_FLAGS:
            i += 2
            continue
        if low.startswith("-"):
            i += 1
            continue
        positionals.append(a)
        i += 1
    if verb in PS_CONTENT_VERBS:
        return targets or positionals[:1]
    return targets + positionals


def _finalize_targets(info: dict, env: dict) -> None:
    """汇总该段真实写/删目标，并做静态变量展开。"""
    cap = info.get("cap")
    if cap not in ("write", "delete"):
        info["targets"] = []
        return
    verb = info.get("verb") or ""
    tokens = info.get("tokens") or []
    args = tokens[1:] if tokens else []
    raw_targets = []
    raw_targets.extend(info.get("writes") or [])
    raw_targets.extend(info.get("declared_targets") or [])
    if verb in DELETE_VERBS:
        raw_targets.extend(delete_targets(verb, args))
    elif verb == "find":
        raw_targets.extend(_operands(args))
    elif verb in ("mv", "move", "move-item", "rename-item", "ren"):
        raw_targets.extend(_operands(args))           # 源与目标都算（移动会移走源）
    elif verb in ("cp", "copy", "copy-item", "xcopy", "robocopy"):
        ops = _operands(args)
        if len(ops) >= 2:
            raw_targets.append(ops[-1])               # 复制只关心落点
    elif verb == "sed":
        raw_targets.extend(_operands(args))
    elif verb in WRITE_VERBS:
        raw_targets.extend(_write_operands(verb, args))
    final = []
    unresolved = bool(info.get("unresolved_writes"))
    unresolved_raw = []
    for t in raw_targets:
        if not str(t or "").strip() or _ps_expr_like(t):
            continue
        val, unres = expand_target(t, env)
        if unres:
            unresolved = True
            unresolved_raw.append(str(t))
        final.append(val)
    info["targets"] = final
    info["unresolved_writes"] = unresolved
    info["unresolved_raw"] = unresolved_raw


def _xargs_cap(args: list) -> str:
    """xargs 后接的显式命令为只读白名单命令时按只读处理；否则保持拒绝。"""
    i = 0
    while i < len(args):
        raw = args[i]
        if getattr(raw, "is_dynamic", lambda: False)():
            return "unknown"
        a = strip_quotes(raw).strip()
        low = a.lower()
        if low in XARGS_VALUE_FLAGS:
            i += 2
            continue
        if low.startswith("-"):
            i += 1
            continue
        break
    if i >= len(args):
        return "unknown"
    raw = args[i]
    if getattr(raw, "is_dynamic", lambda: False)():
        return "unknown"
    verb = verb_of(strip_quotes(raw))
    if verb in READ_SIMPLE or verb == "find":
        return "read"
    return "unknown"


def _ps_block_cap(seg: str, cwd: str = None, env: dict = None) -> str:
    """PowerShell ForEach-Object 脚本块：块内全部命令只读才按只读处理。"""
    start, end = seg.find("{"), seg.rfind("}")
    if start < 0 or end <= start:
        return "unknown"
    inner = seg[start + 1:end].strip()
    if not inner:
        return "read"
    sub = analyze(inner)
    if sub.get("ok") and sub.get("segments") and sub.get("all_read"):
        return "read"
    return "unknown"


def _merge_ps_blocks(segs: list) -> list:
    """把跨管道断开的 PowerShell 脚本块（`{... | ...}`）合并回同一段再分类。"""
    out, i = [], 0
    while i < len(segs):
        s = segs[i]
        low = s.strip().lower()
        if ("{" in s and "}" not in s
                and (low.startswith("foreach-object") or low.startswith("where-object")
                     or low.startswith("select-object"))):
            parts = [s]
            i += 1
            while i < len(segs):
                parts.append(segs[i])
                if "}" in segs[i]:
                    i += 1
                    break
                i += 1
            out.append(" | ".join(parts))
        else:
            out.append(s)
            i += 1
    return out


def classify_segment(seg: str, cwd: str = None, env: dict = None) -> dict:
    parsed = L.parse_segment(seg)
    tokens = parsed["tokens"]
    writes = parsed["writes"]
    raw_tokens = list(tokens)
    env = dict(env or {})
    tokens, assigns, dyn_assigns = _extract_assignments(tokens)
    for k, v in assigns.items():
        env[k] = v
        env[k.lower()] = v
    for k, v in dyn_assigns.items():
        env[k] = v
        env[k.lower()] = v
    info = {
        "raw": seg,
        "verb": "",
        "cap": "unknown",
        "tokens": tokens,
        "all_tokens": raw_tokens,
        "writes": writes,
        "has_data_region": bool(parsed.get("has_data_region")),
        "assigns": assigns,
        "dynamic_assigns": dyn_assigns,
        "script": "",
        "subcmd": "",
        "declared_targets": [],
        "targets": [],
        "unresolved_writes": False,
        "unresolved_raw": [],
        "python_code": "",
        "python_heredoc": False,
        "env": env,
    }
    if not parsed.get("ok"):
        info["cap"] = "exec"
        return info
    if parsed.get("has_cmd_sub"):
        info["cap"] = "eval"
        return info
    if not tokens:
        if writes:
            info["cap"] = "write"
        else:
            info["cap"] = "read" if assigns else "unknown"
        _finalize_targets(info, env)
        return info
    inner = _grouped_expr(seg)
    if inner is not None:
        info["verb"] = "("
        inner_res = analyze(inner)
        info["cap"] = ("read" if (inner_res.get("ok") and inner_res.get("segments")
                                 and inner_res.get("all_read")) else "unknown")
        _finalize_targets(info, env)
        return info
    if len(tokens) == 1 and VAR_PROP_RE.match(strip_quotes(tokens[0])):
        info["verb"] = "expr"
        info["cap"] = "read"
        _finalize_targets(info, env)
        return info
    verb = verb_of(tokens[0])
    args = tokens[1:]
    if verb == "select" and _ps_select_alias(args):
        verb = "select-object"                  # PowerShell 只读别名；POSIX select 仍按控制流
    info["verb"] = verb
    cap = "unknown"
    declared, unresolved, subcmd = None, False, ""
    if verb in DELETE_VERBS:
        cap = "delete"
    elif verb in WRITE_VERBS:
        cap = "write"
    elif verb == "sed":
        cap = _sed_cap(args)
    elif verb == "find":
        cap = "delete" if find_mutating(args) else "read"
    elif verb == "git":
        spec = _git_cap([strip_quotes(a) for a in args], env)
        cap, declared, unresolved = spec.get("cap", "unknown"), spec.get("targets"), spec.get("unresolved", False)
        subcmd = spec.get("subcmd", "")
    elif verb == "gh":
        cap = _gh_cap(args)
    elif verb == "node":
        cap = _node_cap([str(a) for a in args])
    elif verb in HTTP_READ_VERBS:
        spec = _http_cap(verb, args, env)
        cap, declared, unresolved = spec.get("cap", "unknown"), spec.get("targets"), spec.get("unresolved", False)
    elif verb in ("powershell", "pwsh"):
        cap = _powershell_cap(args, cwd, env)
    elif verb in POSIX_SHELL_VERBS:
        cap = _posix_shell_cap(verb, args, cwd, env)
    elif _is_python(verb) or verb in EXEC_VERBS:
        if _is_python(verb):
            spec = _python_exec_spec(args, cwd, env, seg)
        else:
            spec = {"cap": "exec"}
        cap = spec.get("cap", "exec")
        declared = spec.get("targets")
        unresolved = spec.get("unresolved", False)
        info["script"] = spec.get("script", "")
        info["python_code"] = spec.get("code", "")
        info["python_heredoc"] = bool(spec.get("heredoc"))
        subcmd = spec.get("subcmd", "")
    elif verb == "awk":
        spec = _awk_spec(args, env)
        cap, declared, unresolved = (spec.get("cap", "unknown"), spec.get("targets"),
                                     spec.get("unresolved", False))
    elif verb == "uniq":
        ops = _split_operands(args, ("-f", "--skip-fields", "-s", "--skip-chars",
                                     "-w", "--check-chars"))
        if len(ops) >= 2:
            cap, declared = "write", [ops[1]]
        else:
            cap = "read"
    elif verb == "xxd":
        ops = _split_operands(args, ("-c", "-g", "-l", "-s", "-n", "-o",
                                     "-cols", "-groupsize", "-len", "-seek",
                                     "-name", "-offset"))
        if len(ops) >= 2:
            cap, declared = "write", [ops[1]]
        else:
            cap = "read"
    elif verb == "sort":
        spec = _sort_spec(args, env)
        cap, declared, unresolved = spec.get("cap", "read"), spec.get("targets"), spec.get("unresolved", False)
    elif verb == "date":
        if any(a in ("-s", "--set") or a.startswith("--set=") for a in args):
            cap = "write"                      # 设置系统时间不算只读
        else:
            cap = "read"
    elif verb in READ_SIMPLE:
        cap = "read"
    elif verb == "xargs":
        cap = _xargs_cap(args)
    elif verb == "foreach-object":
        cap = _ps_block_cap(seg, cwd, env)
    else:
        cap = "unknown"

    if writes and cap in ("read", "unknown"):
        cap = "write"
    info["cap"] = cap
    info["subcmd"] = subcmd
    info["declared_targets"] = declared or []
    info["unresolved_writes"] = bool(unresolved)
    _finalize_targets(info, env)
    return info


def analyze(cmd: str) -> dict:
    """解析整条命令；为每个分段附带执行时的有效工作目录与静态变量环境。

    `cd .agov/hook && ...` 这类写法后续分段的相对路径按切换后的目录解析，
    避免相对路径绕过受保护判定。popd 用简单栈恢复。
    """
    segs = split_segments(cmd)
    if segs is None:
        return {"ok": False, "segments": [], "all_read": False}
    segs = _merge_ps_blocks(segs)
    cwd = str(C.repo_root())
    env = {}
    stack = []
    segments = []
    for s in segs:
        seg = classify_segment(s, cwd=cwd, env=env)
        seg["cwd"] = cwd
        for k, v in (seg.get("assigns") or {}).items():
            env[k] = v
            env[k.lower()] = v
        for k, v in (seg.get("dynamic_assigns") or {}).items():
            env[k] = v
            env[k.lower()] = v
        verb = seg.get("verb") or ""
        tokens = seg.get("tokens") or []
        args = [strip_quotes(a) for a in tokens[1:]]
        if verb in CD_VERBS:
            dest = _cd_dest(verb, args, cwd)
            if verb == "pushd":
                stack.append(cwd)
            cwd = dest
        elif verb in POPD_VERBS:
            cwd = stack.pop() if stack else cwd
        segments.append(seg)
    return {
        "ok": True,
        "segments": segments,
        "all_read": bool(segments) and all(s["cap"] == "read" for s in segments),
    }


CF_DENY_WORDS = {"select", "case", "function"}
CF_HEADER_CMD_WORDS = {"if", "while", "until", "elif"}
CF_BODY_WORDS = {"do", "then", "else", "elif"}
CF_CLOSE_WORDS = {"done", "fi", "esac"}


def _strip_first_word(raw: str) -> str:
    m = re.match(r"^\s*(?:\"[^\"]*\"|'[^']*'|\S+)\s*(.*)$", raw or "", re.S)
    return m.group(1) if m else ""


def _residual_text_readonly(text: str, cwd: str = None, env: dict = None,
                            depth: int = 0) -> bool:
    if depth > 8:
        return False
    segs = L.split_segments(text)
    if segs is None:
        return False
    for s in segs:
        seg = classify_segment(s, cwd=cwd, env=env)
        if not _segment_residual_readonly(seg, depth + 1):
            return False
    return True


def _segment_residual_readonly(seg: dict, depth: int = 0) -> bool:
    """控制流段剥离后残余是否只读：仅放行 for/if/while/until 体段全 read。"""
    verb = (seg.get("verb") or "").lower()
    raw = seg.get("raw") or ""
    tokens = seg.get("tokens") or []
    first = str(tokens[0]).lower() if tokens else ""
    if verb in CF_DENY_WORDS or first == "select":
        return False
    if verb in CF_CLOSE_WORDS:
        return len(tokens) == 1
    if verb == "for":
        toks = [str(t) for t in tokens]
        if len(toks) < 3 or toks[2] != "in":
            return False
        for t in tokens[3:]:
            if getattr(t, "is_dynamic", lambda: False)():
                return False
        return True
    if verb == "if":
        m = re.match(r"(?is)^\s*if\s*\((.*?)\)\s*\{(.*)\}\s*$", raw)
        if m:
            cond, body = m.group(1).strip(), m.group(2).strip()
            if not _residual_text_readonly(cond, seg.get("cwd"), seg.get("env"), depth):
                return False
            inner = body.strip().strip("{}").strip()
            return True if not inner else _residual_text_readonly(
                inner, seg.get("cwd"), seg.get("env"), depth)
    if verb in (CF_HEADER_CMD_WORDS | CF_BODY_WORDS):
        rest = _strip_first_word(raw)
        if not rest.strip():
            return True
        return _residual_text_readonly(rest, seg.get("cwd"), seg.get("env"), depth)
    return seg.get("cap") == "read"


def control_flow_all_read(segments: list) -> bool:
    """控制流命令：剥离控制流关键字/头段后，残余命令全部 read 才为 True。"""
    segs = segments or []
    has_cf = any((s.get("verb") or "").lower() in CONTROL_FLOW_WORDS for s in segs)
    if not has_cf:
        return False
    return all(_segment_residual_readonly(s) for s in segs)


def build_target_allowed(target: str, base: str = None, guards: list = None) -> bool:
    """build 模式白名单目标：必须在仓库 build/ 子树内（不含 build 本身）且不命中受保护路径。"""
    text = str(target or "").strip().strip('"').strip("'")
    if not text:
        return False
    flat = text.replace("\\", "/")
    if any(part == ".." for part in flat.split("/")):
        return False
    work = base or str(C.repo_root())
    if C.path_hit_protected(text, guards if guards is not None else C.protected_guards(), base=work):
        return False
    if re.match(r"^[A-Za-z]:", flat) or flat.startswith("/"):
        abs_path = os.path.normpath(flat)
    else:
        abs_path = os.path.normpath(os.path.join(work, flat))
    low = os.path.normcase(abs_path)
    broot = os.path.normcase(os.path.normpath(
        os.path.join(str(C.governed_root(work)), "build")))
    return low.startswith(broot + os.sep)


def has_recursive(args: list, verb: str) -> bool:
    for a in args:
        low = a.lower()
        if low in ("--recursive", "-recurse"):
            return True
        if re.match(r"^-[a-z]*r[a-z]*$", low) and verb in ("rm", "rd", "rmdir", "ri"):
            return True
        if low in ("/s",) and verb in ("del", "rd", "rmdir", "erase"):
            return True
    return False


def delete_targets(verb: str, args: list) -> list:
    """提取删除命令的显式目标；跳过选项与 PowerShell 参数名。"""
    out = []
    for a in args:
        low = a.lower()
        if low in ("-path", "-literalpath") and verb in ("remove-item", "ri"):
            continue
        if a.startswith("-"):
            continue
        if a.startswith("/") and verb in ("del", "erase", "rd", "rmdir") and "/" not in a[1:]:
            continue
        if "," in a:
            out.extend(x.strip() for x in a.split(",") if x.strip())
        else:
            out.append(a)
    return [x for x in out if x]


def _operands(args: list) -> list:
    """非选项参数（PowerShell 风格选项以 - 开头，cmd 受保护开关以 / 开头）。"""
    out = []
    for a in args:
        if a.startswith("-"):
            continue
        if a.startswith("/") and "/" not in a[1:] and len(a) == 2:
            continue
        out.append(a)
    return out


def mutation_targets(seg: dict) -> list:
    """该段真正会被写/删/移走的路径（受保护路径检查用）。"""
    if "targets" in seg:
        return list(seg.get("targets") or [])
    verb = seg.get("verb") or ""
    tokens = seg.get("tokens") or []
    args = tokens[1:] if tokens else []
    targets = list(seg.get("writes") or [])
    targets.extend(seg.get("declared_targets") or [])
    if verb in DELETE_VERBS:
        targets.extend(delete_targets(verb, args))
    elif verb == "find":
        targets.extend(_operands(args))
    elif verb in ("mv", "move", "move-item", "rename-item", "ren"):
        targets.extend(_operands(args))
    elif verb in ("cp", "copy", "copy-item", "xcopy", "robocopy"):
        ops = _operands(args)
        if len(ops) >= 2:
            targets.append(ops[-1])
    elif verb == "sed":
        targets.extend(_operands(args))
    elif verb in WRITE_VERBS:
        targets.extend(_operands(args))
    return [t for t in targets if t]
