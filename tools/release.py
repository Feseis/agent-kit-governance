#!/usr/bin/env python3
"""人工终端一站式发布收尾：补丁应用/清理 → 校验 → 重建产物 → 更新全部宿主接线 → 提交并推送源仓库与产物仓库。

用法（须由用户在人工终端执行；脚本会写仓库外产物与本机用户级配置，agent 不直接执行）：
  py -3 tools/release.py                 # 默认 --host all 更新 Trae / Codex / WorkBuddy / pi（全宿主统一更新）
  py -3 tools/release.py --dry-run       # 只检查与打印计划
选项：
  --product DIR    产物目录（默认仓库同级 ../agent-governance-installer）
  --skip-checks    跳过 selftest / selftest_docs / ci
  --skip-package   跳过重建产物
  --skip-product-commit  跳过产物仓库自动提交
  --host HOST      宿主接线范围：all（默认，= trae,codex,workbuddy,pi）、none（跳过）、或逗号子集
  --no-commit      跳过默认的自动提交本轮改动（改为在结尾指令块打印手动 git 命令）
  --no-push        跳过提交后的自动推送（源仓库与有远端的产物仓库）
  --no-tag         跳过发布 tag（默认推送后自动打 v<YYYY-MM-DD> 并推送，触发 GitHub Actions 构建 agov.pyz 附件）
  --commit-message MSG  自定义自动提交说明（默认 chore(release): 校验并重建产物）
  --dry-run        只检查与打印计划，不写文件、不跑校验/打包/安装

规则层补丁：启动时自动扫描 tools/*.patch 逐个 `git apply`，已应用的自动识别并清理，应用失败即停并报文件与 git 输出。
校验顺序：selftest.py → selftest_docs.py → tools/ci.py，全部通过后才打包与更新宿主接线。
宿主更新后用产物模板逐个回读校验命令与 timeout；随后自动 `git add -A` 并提交本轮改动
（命中禁止入库文件时停止提交并报错；`--no-commit` 可改回手动提交），再提交有改动的产物仓库；
提交后按「commit 后直接 push」口径推送：源仓库与有远端的产物仓库有上游直接 push，无上游但有 origin 时
`git push -u origin HEAD`，无远端则跳过；推送失败不 force、不改远端，照常报告并在结束码返回 1（`--no-push` 跳过）。
结束（成功/失败/dry-run）固定输出「【需要你输入的指令】」块；目标仓库安装由用户手工把产物目录复制到目标仓库根目录后双击 install.cmd 完成。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable
DEFAULT_PRODUCT = ROOT.parent / "agent-governance-installer"
ALL_HOSTS = ("trae", "codex", "workbuddy", "pi")
WORKBUDDY_DIRS = (".workbuddy-ai", ".workbuddy")
HOST_FILES = {"trae": Path(".trae") / "hooks.json", "codex": Path(".codex") / "hooks.json",
              "pi": Path(".pi") / "extensions" / "agent-governance.ts"}
PI_HOST = "pi"
INSTRUCTION_HEADING = "【需要你输入的指令】"
DEFAULT_COMMIT_MESSAGE = "chore(release): 校验并重建产物"

_TOOLS_DIR = str(Path(__file__).resolve().parent)
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)
from gitops import GitOpError, commit_all, push_repo  # noqa: E402


FORBIDDEN_COMMIT_PARTS = (
    ".agov/docs/docs.db", ".agov/docs/backup", ".agov/state/", ".agov/view/",
    ".env", ".pem", ".key", "settings.json.bak-", ".bak-",
)


class ReleaseError(Exception):
    """发布收尾失败（输出中文原因并停止后续步骤）。"""


def _env() -> dict:
    return dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")


def _run(args: list, timeout: int = 600, env: dict = None) -> subprocess.CompletedProcess:
    return subprocess.run([str(a) for a in args], cwd=str(ROOT), env=env or _env(),
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout)


def _tail(text: str, limit: int = 8) -> str:
    lines = [ln for ln in (text or "").splitlines() if ln.strip()]
    return "\n".join(lines[-limit:])


def _step(label: str, args: list, timeout: int = 600) -> str:
    """执行一步并打印结果尾行；非 0 退出抛错。"""
    print("[release] %s" % label)
    proc = _run(args, timeout)
    if proc.returncode != 0:
        if proc.stdout:
            print(_tail(proc.stdout))
        if proc.stderr:
            print(_tail(proc.stderr), file=sys.stderr)
        raise ReleaseError("%s 失败（退出码 %d）" % (label, proc.returncode))
    lines = [ln for ln in (proc.stdout or "").splitlines() if ln.strip()]
    print("  %s" % (lines[-1] if lines else "完成"))
    return proc.stdout or ""


def _git(args: list):
    return _run(["git"] + args)


def parse_hosts(text: str) -> list:
    """解析 --host：all（默认）= 全部宿主，none = 跳过，或逗号子集。"""
    raw = (text or "").strip().lower()
    if raw in ("", "all"):
        return list(ALL_HOSTS)
    if raw == "none":
        return []
    out = []
    for part in raw.split(","):
        name = part.strip().lower()
        if not name:
            continue
        if name not in ALL_HOSTS:
            raise ReleaseError("--host 不支持：%s（可选：all、none 或 trae,codex,workbuddy,pi）" % name)
        if name not in out:
            out.append(name)
    if not out:
        raise ReleaseError("--host 无有效宿主：%s" % text)
    return out


def host_paths(host: str) -> list:
    """宿主配置路径：trae/codex 在仓库内；workbuddy 覆盖所有已存在的用户级配置目录（AI 版与 CN 版兼更新）。"""
    if host != "workbuddy":
        return [ROOT / HOST_FILES[host]]
    home = Path.home()
    existing = [home / name / "settings.json"
                for name in WORKBUDDY_DIRS if (home / name).is_dir()]
    if existing:
        return existing
    return [home / ".workbuddy" / "settings.json"]


def verify_hosts(hosts: list, product: Path) -> None:
    """回读宿主配置：JSON 宿主核对模板命令与 timeout；pi 核对扩展文件与模板一致。"""
    problems, checked = [], []
    for host in hosts:
        if host == PI_HOST:
            tpl_path = product / "assets" / "hooks" / "pi.ts"
            for path in host_paths(host):
                if not tpl_path.is_file():
                    problems.append("pi：产物缺少模板 %s" % tpl_path)
                elif not path.is_file():
                    problems.append("pi：扩展不存在 %s" % path)
                elif path.read_bytes() != tpl_path.read_bytes():
                    problems.append("pi：%s 未写入最新模板（重跑 install.py --host pi）" % path)
                else:
                    checked.append("pi：%s" % path)
            continue
        tpl_path = product / "assets" / "hooks" / ("%s.json" % host)
        if not tpl_path.is_file():
            problems.append("%s：产物缺少模板 %s" % (host, tpl_path))
            continue
        try:
            tpl = json.loads(tpl_path.read_text(encoding="utf-8"))
        except Exception as exc:
            problems.append("%s：模板不是合法 JSON（%s）" % (host, exc))
            continue
        for path in host_paths(host):
            if not path.is_file():
                problems.append("%s：配置不存在 %s" % (host, path))
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception as exc:
                problems.append("%s：%s 不是合法 JSON（%s）" % (host, path, exc))
                continue
            hooks = data.get("hooks") if isinstance(data, dict) else None
            if not isinstance(hooks, dict):
                problems.append("%s：%s 缺少 hooks 对象" % (host, path))
                continue
            ok = True
            for event, groups in tpl.get("hooks", {}).items():
                desired = groups[0]["hooks"][0]
                entries = []
                for group in hooks.get(event, []):
                    if isinstance(group, dict) and isinstance(group.get("hooks"), list):
                        entries.extend(e for e in group["hooks"] if isinstance(e, dict))
                matches = [e for e in entries
                           if all(e.get(key) == desired.get(key)
                                  for key in ("command", "commandWindows") if key in desired)]
                if not matches:
                    problems.append("%s：%s 的 %s 未写入最新模板命令" % (host, path, event))
                    ok = False
                    continue
                if "timeout" in desired and matches[0].get("timeout") != desired["timeout"]:
                    problems.append("%s：%s 的 %s timeout=%r，应为 %r" % (
                        host, path, event, matches[0].get("timeout"), desired["timeout"]))
                    ok = False
            if ok:
                checked.append("%s：%s" % (host, path))
    if problems:
        raise ReleaseError("宿主配置校验失败：\n  " + "\n  ".join(problems))
    print("[release] 宿主配置校验通过：")
    for item in checked:
        print("  " + item)


def install_hosts(hosts: list, product: Path, dry_run: bool) -> None:
    if not hosts:
        print("[release] 宿主接线：跳过（--host none）")
        return
    if dry_run:
        print("[release] 将更新宿主接线：%s" % ", ".join(hosts))
        for host in hosts:
            for path in host_paths(host):
                print("  %s：%s" % (host, path))
        return
    installer = product / "scripts" / "install.py"
    if not installer.is_file():
        raise ReleaseError("产物中缺少 scripts/install.py：%s（先重建产物或去掉 --skip-package）" % product)
    print("[release] 更新宿主接线（%s）" % ", ".join(hosts))
    # 发布收尾要覆盖 WorkBuddy 全部已存在配置目录：清除单目录隔离变量（CI 才用 WORKBUDDY_CONFIG_DIR 隔离）。
    install_env = {k: v for k, v in _env().items() if k != "WORKBUDDY_CONFIG_DIR"}
    proc = _run([PY, installer, "--target", ROOT, "--host", ",".join(hosts),
                 "--skill-dir", product], timeout=900, env=install_env)
    if proc.returncode != 0:
        if proc.stdout:
            print(_tail(proc.stdout, 12))
        if proc.stderr:
            print(_tail(proc.stderr, 8), file=sys.stderr)
        raise ReleaseError("宿主接线更新失败（退出码 %d）" % proc.returncode)
    for line in (proc.stdout or "").splitlines():
        if any(host in line for host in hosts) or "hook 配置" in line:
            print("  " + line.strip())
    verify_hosts(hosts, product)


def refresh_docs_derived() -> None:
    """规则层迁移到 .agov/hook 后，刷新文档派生（preview context 依赖 hook），避免 R13 过期。"""
    docs_dir = ROOT / ".agov" / "docs"
    ai = docs_dir / "ai_doc.py"
    if not ai.is_file():
        return
    print("[release] 刷新文档派生（dump/export/view）")
    dump = docs_dir / "docs.dump.sql"
    if not (docs_dir / "docs.db").is_file() and dump.is_file():
        proc = _run([PY, ai, "load", "--in", dump], timeout=300)
        if proc.returncode != 0:
            raise ReleaseError("文档库重建失败（退出码 %d）" % proc.returncode)
    steps = [[PY, ai, "dump"], [PY, ai, "export"]]
    if (ROOT / ".agov" / "view").is_dir():
        steps.append([PY, ai, "export", "--view", "--out", ROOT / ".agov" / "view"])
    for args in steps:
        proc = _run(args, timeout=300)
        if proc.returncode != 0:
            if proc.stderr:
                print(_tail(proc.stderr, 6), file=sys.stderr)
            raise ReleaseError("文档派生刷新失败（退出码 %d）" % proc.returncode)


def run_checks() -> None:
    _step("规则自测", [PY, ROOT / ".agov" / "hook" / "selftest.py"])
    _step("文档自测", [PY, ROOT / ".agov" / "docs" / "selftest_docs.py"])
    _step("全量校验", [PY, ROOT / "tools" / "ci.py"], timeout=900)


def package(product: Path) -> str:
    _step("重建产物", [PY, ROOT / "tools" / "package.py", "--to", product], timeout=900)
    snap = product / "assets" / "SNAPSHOT.txt"
    if not snap.is_file():
        raise ReleaseError("产物缺少 assets/SNAPSHOT.txt：%s" % product)
    digest = hashlib.sha256(snap.read_bytes()).hexdigest()[:12]
    fingerprint = "assets/SNAPSHOT.txt sha256=%s" % digest
    print("  产物指纹：%s" % fingerprint)
    return fingerprint


def _dirty_lines() -> list:
    """返回 git status --short 的原始行（未跟踪/修改/暂存均含）。"""
    status = _git(["status", "--short"])
    if status.returncode != 0:
        raise ReleaseError("读取 git 状态失败：%s" % _tail(status.stderr, 3))
    return [ln for ln in (status.stdout or "").splitlines() if ln.strip()]


def auto_commit_changes(message: str) -> str:
    """暂存并提交当前工作区全部改动（遵守 .gitignore）；禁止入库文件命中时停止。

    返回短 commit 号；工作区干净返回空串。
    """
    dirty = _dirty_lines()
    if not dirty:
        print("[release] 自动提交：工作区干净，无需提交")
        return ""
    blocked = []
    for line in dirty:
        low = line.lower()
        if any(part in low for part in FORBIDDEN_COMMIT_PARTS):
            blocked.append(line.strip())
    if blocked:
        raise ReleaseError("检测到不应提交的文件，已停止自动提交（请先处理或加 --no-commit）：\n  "
                           + "\n  ".join(blocked))
    print("[release] 自动提交本轮改动（%d 项）" % len(dirty))
    _step("暂存改动", ["git", "add", "-A"])
    _step("提交改动", ["git", "commit", "-m", message])
    head = _git(["rev-parse", "--short", "HEAD"])
    short = (head.stdout or "").strip()
    print("  已提交：%s %s" % (short, message))
    return short


def patch_targets(path: Path) -> list:
    """从补丁 +++ b/<path> 头提取改动目标文件（去重，排除 /dev/null）。"""
    text = path.read_text(encoding="utf-8", errors="replace")
    out = []
    for m in re.finditer(r"(?m)^\+\+\+\s+b/(.+?)\s*$", text):
        target = m.group(1).strip()
        if target and target != "/dev/null" and target not in out:
            out.append(target)
    return out


def remap_patch_anchors(maps: list) -> None:
    """补丁清理后，把文档锚点里指向补丁路径的条目迁到该补丁改动的首个源码文件。"""
    if not maps:
        return
    ai = ROOT / ".agov" / "docs" / "ai_doc.py"
    if not ai.is_file():
        return
    args = [PY, ai, "remap-anchor"]
    moved = []
    for rel, targets in maps:
        existing = [t for t in targets if (ROOT / t).exists()]
        if not existing:
            print("[release] 锚点迁移：%s 无可用目标文件，跳过" % rel)
            continue
        args += ["--map", "%s=%s" % (rel, existing[0])]
        moved.append((rel, existing[0]))
    if not moved:
        return
    proc = _run(args, timeout=300)
    if proc.returncode != 0:
        if proc.stdout:
            print(_tail(proc.stdout))
        if proc.stderr:
            print(_tail(proc.stderr), file=sys.stderr)
        raise ReleaseError("补丁锚点迁移失败（退出码 %d）" % proc.returncode)
    lines = [ln for ln in (proc.stdout or "").splitlines() if ln.strip()]
    print("[release] 补丁锚点迁移（%s）：%s" % (
        "、".join("%s→%s" % pair for pair in moved), lines[-1] if lines else "完成"))


def apply_patches(dry_run: bool = False) -> list:
    """扫描 tools/*.patch：未应用则 git apply 后删除；已应用则清理；失败即停并报文件。

    返回已清理的补丁映射 [(补丁相对路径, [改动目标文件...]), ...]，供后续锚点迁移。
    """
    patches = sorted((ROOT / "tools").glob("*.patch"))
    if not patches:
        print("[release] 规则层补丁：无（tools/*.patch 为空）")
        return []
    done = []
    for p in patches:
        rel = p.relative_to(ROOT).as_posix()
        targets = patch_targets(p)
        check = _git(["apply", "--check", rel])
        if check.returncode == 0:
            if dry_run:
                print("[release] 将应用并清理补丁：%s" % rel)
                if targets:
                    print("[release] 将迁移指向该补丁的文档锚点 → %s" % targets[0])
                done.append((rel, targets))
                continue
            proc = _git(["apply", rel])
            if proc.returncode != 0:
                raise ReleaseError("补丁应用失败：%s\n%s" % (
                    rel, _tail(proc.stderr or proc.stdout, 8)))
            p.unlink()
            done.append((rel, targets))
            print("[release] 已应用并清理补丁：%s" % rel)
            continue
        rev = _git(["apply", "--reverse", "--check", rel])
        if rev.returncode == 0:
            if dry_run:
                print("[release] 补丁已应用，将清理：%s" % rel)
            else:
                p.unlink()
                done.append((rel, targets))
                print("[release] 补丁已应用，已清理：%s" % rel)
            continue
        raise ReleaseError("补丁无法应用（上下文不匹配，可能已过时或目标已改动）：%s\n%s" % (
            rel, _tail(check.stderr or check.stdout, 8)))
    return done


def rebuild_whatis() -> None:
    """重建对外标识页：规则层文案/正则变更后必须重建，否则 ci「标识页与规则同源」必失败。"""
    script = ROOT / "tools" / "build_whatis.py"
    if not script.is_file():
        return
    print("[release] 重建 whatis 标识页")
    proc = _run([PY, script], timeout=300)
    if proc.returncode != 0:
        if proc.stdout:
            print(_tail(proc.stdout))
        if proc.stderr:
            print(_tail(proc.stderr), file=sys.stderr)
        raise ReleaseError("标识页重建失败（退出码 %d）" % proc.returncode)
    lines = [ln for ln in (proc.stdout or "").splitlines() if ln.strip()]
    print("  %s" % (lines[-1] if lines else "完成"))


def cleanup_legacy_layout() -> None:
    """补丁完成 agent/→.agov/ 迁移后，清理旧 agent/ 空目录与运行缓存。"""
    legacy = ROOT / "agent"
    if not legacy.is_dir():
        return
    for p in legacy.rglob("*"):
        if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc":
            return
    shutil.rmtree(legacy, ignore_errors=True)
    if not legacy.exists():
        print("[release] 已清理旧 agent/ 空目录")


def commit_product(product: Path, message: str, skip: bool = False) -> str:
    """产物仓库有未提交改动时自动提交；非 git 仓库/干净则跳过。"""
    if skip:
        print("[release] 产物仓库提交：跳过（--skip-product-commit）")
        return ""
    if not (product / ".git").exists():
        print("[release] 产物仓库：非 git 仓库，跳过提交")
        return ""
    dirty = _product_dirty(product)
    if not dirty:
        print("[release] 产物仓库：工作区干净，无需提交")
        return ""
    print("[release] 提交产物仓库（%d 项）" % len(dirty))
    try:
        short = commit_all(product, message)
    except GitOpError as exc:
        print(str(exc), file=sys.stderr)
        raise ReleaseError("产物仓库提交失败：%s" % exc)
    if not short:
        print("[release] 产物仓库：工作区干净，无需提交")
        return ""
    print("  产物已提交：%s %s" % (short, message))
    return short


def next_release_tag() -> str:
    """当天的发布 tag：v<YYYY-MM-DD>，已存在则顺延 -N（推送后触发 GitHub Actions 构建 agov.pyz）。"""
    base = "v%s" % time.strftime("%Y-%m-%d")
    existing = set()
    proc = _run(["git", "tag", "--list", "%s*" % base], timeout=30)
    if proc.returncode == 0:
        existing = {ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()}
    if base not in existing:
        return base
    n = 2
    while "%s-%d" % (base, n) in existing:
        n += 1
    return "%s-%d" % (base, n)


def push_release_tag(dry_run: bool = False, no_push: bool = False) -> dict:
    """打发布 tag 并推送（触发 GitHub Actions 构建 agov.pyz 附件）；dry-run 只打印计划。"""
    tag = next_release_tag()
    if dry_run:
        print("[release] 将打发布 tag 并推送：%s（触发 GitHub Actions 构建 agov.pyz）" % tag)
        return {"status": "skip", "detail": "dry-run", "tag": tag}
    proc = _run(["git", "tag", tag], timeout=30)
    if proc.returncode != 0:
        return {"status": "fail", "detail": _tail(proc.stderr or proc.stdout, 2), "tag": tag}
    if no_push:
        return {"status": "skip", "detail": "--no-push", "tag": tag}
    remotes = _run(["git", "remote"], timeout=30)
    if remotes.returncode != 0 or not (remotes.stdout or "").strip():
        return {"status": "skip", "detail": "无远端", "tag": tag}
    proc = _run(["git", "push", "origin", tag], timeout=120)
    if proc.returncode != 0:
        return {"status": "fail", "detail": _tail(proc.stderr or proc.stdout, 3), "tag": tag}
    return {"status": "ok", "detail": "tag %s" % tag, "tag": tag}


def _product_dirty(product: Path) -> list:
    """只读检查产物仓库未提交改动；非 git/无 git/异常返回空。"""
    if not (product / ".git").exists():
        return []
    try:
        proc = _run(["git", "-C", str(product), "status", "--porcelain"], timeout=8)
    except Exception:
        return []
    if proc.returncode != 0:
        return []
    return [ln for ln in (proc.stdout or "").splitlines() if ln.strip()]


def print_final_block(hosts: list, product: Path, failed: bool = False,
                      dry_run: bool = False, commit_hash: str = "",
                      auto_commit: bool = True,
                      product_commit: str = "", pushes: dict = None,
                      no_push: bool = False, tag: dict = None) -> None:
    """固定「需要你输入的指令」块：成功/失败/dry-run 都输出可直接复制的下一步命令。"""
    dirty = []
    if not failed and not dry_run and not auto_commit:
        dirty = _dirty_lines()
        if dirty:
            print("\n[release] 未提交改动：")
            for line in dirty[:25]:
                print("  " + line)
    print("\n%s" % INSTRUCTION_HEADING)
    if failed:
        print("  修复上述问题后重新执行：")
        print("    py -3 tools/release.py")
        return
    if dry_run:
        print("  确认计划后正式执行（结束时自动提交%s源仓库与产物仓库）：" % (
            "" if no_push else "并推送"))
        print("    py -3 tools/release.py")
        return
    if hosts:
        print("  1) 重启 %s（或重开新会话）使新接线/超时生效" % " / ".join(hosts))
    else:
        print("  1) 未更新宿主接线（--host none）")
    if auto_commit:
        if commit_hash:
            print("  2) 源仓库改动已自动提交（%s）" % commit_hash)
        else:
            print("  2) 源仓库工作区无改动")
    elif dirty:
        print("  2) 提交本轮改动：")
        print("    git add -A")
        print("    git commit -m %s" % json.dumps(DEFAULT_COMMIT_MESSAGE, ensure_ascii=False))
    else:
        print("  2) 源仓库工作区干净，无需提交")
    if product_commit:
        print("     产物仓库已提交（%s）" % product_commit)
    if pushes:
        for key, label in (("source", "源仓库"), ("product", "产物仓库")):
            res = pushes.get(key)
            if not res:
                continue
            status = res.get("status")
            if status == "ok":
                print("     %s已推送（%s）" % (label, res.get("ref") or "upstream"))
            elif status == "skip":
                print("     %s未推送（%s）" % (label, res.get("detail") or "跳过"))
            else:
                print("     %s推送失败（%s）；修复后手动 git push" % (label, res.get("detail") or "未知错误"))
    if tag:
        status = tag.get("status")
        if status == "ok":
            print("     发布 tag 已推送（%s）；GitHub Actions 将构建 agov.pyz 附件" % tag.get("tag"))
        elif status == "skip":
            print("     发布 tag 未推送（%s）：%s" % (tag.get("detail") or "跳过", tag.get("tag") or ""))
        else:
            print("     发布 tag 失败（%s）；修复后手动 git push origin %s" % (
                tag.get("detail") or "未知错误", tag.get("tag") or "<tag>"))
    print("  3) 目标仓库安装：把产物目录 %s 复制到任意目标项目根目录，双击其中的 install.cmd 安装/升级" % product)
    print("     （agent-governance 与 fall 等目标项目彼此独立，release 不自动同步任何目标仓库）")


def main() -> int:
    parser = argparse.ArgumentParser(description="agent-governance 人工终端一站式发布收尾")
    parser.add_argument("--product", default=str(DEFAULT_PRODUCT),
                        help="产物目录（默认仓库同级 ../agent-governance-installer）")
    parser.add_argument("--skip-checks", action="store_true", help="跳过三项校验")
    parser.add_argument("--skip-package", action="store_true", help="跳过重建产物")
    parser.add_argument("--skip-product-commit", action="store_true",
                        help="跳过产物仓库自动提交")
    parser.add_argument("--host", default="all",
                        help="宿主接线范围：all（默认，= trae,codex,workbuddy,pi）、none 或逗号子集")
    parser.add_argument("--no-commit", action="store_true",
                        help="跳过默认的自动提交本轮改动（改在结尾指令块打印手动 git 命令）")
    parser.add_argument("--no-push", action="store_true",
                        help="跳过提交后的自动推送（源仓库与有远端的产物仓库）")
    parser.add_argument("--no-tag", action="store_true",
                        help="跳过发布 tag（默认推送后自动打 v<YYYY-MM-DD> 并推送，触发 GitHub Actions 构建 agov.pyz）")
    parser.add_argument("--commit-message", default=DEFAULT_COMMIT_MESSAGE,
                        help="自动提交说明（默认：%s）" % DEFAULT_COMMIT_MESSAGE)
    parser.add_argument("--dry-run", action="store_true", help="只检查与打印计划，不写文件")
    args = parser.parse_args()
    product = Path(args.product).expanduser().resolve()
    try:
        print("[release] 仓库：%s" % ROOT)
        print("[release] 产物：%s%s" % (product, "（dry-run）" if args.dry_run else ""))
        hosts = parse_hosts(args.host)
        if args.dry_run:
            print("[release] 计划：补丁 tools/*.patch → 校验 %s → 打包 %s → 宿主 %s → 提交源仓库%s → 提交产物仓库%s → 推送 %s → 发布 tag %s" % (
                "跳过" if args.skip_checks else "selftest + selftest_docs + ci",
                "跳过" if args.skip_package else product,
                ",".join(hosts) if hosts else "跳过",
                " 跳过" if args.no_commit else "",
                " 跳过" if args.skip_product_commit else "",
                "跳过" if args.no_push else "源仓库 + 产物仓库（有远端时）",
                "跳过" if args.no_tag else "v<日期>（触发 GitHub Actions 构建 agov.pyz 附件）"))
            apply_patches(dry_run=True)
            print("[release] 将重建 whatis 标识页（build_whatis.py）")
            install_hosts(hosts, product, True)
            dry_tag = None if args.no_tag else push_release_tag(dry_run=True)
            print_final_block(hosts, product, dry_run=True, no_push=args.no_push, tag=dry_tag)
            return 0
        patch_maps = apply_patches(False)
        cleanup_legacy_layout()
        refresh_docs_derived()
        remap_patch_anchors(patch_maps)
        rebuild_whatis()
        if not args.skip_checks:
            run_checks()
        fingerprint = ""
        if not args.skip_package:
            fingerprint = package(product)
        install_hosts(hosts, product, False)
        commit_hash = ""
        if not args.no_commit:
            commit_hash = auto_commit_changes(args.commit_message)
        product_commit = ""
        if not args.skip_product_commit:
            product_commit = commit_product(product, "chore: 同步 %s 产物" % time.strftime("%Y-%m-%d"))
        push_src = push_repo(ROOT, "源仓库", skip=args.no_push)
        push_prod = push_repo(product, "产物仓库", skip=args.no_push)
        tag_res = None
        if not args.no_tag:
            if push_src.get("status") == "fail":
                tag_res = {"status": "fail", "detail": "源仓库未推送，跳过 tag",
                           "tag": next_release_tag()}
            else:
                tag_res = push_release_tag(no_push=args.no_push)
        push_failed = any(r.get("status") == "fail" for r in (push_src, push_prod, tag_res) if r)
        summary_status = {"ok": "已推送", "skip": "跳过", "fail": "失败"}
        push_note = ""
        if push_src or push_prod:
            push_note = "｜源推送 %s｜产物推送 %s" % (
                summary_status.get(push_src.get("status"), push_src.get("status")),
                summary_status.get(push_prod.get("status"), push_prod.get("status")))
        print("\n[release] 完成%s%s%s%s" % (
            ("：产物指纹 %s" % fingerprint) if fingerprint else "",
            ("｜源提交 %s" % commit_hash) if commit_hash else "",
            ("｜产物提交 %s" % product_commit) if product_commit else "",
            push_note))
        print_final_block(hosts, product, commit_hash=commit_hash,
                          auto_commit=not args.no_commit,
                          product_commit=product_commit,
                          pushes={"source": push_src, "product": push_prod},
                          no_push=args.no_push, tag=tag_res)
        return 1 if push_failed else 0
    except ReleaseError as exc:
        print("\n[release] 失败：%s" % exc, file=sys.stderr)
        print_final_block([], product, failed=True)
        return 1
    except subprocess.TimeoutExpired as exc:
        print("\n[release] 失败：步骤超时（%s）" % exc, file=sys.stderr)
        print_final_block([], product, failed=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
