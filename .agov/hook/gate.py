"""总闸：mode + 工具 + 命令 → 放行或拒绝。

宿主 PreToolUse 事件从 stdin 进来，判定结果用退出码表达。
无有效授权回落 plan。普通未知工具在 plan 下拒绝，build 仍检查参数和各守卫。

Shell 命令由 cmd_policy 解析成段后按能力（read/write/delete/state/exec/unknown）判定；
受保护路径只看真实写入/删除目标与非只读命令里的路径参数，不再整串子串匹配。
治理脚本按子命令声明效果：状态写（mode.py set/reset、proc_guard record/clear 等）所有模式拒绝；
写目标含动态展开/通配无法静态解析时 fail-closed（R-UNRESOLVED-TARGET）。
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time

try:
    import _common as C
    import cmd_policy as P
    import fs_guard
    import net_guard
    import proc_guard
    import py_analysis as PA
except BaseException as _exc:                # 依赖缺失也必须阻塞，不能非零放行
    print("[agent-hook] R-GATE-IMPORT: %s" % _exc, file=sys.stderr)
    sys.exit(2)

PLAN_DENY_CMDS = [
    r"\bgradlew?(\.bat)?\s+\S*\b(build|run|test|clean|assemble|check|publish)\b",
    r"\b(mvn|mvnw)\s+(compile|test|package|install|clean)\b",
    r"\bgit\s+(commit|push|checkout|reset|merge|rebase|tag|stash|clean|apply|switch)\b",
    r"\b(pip|pip3)\s+install\b",
    r"\bpython[0-9.]*\s+-m\s+pip\s+install\b",
    r"\b(npm|pnpm|yarn)\s+(i|install|add|run)\b",
    r"\b(curl|wget|invoke-webrequest|iwr|invoke-restmethod|irm)\b",
    r"\bgit\s+(clone|fetch|pull)\b",
    r"\bdocker\s+(pull|run|build|compose)\b",
    r"\b(apt|apt-get|brew|choco|winget)\s+(install|upgrade)\b",
    r"\bdeploy\b",
]

STOP_HINT = "被拒即停，勿拆命令或换工具绕过。说明原因与方案，仅需写入或执行时申请 do"

GIT_REMOTE_MUTATIONS = {"add", "remove", "rm", "rename", "set-url",
                        "set-branches", "set-head", "prune"}
GIT_REWRITE_SUBS = {"reset", "apply", "merge", "rebase", "cherry-pick",
                    "revert", "clean", "am"}
GIT_PATH_REWRITE_SUBS = {"checkout", "restore", "switch"}
GIT_PUSH_RAW_RE = re.compile(
    r"(?i)\bgit\b(?:\s+-[Cc]\s+\S+|\s+--(?:git-dir|work-tree)(?:=\S+)?)*\s+push\b")
GIT_PUSH_FORCE_FLAGS = {"--force", "-f", "--force-with-lease", "--force-if-includes"}
GIT_PUSH_FORCE_RAW_RE = re.compile(
    r"(?i)\bpush\b[^\n]*(?:--force(?:-with-lease|-if-includes)?\b|(?:^|\s)-f\b)")
GIT_REMOTE_RAW_RE = re.compile(
    r"(?i)\bgit\b(?:\s+-[Cc]\s+\S+)*\s+remote\b[^\n;|&]*\b"
    r"(add|remove|rm|rename|set-url|set-branches|set-head|prune)\b")
GIT_REWRITE_RAW_RE = re.compile(
    r"(?i)\bgit\b(?:\s+-[Cc]\s+\S+)*\s+"
    r"(reset|apply|merge|rebase|cherry-pick|revert|clean|am|stash)\b")
GIT_WRAPPER_VERBS = {"powershell", "pwsh", "cmd"}


def _git_policy_deny(seg: dict, mode: str = "plan"):
    """git 策略：plan 拒 push；build 允许普通 push（自动 commit 后直接 push）；force/remote/rewrite 仍拒。"""
    verb = (seg.get("verb") or "").lower()
    raw = (seg.get("raw") or "")[:120]
    if verb == "git":
        sub = (seg.get("subcmd") or "").lower()
        tokens = [str(t) for t in (seg.get("tokens") or [])]
        if sub == "push":
            forced = any(t in GIT_PUSH_FORCE_FLAGS or t.startswith("--force-with-lease=")
                         for t in tokens)
            if mode == "build" and not forced:
                return None
            if forced:
                return (C.DENY, "R-GIT-PUSH",
                        "强制推送仍由用户决定，agent 不执行 force push：%s" % raw,
                        "普通 push 可在 build 授权轮执行；force push 请用户在人工终端执行")
            return (C.DENY, "R-GIT-PUSH",
                    "plan 下不推送；自动 commit 后直接 push 在 build 授权轮执行：%s" % raw,
                    "当前为 plan（只读）；用户消息末词加 do 进入 build 后自动 commit 并直接 push")
        if sub.startswith("remote ") and sub.split(" ", 1)[1] in GIT_REMOTE_MUTATIONS:
            return (C.DENY, "R-GIT-REMOTE",
                    "禁止修改 git 远端配置：%s" % raw,
                    "远端由用户在人工终端配置；只读查看用 git remote -v")
        if sub == "checkout" and "-b" in tokens:
            return None
        if sub == "switch" and ("-c" in tokens or "--create" in tokens):
            return None
        if sub == "stash":
            action = ""
            for i, t in enumerate(tokens):
                if t == "stash":
                    for nxt in tokens[i + 1:]:
                        if not nxt.startswith("-"):
                            action = nxt.lower()
                            break
                    break
            if action in ("list", "show"):
                return None
        if sub in GIT_REWRITE_SUBS or sub in GIT_PATH_REWRITE_SUBS or sub == "stash":
            return (C.DENY, "R-GIT-REWRITE",
                    "整仓还原/历史改写类 git 命令归用户：%s" % raw,
                    "回退、合并、补丁与清理请用户在人工终端执行；创建分支可用 git checkout -b / git switch -c")
        return None
    if verb in GIT_WRAPPER_VERBS:
        raw_text = seg.get("raw") or ""
        if GIT_PUSH_RAW_RE.search(raw_text):
            if mode == "build" and not GIT_PUSH_FORCE_RAW_RE.search(raw_text):
                pass
            elif GIT_PUSH_FORCE_RAW_RE.search(raw_text):
                return (C.DENY, "R-GIT-PUSH",
                        "强制推送仍由用户决定，agent 不执行 force push：%s" % raw,
                        "普通 push 可在 build 授权轮执行；force push 请用户在人工终端执行")
            else:
                return (C.DENY, "R-GIT-PUSH",
                        "plan 下不推送；自动 commit 后直接 push 在 build 授权轮执行：%s" % raw,
                        "当前为 plan（只读）；用户消息末词加 do 进入 build 后自动 commit 并直接 push")
        if GIT_REMOTE_RAW_RE.search(raw_text):
            return (C.DENY, "R-GIT-REMOTE",
                    "禁止修改 git 远端配置：%s" % raw,
                    "远端由用户在人工终端配置；只读查看用 git remote -v")
        if GIT_REWRITE_RAW_RE.search(raw_text):
            return (C.DENY, "R-GIT-REWRITE",
                    "整仓还原/历史改写类 git 命令归用户：%s" % raw,
                    "回退、合并、补丁与清理请用户在人工终端执行")
    return None


DEFAULT_COMMIT_GUARD = (".agov/UPSTREAM.md", ".agov/CHANGELOG.md",
                        ".agov/INSTALLATION.json", ".agov/.install-journal.json")
GIT_ADD_VALUE_OPTS = {"--chmod", "--pathspec-from-file"}
GIT_COMMIT_VALUE_OPTS = {"-m", "--message", "-F", "--file", "-C", "--reuse-message",
                         "-c", "--reedit-message", "--author", "--date", "--template",
                         "-t", "--cleanup", "--fixup", "--squash", "--trailer",
                         "--pathspec-from-file"}
GIT_COMMIT_VALUE_PREFIXES = ("--message=", "--file=", "--author=", "--date=",
                             "--cleanup=", "--template=", "--fixup=", "--squash=",
                             "--reuse-message=", "--reedit-message=", "--trailer=")


def _commit_guards(config: dict = None) -> list:
    """受保护路径 + 上游同步文件（不纳入 agent 提交）；配置 commit_guard_paths 可覆写。"""
    guards = list(C.protected_guards(config))
    extra = (config or {}).get("commit_guard_paths")
    if extra is None:
        extra = list(DEFAULT_COMMIT_GUARD)
    for item in extra or []:
        s = str(item).strip()
        if s and s not in guards:
            guards.append(s)
    return guards


def _git_pathspecs(args: list, sub: str) -> tuple:
    """解析 git add/commit 的 pathspec 与全量暂存标记；返回 (specs, blanket, dry_run)。"""
    raw = [str(a) for a in args]
    specs, blanket, dry = [], False, False
    i, after_dd = 0, False
    while i < len(raw):
        a = raw[i]
        low = a.lower()
        if after_dd:
            specs.append(a)
            i += 1
            continue
        if a == "--":
            after_dd = True
            i += 1
            continue
        if sub == "add":
            if low in ("-n", "--dry-run"):
                dry = True
                i += 1
                continue
            if a == "-A" or low in ("--all", "-u", "--update", "-p", "--patch", "-i",
                                    "--interactive", "-e", "--edit"):
                blanket = True
                i += 1
                continue
            if low == "--pathspec-from-file":
                blanket = True
                i += 2
                continue
            if low.startswith("--pathspec-from-file="):
                blanket = True
                i += 1
                continue
            if low in GIT_ADD_VALUE_OPTS:
                i += 2
                continue
            if low.startswith("-"):
                i += 1
                continue
            specs.append(a)
            i += 1
            continue
        if re.match(r"^-[A-Za-z]*a[A-Za-z]*m$", a):
            blanket = True
            i += 2
            continue
        if low in ("-a", "--all") or re.match(r"^-[A-Za-z]*a[A-Za-z]*$", a):
            blanket = True
            i += 1
            continue
        if low in GIT_COMMIT_VALUE_OPTS:
            i += 2
            continue
        if low.startswith(GIT_COMMIT_VALUE_PREFIXES):
            i += 1
            continue
        if low.startswith("-"):
            i += 1
            continue
        specs.append(a)
        i += 1
    return specs, blanket, dry


def _git_porcelain(args: list, base: str = None):
    """只读查询 git 状态/暂存清单；失败返回 None（调用方 fail-closed）。"""
    try:
        proc = subprocess.run(
            ["git"] + [str(a) for a in args], cwd=base or str(C.repo_root()),
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5)
    except Exception:
        return None
    if proc.returncode != 0:
        err = (proc.stderr or "").lower()
        if "not a git repository" in err:
            return ""                     # 非 git 仓库：git 命令自身会失败，无需护栏误拦
        return None
    return proc.stdout or ""


def _git_query_guards(guards: list) -> list:
    """运行时查询用 guard 列表：只留仓库内路径，排除 .git（git 不接受其为 pathspec）。"""
    root = os.path.normcase(os.path.normpath(str(C.repo_root())))
    out = []
    for g in guards:
        s = str(g).strip()
        if not s:
            continue
        raw = s if os.path.isabs(s) else os.path.join(root, s)
        gp = os.path.normcase(os.path.normpath(raw))
        if not (gp == root or gp.startswith(root + os.sep)):
            continue                      # 仓库外 guard 不参与 git 查询
        rel = os.path.relpath(gp, root).replace("\\", "/")
        if rel == ".git" or rel.startswith(".git/"):
            continue
        out.append(s)
    return out


def _git_inside_worktree(base: str) -> bool:
    """当前目录是否在 git 工作树内；非 git 仓库返回 False（git 命令自身会失败，护栏不误拦）。"""
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--is-inside-work-tree"], cwd=base or str(C.repo_root()),
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5)
    except Exception:
        return False
    return proc.returncode == 0 and (proc.stdout or "").strip().lower() == "true"


def _git_guard_deny(seg: dict, mode: str, config: dict = None):
    """build 下 git add/commit 的受保护/上游同步文件护栏（R-GIT-PROTECTED）。"""
    if mode != "build" or (seg.get("verb") or "").lower() != "git":
        return None
    tokens = [str(t) for t in (seg.get("tokens") or [])]
    i = 1
    while i < len(tokens):
        a = tokens[i]
        if a in ("-C", "-c", "--git-dir", "--work-tree"):
            i += 2
            continue
        if a.startswith("-"):
            i += 1
            continue
        break
    if i >= len(tokens):
        return None
    sub = tokens[i].lower()
    if sub not in ("add", "commit"):
        return None
    specs, blanket, dry = _git_pathspecs(tokens[i + 1:], sub)
    if dry:
        return None
    guards = _commit_guards(config)
    base = seg.get("cwd") or str(C.repo_root())
    for spec in specs:
        hit = C.path_hit_protected(spec, guards, base=base)
        if hit:
            return (C.DENY, "R-GIT-PROTECTED",
                    "受保护/上游同步路径不纳入 agent 提交（%s）：%s" % (hit, spec),
                    "精确 add 普通文件；受保护/上游同步文件由人工终端提交")
        if _protected_cover(spec, guards, base=base):
            blanket = True
    query = _git_query_guards(guards)
    if not query:
        return None
    root = str(C.repo_root())
    if not _git_inside_worktree(root):
        return None
    if sub == "commit":
        staged = _git_porcelain(["diff", "--cached", "--name-only", "--"] + query,
                                base=root)
        if staged is None:
            return (C.DENY, "R-GIT-PROTECTED",
                    "无法确认已暂存改动是否含受保护/上游同步文件",
                    "在人工终端核对 git diff --cached；查询失败按 fail-closed 拒绝")
        if staged.strip():
            return (C.DENY, "R-GIT-PROTECTED",
                    "已暂存改动含受保护/上游同步文件：%s" % staged.strip().splitlines()[0][:100],
                    "先 git restore --staged 这些文件，或改由人工终端提交")
    if blanket:
        args = ["status", "--porcelain"]
        if sub == "commit":
            args.append("--untracked-files=no")
        args += ["--"] + query
        dirty = _git_porcelain(args, base=root)
        if dirty is None:
            return (C.DENY, "R-GIT-PROTECTED",
                    "无法确认受保护/上游同步文件是否干净",
                    "在人工终端核对 git status；查询失败按 fail-closed 拒绝")
        if dirty.strip():
            return (C.DENY, "R-GIT-PROTECTED",
                    "受保护/上游同步文件有未提交改动，全量暂存/提交会混入：%s"
                    % dirty.strip().splitlines()[0][:100],
                    "精确 add 普通文件；受保护/上游同步文件由人工终端提交")
    return None


def _with_stop(result: tuple) -> tuple:
    code, rule, reason, hint = result
    if code == C.DENY:
        hint = (hint + "；" + STOP_HINT) if hint else STOP_HINT
    return (code, rule, reason, hint)


def resolve_mode(state: dict, config: dict, session_id: str = "") -> tuple:
    """返回 (mode, rule)。

    build 的寿命由事件决定：下一条用户消息会重写状态，不需要时间。
    这里只做两道与时钟无关的检查：会话是否同一个、可选的绝对上限。
    """
    if not state:
        return "plan", "R-GATE-NOSTATE"
    if state.get("mode") != "build":
        return "plan", "R-GATE-PLAN"

    bound = state.get("session_id") or ""
    if bound == "*":                             # 人工终端显式授权（非宿主事件）
        pass
    elif not bound:
        return "plan", "R-GATE-NOSESSION"        # 未绑定会话不授权，避免跨会话沿用
    elif bound != (session_id or ""):
        return "plan", "R-GATE-SESSION"          # 换会话不继承旧授权

    try:
        ttl = float(config.get("mode_ttl_min") or 0)
    except Exception:
        ttl = 0
    if ttl > 0:                                  # 默认 0：不按时间过期
        try:
            age = time.time() - float(state.get("ts") or 0)
        except Exception:
            return "plan", "R-GATE-BADSTATE"
        if age > ttl * 60:
            return "plan", "R-GATE-STALE"
    return "build", ""


def is_readonly_cmd(cmd: str) -> bool:
    """整条命令是否全部落在只读能力内（解析失败按非只读处理）。"""
    return bool(P.analyze(cmd or "")["all_read"])


def _protected_cover(root: str, guards: list, base: str = None) -> str:
    """目录通配根：根本身受保护，或任一受保护路径落在该根之下。"""
    hit = C.path_hit_protected(root, guards, base=base)
    if hit:
        return hit
    root_base = base or str(C.repo_root())
    root_abs = os.path.normcase(os.path.normpath(os.path.abspath(
        root if os.path.isabs(root) else os.path.join(root_base, root))))
    for g in guards:
        gs = str(g)
        gp = gs if os.path.isabs(gs) else os.path.join(str(C.repo_root()), gs)
        gv = os.path.normcase(os.path.normpath(os.path.abspath(gp)))
        if gv == root_abs or gv.startswith(root_abs + os.sep):
            return gs
    return ""


def _risk_literal_hit(literals: list, guards: list, base: str = None) -> str:
    """写/执行 sink 传递出的字符串里是否含受保护路径（与行内扫描同口径）。"""
    for item in literals or []:
        text = str(item or "")
        if not text:
            continue
        hit = C.path_hit_protected(text, guards, base=base)
        if hit:
            return hit
        low = text.replace("\\", "/").lower()
        for g in guards:
            gs = str(g).replace("\\", "/").lower().strip("/")
            if not gs:
                continue
            if re.search(re.escape(gs) + r"(?=$|[/'\s\"])", low):
                return str(g)
    return ""


def _python_protected(seg: dict, guards: list, base: str = None):
    """内联 Python 脚本的受保护判定：返回 (verdict, hit)。

    verdict 为 py_analysis.analyze_script 结果；status=safe / writes / 可解析 unknown
    都按实际写目标或 sink 传递出的字符串判定，命中即拒、未命中即跳过 token/行内扫描；
    只有脚本为空/超长/语法错误等无法解析的情况返回 None，继续原有行内扫描（fail-closed）。
    """
    code = seg.get("python_code") or ""
    if not code:
        return None, ""
    verdict = PA.analyze_script(code, cwd=base)
    status = verdict.get("status")
    if status == "safe":
        return verdict, ""
    if status == "writes":
        for target in verdict.get("targets") or []:
            if target.get("wildcard"):
                hit = _protected_cover(target.get("path", ""), guards, base)
            else:
                hit = C.path_hit_protected(target.get("path", ""), guards, base=base)
            if hit:
                return verdict, hit
        return verdict, ""
    if verdict.get("parsed"):
        return verdict, _risk_literal_hit(verdict.get("risk_literals"), guards, base)
    return None, ""


def _protected_from_analysis(analysis: dict, guards: list, inline: bool) -> str:
    """按分段判断是否触及受保护路径。

    - read 段放行（读源码、诊断命令不算）；
    - write/delete 段只看声明或解析出的真实写/删/移目标（白名单治理脚本只报声明写面）；
    - exec/eval 段看全部 token；Python 内联脚本先按 AST 实际写目标判定（safe/可解析目标/sink 传递
      字符串不命中即跳过行内字样扫描，仅语法错误等无法解析时兜底）；build 下非 Python 行内代码做路径字样兜底；
    - unknown 段看全部 token 与写目标。
    """
    for seg in analysis.get("segments") or []:
        cap = seg.get("cap")
        if cap == "read":
            continue
        base = seg.get("cwd")
        if cap in ("write", "delete"):
            targets = P.mutation_targets(seg)
            for item in targets:
                hit = C.path_hit_protected(item, guards, base=base)
                if hit:
                    return hit
            continue
        if cap in ("exec", "eval"):
            verdict, hit = _python_protected(seg, guards, base)
            if hit:
                return hit
            if verdict is not None:
                continue
        scan = list(seg.get("all_tokens") or seg.get("tokens") or [])
        scan += list(seg.get("writes") or [])
        for item in scan:
            hit = C.path_hit_protected(item, guards, base=base)
            if hit:
                return hit
        if inline and cap in ("exec", "eval"):
            low = seg.get("raw", "").replace("\\", "/").lower()
            low = re.sub(r"['\"]\s*\+\s*['\"]", "", low)   # 拼接字面量还原
            for g in guards:
                gs = str(g).replace("\\", "/").lower().strip("/")
                if not gs:
                    continue
                if re.search(re.escape(gs) + r"(?=$|[/'\s\"])", low):
                    return str(g)
    return ""


def _seg_preview(seg: dict, fallback: str = "") -> str:
    """拒绝原因里的命中分段：只取该段原始文本，长度有界。"""
    shown = str((seg or {}).get("raw") or "").strip() or fallback.strip()
    return shown[:120]


def _plan_shell_deny(analysis: dict, cmd: str) -> tuple:
    """plan 下非只读命令的拒绝原因与定向提示（原因附命中分段）。"""
    if not analysis.get("ok"):
        return (C.DENY, "R-PLAN-SHELL",
                "无法可靠解析命令（引号未闭合或格式异常）：%s" % cmd[:80],
                "简化命令并保证引号闭合")
    segments = analysis["segments"]
    cf = next((s for s in segments
               if (s.get("verb") or "") in P.CONTROL_FLOW_WORDS), None)
    if cf is not None:
        return (C.DENY, "R-PLAN-SHELL",
                "plan 模式下只允许只读命令（控制流段：%s）" % _seg_preview(cf, cmd),
                "plan 不支持控制流（for/while/if 等），请先说明所需检查和替代方案")
    bad = next((s for s in segments if s["cap"] != "read"), None)
    cap = bad["cap"] if bad else "unknown"
    shown = _seg_preview(bad, cmd) if bad else cmd[:120]
    ai_doc_hint = ("ai_doc.py 在 plan 下须用 --read-only 形式（如 ai_doc.py --read-only search 关键词 "
                   "或 ai_doc.py --read-only check）；普通模式会建库/写库，需 build 授权")
    sqlite_hint = ("SQLite 只读查询用 py -3 .agov/hook/sqlite_ro.py --db <库> --sql \"SELECT ...\""
                   "（URI 只读 + query_only）；直接 sqlite3 与 python -c 里的 sqlite3 不静态放行，属设计拒绝")
    if cap in ("exec", "eval"):
        hint = ("任意脚本、未知 -c/-m、node -e 或命令替换无法静态判定只读（python -c 仅放行 "
                "json/re/pathlib 等只读白名单），属设计拒绝；只读查看用 Read/Grep/白名单命令，"
                "需执行请让用户以 do 授权进入 build")
        if "sqlite3" in cmd:
            hint = sqlite_hint
        elif "ai_doc.py" in cmd and "--read-only" not in cmd:
            hint = ai_doc_hint
        elif "check_all.py" in cmd:
            hint = "check_all 会跑编译并写 docs 库，plan 不可用；只读校验用 py -3 .agov/docs/ai_doc.py --read-only check 或 doctor.py"
        return (C.DENY, "R-PLAN-SHELL",
                "plan 模式下只允许只读命令（非只读段：%s）" % shown[:120], hint)
    if cap == "unknown":
        hint = "未识别命令不在只读白名单；改用只读工具/白名单命令，或让用户以 do 授权"
        if "convertfrom-json" in shown.lower() and "audit.jsonl" in cmd.lower():
            hint = "诊断审计可运行 python -X utf8 .agov/hook/doctor.py --stats --denies，按 --rules 或 --since 筛选"
        elif "outputencoding" in shown.lower():
            hint = "控制台编码赋值改变会话状态。读取中文文件可预先选 Get-Content -Encoding UTF8，Python 只读入口支持 -X utf8"
        elif "sqlite3" in cmd:
            hint = sqlite_hint
        return (C.DENY, "R-PLAN-SHELL",
                "plan 模式下只允许只读命令（非只读段：%s）" % shown[:120], hint)
    hint = "写/删操作请让用户以 do 授权进入 build，或改为只读操作"
    if "ai_doc.py" in cmd and "--read-only" not in cmd:
        hint = ai_doc_hint
    return (C.DENY, "R-PLAN-SHELL",
            "plan 模式下只允许只读命令（含写/删操作；非只读段：%s）" % shown[:120], hint)


def decide(event: dict, mode: str = None, config: dict = None) -> tuple:
    """纯函数，便于回归测试。返回 (code, rule, reason, hint)。"""
    config = config or C.load_config()
    if mode is None:
        sid = event.get("session_id") or ""
        mode, _ = resolve_mode(C.effective_mode(sid), config, sid)

    tool = C.tool_name(event)
    cmd = C.extract_command(event)
    kind = C.classify_tool(tool, event, config)

    if not tool:                             # 事件坏了：不能默认放行
        return _with_stop((C.DENY, "R-GATE-NOEVENT",
                           "事件里没有工具名，按最严格处理",
                           "检查宿主是否把事件 JSON 传到 stdin"))

    if kind == "read":                       # 只读永远放行
        return (C.ALLOW, "", "", "")
    if kind == "consult":                    # 只读咨询/插件发现：不碰文件系统，plan 也放行
        return (C.ALLOW, "", "", "")
    if kind == "delegate":                   # 子代理/委托类默认放行；子代理内部工具沿用同一会话模式
        return (C.ALLOW, "", "", "")

    guards = C.protected_guards(config)
    analysis = None
    cf_all_read = False
    if cmd:
        analysis = P.analyze(cmd)
        for seg in analysis.get("segments") or []:
            git_deny = _git_policy_deny(seg, mode)
            if git_deny:
                return _with_stop(git_deny)
        for seg in analysis.get("segments") or []:
            git_guard = _git_guard_deny(seg, mode, config)
            if git_guard:
                return _with_stop(git_guard)
        for seg in analysis.get("segments") or []:
            if seg.get("cap") == "state":
                return _with_stop((C.DENY, "R-STATE-WRITE",
                                   "治理脚本写状态/改模式或执行条目 verify 不对 agent 开放：%s" % cmd[:120],
                                   "状态与条目 verify 由宿主事件、人工终端或 CI 管理；不要由 agent 调用 mode.py set/reset、proc_guard record/clear 或 ai_doc check --verify"))
        if analysis.get("ok"):
            if mode == "build":
                for seg in analysis.get("segments") or []:
                    if seg.get("script") == "pending.py" and seg.get("subcmd") == "add":
                        toks = [str(t) for t in seg.get("tokens") or []]
                        kind = ""
                        for i, tok in enumerate(toks):
                            if tok == "--kind" and i + 1 < len(toks):
                                kind = toks[i + 1]
                            elif tok.startswith("--kind="):
                                kind = tok.split("=", 1)[1]
                        if kind in ("todo", "proposed"):
                            return _with_stop((
                                C.DENY, "R-PENDING-PROPOSED",
                                "build 轮不新增挂起 proposed/todo：跨轮待办直接建 T-xxx",
                                "改用 py -3 .agov/docs/ai_doc.py new --kind todo --section 目标=... "
                                "--section 验收=...；plan 阶段才用 pending.py add --kind proposed"))
            for seg in analysis.get("segments") or []:
                if seg.get("cap") == "write" and seg.get("unresolved_writes"):
                    targets = seg.get("targets") or []
                    for item in targets:
                        hit = C.path_hit_protected(str(item), guards, base=seg.get("cwd"))
                        if hit:
                            return _with_stop((C.DENY, "R-PROTECTED",
                                               "禁止改动受保护路径：%s；命令：%s" % (hit, cmd[:120]),
                                               "受保护路径对 agent 只读：请在人工终端执行或出补丁交用户应用"))
                    if mode == "build" and targets and all(
                            P.build_target_allowed(str(item), base=seg.get("cwd"), guards=guards)
                            for item in targets):
                        continue                    # build 下白名单：目标全在 build/ 子树的动态写
                    raw = seg.get("unresolved_raw") or []
                    if raw:
                        detail = "（%s：%s）" % (seg.get("verb") or "未知命令",
                                                str(raw[0])[:120])
                    else:
                        detail = "：%s" % cmd[:120]
                    return _with_stop((C.DENY, "R-UNRESOLVED-TARGET",
                                       "写目标含无法静态解析的变量、通配或命令替换%s" % detail,
                                       "改用固定字面量路径，或让用户手动执行"))
        if mode == "plan" and analysis.get("ok"):
            segs = analysis.get("segments") or []
            if any((s.get("verb") or "") in P.CONTROL_FLOW_WORDS for s in segs):
                if not P.control_flow_all_read(segs):
                    return _with_stop(_plan_shell_deny(analysis, cmd))
                cf_all_read = True
            data_seg = next((s for s in segs if s.get("has_data_region")), None)
            if data_seg is not None and not (
                    data_seg.get("cap") == "read" and data_seg.get("python_heredoc")):
                return _with_stop((C.DENY, "R-PLAN-SHELL",
                                   "plan 模式下只允许只读命令（heredoc/here-string 数据区无法静态判定）：%s"
                                   % _seg_preview(data_seg, cmd)[:80],
                                   "plan 不接受多行数据区脚本；只读查看用 Read/Grep，"
                                   "执行脚本请让用户以 do 授权进入 build"))
        hit = (None if (mode == "plan" and cf_all_read)
               else _protected_from_analysis(analysis, guards, inline=(mode != "plan")))
        if hit:
            rule = "R-PLAN-PROTECTED" if mode == "plan" else "R-PROTECTED"
            detail = "禁止改动受保护路径：%s" % hit
            detail += "；命令：%s" % cmd[:120]
            return _with_stop((C.DENY, rule, detail,
                               "受保护路径对 agent 只读：请在人工终端执行或出补丁交用户应用；普通文件写入需用户消息末词加 do 授权"))
    elif kind == "shell":
        analysis = {"ok": False, "segments": [], "all_read": False}

    if tool.lower() == "apply_patch" and (cmd or not C.patch_paths(event)):
        return _with_stop((C.DENY, "R-PATCH-INPUT", "无法确认补丁目标或混入独立命令",
                           "请核对宿主传入的补丁格式"))
    if kind != "shell" and (not cmd or C.patch_paths(event)):
        guarded = C.hits_protected(event, config)
        if guarded:
            rule = "R-PLAN-PROTECTED" if mode == "plan" else "R-PROTECTED"
            return _with_stop((C.DENY, rule,
                               "禁止改动受保护路径：%s" % guarded,
                               "受保护路径对 agent 只读：请在人工终端执行或出补丁交用户应用；普通文件写入需用户消息末词加 do 授权"))

    if mode == "plan":
        if kind == "write":
            return _with_stop((C.DENY, "R-PLAN-WRITE",
                               "plan 模式下禁止写操作（tool=%s）" % tool,
                               "用户消息末词为 do 才会进入 build"))
        effective_all_read = bool(analysis and analysis.get("all_read")) or cf_all_read
        if (cmd and not effective_all_read
                and C.matches_any(cmd, PLAN_DENY_CMDS)):
            return _with_stop((C.DENY, "R-PLAN-CMD",
                               "plan 模式下禁止该命令：%s" % cmd[:80],
                               "把请求改成以 do 结尾，或改为只读操作"))
        if kind == "shell":
            if not cmd:
                return _with_stop((C.DENY, "R-PLAN-NOCMD",
                                   "无法读取命令文本，按最严格处理",
                                   "确认宿主把 command 字段放进事件"))
            if not effective_all_read:
                return _with_stop(_plan_shell_deny(analysis, cmd))
        else:
            return _with_stop((C.DENY, "R-PLAN-UNKNOWN",
                               "plan 模式下禁止未知工具（tool=%s）" % tool,
                               "只读工具名需加进 _common.READ_TOOLS"))

    result = fs_guard.check(event, mode=mode)
    if result:
        return _with_stop(result)
    result = net_guard.check(event)             # 红线与模式无关
    if result:
        return _with_stop(result)

    proc_guard.check(event)                  # 只登记，不拦截
    return (C.ALLOW, "", "", "")


def main() -> int:
    C.hook_begin("gate")
    try:
        return _run()
    finally:
        C.hook_end("gate")


def _run() -> int:
    C.state_dir()                          # 状态目录不可写时直接 fail-closed（退出码 2）
    p = argparse.ArgumentParser(description="pre-tool-use gate")
    p.add_argument("--explain", action="store_true",
                   help="放行时也输出判定依据，便于排障")
    p.add_argument("--mode", default=None, help="强制指定模式（调试用）")
    p.add_argument("--emit", default="exit", choices=["exit", "claude"],
                   help="exit（默认，退出码 2 阻塞）；claude（stdout JSON + 0 退出）")
    args = p.parse_args()

    event = C.read_event()
    C.hook_bind("gate", event)
    event["_tool"] = C.tool_name(event)
    config = C.load_config()
    sid = event.get("session_id") or ""
    if C.codex_active():
        sid, turn = C.codex_scope(event, "PreToolUse")
        state = C.load_mode(sid)
        state = state if turn and state.get("turn_id") == turn else {}
        mode = resolve_mode(state, config, sid)[0]
        event["_policy_session"] = sid
        event["_auth"] = {"source": "slot" if state else "none", "adapter": "codex",
                          "turn_bound": bool(turn), "msg_sha": state.get("msg_sha"),
                          "turn": C.sha12(turn) if turn else None,
                          "slot_ts": state.get("ts")}
    elif C.workbuddy_active():
        sid, _ = C.workbuddy_scope(event, "PreToolUse")
        state, source = C.effective_slot(sid)
        mode = resolve_mode(state, config, sid)[0]
        event["_policy_session"] = sid
        event["_auth"] = {"source": source, "adapter": "workbuddy",
                          "turn_bound": False, "msg_sha": state.get("msg_sha"),
                          "slot_ts": state.get("ts")}
    else:
        state, source = C.effective_slot(sid)
        mode = args.mode or resolve_mode(state, config, sid)[0]
        auth = {"source": source, "adapter": C.host_adapter(),
                "turn_bound": False, "msg_sha": state.get("msg_sha"),
                "slot_ts": state.get("ts")}
        if args.mode:
            auth["override"] = True
        event["_auth"] = auth
    code, hit, reason, hint = decide(event, mode=mode, config=config)
    C.emit(code, hit, reason, hint, event=event, explain=args.explain,
           mode=mode, fmt=args.emit, cfg=config)
    return C.ALLOW


def safe_main() -> int:
    """任何未捕获异常都转成阻塞码，保证 fail-closed。"""
    try:
        return main()
    except SystemExit:
        raise
    except BaseException as exc:
        detail = C.redact_text(str(exc))[:C.limit("error_detail_max")]
        try:
            C.audit({
                "tool": "", "mode": "", "decision": "error",
                "rule": "R-GATE-CRASH", "reason": detail,
                "reason_len": len(str(exc)),
                "host": os.environ.get("AGENT_GOVERNANCE_HOST") == "1",
            })
        except BaseException:
            pass
        try:
            C.feedback_write("error", kind="gate_crash", adapter=C.host_adapter(),
                             detail=detail, detail_len=len(str(exc)))
        except BaseException:
            pass
        print("[agent-hook] R-GATE-CRASH: %s" % exc, file=sys.stderr)
        return C.ERROR


if __name__ == "__main__":
    sys.exit(safe_main())
