#!/usr/bin/env python3
"""本地全量校验：测试、AGENTS.md 形态、打包哈希、个人信息扫描、临时安装验证。

用法：
  python tools/ci.py              # 全量校验
  python tools/ci.py --timings    # 同校验内容，额外打印每步耗时
退出码：0 全过 / 1 有不通过
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
MECHANISM_WORDS = ("末词", "末 token", "do 结尾", "以 do 结尾", "以独立 do",
                   "末尾加 do", "末尾加 /do")
MECHANISM_RE = re.compile(r"(?<![A-Za-z])/do(?![A-Za-z])")
SNAP_HEADER_PATH_RE = re.compile(r"(?i)[a-z]:[\\/]+|/(?:Users|home)/")
PERSONAL_PATH_RE = re.compile(
    r"(?i)[a-z]:[\\/]+users[\\/]|/(?:Users|home)/[A-Za-z0-9._-]+")


class CiError(Exception):
    pass


TIMINGS: list = []


def _record(label: str, start: float) -> None:
    TIMINGS.append((label, time.perf_counter() - start))


def timed(label: str, fn, *a, **kw):
    """记录一步耗时（--timings 打开时打印）。"""
    start = time.perf_counter()
    try:
        return fn(*a, **kw)
    finally:
        _record(label, start)


def print_timings(total: float) -> None:
    if not TIMINGS:
        return
    print("\n[ci] 耗时（--timings；顶层合计 %.1fs）" % total)
    for label, seconds in TIMINGS:
        print("  %6.1fs  %s" % (seconds, label))


def run(label: str, args: list, extra_env: dict = None) -> None:
    start = time.perf_counter()
    try:
        env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
        if extra_env:
            env.update(extra_env)
        print("[ci] %s" % label)
        proc = subprocess.run(
            [PY] + [str(a) for a in args], cwd=str(ROOT),
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", env=env, timeout=360)
        if proc.returncode != 0:
            if proc.stdout:
                print(proc.stdout.rstrip())
            if proc.stderr:
                print(proc.stderr.rstrip(), file=sys.stderr)
            raise CiError("%s 失败（退出码 %d）" % (label, proc.returncode))
        lines = [ln for ln in (proc.stdout or "").splitlines() if ln.strip()]
        print("  %s" % (lines[-1] if lines else "完成"))
    finally:
        _record("[ci] %s" % label, start)


def sha12(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()[:12]


def check_agents() -> None:
    print("[ci] AGENTS.md 形态")
    sys.path.insert(0, str(ROOT / ".agov" / "hook"))
    try:
        import doctor                                       # noqa: E402
        issues = doctor.agents_issues(ROOT)
    finally:
        sys.path.pop(0)
    path = ROOT / "AGENTS.md"
    if path.exists():
        text = path.read_text(encoding="utf-8", errors="replace")
        leak = [w for w in MECHANISM_WORDS if w in text]
        if MECHANISM_RE.search(text) and "/do" not in leak:
            leak.append("/do")
        if leak:
            issues.append("出现判定机制词：" + "、".join(leak))
    if issues:
        raise CiError("AGENTS.md 形态不通过：" + "；".join(issues))
    print("  通过")


def check_snapshot(pkg: Path) -> None:
    print("[ci] SNAPSHOT 哈希校验")
    snap = pkg / "assets" / "SNAPSHOT.txt"
    if not snap.exists():
        raise CiError("缺少 SNAPSHOT.txt")
    entries = []
    for line in snap.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^([0-9a-f]{12})\s+(.+)$", line)
        if m:
            entries.append((m.group(1), m.group(2).strip()))
    if not entries:
        raise CiError("SNAPSHOT.txt 没有文件条目")
    for digest, rel in entries:
        path = pkg / rel
        if not path.is_file():
            raise CiError("SNAPSHOT 指向的文件不存在：%s" % rel)
        if sha12(path) != digest:
            raise CiError("SNAPSHOT 哈希不一致：%s" % rel)
    actual = {p.relative_to(pkg).as_posix() for p in pkg.rglob("*") if p.is_file()}
    expected = {rel for _, rel in entries} | {"assets/SNAPSHOT.txt"}
    if actual != expected:
        raise CiError("产物文件清单不一致：多余 %s；缺少 %s" % (
            sorted(actual - expected), sorted(expected - actual)))
    print("  %d 个文件哈希一致" % len(entries))


def check_no_personal_paths(pkg: Path) -> None:
    print("[ci] 产物个人信息扫描")
    snap = pkg / "assets" / "SNAPSHOT.txt"
    for line in snap.read_text(encoding="utf-8").splitlines():
        if re.match(r"^[0-9a-f]{12}\s+(.+)$", line):
            continue
        if SNAP_HEADER_PATH_RE.search(line):
            raise CiError("SNAPSHOT 头部含本机路径：%s" % line)
    for path in sorted(pkg.rglob("*")):
        if not path.is_file() or path == snap:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        hit = PERSONAL_PATH_RE.search(text)
        if hit:
            rel = path.relative_to(pkg).as_posix()
            raise CiError("产物含本机用户目录路径：%s（%s）" % (rel, hit.group(0)))
    print("  通过")


def check_source_no_personal_paths() -> None:
    print("[ci] 源码个人信息扫描")
    skip_dirs = {".git", ".screenshots", "__pycache__"}
    skip_prefixes = (
        ".agov/state",
        ".agov/docs/backup",
        "evaluation/pilot/workspaces",
        "evaluation/pilot/runs",
    )
    text_suffixes = {".md", ".py", ".json", ".sql", ".txt",
                     ".toml", ".yml", ".yaml", ".template"}
    for path in sorted(ROOT.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(ROOT)
        if set(rel.parts[:-1]) & skip_dirs:
            continue
        rel_posix = rel.as_posix()
        if any(rel_posix == p or rel_posix.startswith(p + "/")
               for p in skip_prefixes):
            continue
        if rel.name.startswith(("AGENTS.md.bak-", "docs.db")):
            continue
        if path.suffix.lower() not in text_suffixes and rel.name != ".gitignore":
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        hit = PERSONAL_PATH_RE.search(text)
        if hit:
            raise CiError("源码含本机用户目录路径：%s（%s）" % (
                rel_posix, hit.group(0)))
    print("  通过")


def check_replay_audit() -> None:
    """回放 evaluation/corpus/deny-corpus.json（语料存在才运行）。"""
    corpus = ROOT / "evaluation" / "corpus" / "deny-corpus.json"
    if not corpus.is_file():
        print("[ci] 审计语料回放")
        print("  跳过（尚无 evaluation/corpus/deny-corpus.json）")
        return
    args = [ROOT / "evaluation" / "replay_audit.py", "--corpus", corpus]
    baseline = corpus.with_name("deny-baseline.json")
    if baseline.is_file():
        args += ["--baseline", baseline]
    try:
        run("审计语料回放", args)
    except CiError as exc:
        raise CiError("审计语料回放不通过（存在新增翻转）：%s" % exc)


def check_reachability(pkg: Path, target: Path) -> None:
    """复用临时安装，负例不改宿主配置，不额外执行目标命令。"""
    verify = runpy.run_path(str(pkg / "scripts" / "verify.py"))
    links = verify["local_links"]
    issues = verify["hook_issues"]
    fixture = target.parent / "worktree"
    fixture.mkdir()
    (fixture / ".git").write_text("gitdir: meta", encoding="utf-8")
    (fixture / "meta").mkdir()
    (fixture / "meta" / "commondir").write_text("..", encoding="utf-8")
    text = ("[手册](guide%20v1.md#example) [外链](https://example.org) [锚点](#intro)\n"
            "[跨仓库](../other/docs.md) `[示例](skip)`\n~~~\n[示例](skip)\n~~~")
    errors, skipped = links(fixture, text)
    if (verify["workspace_kind"](fixture) != "关联 worktree" or skipped != 2
            or len(errors) != 1 or "AGENTS.md:1" not in errors[0] or "guide%20v1.md" not in errors[0]):
        raise CiError("关联 worktree 失效链接定位异常：%s" % errors)
    (fixture / "guide v1.md").touch()
    if links(fixture, text)[0]:
        raise CiError("有效链接误报")
    if links(target, "[手册](.agov/hook/README.md) [脚本](.agov/docs/ai_doc.py)")[0]:
        raise CiError("安装目录内的文档与脚本应可达")
    for rel, field in ((".trae/hooks.json", "command"), (".codex/hooks.json", "commandWindows")):
        config = json.loads((target / rel).read_text(encoding="utf-8"))["hooks"]
        prompt, tool = config["UserPromptSubmit"], config["PreToolUse"]
        if not issues(target, {"UserPromptSubmit": tool, "PreToolUse": prompt}):
            raise CiError("%s 未识别两个事件的脚本错接" % rel)
        if field in prompt[0]["hooks"][0]:
            prompt[0]["hooks"][0][field] = "python scripts/missing.py"
            if "scripts/missing.py" not in " ".join(issues(target, config)):
                raise CiError("%s 未定位平台命令中缺失的脚本" % rel)
    path_issues = verify["path_issues"]
    abs_line = ('py -3 "C:' + '/' + 'Users' + '/' + 'demo'
                + '/agent-governance-installer/scripts/check_knowledge.py" --target .')
    abs_hits = path_issues(target, abs_line)
    if not abs_hits or "AGENTS.md:1" not in abs_hits[0] or "绝对路径" not in abs_hits[0]:
        raise CiError("未定位 AGENTS.md 命令中的本机绝对路径：%s" % abs_hits)
    missing_hits = path_issues(target, 'py -3 "scripts/missing.py" --target .')
    if not missing_hits or "不可达" not in missing_hits[0]:
        raise CiError("未定位 AGENTS.md 中不可达的脚本引用：%s" % missing_hits)
    if path_issues(target, 'py -3 "<agent-governance-installer>/scripts/check_knowledge.py" --target .'):
        raise CiError("占位写法 <agent-governance-installer> 被误报")
    if path_issues(target, 'py -3 .agov/scripts/check_knowledge.py --target . --strict'):
        raise CiError("目标仓库 .agov/scripts/ 内的校验脚本被误报为不可达")
    rel_line = 'py -3 "../agent-governance-installer/scripts/check_knowledge.py" --target .'
    if path_issues(target, rel_line):
        raise CiError("存在的相对安装包路径被误报")
    print("[ci] 关联 worktree 链接、事件错接、平台路径与绝对路径告警检查通过")


def smoke_zipapp(pkg: Path, parent: Path) -> None:
    """单文件安装器（agov.pyz）：构建 → 空目标全新安装 → 已有目标升级（保留 knowledge/AGENTS.md）。"""
    print("[ci] 构建 agov.pyz 并冒烟")
    out = parent / "agov.pyz"
    env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    proc = subprocess.run([PY, str(ROOT / "tools" / "build_zipapp.py"), "--source", str(pkg),
                           "--out", str(out)], cwd=str(ROOT), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", env=env, timeout=180)
    if proc.returncode != 0 or not out.is_file():
        raise CiError("agov.pyz 构建失败：%s" % (proc.stderr or proc.stdout))
    target = parent / "zipapp-target"
    target.mkdir(parents=True, exist_ok=True)
    first = subprocess.run([PY, str(out)], cwd=str(target), capture_output=True, text=True,
                           encoding="utf-8", errors="replace", env=env, timeout=300)
    if first.returncode != 0:
        raise CiError("agov.pyz 全新安装失败：%s" % ((first.stdout or "") + (first.stderr or "")))
    for rel in (".agov/hook/gate.py", ".agov/UPSTREAM.md", ".trae/hooks.json",
                ".codex/hooks.json", ".pi/extensions/agent-governance.ts", "AGENTS.md"):
        if not (target / rel).is_file():
            raise CiError("agov.pyz 未写入 %s" % rel)
    if "【贴给 AI 的对齐指令】" not in first.stdout:
        raise CiError("agov.pyz 全新安装未输出对齐指令")
    if "<agent-governance-installer>" not in (target / ".agov" / "UPSTREAM.md").read_text(
            encoding="utf-8"):
        raise CiError("agov.pyz 安装不应把临时解包目录写进 UPSTREAM.md")
    with (target / "AGENTS.md").open("a", encoding="utf-8") as fh:
        fh.write("\n<!-- custom line -->\n")
    know = target / ".agov" / "knowledge" / "mykb"
    know.mkdir(parents=True, exist_ok=True)
    (know / "00-索引.md").write_text("keep\n", encoding="utf-8")
    again = subprocess.run([PY, str(out), "--no-verify"], cwd=str(target), capture_output=True, text=True,
                           encoding="utf-8", errors="replace", env=env, timeout=300)
    if again.returncode != 0 or "模式：升级" not in again.stdout:
        raise CiError("agov.pyz 重跑未走升级路径：%s" % ((again.stdout or "") + (again.stderr or "")))
    if "<!-- custom line -->" not in (target / "AGENTS.md").read_text(encoding="utf-8"):
        raise CiError("agov.pyz 升级覆盖了 AGENTS.md 原文")
    if not (know / "00-索引.md").is_file():
        raise CiError("agov.pyz 升级丢失了 .agov/knowledge")
    record = json.loads((target / ".agov" / "INSTALLATION.json").read_text(encoding="utf-8"))
    if not record.get("package_version"):
        raise CiError("INSTALLATION.json 缺少 package_version")
    print("  通过（全新安装 + 升级保留 knowledge/AGENTS.md）")


def _find_posix_bash():
    """查找可用的 POSIX bash；Windows 上排除 System32 的 WSL 启动器并做可执行自检。"""
    candidates = []
    found = shutil.which("bash")
    if found:
        candidates.append(found)
    git = shutil.which("git")
    if git:
        gp = Path(git).resolve()
        for cand in (gp.parent.parent / "bin" / "bash.exe",
                     gp.parent.parent / "usr" / "bin" / "bash.exe",
                     gp.parent / "bin" / "bash.exe",
                     gp.parent / "usr" / "bin" / "bash.exe"):
            if cand.is_file():
                candidates.append(str(cand))
    if os.name == "nt":
        for env_name in ("ProgramFiles", "ProgramFiles(x86)"):
            base = os.environ.get(env_name)
            if base:
                for rel in ("Git/bin/bash.exe", "Git/usr/bin/bash.exe"):
                    cand = Path(base) / rel
                    if cand.is_file():
                        candidates.append(str(cand))
    seen = set()
    for cand in candidates:
        try:
            resolved = Path(cand).resolve()
        except OSError:
            resolved = Path(cand)
        key = str(resolved).lower()
        if key in seen:
            continue
        seen.add(key)
        if os.name == "nt":
            if (resolved.name.lower() == "bash.exe"
                    and resolved.parent.name.lower() == "system32"):
                continue
        try:
            proc = subprocess.run(
                [cand, "-c", "printf agov-posix-ok"], capture_output=True,
                text=True, encoding="utf-8", errors="replace", timeout=10)
        except (OSError, subprocess.SubprocessError):
            continue
        if proc.returncode == 0 and "agov-posix-ok" in (proc.stdout or ""):
            return cand
    return None


def probe_template_exit_guards(target: Path, wb_path: Path, parent: Path) -> None:
    """T-030 回归断言：模板在 hook 脚本/解释器缺失时返回退出码 2；WorkBuddy 非受治理仓库仍放行。"""
    codex = json.loads((target / ".codex" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
    wb = json.loads(wb_path.read_text(encoding="utf-8"))["hooks"]
    posix_cmd = codex["UserPromptSubmit"][0]["hooks"][0]["command"]
    ps_cmd = codex["PreToolUse"][0]["hooks"][0]["commandWindows"]
    wb_cmd = wb["UserPromptSubmit"][0]["hooks"][0]["command"]
    empty = parent / "probe-empty"
    governed = parent / "probe-governed"
    nobin = parent / "probe-nobin"
    for path in (empty, governed):
        path.mkdir(parents=True, exist_ok=True)
    (governed / ".agov" / "hook").mkdir(parents=True, exist_ok=True)
    (governed / ".agov" / "hook" / "mode.py").write_text("print('probe')\n", encoding="utf-8")

    def fail(label, rc, out):
        raise CiError("T-030 模板退出码断言失败（%s）：实际 %d，输出 %s" % (
            label, rc, (out or "").strip()[-160:]))

    bash = _find_posix_bash()
    if bash:
        def run_bash(cmd, cwd, path_value=None):
            env = dict(os.environ)
            env.pop("CODEBUDDY_PROJECT_DIR", None)
            if path_value is not None:
                env["PATH"] = path_value
            proc = subprocess.run([bash, "-c", cmd], cwd=str(cwd), env=env,
                                  capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", timeout=60)
            return proc.returncode, (proc.stderr or proc.stdout)

        rc, out = run_bash(posix_cmd, empty)
        if rc != 2:
            fail("Codex POSIX 缺 hook 脚本", rc, out)
        rc, out = run_bash(posix_cmd, governed, str(nobin))
        if rc != 2:
            fail("Codex POSIX 缺解释器", rc, out)
        rc, out = run_bash(wb_cmd, empty)
        if rc != 0:
            fail("WorkBuddy 非受治理仓库应放行", rc, out)
        rc, out = run_bash(wb_cmd, governed, str(nobin))
        if rc != 2:
            fail("WorkBuddy 缺解释器", rc, out)
    elif os.name == "nt":
        print("  [skip] 未找到可用 POSIX bash（已排除 WSL bash.exe），跳过 T-030 POSIX 模板探针")
    else:
        raise CiError("未找到 POSIX bash，无法执行 T-030 POSIX 模板探针")

    ps_exe = shutil.which("powershell") if os.name == "nt" else None
    if not ps_exe and os.name == "nt":
        candidate = Path(os.environ.get("SystemRoot", r"C:\Windows")) / (
            "System32/WindowsPowerShell/v1.0/powershell.exe")
        ps_exe = str(candidate) if candidate.is_file() else None
    if ps_exe:
        def run_ps(cwd, path_value=None):
            env = dict(os.environ, AGOV_PROBE_CMD=ps_cmd)
            if path_value is not None:
                env["PATH"] = path_value
            proc = subprocess.run(
                [ps_exe, "-NoProfile", "-NonInteractive", "-Command",
                 "& ([scriptblock]::Create($env:AGOV_PROBE_CMD))"],
                cwd=str(cwd), env=env, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=60)
            return proc.returncode, (proc.stderr or proc.stdout)

        rc, out = run_ps(empty)
        if rc != 2:
            fail("Codex PowerShell 缺 hook 脚本", rc, out)
        sysroot = os.environ.get("SystemRoot", r"C:\Windows")
        restricted = r"%s\System32;%s\System32\WindowsPowerShell\v1.0" % (sysroot, sysroot)
        rc, out = run_ps(governed, restricted)
        if rc != 2:
            raise CiError("T-030 模板退出码断言跳过或失败（Codex PowerShell 缺解释器）："
                          "实际 %d，输出 %s" % (rc, (out or "").strip()[-160:]))


def smoke_install(pkg: Path, parent: Path) -> None:
    target = parent / "target"
    target.mkdir(parents=True, exist_ok=True)
    wb_path = Path(os.environ["WORKBUDDY_CONFIG_DIR"]) / "settings.json"
    wb_path.parent.mkdir(parents=True, exist_ok=True)
    wb_original = {"theme": "keep-me", "sandbox": {"allowUnsandboxedCommands": False}}
    wb_path.write_text(json.dumps(wb_original, ensure_ascii=False), encoding="utf-8")
    run("安装到临时空目录", [pkg / "scripts" / "install.py", "--target", target, "--no-verify"])
    # pi：项目级扩展文件（.pi/extensions/agent-governance.ts），默认宿主包含 pi 统一写入
    pi_ext = target / ".pi" / "extensions" / "agent-governance.ts"
    if not pi_ext.is_file():
        raise CiError("默认安装未写入 pi 扩展 .pi/extensions/agent-governance.ts")
    pi_text = pi_ext.read_text(encoding="utf-8", errors="replace")
    for word in ('AGENT_GOVERNANCE_ADAPTER', 'ADAPTER = "pi"', "gate.py", "mode.py"):
        if word not in pi_text:
            raise CiError("pi 扩展模板缺少关键接线：%s" % word)
    pi_bytes = pi_ext.read_bytes()
    run("重复执行 pi 接线（幂等）",
        [pkg / "scripts" / "install.py", "--target", target, "--host", "pi", "--no-verify"])
    if pi_ext.read_bytes() != pi_bytes:
        raise CiError("重复安装改动了 pi 扩展")
    pi_ext.write_text(pi_text + "\n// user tweak\n", encoding="utf-8")
    run("升级 pi 接线（模板变更原位覆盖）",
        [pkg / "scripts" / "install.py", "--target", target, "--host", "pi", "--no-verify"])
    if pi_ext.read_bytes() != pi_bytes:
        raise CiError("pi 扩展未原位覆盖为最新模板")
    if (target / ".codebuddy").exists():
        raise CiError("WorkBuddy 配置不应写进目标仓库 .codebuddy/（CLI 只加载用户级 settings.json）")
    wb_initial = json.loads(wb_path.read_text(encoding="utf-8"))
    if (wb_initial.get("theme") != "keep-me"
            or wb_initial.get("sandbox") != wb_original["sandbox"]):
        raise CiError("WorkBuddy 用户级 settings.json 未保留原有设置键")
    if not list(wb_path.parent.glob("settings.json.bak-*")):
        raise CiError("WorkBuddy 用户级 settings.json 首次写入未备份原文件")
    upstream = target / ".agov" / "UPSTREAM.md"
    if not upstream.is_file():
        raise CiError("安装未生成 .agov/UPSTREAM.md")
    up_text = upstream.read_text(encoding="utf-8")
    if "上游" not in up_text or "下游" not in up_text or "{{" in up_text:
        raise CiError(".agov/UPSTREAM.md 内容不完整或残留占位符")
    bad_bits = ("C:" + "/", "C:" + "\\", "/" + "Users/", "/" + "home/")
    if any(bit in up_text for bit in bad_bits):
        raise CiError(".agov/UPSTREAM.md 含本机绝对路径")
    if "<agent-governance-installer>" in up_text or "../agent-governance-installer" not in up_text:
        raise CiError(".agov/UPSTREAM.md 未回填技能包相对路径")
    up_bytes = upstream.read_bytes()
    agents = target / "AGENTS.md"
    text = agents.read_text(encoding="utf-8")
    if ("<agent-governance-installer>" in text
            or ".agov/scripts/check_knowledge.py" not in text):
        raise CiError("AGENTS.md 命令表未指向随安装入库的 .agov/scripts/ 校验脚本")
    scripts_dir = target / ".agov" / "scripts"
    for name in ("_paths.py", "_installation.py", "verify.py",
                 "check_knowledge.py", "check_all.py"):
        if not (scripts_dir / name).is_file():
            raise CiError("安装未把校验脚本复制到 .agov/scripts/：缺少 %s" % name)
    for path in (".codex/hooks.json", ".trae/hooks.json"):
        hooks = json.loads((target / path).read_text(encoding="utf-8"))["hooks"]
        for event, groups in hooks.items():
            for entry in groups[0].get("hooks", []):
                for field in ("command", "commandWindows"):
                    cmd = entry.get(field)
                    if not isinstance(cmd, str):
                        continue
                    if "exit 2" not in cmd or "agent-governance requires Python 3.9+ on PATH" in cmd:
                        raise CiError("%s %s.%s 缺少脚本/解释器缺失退出码 2 兜底" % (path, event, field))
    agents.write_text(re.sub(r"\{\{[^}]+\}\}", "demo", text), encoding="utf-8")
    gi = (target / ".gitignore").read_text(encoding="utf-8")
    if ".agov/view/" not in gi:
        raise CiError(".gitignore 未包含 .agov/view/")
    check_reachability(pkg, target)
    # 统一校验入口内部已覆盖 verify.py 的全部非自检检查（并显式跑两套自检），不再重复调 verify.py。
    # 直接用目标仓库随安装入库的 .agov/scripts/ 执行，验证安装包目录不可依赖时仍可独立校验。
    run("统一校验入口（目标仓库 .agov/scripts）",
        [target / ".agov" / "scripts" / "check_all.py", "--target", target])

    hooks_path = target / ".codex" / "hooks.json"
    installed = json.loads(hooks_path.read_text(encoding="utf-8"))
    legacy = {
        "UserPromptSubmit": "AGENT_KIT_HOST=1 py -3 agent/hook/mode.py set --stdin-json",
        "PreToolUse": "$env:AGENT_KIT_HOST='1'; py -3 agent/hook/gate.py",
    }
    custom = {"type": "command", "command": "echo custom-hook"}
    wb = json.loads(wb_path.read_text(encoding="utf-8"))
    wb_hooks = wb.get("hooks", {})
    for event in ("UserPromptSubmit", "PreToolUse"):
        entries = wb_hooks.get(event, [{}])[0].get("hooks", [])
        if not entries or "AGENT_GOVERNANCE_ADAPTER=workbuddy" not in entries[0].get("command", ""):
            raise CiError("WorkBuddy 接线缺失或未设置适配器：%s" % event)
        if "exit 2" not in entries[0].get("command", ""):
            raise CiError("WorkBuddy 模板缺少脚本/解释器缺失退出码 2 兜底：%s" % event)
    probe_template_exit_guards(target, wb_path, parent)
    wb["theme"] = "keep-me"
    wb["hooks"]["Stop"] = [{"hooks": [custom]}]
    wb_hooks["PreToolUse"][0]["hooks"].append(custom)
    wb_expected = json.loads(json.dumps(wb, ensure_ascii=False))
    for event in ("UserPromptSubmit", "PreToolUse"):
        wb_hooks[event][0]["hooks"][0]["timeout"] = 10
    wb_hooks["PreToolUse"][0]["hooks"][0]["command"] = "AGENT_KIT_HOST=1 py -3 agent/hook/gate.py"
    wb_path.write_text(json.dumps(wb, ensure_ascii=False), encoding="utf-8")
    wb_upgrade = [pkg / "scripts" / "install.py", "--target", target,
                  "--host", "workbuddy", "--no-verify"]
    run("原位升级旧 WorkBuddy 接线", wb_upgrade)
    wb_upgraded = wb_path.read_bytes()
    if json.loads(wb_upgraded) != wb_expected:
        raise CiError("WorkBuddy 接线升级结果异常、timeout 未同步或未保留其他设置/自定义 hook")
    for event in ("UserPromptSubmit", "PreToolUse"):
        entry = json.loads(wb_upgraded)["hooks"][event][0]["hooks"][0]
        if entry.get("timeout") != 30:
            raise CiError("WorkBuddy 接线升级未同步 timeout：%s（%r）" % (event, entry.get("timeout")))
    run("重复执行 WorkBuddy 接线升级", wb_upgrade)
    if wb_path.read_bytes() != wb_upgraded:
        raise CiError("重复升级修改了 WorkBuddy 接线")
    # 上一版模板（从 cwd 的 Git 根定位）原位替换为新命令
    new_prefix = ('root="${CODEBUDDY_PROJECT_DIR:-$(pwd)}"; root=$(git -C "$root" '
                  'rev-parse --show-toplevel 2>/dev/null || printf \'%s\' "$root"); ')
    old_prefix = "root=$(git rev-parse --show-toplevel 2>/dev/null || pwd); "
    wb_v1 = json.loads(wb_upgraded)
    for event in ("UserPromptSubmit", "PreToolUse"):
        entry = wb_v1["hooks"][event][0]["hooks"][0]
        if not entry["command"].startswith(new_prefix):
            raise CiError("WorkBuddy 新模板命令前缀异常：%s" % event)
        entry["command"] = old_prefix + entry["command"][len(new_prefix):]
    wb_path.write_text(json.dumps(wb_v1, ensure_ascii=False), encoding="utf-8")
    run("原位升级上一版 WorkBuddy 模板命令", wb_upgrade)
    if json.loads(wb_path.read_bytes()) != json.loads(wb_upgraded):
        raise CiError("上一版 WorkBuddy 模板命令未原位替换")
    # 重复分发的同命令条目收敛为一条，保留自定义 hook
    wb_dup = json.loads(wb_upgraded)
    for event in ("UserPromptSubmit", "PreToolUse"):
        first = wb_dup["hooks"][event][0]
        wb_dup["hooks"][event].insert(0, json.loads(json.dumps(first)))
    wb_path.write_text(json.dumps(wb_dup, ensure_ascii=False), encoding="utf-8")
    run("收敛重复的 WorkBuddy 分发条目", wb_upgrade)
    wb_fixed = json.loads(wb_path.read_bytes())
    for event in ("UserPromptSubmit", "PreToolUse"):
        entries = [entry for group in wb_fixed["hooks"][event]
                   for entry in group.get("hooks", [])
                   if isinstance(entry, dict) and "AGENT_GOVERNANCE_ADAPTER=workbuddy" in
                   entry.get("command", "")]
        if len(entries) != 1:
            raise CiError("重复的 WorkBuddy 条目未收敛：%s（剩 %d 条）" % (event, len(entries)))
    if not any(custom in group.get("hooks", [])
               for group in wb_fixed["hooks"]["PreToolUse"]):
        raise CiError("收敛重复条目时丢失自定义 hook")

    for event in legacy:
        installed["hooks"][event][0]["hooks"].append(custom)
    expected = json.dumps(installed, ensure_ascii=False)
    for event, command in legacy.items():
        entry = installed["hooks"][event][0]["hooks"][0]
        entry["command"] = command
        entry["timeout"] = 10
        del entry["commandWindows"]
    hooks_path.write_text(json.dumps(installed), encoding="utf-8")

    upgrade = [pkg / "scripts" / "install.py", "--target", target, "--host", "codex",
               "--no-verify"]
    run("原位升级旧 Codex 接线", upgrade)
    upgraded = hooks_path.read_bytes()
    if json.loads(upgraded) != json.loads(expected):
        raise CiError("Codex 接线升级结果异常、timeout 未同步或未保留自定义 hook")
    for event in ("UserPromptSubmit", "PreToolUse"):
        entry = json.loads(upgraded)["hooks"][event][0]["hooks"][0]
        if entry.get("timeout") != 30:
            raise CiError("Codex 接线升级未同步 timeout：%s（%r）" % (event, entry.get("timeout")))
    run("重复执行 Codex 接线升级", upgrade)
    if hooks_path.read_bytes() != upgraded:
        raise CiError("重复升级修改了 Codex 接线")

    trae_path = target / ".trae" / "hooks.json"
    trae = json.loads(trae_path.read_text(encoding="utf-8"))
    legacy_trae = {
        "UserPromptSubmit": "$env:AGENT_KIT_HOST='1'; py -3 agent/hook/mode.py set --stdin-json",
        "PreToolUse": "$env:AGENT_KIT_HOST='1'; py -3 agent/hook/gate.py",
    }
    for event in legacy_trae:
        trae["hooks"][event][0]["hooks"].append(custom)
    trae_expected = json.dumps(trae, ensure_ascii=False)
    for event, command in legacy_trae.items():
        entry = trae["hooks"][event][0]["hooks"][0]
        entry["command"] = command
        entry["timeout"] = 10
    trae_path.write_text(json.dumps(trae), encoding="utf-8")

    trae_upgrade = [pkg / "scripts" / "install.py", "--target", target, "--host", "trae",
                    "--no-verify"]
    run("原位升级旧 Trae 接线", trae_upgrade)
    trae_upgraded = trae_path.read_bytes()
    if json.loads(trae_upgraded) != json.loads(trae_expected):
        raise CiError("Trae 接线升级结果异常、timeout 未同步或未保留自定义 hook")
    for event in ("UserPromptSubmit", "PreToolUse"):
        entry = json.loads(trae_upgraded)["hooks"][event][0]["hooks"][0]
        if entry.get("timeout") != 30:
            raise CiError("Trae 接线升级未同步 timeout：%s（%r）" % (event, entry.get("timeout")))
        if "AGENT_GOVERNANCE_ADAPTER = 'trae'" not in entry.get("command", ""):
            raise CiError("Trae 接线升级未写入 AGENT_GOVERNANCE_ADAPTER=trae：%s" % event)
    trae_noadapter = json.loads(trae_upgraded)
    for event in ("UserPromptSubmit", "PreToolUse"):
        cmd = trae_noadapter["hooks"][event][0]["hooks"][0]["command"]
        trae_noadapter["hooks"][event][0]["hooks"][0]["command"] = cmd.replace(
            "$env:AGENT_GOVERNANCE_ADAPTER = 'trae'; ", "")
    trae_path.write_text(json.dumps(trae_noadapter), encoding="utf-8")
    run("原位升级未声明 adapter 的 Trae 接线", trae_upgrade)
    if json.loads(trae_path.read_bytes()) != json.loads(trae_expected):
        raise CiError("未声明 adapter 的 Trae 接线升级结果异常")
    run("重复执行 Trae 接线升级", trae_upgrade)
    if trae_path.read_bytes() != trae_upgraded:
        raise CiError("重复升级修改了 Trae 接线")
    if upstream.read_bytes() != up_bytes:
        raise CiError("重复安装改变了 .agov/UPSTREAM.md")

    upstream.unlink()
    run("只更新 docs 组件（补回接入清单）",
        [pkg / "scripts" / "install.py", "--target", target, "--only", "docs",
         "--force", "--host", "none", "--no-verify"])
    if not upstream.is_file() or upstream.read_bytes() != up_bytes:
        raise CiError("--only 升级未生成或改变了 .agov/UPSTREAM.md")
    inventory_path = target / ".agov" / "INSTALLATION.json"
    inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
    if not inventory["components"]["hook"]["source"] or inventory["components"]["hook"]["result"] != "本次未选择":
        raise CiError("仅升级 docs 丢失既有 hook 的来源")
    if inventory["hosts"]["codex"]["result"] != "本次未操作":
        raise CiError("仅升级 docs 不应写入宿主配置")
    run("组件实装复核", [pkg / "scripts" / "verify.py", "--target", target, "--inventory"])
    smoke_install_recovery(pkg, parent)


def smoke_install_recovery(pkg: Path, parent: Path):
    """真实文件中断后复验，分别覆盖同计划重试、冲突拒绝和回滚。"""
    library = runpy.run_path(str(pkg / "scripts" / "_installation.py"))
    publication = library["Publication"]
    journal = library["JOURNAL"]
    scope = publication._apply_locked.__globals__
    basename = Path(".agov/UPSTREAM.md")
    second = Path(".agov/INSTALLATION.json")
    identity = {"package": "fixture"}
    replace = scope["replace"]

    def interrupt(path, data):
        if path.name == second.name:
            raise OSError("模拟第二个文件写入失败")
        return replace(path, data)

    for action in ("resume", "rollback"):
        target = parent / action
        (target / ".agov").mkdir(parents=True)
        (target / basename).write_bytes(b"original")
        install = publication(target)
        install.put(basename, b"updated")
        install.put(second, b"new")
        scope["replace"] = interrupt
        try:
            install.apply(identity)
        except OSError:
            pass
        else:
            raise CiError("未触发安装中断")
        finally:
            scope["replace"] = replace
        if not (target / journal).is_file() or (target / basename).read_bytes() != b"updated":
            raise CiError("中断后未保存实际安装进度")
        (target / basename).write_bytes(b"user change")
        retry = publication(target)
        retry.put(second, b"new")
        try:
            retry.apply(identity)
        except ValueError:
            pass
        else:
            raise CiError("中断后覆盖了用户修改")
        (target / basename).write_bytes(b"updated")
        if action == "resume":
            retry.apply(identity)
            expected = b"updated"
        else:
            retry.rollback()
            expected = b"original"
        if (target / journal).exists() or (target / basename).read_bytes() != expected:
            raise CiError("恢复计划结果异常：" + action)
    print("[ci] 组件安装中断、重试、回滚")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--timings", action="store_true",
                        help="打印每步耗时（排障/优化用；不改变校验内容）")
    args = parser.parse_args()
    tmp_root = None
    started = time.perf_counter()
    try:
        run("hook 自检", [ROOT / ".agov" / "hook" / "selftest.py"])
        run("文档自检", [ROOT / ".agov" / "docs" / "selftest_docs.py"])
        timed("AGENTS.md 形态", check_agents)
        run("发布收尾脚本自检", [ROOT / "tools" / "release.py", "--help"])
        run("发布收尾脚本预演", [ROOT / "tools" / "release.py", "--dry-run",
                              "--skip-checks", "--skip-package"])
        run("文档协议一致性", [ROOT / "tools" / "check_consistency.py"])
        run("标识页与规则同源", [ROOT / "tools" / "build_whatis.py", "--check"])
        timed("个人信息扫描", check_source_no_personal_paths)
        if (ROOT / ".agov" / "docs" / "docs.db").exists():
            run("文档库校验", [ROOT / ".agov" / "docs" / "ai_doc.py", "check", "--verify"])
        else:
            print("[ci] 文档库校验")
            print("  跳过（尚无 docs.db）")
        run("知识库校验", [ROOT / "skill" / "scripts" / "check_knowledge.py",
                          "--target", ROOT, "--strict"])
        timed("审计语料回放", check_replay_audit)

        tmp_root = Path(tempfile.mkdtemp(prefix="agkit-ci-"))
        # WorkBuddy 写用户级 settings.json：临时安装必须重定向到隔离目录，不能碰本机真实配置。
        os.environ["WORKBUDDY_CONFIG_DIR"] = str(tmp_root / "workbuddy-home")
        pkg = tmp_root / "agent-governance-installer"
        # ci 开头已跑过 hook selftest，打包步骤不再重复跑同一套自检。
        run("打包", [ROOT / "tools" / "package.py", "--to", pkg, "--skip-selftest"])
        timed("SNAPSHOT 哈希校验", check_snapshot, pkg)
        timed("产物个人信息扫描", check_no_personal_paths, pkg)
        timed("agov.pyz 冒烟", smoke_zipapp, pkg, tmp_root)
        timed("临时安装冒烟", smoke_install, pkg, tmp_root)
        print("\n全部通过")
        return 0
    except (CiError, subprocess.CalledProcessError) as exc:
        print("\n失败：%s" % exc, file=sys.stderr)
        return 1
    finally:
        if args.timings:
            print_timings(time.perf_counter() - started)
        if tmp_root and tmp_root.exists():
            shutil.rmtree(tmp_root, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
