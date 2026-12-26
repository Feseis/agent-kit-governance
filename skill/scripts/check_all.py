#!/usr/bin/env python3
"""统一校验入口：自动探测并顺序执行目标仓库中存在的检查，缺失项显式标注跳过。

用法（安装后脚本位于目标仓库 .agov/scripts/，不再依赖安装包目录）：
  python .agov/scripts/check_all.py --target <repo>
  python .agov/scripts/check_all.py --target <repo> --strict  # 严格：缺失/跳过与告警视为失败
  python .agov/scripts/check_all.py --target <repo> --verify   # 人工终端/CI：同时执行条目 verify
  python scripts/check_all.py --target <repo>                  # 安装包目录/源仓库内同样可用

项目自定义检查：目标仓库 `.agov/checks.json`（version 1）：
  {"version": 1, "checks": [
    {"name": "node-tests", "command": "node --test ...", "timeout": 120},
    {"name": "e2e", "command": "node --test .ai/tools/e2e/*.test.js", "timeout": 300,
     "tier": "manual"}
  ]}
命令在目标仓库根目录执行并计入汇总；格式非法直接失败。
tier 可选 auto（默认）或 manual：manual 为人工/专项验收（如 E2E/浏览器冒烟），
默认输出 SKIP 不计失败，加 --include-manual 才执行。
--strict：缺失/跳过的检查与 check_knowledge 告警（如 triggers scope 零匹配）计为失败；
tier=manual 人工/专项检查仍按 SKIP 处理，不计失败（需 --include-manual 才执行）。
退出码：0 全部通过（含显式跳过）/ 1 有失败 / 2 参数或目标目录错误
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import _paths  # noqa: E402

MANUAL_SKIP = "人工/专项（tier=manual；--include-manual 运行）"


def _env():
    return dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")


def _tail(proc):
    output = ((proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")).strip()
    lines = [ln.strip() for ln in output.splitlines() if ln.strip()]
    return (lines[-1] if lines else "完成"), lines


def _run(label, command, timeout, cwd=None, shell=False):
    """执行子进程检查并取末行摘要；失败/超时/无法执行统一返回 (False, tail, lines)。"""
    kwargs = {"shell": shell} if shell else {}
    if cwd is not None:
        kwargs["cwd"] = str(cwd)
    try:
        proc = subprocess.run(
            command, capture_output=True, text=True, encoding="utf-8",
            errors="replace", env=_env(), timeout=timeout, **kwargs)
    except subprocess.TimeoutExpired:
        return False, "超时（%ds）" % timeout, []
    except OSError as exc:
        return False, "无法执行：%s" % exc, []
    tail, lines = _tail(proc)
    return proc.returncode == 0, tail, lines


def run_check(label, args, timeout=180):
    return _run(label, [sys.executable] + [str(a) for a in args], timeout)


def run_shell_check(label, command, timeout, cwd):
    return _run(label, command, timeout, cwd=cwd, shell=True)


def project_checks(target: Path):
    """读取 .agov/checks.json；返回 (checks, error)。"""
    path = target / ".agov" / "checks.json"
    if not path.is_file():
        return [], ""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return [], "无法解析 .agov/checks.json：%s" % exc
    if not isinstance(data, dict) or data.get("version") != 1:
        return [], ".agov/checks.json 需为 version=1 的对象"
    items = data.get("checks")
    if not isinstance(items, list):
        return [], ".agov/checks.json 缺少 checks 数组"
    out = []
    for i, item in enumerate(items, 1):
        if not isinstance(item, dict):
            return [], ".agov/checks.json 第 %d 项不是对象" % i
        name = str(item.get("name") or "").strip()
        command = str(item.get("command") or "").strip()
        if not name or not command:
            return [], ".agov/checks.json 第 %d 项缺少 name 或 command" % i
        try:
            timeout = int(item.get("timeout", 180))
        except (TypeError, ValueError):
            return [], ".agov/checks.json 第 %d 项 timeout 非法" % i
        if timeout < 1 or timeout > 3600:
            return [], ".agov/checks.json 第 %d 项 timeout 需在 1..3600" % i
        tier = str(item.get("tier") or "auto").strip().lower()
        if tier not in ("auto", "manual"):
            return [], ".agov/checks.json 第 %d 项 tier 非法（可选 auto/manual）" % i
        out.append((name, command, timeout, tier))
    return out, ""


def main() -> int:
    p = argparse.ArgumentParser(description="run all available agent-governance checks in a repo",
                                allow_abbrev=False)
    p.add_argument("--target", default=".", help="目标仓库根目录（默认当前目录）")
    p.add_argument("--skill-dir", default="",
                   help="技能包根目录（默认取 AGENT_GOVERNANCE_SKILL_DIR 或脚本所在目录；"
                        "已安装仓库 .agov/scripts/ 内运行时用同目录校验脚本）")
    p.add_argument("--verify", action="store_true",
                   help="同时执行 ai_doc 条目的 verify 命令（人工终端/CI 专用；agent 调用会被 hook 拒绝）")
    p.add_argument("--include-manual", action="store_true",
                   help="同时执行 checks.json 中 tier=manual 的人工/专项检查")
    p.add_argument("--strict", action="store_true",
                   help="严格模式：缺失/跳过的检查与 check_knowledge 告警（如 triggers scope 零匹配）"
                        "视为失败；tier=manual 仍按跳过处理，不计失败")
    args = p.parse_args()
    package = _paths.package_root(getattr(args, "skill_dir", ""))
    HERE = _paths.scripts_dir(package) if package else _paths.scripts_dir()

    target = Path(args.target).expanduser().resolve()
    if not target.is_dir():
        print("目标目录不存在：%s" % target, file=sys.stderr)
        return 2

    checks = []
    agent_dir = target / ".agov"
    if agent_dir.is_dir():
        checks.append(("compile", ["-m", "compileall", "-q", str(agent_dir)]))
    else:
        checks.append(("compile", None, "未找到 .agov/"))

    hook_selftest = target / ".agov" / "hook" / "selftest.py"
    if hook_selftest.is_file():
        checks.append(("hook selftest", [hook_selftest]))
    else:
        checks.append(("hook selftest", None, "未找到 .agov/hook/selftest.py"))

    docs_selftest = target / ".agov" / "docs" / "selftest_docs.py"
    if docs_selftest.is_file():
        checks.append(("docs selftest", [docs_selftest]))
    else:
        checks.append(("docs selftest", None, "未找到 .agov/docs/selftest_docs.py"))

    ai_doc = target / ".agov" / "docs" / "ai_doc.py"
    docs_db = target / ".agov" / "docs" / "docs.db"
    ai_doc_args = [ai_doc, "check"] + (["--verify"] if args.verify else [])
    if ai_doc.is_file() and docs_db.is_file():
        checks.append(("ai_doc check", ai_doc_args, 300 if args.verify else 180))
    elif not ai_doc.is_file():
        checks.append(("ai_doc check", None, "未找到 .agov/docs/ai_doc.py"))
    else:
        checks.append(("ai_doc check", None, "docs.db 不存在，跳过"))

    if (target / ".agov" / "knowledge").is_dir():
        script = HERE / "check_knowledge.py"
        if script.is_file():
            checks.append(("check_knowledge",
                           [script, "--target", target] + (["--strict"] if args.strict else [])))
        else:
            checks.append(("check_knowledge", None,
                           "未找到 check_knowledge.py（应与 check_all.py 同目录，安装后在 .agov/scripts/）"))
    else:
        checks.append(("check_knowledge", None, "未找到 .agov/knowledge"))

    verify = HERE / "verify.py"
    if verify.is_file():
        # check_all 已显式跑过两套自检，verify 不再重复执行同一套自检子进程。
        checks.append(("verify.py（安装/形态）", [verify, "--target", target, "--skip-selftest"]))
    else:
        checks.append(("verify.py（安装/形态）", None,
                       "未找到 verify.py（应与 check_all.py 同目录，安装后在 .agov/scripts/）"))

    extra, extra_error = project_checks(target)
    for name, command, timeout, tier in extra:
        if tier == "manual" and not args.include_manual:
            checks.append((name, None, MANUAL_SKIP, "manual"))
        else:
            checks.append((name, ("shell", command, timeout)))

    flags = [flag for flag, on in (("--verify", args.verify), ("--strict", args.strict)) if on]
    print("[check_all] 目标：%s%s" % (target, "（含 %s）" % "、".join(flags) if flags else ""))
    passed = failed = skipped = 0
    width = max([len(name) for name, *_ in checks] + [len("checks.json")])
    if extra_error:
        failed += 1
        print("FAIL  %-*s  %s" % (width, "checks.json", extra_error))
    for item in checks:
        name, cmd = item[0], item[1]
        manual = len(item) > 3 and item[3] == "manual"
        if cmd is None:
            if args.strict and not manual:
                failed += 1
                print("FAIL  %-*s  %s（--strict 缺失/跳过视为失败）" % (width, name, item[2]))
            else:
                skipped += 1
                print("SKIP  %-*s  %s" % (width, name, item[2]))
            continue
        if isinstance(cmd, tuple) and cmd and cmd[0] == "shell":
            ok, tail, lines = run_shell_check(name, cmd[1], cmd[2], target)
        else:
            ok, tail, lines = run_check(name, cmd, item[2] if len(item) > 2 else 180)
        if ok:
            passed += 1
            print("PASS  %-*s  %s" % (width, name, tail))
        else:
            failed += 1
            print("FAIL  %-*s  %s" % (width, name, tail))
            for line in lines[-12:]:
                print("      %s" % line)
        if name == "ai_doc check":
            for line in lines:
                if "未执行" in line and "verify" in line:
                    print("NOTE  %-*s  %s" % (width, "ai_doc 条目 verify", line))
                    break
    upstream = target / ".agov" / "UPSTREAM.md"
    if upstream.is_file():
        utext = upstream.read_text(encoding="utf-8", errors="replace")
        if "检测到本仓库" in utext and "工作流口径不一致" in utext:
            print("NOTE  %-*s  %s" % (width, "对齐待办",
                  "见 .agov/UPSTREAM.md「给下游 AI」与 .agov/CHANGELOG.md 顶部条目；由下游 AI 对齐后复查"))
    print("\n汇总：通过 %d / 失败 %d / 跳过 %d" % (passed, failed, skipped))
    if args.strict:
        print("口径：--strict 下缺失/跳过与 check_knowledge 告警视为失败；tier=manual 不计失败。")
    if args.verify:
        print("口径：verify.py（安装/形态）与 ai_doc 条目 verify（本次 --verify 已执行）分开计数。")
    else:
        print("口径：verify.py（安装/形态）与 ai_doc 条目 verify 命令分开；"
              "条目 verify 默认不执行，由人工终端/CI 加 --verify。")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
