#!/usr/bin/env python3
"""验收 agent-governance 是否装对。零依赖。

用法（安装后脚本位于目标仓库 .agov/scripts/）：
  python .agov/scripts/verify.py --target <repo>
  python scripts/verify.py --target <repo>       # 安装包目录/源仓库内同样可用
退出码：0 全过 / 1 有不通过
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import unquote

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import _paths  # noqa: E402
import _installation as installation

MECHANISM_WORDS = ("末词", "末 token", "do 结尾", "以 do 结尾", "以独立 do",
                   "末尾加 do", "末尾加 /do")
MECHANISM_RE = re.compile(r"(?<![A-Za-z])/do(?![A-Za-z])")
AGENTS_SOFT_CHARS = 6000
AGENTS_HARD_CHARS = 8000
AGENTS_LINE_SOFT = 240
ABS_PATH_RE = re.compile(r"(?i)(?<![A-Za-z0-9])[A-Za-z]:[\\/][^\s`\"'<>|)]*")
POSIX_HOME_RE = re.compile(r"(?<![A-Za-z0-9])/(?:Users|home)/[^\s`\"'<>|)]+")
SCRIPT_TOKEN_RE = re.compile(r"[^\s`\"'();]*scripts[\\/][\w.-]+\.py")


def run(cmd, cwd, stdin=None, env=None):
    child_env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    if env:
        child_env.update(env)
    return subprocess.run(cmd, cwd=str(cwd), input=stdin, text=True,
                          encoding="utf-8", errors="replace",
                          capture_output=True, env=child_env)


def _top_changelog_date(path: Path) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return ""
    m = re.search(r"(?m)^##\s+(\d{4}-\d{2}-\d{2})", text)
    return m.group(1) if m else ""


def _protected_dirty(target: Path) -> list:
    """只读检查受保护路径是否有未提交改动；非 git/无 git/异常一律跳过。"""
    if not (target / ".git").exists():
        return []
    git = shutil.which("git")
    if not git:
        return []
    guards = [".git", ".agov/hook", ".agov/state"]
    cfg_path = target / ".git" / "agent-governance" / "config.json"
    if cfg_path.is_file():
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(cfg, dict) and isinstance(cfg.get("protected_paths"), list):
                guards = [str(x) for x in cfg["protected_paths"] if str(x).strip()]
        except Exception:
            pass
    paths = []
    for g in guards:
        s = str(g).replace("\\", "/").strip()
        if not s or s.startswith("/") or re.match(r"^[A-Za-z]:", s):
            continue
        if s == ".git" or s.startswith(".git/") or ".." in Path(s).parts:
            continue
        if s not in paths:
            paths.append(s)
    if not paths:
        return []
    try:
        proc = subprocess.run(
            [git, "-C", str(target), "status", "--porcelain",
             "--untracked-files=normal", "--"] + paths,
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=8)
    except Exception:
        return []
    if proc.returncode != 0:
        return []
    return [ln for ln in proc.stdout.splitlines() if ln.strip()]


def _skill_repo_dirty(skill_root: Path) -> list:
    """只读检查技能包仓库（产物目录）是否有未提交改动；非 git/无 git/异常跳过。"""
    if not (skill_root / ".git").exists():
        return []
    git = shutil.which("git")
    if not git:
        return []
    try:
        proc = subprocess.run(
            [git, "-C", str(skill_root), "status", "--porcelain"],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=8)
    except Exception:
        return []
    if proc.returncode != 0:
        return []
    return [ln for ln in proc.stdout.splitlines() if ln.strip()]


def workspace_kind(target: Path) -> str:
    """区分独立目录、主工作区与使用 commondir 的关联工作树。"""
    git_meta = target / ".git"
    if not git_meta.exists():
        return "独立目录"
    if git_meta.is_file():
        try:
            raw = git_meta.read_text(encoding="utf-8", errors="replace").strip()
            if raw.startswith("gitdir:") and (target / raw[7:].strip() / "commondir").is_file():
                return "关联 worktree"
        except (OSError, ValueError):
            return "Git 工作区类型未知"
    return "Git 工作区"


def local_links(target: Path, text: str) -> tuple:
    """检查正文行内链接。只探测仓库内的文件，跳过纯锚点和代码示例。"""
    target = target.resolve()
    errors, skipped = [], 0
    fence = ""
    for n, line in enumerate(text.splitlines(), 1):
        marker = re.match(r"^\s*(~{3,}|`{3,})", line)
        if marker:
            if not fence:
                fence = marker[1]
            elif marker[1].startswith(fence):
                fence = ""
            continue
        if fence:
            continue
        line = re.sub(r"(`+).+?\1", "", line)
        for match in re.finditer(r"\[[^\]\n]*\]\(\s*(?:<([^>]+)>|((?:\([^\s()]*\)|[^\s()])+))"
                                 r"""(?:\s+["'][^"']*["'])?\s*\)""", line):
            href = match[1] or match[2]
            path = unquote(re.split(r"[?#]", href, 1)[0]).replace("\\", "/")
            if not path:
                continue
            if re.match(r"^(?:[a-zA-Z][\w+.-]*:|/)", path):
                skipped += 1
                continue
            try:
                resolved = (target / path).resolve()
                if not resolved.is_relative_to(target):
                    skipped += 1
                    continue
                if resolved.exists():
                    continue
            except (OSError, RuntimeError, ValueError):
                pass
            errors.append("AGENTS.md:%d 链接不可达：%s" % (n, href))
    return errors, skipped


def path_issues(target: Path, text: str) -> list:
    """检查 AGENTS.md 命令中的本机绝对路径与不可达脚本引用（建议项，不阻断）。"""
    target = target.resolve()
    issues = []
    for n, line in enumerate(text.splitlines(), 1):
        hits = ABS_PATH_RE.findall(line) + POSIX_HOME_RE.findall(line)
        if hits:
            issues.append("AGENTS.md:%d 写死本机绝对路径：%s" % (n, hits[0]))
            continue
        for token in SCRIPT_TOKEN_RE.findall(line):
            raw = token.strip()
            if not raw or "<" in raw or "{{" in raw:
                continue
            norm = raw.replace("\\", "/")
            if re.match(r"^/|^[A-Za-z]:/", norm):
                issues.append("AGENTS.md:%d 写死本机绝对路径：%s" % (n, raw))
                continue
            try:
                if (target / norm).resolve().exists():
                    continue
            except (OSError, RuntimeError, ValueError):
                pass
            if "agent-governance-installer/" in norm:
                issues.append("AGENTS.md:%d 脚本引用不可达：%s（校验脚本随安装位于 .agov/scripts/，勿写安装包目录）"
                              % (n, raw))
            else:
                issues.append("AGENTS.md:%d 脚本引用不可达：%s（校验脚本随安装位于 .agov/scripts/，请重装/升级补齐）"
                              % (n, raw))
    return sorted(set(issues))


def pi_issues(text: str) -> list:
    """pi 扩展静态检查：不执行 TS，只核对接线必需片段（适配器、两个脚本、三个事件）。"""
    issues = []
    if "AGENT_GOVERNANCE_ADAPTER" not in text or '"pi"' not in text:
        issues.append("未声明 pi 适配器（AGENT_GOVERNANCE_ADAPTER）")
    for script in ("gate.py", "mode.py"):
        if script not in text:
            issues.append("未调用 .agov/hook/%s" % script)
    for event in ('"tool_call"', '"input"', '"context"'):
        if event not in text:
            issues.append("未接管 pi 事件 %s" % event)
    return issues


def hook_issues(target: Path, hooks: dict) -> list:
    """只检查声明，不执行宿主命令。分别核对两个事件和平台覆盖命令。"""
    issues = []
    # 识别安装器两种平台的命令、相对路径及指向本工作区的绝对路径。
    prefix = re.escape(target.resolve().as_posix().rstrip("/"))
    pattern = re.compile(
        r"""(?:^|[\s'"])(?:(?:\.|\$root|%s)/)?((?:\.agov|scripts)/[\w./-]+\.py)(?=$|[\s'";)])""" % prefix)
    for event, script in (("UserPromptSubmit", "mode.py"), ("PreToolUse", "gate.py")):
        expected = ".agov/hook/" + script
        groups = hooks.get(event)
        found = False
        for group in groups if isinstance(groups, list) else []:
            entries = group.get("hooks") if isinstance(group, dict) else None
            for item in entries if isinstance(entries, list) else []:
                if not isinstance(item, dict) or item.get("type", "command") != "command":
                    continue
                fields = ["command"] + (["commandWindows"] if "commandWindows" in item else [])
                matched = []
                for field in fields:
                    cmd = item.get(field)
                    paths = pattern.findall(cmd.replace("\\", "/")) if isinstance(cmd, str) else []
                    matched.append(expected in paths)
                    for path in paths:
                        if ".." in Path(path).parts:
                            continue
                        if not (target / path).is_file():
                            issues.append("%s.%s 缺少 %s" % (event, field, path))
                if any(matched) and not all(matched):
                    issues.append("%s 平台命令不一致" % event)
                found |= all(matched)
        if not found:
            issues.append("%s 未接到 %s" % (event, expected))
    return sorted(set(issues))


def main() -> int:
    p = argparse.ArgumentParser(description="verify agent-governance installation")
    p.add_argument("--target", required=True)
    p.add_argument("--inventory", action="store_true", help="只读核对实际安装组件")
    p.add_argument("--skip-selftest", action="store_true",
                   help="跳过两套自检子进程（调用方已跑过）；仍做规则层静态基线比对")
    p.add_argument("--skill-dir", default="",
                   help="技能包根目录（默认取 AGENT_GOVERNANCE_SKILL_DIR 或本脚本所在包）")
    args = p.parse_args()
    # 安装到目标仓库后脚本位于 .agov/scripts/：无技能包可依赖，只做目标仓库自检。
    package = _paths.package_root(getattr(args, "skill_dir", ""))

    target = Path(args.target).expanduser().resolve()
    rows = []

    def check(name, ok, detail=""):
        rows.append((name, bool(ok), detail))

    try:
        inventory = installation.inspect(target, (package / "assets") if package else None)
        record = inventory["record"]
        print("组件实装：")
        for name in installation.COMPONENTS:
            component = record.get("components", {}).get(name, {})
            drift = inventory["changed"].get(name, [])
            actual = {**inventory["actuals"].get(name, {}), **component.get("files", {})}
            for file in drift:
                actual[file] = installation.digest(installation.content(target / file))
            summary = installation.digest(installation.encode(actual))[:12] if any(actual.values()) else "未知"
            print("  %s｜来源 %s｜实际摘要 %s｜%s" % (
                name, component.get("source") or "未知", summary,
                ("偏离记录 %d 项" % len(drift)) if drift else component.get("result", "旧安装未登记")))
        for name, host in inventory["hosts"].items():
            print("  %s｜配置 %s｜信任 %s｜%s" % (
                name, (host["actual"] or "未知")[:12], host["trust"], host.get("result", "旧安装未登记")))
        if inventory["interrupted"]:
            print("  安装中断：请用原来源包与参数重试")
            check("组件安装状态", False, "存在未完成的写入计划")
        if args.inventory:
            return 2 if inventory["interrupted"] or any(inventory["changed"].values()) else 0
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print("无法核对组件实装：%s" % exc)
        if args.inventory:
            return 2
        check("组件安装状态", False, str(exc))

    # 1 代码就位
    need = [".agov/hook/gate.py", ".agov/hook/mode.py", ".agov/hook/selftest.py",
            ".agov/hook/doctor.py", ".agov/docs/ai_doc.py", ".agov/docs/schema.sql"]
    missing = [n for n in need if not (target / n).exists()]
    check("规则层与资产层就位", not missing, "缺 " + ", ".join(missing) if missing else "")

    scripts_need = [".agov/scripts/_paths.py", ".agov/scripts/_installation.py",
                    ".agov/scripts/verify.py", ".agov/scripts/check_knowledge.py",
                    ".agov/scripts/check_all.py"]
    missing_scripts = [n for n in scripts_need if not (target / n).is_file()]
    check("校验脚本 .agov/scripts 就位（随仓库入库）", not missing_scripts,
          ("缺 " + ", ".join(missing_scripts) + "；请用新版 install.py 重装/升级补齐")
          if missing_scripts else "安装包目录缺失时也可独立运行统一校验")

    upstream = target / ".agov" / "UPSTREAM.md"
    up_text = upstream.read_text(encoding="utf-8", errors="replace") if upstream.is_file() else ""
    up_ok = upstream.is_file() and "上游" in up_text and "下游" in up_text
    up_detail = ""
    if not up_ok:
        up_detail = ("缺少 .agov/UPSTREAM.md；请用新版产物 scripts/install.py 重新安装"
                     if not upstream.is_file() else ".agov/UPSTREAM.md 缺少上游/下游定义")
    check("接入说明 .agov/UPSTREAM.md 就位", up_ok, up_detail)

    agents_ref = target / ".agov" / "AGENTS.md.template"
    ref_text = agents_ref.read_text(encoding="utf-8", errors="replace") if agents_ref.is_file() else ""
    ref_ok = agents_ref.is_file() and "回执" in ref_text and "审查/场景" in ref_text
    ref_detail = ""
    if not ref_ok:
        ref_detail = ("缺少 .agov/AGENTS.md.template；请用新版产物 scripts/install.py 重新安装"
                      if not agents_ref.is_file() else
                      ".agov/AGENTS.md.template 缺少工作流关键口径（回执/审查/场景）")
    check("AGENTS.md 工作流参考 .agov/AGENTS.md.template 就位", ref_ok, ref_detail)

    # 2 hook 配置（Trae / Codex 按存在的文件自动识别）
    found_hosts = []
    for name, rel in (("Trae", ".trae/hooks.json"), ("Codex", ".codex/hooks.json")):
        hooks = target / rel
        if not hooks.exists():
            continue
        found_hosts.append(name)
        try:
            data = json.loads(hooks.read_text(encoding="utf-8"))
        except Exception as exc:
            check("%s hooks.json 可解析" % name, False, str(exc))
            continue
        config = data.get("hooks") if isinstance(data, dict) else None
        config = config if isinstance(config, dict) else {}
        events = list(config)
        check("%s 声明两个事件" % name,
              {"PreToolUse", "UserPromptSubmit"} <= set(events),
              "实际：" + ", ".join(events or ["无"]))
        problems = hook_issues(target, config)
        check("%s 事件对应脚本及路径" % name, not problems, "；".join(problems))
    pi_ext = target / ".pi" / "extensions" / "agent-governance.ts"
    if pi_ext.exists():
        found_hosts.append("pi")
        problems = pi_issues(pi_ext.read_text(encoding="utf-8", errors="replace"))
        check("pi 扩展接线", not problems, "；".join(problems))
    if not found_hosts:
        check("hook 配置（宿主）", True,
              "未检测到 .trae/hooks.json、.codex/hooks.json 或 .pi/extensions/agent-governance.ts，跳过；见 references/02-宿主接入.md")

    # 3 忽略规则
    gi = target / ".gitignore"
    gi_text = gi.read_text(encoding="utf-8", errors="replace") if gi.exists() else ""
    gi_ok = ".agov/docs/docs.db" in gi_text
    check(".gitignore 含忽略规则", gi_ok,
          "" if gi_ok else "缺少 .agov/docs/docs.db 等条目")

    # 3a AGENTS.md 形态、预算和本地引用
    agents = target / "AGENTS.md"
    leak = []
    if agents.exists():
        text = agents.read_text(encoding="utf-8", errors="replace")
        leak = [w for w in MECHANISM_WORDS if w in text]
        if MECHANISM_RE.search(text) and "/do" not in leak:
            leak.append("/do")
    check("AGENTS.md 存在", agents.exists())
    check("AGENTS.md 未写判定机制", agents.exists() and not leak,
          ("出现：" + "、".join(leak)) if leak else "")
    if agents.exists():
        lines = text.splitlines()
        chars = len(text)
        check("AGENTS.md 字符预算 ≤%d" % AGENTS_HARD_CHARS,
              chars <= AGENTS_HARD_CHARS,
              "实际 %d 字符（软预算 %d）；超预算请把共享协议细则迁往 .agov/docs 或上游 references"
              % (chars, AGENTS_SOFT_CHARS))
        check("AGENTS.md 字符预算 ≤%d（建议）" % AGENTS_SOFT_CHARS, True,
              "" if chars <= AGENTS_SOFT_CHARS else
              "实际 %d 字符，建议迁出细则" % chars)
        long_lines = [(i + 1, len(ln)) for i, ln in enumerate(lines)
                      if len(ln) > AGENTS_LINE_SOFT]
        check("AGENTS.md 单行 ≤%d 字（建议）" % AGENTS_LINE_SOFT, True,
              "" if not long_lines else
              "超长行：%s；请换行或迁出细则" % "、".join(
                  "第 %d 行(%d 字)" % item for item in long_lines[:5]))
        bad_refs, skipped = local_links(target, text)
        for m in re.finditer(r".agov/knowledge/([A-Za-z0-9._-]+)/", text):
            lib = m.group(1)
            if lib.startswith("_"):
                continue
            if not (target / ".agov" / "knowledge" / lib).is_dir():
                bad_refs.append("知识库不存在：%s" % lib)
        export_dir = target / ".agov" / "docs" / "export"
        if export_dir.is_dir():
            for m in re.finditer(r"\b([DSTM]-\d{3})\b", text):
                doc_id = m.group(1)
                if not (export_dir / (doc_id + ".md")).is_file():
                    bad_refs.append("文档编号不存在：%s" % doc_id)
        check("AGENTS.md 链接和索引引用", not bad_refs,
              "%s，跳过外部链接 %d 个。%s" % (workspace_kind(target), skipped, "；".join(sorted(set(bad_refs)))))
        multi = []
        for i, ln in enumerate(lines):
            if len(re.findall(r".agov/knowledge/[A-Za-z0-9._-]+/", ln)) >= 2:
                multi.append("第 %d 行" % (i + 1))
        check("AGENTS.md 场景入口不逐库列路由（建议）", True,
              "" if not multi else
              "以下行罗列多个知识库入口，建议交给 triggers.json：%s" % "、".join(multi[:5]))
        placeholders = sorted(set(re.findall(r"\{\{[^}]+\}\}", text)))
        check("AGENTS.md 无未填占位符", not placeholders,
              ("残留：" + ", ".join(placeholders)) if placeholders else "")
        bad_paths = path_issues(target, text)
        check("AGENTS.md 脚本路径可移植（建议）", True,
              "" if not bad_paths else "；".join(bad_paths[:5]) +
              (" 等 %d 处" % len(bad_paths) if len(bad_paths) > 5 else ""))
        bad_heads = [ln.strip() for ln in lines
                     if re.match(r"^##\s+", ln) and re.search(r"(状态|进度|概览)", ln)]
        check("AGENTS.md 不含状态/进度/概览章节", not bad_heads,
              ("发现：" + "；".join(bad_heads)) if bad_heads else "")
        check("AGENTS.md 含知识库章节", "## 知识库" in text)
        heads = {m.group(1).strip() for m in
                 (re.match(r"^##\s+(.+)$", ln) for ln in lines) if m}
        lack = [h for h in ("项目", "命令", "边界", "未覆盖情形") if h not in heads]
        advice = [h for h in ("模块", "场景入口", "代码风格", "提交") if h not in heads]
        detail = ("缺少：" + "、".join(lack)) if lack else (
            ("建议补充：" + "、".join(advice)) if advice else "")
        check("AGENTS.md 含核心章节", not lack, detail)
        has_sediment = ("沉淀" in text and "knowledge" in text
                        and ("待写入" in text or "docs：" in text or "docs:" in text))
        check("AGENTS.md 含收尾三问/回执规则（建议）", True,
              "" if has_sediment else
              "建议补充：收尾三问与四行回执（docs/knowledge/todo/审查，无则写无，plan 写待写入，见 references/03）")
        has_restate = ("复述" in text and "确认" in text)
        has_root = ("根因" in text and "重构" in text and "可预见" in text
                    and "结构判定" in text and "边界矩阵" in text)
        missing_advice = []
        if not has_restate:
            missing_advice.append("接到需求先复述理解与边界，确认后再动手（见 references/01）")
        if not has_root:
            missing_advice.append("改动先写结构判定（根因/影响面/落点与不重构理由/边界矩阵），按触发条件整体重构或局部修改（见 references/01）")
        check("AGENTS.md 含复述对齐与根因重构原则（建议）", True,
              ("建议补充：" + "；".join(missing_advice)) if missing_advice else "")

    # 3b 知识库骨架与库结构（_ 开头目录不计入正式库）
    kdir = target / ".agov" / "knowledge"
    readme_ok = (kdir / "README.md").is_file()
    check("知识库骨架就位", readme_ok,
          "" if readme_ok else "缺少 .agov/knowledge/README.md")
    bad_libs = []
    if kdir.is_dir():
        for lib in sorted(kdir.iterdir()):
            if not lib.is_dir() or lib.name.startswith("_"):
                continue
            lack = [n for n in ("00-使用说明.md", "00-索引.md")
                    if not (lib / n).is_file()]
            if lack:
                bad_libs.append("%s 缺 %s" % (lib.name, "、".join(lack)))
    check("知识库每库有使用说明与索引", not bad_libs, "；".join(bad_libs))

    # 3c 结构化触发清单（可选）
    trig = kdir / "triggers.json"
    if trig.is_file():
        tbad = []
        try:
            tdata = json.loads(trig.read_text(encoding="utf-8"))
            if not isinstance(tdata, dict) or tdata.get("version") != 1:
                tbad.append("version 必须为 1")
            tlibs = tdata.get("libraries") if isinstance(tdata, dict) else None
            if not isinstance(tlibs, list):
                tbad.append("libraries 必须是数组")
                tlibs = []
            seen = set()
            for i, item in enumerate(tlibs, 1):
                if not isinstance(item, dict):
                    tbad.append("libraries[%d] 必须是对象" % i)
                    continue
                lid = str(item.get("id") or "").strip()
                if not lid:
                    tbad.append("libraries[%d] 缺少 id" % i)
                    continue
                if lid in seen:
                    tbad.append("库 %s 重复" % lid)
                seen.add(lid)
                if not (kdir / lid).is_dir():
                    tbad.append("库目录不存在：%s" % lid)
                entry = item.get("entry")
                if not isinstance(entry, list) or not entry:
                    tbad.append("库 %s 缺少 entry" % lid)
                else:
                    for e in entry:
                        ep = str(e).strip().replace("\\", "/")
                        if (not ep or ep.startswith("/")
                                or re.match(r"^[A-Za-z]:", ep)
                                or ".." in Path(ep).parts
                                or not (target / ep).is_file()):
                            tbad.append("库 %s 入口不存在：%s" % (lid, e))
        except Exception as exc:
            tbad.append("无法解析：%s" % exc)
        check("知识库触发清单可解析（可选）", not tbad, "；".join(tbad))
    else:
        check("知识库触发清单（可选）", True, "未配置 triggers.json，跳过")

    # 4 自检（同时比对产物基线用例数，防止旧规则层被误判为已同步）
    selftest = target / ".agov" / "hook" / "selftest.py"
    if selftest.exists():
        ref_self = (package / "assets" / ".agov" / "hook" / "selftest.py") if package else None
        baseline = None
        if ref_self is not None and ref_self.is_file():
            ref_text = ref_self.read_text(encoding="utf-8", errors="replace")
            baseline = len(re.findall(r"(?m)^@case\(", ref_text))
        if args.skip_selftest:
            target_text = selftest.read_text(encoding="utf-8", errors="replace")
            actual = len(re.findall(r"(?m)^@case\(", target_text))
            ok = True
            detail = "已跳过执行（--skip-selftest；静态用例 %d 组）" % actual
            if baseline is not None and actual < baseline:
                ok = False
                detail = ("目标规则层 %d 组，低于产物基线 %d 组；请用产物 scripts/install.py "
                          "--only hook --force --host none 升级（%s）" % (
                              actual, baseline, detail))
            check("selftest 全过", ok, detail)
        else:
            proc = run([sys.executable, str(selftest)], target)
            tail = (proc.stdout or "").strip().splitlines()
            detail = tail[-1] if tail else ""
            ok = proc.returncode == 0
            m = re.search(r"(\d+)/(\d+)\s*通过", detail)
            actual = int(m.group(1)) if m else None
            if baseline is not None and actual is not None and actual < baseline:
                ok = False
                detail = ("目标规则层 %d 组，低于产物基线 %d 组；请用产物 scripts/install.py "
                          "--only hook --force --host none 升级（%s）" % (
                              actual, baseline, detail))
            check("selftest 全过", ok, detail)

    docs_selftest = target / ".agov" / "docs" / "selftest_docs.py"
    if docs_selftest.exists():
        if args.skip_selftest:
            check("文档层自检全过", True, "已跳过执行（--skip-selftest）")
        else:
            proc = run([sys.executable, str(docs_selftest)], target)
            tail = (proc.stdout or "").strip().splitlines()
            check("文档层自检全过", proc.returncode == 0, tail[-1] if tail else "")

    # 5 闸门行为：plan 拒、build 放
    gate = target / ".agov" / "hook" / "gate.py"
    mode = target / ".agov" / "hook" / "mode.py"
    if gate.exists() and mode.exists():
        with tempfile.TemporaryDirectory(prefix="agkit-verify-") as state:
            env = {"AGENT_GOVERNANCE_STATE": state, "AGENT_GOVERNANCE_HOST": "0"}
            event = json.dumps({"tool": "Write", "tool_input": {"file_path": "x.txt"}})
            deny = run([sys.executable, str(gate)], target, stdin=event, env=env)
            check("plan 下写操作被拒（退出码 2）", deny.returncode == 2,
                  "实际 %d" % deny.returncode)
            setup = run([sys.executable, str(mode), "set", "--msg", "probe do"], target,
                        stdin="", env=env)
            allow = run([sys.executable, str(gate)], target, stdin=event, env=env)
            check("build 下写操作放行（退出码 0）", setup.returncode == allow.returncode == 0,
                  "模式设置 %d，闸门 %d" % (setup.returncode, allow.returncode))

    width = max(len(n) for n, _, _ in rows)
    for name, ok, detail in rows:
        print("%s  %-*s  %s" % ("PASS" if ok else "FAIL", width, name, detail))

    warnings = []
    if package is not None:
        product_changelog = package / "CHANGELOG.md"
        target_changelog = target / ".agov" / "CHANGELOG.md"
        prod_date = _top_changelog_date(product_changelog)
        tgt_date = _top_changelog_date(target_changelog)
        if prod_date and (not tgt_date or tgt_date < prod_date):
            warnings.append(
                "目标 .agov/CHANGELOG.md 顶部为 %s，落后于产物 %s；可用产物 scripts/install.py --only hook|docs --force 同步"
                % (tgt_date or "缺失", prod_date))
    dirty = _protected_dirty(target)
    if dirty:
        preview = "、".join(ln.strip() for ln in dirty[:5])
        more = " 等 %d 处" % len(dirty) if len(dirty) > 5 else ""
        warnings.append("受保护路径有未提交改动：%s%s（规则层/治理文件变更请在人工终端核对并提交，仅提示）" % (preview, more))
    if agents.exists():
        atext = agents.read_text(encoding="utf-8", errors="replace")
        stale_hits = [p for p in ("无需人工终端指令", "固定给「【需要你输入的指令】」代码块")
                      if p in atext]
        missing_marks = [m for m in ("有内容才写", "整块省略", "结构判定", "验证档")
                         if m not in atext]
        if stale_hits or missing_marks:
            bits = []
            if stale_hits:
                bits.append("旧口径「%s」" % "」「".join(stale_hits))
            if missing_marks:
                bits.append("缺少「%s」" % "」「".join(missing_marks))
            warnings.append(
                "AGENTS.md 工作流口径待对齐（%s）：请下游 AI 阅读 .agov/AGENTS.md.template 更新 AGENTS.md"
                "（保留项目自有内容），详见 .agov/UPSTREAM.md「给下游 AI」" % "；".join(bits))
    skill_dirty = _skill_repo_dirty(package) if package is not None else []
    if skill_dirty:
        warnings.append("技能包仓库工作树有未提交改动：%d 项（避免以未提交状态分发）" % len(skill_dirty))
    if warnings:
        print("\n提示（不影响判定）：")
        for w in warnings:
            print("  - " + w)

    failed = [r for r in rows if not r[1]]
    print("\n%d/%d 通过" % (len(rows) - len(failed), len(rows)))
    if failed:
        print("未通过项先看 references/04-排障与验收.md")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
