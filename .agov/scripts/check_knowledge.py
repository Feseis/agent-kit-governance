#!/usr/bin/env python3
"""校验 .agov/knowledge 各库的索引引用与条目元数据。零依赖。

用法（安装后脚本位于目标仓库 .agov/scripts/）：
  python .agov/scripts/check_knowledge.py --target <repo> [--stale-days 180] [--strict]
  python scripts/check_knowledge.py --target <repo>       # 安装包目录/源仓库内同样可用
退出码：0 全过（可带告警；--strict 时告警与未声明跳过也算失败）/ 1 有校验失败或未覆盖

索引契约（可选，写在 00-索引.md 头部、第一个 `## ` 之前）：
  - 条目映射：编号|章节    显式声明映射方式；不写则自动推断
  - 条目编号：1–90        显式声明条目编号全集（支持范围与逗号）
  - 检查豁免：条目级反向   章节/文件映射库显式声明该覆盖缺口；不声明时 --strict 视为未覆盖
检查项（仅针对 `_` 开头目录之外的正式库）：
 正向（失败，退出码 1）：
  1. 00-索引.md 存在；
  2. 索引里反引号包裹的 `*.md` 文件引用能解析到存在的文件；
  3. 索引里的 `§N` / `§N.M` / `§N.M.K` 章节号在目标文档标题中存在；
  4. 表格数字单元格（含 `1–9` 范围与逗号混合）与项目符号数字引用
     在库内 `## Item N` / `## N` 标题中存在（范围内逐号校验）；
  5. 条目头 `验证依据：<路径>[; <路径>...]` 中的路径存在（相对仓库根）。
 反向（告警，不阻断；--strict 时阻断）：
  6. 主题文件未被 00-索引.md 引用；
  7. 条目编号未被索引引用（仅条目映射模式；纯章节/文件映射跳过，输出 note 并计入覆盖汇总；
     --strict 下未声明 `检查豁免：条目级反向` 视为未覆盖失败）；
  8. 条目头 `验证日期：YYYY-MM-DD` 距今天数超过阈值（默认 180 天）。
触发清单（`.agov/knowledge/triggers.json`，可选；缺失跳过）：
  9. 失败：JSON/version 非法、id 缺失/重复/目录不存在、entry 缺失或文件不存在、
     scope/exclude 非法 glob、scope 与 actions 同时为空、actions 标签非法、
     hint 非字符串/为空/含换行/超过 60 字、顶层 aliases 非对象/键或别名非法；
  10. 告警：scope 过宽（`**`/`**/*`/`*`）、scope 重复、exclude 过宽、
      scope/exclude 未匹配仓库内任何文件（疑似旧路径）、
      正式库未在清单声明、AGENTS.md 引用不存在的库。
解析不到目标的引用跳过并提示，不判失败，避免误报。
安全上限：索引条目范围 `a–b` 跨度默认 ≤1000（MAX_RANGE_SPAN），可由状态目录
config.json 的 limits.knowledge_max_range_span 覆盖；超限报错带实际跨度与上限。
硬契约单一真源：知识库条目只引用 .agov/docs 的 D/T 编号，不复制项目数值或协议字段。
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import sys
from datetime import date
from pathlib import Path

_here = Path(__file__).resolve().parent
# 源仓库/打包产物：脚本位于 <根>/scripts；随安装复制到目标仓库：<repo>/.agov/scripts
_root = _here.parent.parent if _here.parent.name == ".agov" else _here.parent
_routes_dir = _root / ".agov" / "docs"
for _cand in (_root / "assets" / ".agov" / "docs",      # 打包产物
              _root / ".agov" / "docs",                # 已安装仓库 .agov/scripts/
              _root.parent / ".agov" / "docs"):        # 源仓库 skill/scripts/
    if _cand.is_dir():
        _routes_dir = _cand
        break
sys.path.insert(0, str(_routes_dir))
from retrieval import route_matches, route_path_error, route_pattern_matcher

MD_REF_RE = re.compile(r"`([^`\n]+?\.md)`")
SECTION_RE = re.compile(r"§\s*(\d+(?:\.\d+)*)")
HEAD_NUM_RE = re.compile(r"^#{2,6}\s+(?:Item\s+)?(\d+(?:\.\d+)?)(?=[.、:：\s]|$)")
NUM_TOKEN_RE = re.compile(r"^(\d+)(?:\s*[–—\-~]\s*(\d+))?$")
NUM_CELL_RE = re.compile(
    r"^\d+(?:\s*[–—\-~]\s*\d+)?(?:\s*[,，、]\s*\d+(?:\s*[–—\-~]\s*\d+)?)*$")
BULLET_REF_RE = re.compile(
    r"\d+(?:\s*[–—\-~]\s*\d+)?(?:\s*[,，、]\s*\d+(?:\s*[–—\-~]\s*\d+)?)+"
    r"|\d+\s*[–—\-~]\s*\d+")
MAP_RE = re.compile(r"^\s*[-*]\s*条目映射\s*[:：]\s*(编号|章节)\s*$")
IDS_RE = re.compile(r"^\s*[-*]\s*条目编号\s*[:：]\s*(.+?)\s*$")
EXEMPT_RE = re.compile(r"^\s*[-*]\s*检查豁免\s*[:：]\s*(.+?)\s*$")
BASIS_RE = re.compile(r"^\s*[-*]?\s*验证依据\s*[:：]\s*(.+)$")
VDATE_RE = re.compile(r"^\s*[-*]?\s*验证日期\s*[:：]\s*(.+)$")
MAX_RANGE_SPAN = 1000
RANGE_SPAN_LIMIT_KEY = "knowledge_max_range_span"
MAX_HINT_CHARS = 60
STALE_DAYS_DEFAULT = 180


def _positive_int(value):
    """config limits 覆盖值归一为正整数；非数字/布尔/非正数/非整数小数返回 None。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")) or not value.is_integer():
            return None
        value = int(value)
    return value if isinstance(value, int) and value > 0 else None


def _state_dir(target: Path) -> Path:
    """与 .agov/hook/_common.state_location 同规则的状态目录（只读，不创建）。"""
    env = os.environ.get("AGENT_GOVERNANCE_STATE")
    if env:
        path = Path(env)
        return (path if path.is_absolute() else target / path).resolve()
    dot = target / ".git"
    if dot.is_dir():
        return (dot / "agent-governance").resolve()
    if dot.is_file():
        try:
            line = dot.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            line = ""
        if line.lower().startswith("gitdir:"):
            path = Path(line.split(":", 1)[1].strip())
            return ((path if path.is_absolute() else target / path) / "agent-governance").resolve()
    return (target / ".agov" / "state").resolve()


def max_range_span(target: Path) -> int:
    """生效上限：默认 MAX_RANGE_SPAN；状态目录 config.json 的 limits.knowledge_max_range_span 可覆盖。"""
    runtime = target / ".agov" / "hook" / "_common.py"
    if runtime.is_file():
        try:
            spec = importlib.util.spec_from_file_location("_ak_knowledge_limit_probe", str(runtime))
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            if hasattr(module, "limit"):
                value = _positive_int(module.limit(RANGE_SPAN_LIMIT_KEY))
                if value is not None:
                    return value
        except Exception:
            pass
    try:
        config = json.loads((_state_dir(target) / "config.json").read_text(encoding="utf-8"))
    except Exception:
        config = None
    overrides = config.get("limits") if isinstance(config, dict) else None
    if isinstance(overrides, dict):
        value = _positive_int(overrides.get(RANGE_SPAN_LIMIT_KEY))
        if value is not None:
            return value
    return MAX_RANGE_SPAN


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


ROUTE_SKIP_DIRS = {".git", "node_modules", "__pycache__", ".gradle", ".idea",
                   ".venv", "venv", "target"}
ROUTE_SKIP_PREFIXES = (".agov/state", ".agov/view", ".agov/docs/backup",
                       ".agov/docs/export")


def repo_files(target: Path) -> list:
    """仓库内文件相对路径（posix），跳过依赖/缓存/生成物目录；用于 scope 零匹配校验。"""
    out = []
    for root, dirs, files in os.walk(str(target)):
        rel_root = os.path.relpath(root, str(target)).replace(os.sep, "/")
        rel_root = "" if rel_root == "." else rel_root
        pruned = []
        for name in dirs:
            rel = (rel_root + "/" + name).lstrip("/")
            if name in ROUTE_SKIP_DIRS or any(
                    rel == p or rel.startswith(p + "/") for p in ROUTE_SKIP_PREFIXES):
                continue
            pruned.append(name)
        dirs[:] = pruned
        for name in files:
            out.append((rel_root + "/" + name).lstrip("/"))
    return out


def headings(path: Path) -> list:
    return [ln.strip() for ln in read(path).splitlines() if ln.lstrip().startswith("#")]


def heading_numbers(path: Path) -> set:
    nums = set()
    for line in headings(path):
        m = HEAD_NUM_RE.match(line)
        if m:
            nums.add(m.group(1))
    return nums


def entry_blocks(path: Path) -> list:
    """按 `## ` 标题切分，返回 [(条目编号, 条目文本)]；只保留带数字编号的条目。"""
    out, cur_num, buf = [], None, []
    for line in read(path).splitlines():
        if line.lstrip().startswith("## "):
            if cur_num is not None:
                out.append((cur_num, "\n".join(buf)))
            m = HEAD_NUM_RE.match(line.strip())
            cur_num = m.group(1) if m else None
            buf = [line]
        elif cur_num is not None:
            buf.append(line)
    if cur_num is not None:
        out.append((cur_num, "\n".join(buf)))
    return out


def resolve_md(target: Path, lib_dir: Path, ref: str):
    ref = ref.strip().replace("\\", "/")
    candidates = []
    if ref.startswith(".agov/"):
        candidates.append(target / ref)
    else:
        candidates.append(lib_dir / ref)
        candidates.append(target / ".agov" / "knowledge" / ref)
        candidates.append(target / ref)
    for c in candidates:
        if c.is_file():
            return c
    return None


def default_target(lib_dir: Path, index_text: str):
    m = re.search(r"主体[:：]\s*`([^`]+?\.md)`", index_text)
    if m:
        cand = lib_dir / m.group(1).strip()
        if cand.is_file():
            return cand
    skill = lib_dir / "SKILL.md"
    if skill.is_file():
        return skill
    others = [p for p in sorted(lib_dir.glob("*.md"))
              if not p.name.startswith("00-")]
    if len(others) == 1:
        return others[0]
    return None


def _num_covered(num: str, refs: set) -> bool:
    if num in refs:
        return True
    for r in refs:
        if num.startswith(r + ".") or r.startswith(num + "."):
            return True
    return False


def check_metadata(target: Path, lib_dir: Path, topic_files: list,
                   stale_days: int) -> tuple:
    """检查条目头元数据：验证依据路径必须存在（失败），验证日期超期告警。"""
    issues, warns = [], []
    today = date.today()
    for path in topic_files:
        for num, block in entry_blocks(path):
            for line in block.splitlines():
                m = BASIS_RE.match(line)
                if m:
                    raw = m.group(1).strip()
                    parts = [x.strip().strip("`").strip()
                             for x in re.split(r"[;；]", raw) if x.strip()]
                    for part in parts:
                        if not part:
                            continue
                        cand = Path(part)
                        if not cand.is_absolute():
                            cand = target / part
                        if not cand.exists():
                            issues.append("%s 条目 %s 验证依据路径不存在：%s" % (
                                path.name, num, part))
                    continue
                m = VDATE_RE.match(line)
                if m:
                    raw = m.group(1).strip().strip("`").strip()
                    try:
                        d = date.fromisoformat(raw)
                    except ValueError:
                        issues.append("%s 条目 %s 验证日期格式非法（应为 YYYY-MM-DD）：%s" % (
                            path.name, num, raw))
                        continue
                    age = (today - d).days
                    if age > stale_days:
                        warns.append("%s 条目 %s 验证日期已过 %d 天（阈值 %d 天），请复核" % (
                            path.name, num, age, stale_days))
    return issues, warns


def check_route_examples(target: Path, data: dict, library_ids: set) -> list:
    """验证项目显式声明的真实正例与路径排除负例。"""
    examples = data.get("examples", [])
    if not isinstance(examples, list):
        return ["triggers.json examples 必须是数组"]
    issues = []
    for i, example in enumerate(examples, 1):
        label = "triggers.json examples[%d]" % i
        if not isinstance(example, dict):
            issues.append("%s 必须是对象" % label)
            continue
        path = example.get("path")
        error = route_path_error(path)
        if error:
            issues.append("%s path 非法：%s" % (label, error))
            continue
        expected = {}
        for key in ("must_match", "must_not_match"):
            values = example.get(key, [])
            if not isinstance(values, list) or any(
                    not isinstance(value, str) or value not in library_ids for value in values):
                issues.append("%s %s 必须列出已声明库" % (label, key))
                break
            expected[key] = set(values)
        if len(expected) != 2:
            continue
        positive, negative = expected["must_match"], expected["must_not_match"]
        if positive & negative or not (positive or negative):
            issues.append("%s 需声明非空且互不冲突的预期" % label)
            continue
        file = target / path.replace("\\", "/")
        if positive and (not file.resolve().is_relative_to(target.resolve()) or not file.is_file()):
            issues.append("%s 正例路径不存在或不在仓库内：%s" % (label, path))
        actual = {item["id"] for item in route_matches(data, path=path)["libraries"]}
        if positive - actual:
            issues.append("%s %s 漏匹配：%s" % (label, path, "、".join(sorted(positive - actual))))
        if negative & actual:
            issues.append("%s %s 意外匹配：%s" % (label, path, "、".join(sorted(negative & actual))))
    return issues


def _probe_hint_digest(target: Path, data: dict):
    """用目标规则层同一份 trigger_digest.py 渲染，判断 hint 是否真正进入摘要。"""
    path = target / ".agov" / "hook" / "trigger_digest.py"
    if not path.is_file():
        return None, "目标规则层缺少 .agov/hook/trigger_digest.py（旧规则层），无法确认 hint 实际注入，请同步 .agov/hook"
    try:
        spec = importlib.util.spec_from_file_location("_ak_trigger_digest_probe", str(path))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod.render_manifest(data), ""
    except Exception as exc:
        return None, "无法评估 hint 注入：%s" % exc


def check_triggers(target: Path) -> tuple:
    """校验 .agov/knowledge/triggers.json。返回 (issues, warns, notes, lib_count)。"""
    issues, warns, notes = [], [], []
    kdir = target / ".agov" / "knowledge"
    manifest = kdir / "triggers.json"
    if not manifest.is_file():
        notes.append("未配置 triggers.json，跳过触发清单校验")
        return issues, warns, notes, 0
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except Exception as exc:
        issues.append("triggers.json 不是合法 JSON：%s" % exc)
        return issues, warns, notes, 0
    if not isinstance(data, dict):
        issues.append("triggers.json 顶层必须是对象")
        return issues, warns, notes, 0
    if data.get("version") != 1:
        issues.append("triggers.json version 必须为 1")
    libs = data.get("libraries")
    if not isinstance(libs, list):
        issues.append("triggers.json libraries 必须是数组")
        return issues, warns, notes, 0

    aliases = data.get("aliases")
    if aliases is not None:
        if not isinstance(aliases, dict):
            issues.append("triggers.json aliases 必须是对象（词 -> 别名数组）")
        else:
            for key, values in aliases.items():
                if not isinstance(key, str) or not key.strip():
                    issues.append("triggers.json aliases 的键必须是非空字符串")
                    continue
                if "\n" in key or "\r" in key or len(key.strip()) > MAX_HINT_CHARS:
                    issues.append("triggers.json aliases 键非法（单行且 ≤%d 字，当前 %d 字）：%r"
                                  % (MAX_HINT_CHARS, len(key.strip()), key))
                if not isinstance(values, list) or not values:
                    issues.append("triggers.json aliases[%r] 必须是非空数组" % key)
                    continue
                for value in values:
                    if (not isinstance(value, str) or not value.strip()
                            or "\n" in value or "\r" in value
                            or len(value.strip()) > MAX_HINT_CHARS):
                        issues.append("triggers.json aliases[%r] 含非法别名（非空单行且 ≤%d 字）：%r"
                                      % (key, MAX_HINT_CHARS, value))

    formal = {d.name for d in kdir.iterdir()
              if d.is_dir() and not d.name.startswith("_")}
    seen = set()
    files = repo_files(target)
    for i, item in enumerate(libs, 1):
        tag = "libraries[%d]" % i
        if not isinstance(item, dict):
            issues.append("%s 必须是对象" % tag)
            continue
        lib_id = item.get("id")
        if not isinstance(lib_id, str) or not lib_id.strip():
            issues.append("%s 缺少 id" % tag)
            continue
        lib_id = lib_id.strip()
        tag = "库 %s" % lib_id
        if lib_id in seen:
            issues.append("%s id 重复" % tag)
        seen.add(lib_id)
        if lib_id.startswith("_"):
            issues.append("%s 不能是模板/草稿目录" % tag)
        elif not (kdir / lib_id).is_dir():
            issues.append("%s 目录不存在：.agov/knowledge/%s" % (tag, lib_id))

        entry = item.get("entry")
        if not isinstance(entry, list) or not entry:
            issues.append("%s entry 必须是非空数组" % tag)
        else:
            for e in entry:
                if not isinstance(e, str) or not e.strip():
                    issues.append("%s entry 含非法项" % tag)
                    continue
                ep = e.strip().replace("\\", "/")
                if (ep.startswith("/") or re.match(r"^[A-Za-z]:", ep)
                        or ".." in Path(ep).parts):
                    issues.append("%s entry 必须是仓库内相对路径：%s" % (tag, e))
                elif not (target / ep).is_file():
                    issues.append("%s entry 文件不存在：%s" % (tag, ep))

        scopes = item.get("scope", [])
        if scopes is None:
            scopes = []
        if not isinstance(scopes, list):
            issues.append("%s scope 必须是数组" % tag)
            scopes = []
        excludes = item.get("exclude", [])
        if excludes is None:
            excludes = []
        if not isinstance(excludes, list):
            issues.append("%s exclude 必须是数组" % tag)
            excludes = []
        for key, values in (("scope", scopes), ("exclude", excludes)):
            for pat in values:
                err = route_path_error(pat, pattern=True)
                if err:
                    issues.append("%s %s 非法（%s）：%r" % (tag, key, err, pat))
        for pat in scopes:
            if isinstance(pat, str) and pat.strip() in ("**", "**/*", "*"):
                warns.append("%s scope 过宽（%s），会匹配过多文件" % (tag, pat))
        for key, values in (("scope", scopes), ("exclude", excludes)):
            for pat in values:
                if not isinstance(pat, str) or not pat.strip():
                    continue
                if route_path_error(pat, pattern=True):
                    continue
                matcher = route_pattern_matcher(pat)
                if not any(matcher(rel) for rel in files):
                    warns.append("%s %s 未匹配仓库内任何文件（疑似旧路径）：%s"
                                 % (tag, key, pat))
        str_scopes = [str(p) for p in scopes]
        dup = sorted({p for p in str_scopes if str_scopes.count(p) > 1})
        if dup:
            warns.append("%s scope 有重复项：%s" % (tag, "、".join(dup)))
        if any(str(p).strip() in ("**", "**/*", "*") for p in excludes):
            warns.append("%s exclude 过宽，可能导致该库永不触发" % tag)

        actions = item.get("actions", [])
        if actions is None:
            actions = []
        if not isinstance(actions, list):
            issues.append("%s actions 必须是数组" % tag)
            actions = []
        else:
            for a in actions:
                if (not isinstance(a, str) or not a.strip()
                        or "\n" in a or "\r" in a):
                    issues.append("%s actions 含非法标签：%r" % (tag, a))
        if not scopes and not actions:
            issues.append("%s scope 与 actions 不能同时为空" % tag)

        hint = item.get("hint")
        if hint is not None:
            if not isinstance(hint, str) or not hint.strip():
                issues.append("%s hint 必须是非空字符串" % tag)
            elif "\n" in hint or "\r" in hint:
                issues.append("%s hint 必须单行" % tag)
            elif len(hint.strip()) > MAX_HINT_CHARS:
                issues.append("%s hint 超过上限 %d 字（当前 %d 字）"
                              % (tag, MAX_HINT_CHARS, len(hint.strip())))

    issues.extend(check_route_examples(target, data, seen))
    missing = sorted(formal - seen)
    if missing:
        warns.append("正式知识库未在 triggers.json 声明：%s" % "、".join(missing))

    agents = target / "AGENTS.md"
    if agents.is_file():
        text = read(agents)
        refs = set(re.findall(r".agov/knowledge/([A-Za-z0-9._-]+)/", text))
        undeclared = sorted(r for r in refs
                            if not r.startswith("_") and r not in formal)
        if undeclared:
            warns.append("AGENTS.md 引用了不存在的知识库：%s" % "、".join(undeclared))

    has_hint = any(
        isinstance(item, dict) and isinstance(item.get("hint"), str)
        and item.get("hint").strip() for item in libs)
    if has_hint:
        info, err = _probe_hint_digest(target, data)
        if err:
            warns.append("triggers.json 含 hint：%s" % err)
        else:
            total = info.get("hint_total", 0)
            full = info.get("hint_full", 0)
            trunc = info.get("hint_truncated", 0)
            omitted = info.get("hint_omitted", 0)
            if total and full < total:
                parts = []
                if info.get("hint_truncated_ids"):
                    parts.append("截断 " + "、".join(info["hint_truncated_ids"]))
                if info.get("hint_omitted_ids"):
                    parts.append("省略 " + "、".join(info["hint_omitted_ids"]))
                warns.append(
                    "triggers.json 的 hint 未完整进入 %d 字触发摘要"
                    "（完整 %d / 截断 %d / 省略 %d；%s）；缩短 hint 或减少库数"
                    % (info.get("budget", 300), full, trunc, omitted, "；".join(parts)))
            if info.get("over_budget"):
                warns.append("触发摘要库 id 骨架本身超过 %d 字预算（%d 字），摘要将超长"
                             % (info.get("budget", 300), info.get("length", 0)))
    return issues, warns, notes, len(seen)


def check_lib(target: Path, lib_dir: Path,
              stale_days: int = STALE_DAYS_DEFAULT) -> tuple:
    """返回 (issues, warns, notes, checked_count, coverage)。

    coverage = {"skipped": bool, "exempt": bool}：是否跳过条目级反向检查及是否显式声明豁免。
    """
    issues, warns, notes = [], [], []
    empty_cov = {"skipped": False, "exempt": False}
    range_span_limit = max_range_span(target)
    idx = lib_dir / "00-索引.md"
    if not idx.is_file():
        issues.append("缺少 00-索引.md")
        return issues, warns, notes, 0, empty_cov
    text = read(idx)
    fallback = default_target(lib_dir, text)
    checked = 0
    skipped = 0
    has_entry_mapping = False
    num_cache = {}

    def nums_of(path: Path) -> set:
        if path not in num_cache:
            num_cache[path] = heading_numbers(path)
        return num_cache[path]

    topic_files = sorted(p for p in lib_dir.glob("*.md")
                         if not p.name.startswith("00-"))
    entry_ok = set()
    for p in topic_files:
        entry_ok |= heading_numbers(p)
    referenced_files = set()
    referenced_nums = set()

    # 头部契约
    mapping_mode = None
    ids_raw, ids_lineno = None, 0
    entry_reverse_exempt = False
    for lineno, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith("## "):
            break
        m = MAP_RE.match(line)
        if m:
            mapping_mode = m.group(1)
            continue
        m = IDS_RE.match(line)
        if m:
            ids_raw, ids_lineno = m.group(1), lineno
            continue
        m = EXEMPT_RE.match(line)
        if m:
            tokens = [x.strip() for x in re.split(r"[,，、;；\s]+", m.group(1)) if x.strip()]
            if "条目级反向" in tokens:
                entry_reverse_exempt = True
            continue

    def check_token(tok: str, lineno: int):
        nonlocal has_entry_mapping, checked
        tok = tok.strip()
        if not tok:
            return
        m = NUM_TOKEN_RE.match(tok)
        if not m:
            issues.append("第 %d 行索引条目格式非法：%s" % (lineno, tok))
            return
        a = int(m.group(1))
        b = int(m.group(2)) if m.group(2) else None
        if b is None:
            has_entry_mapping = True
            checked += 1
            referenced_nums.add(str(a))
            if str(a) not in entry_ok:
                issues.append("第 %d 行索引条目 %s 无对应标题" % (lineno, a))
            return
        if a > b:
            issues.append("第 %d 行索引条目范围逆序：%s" % (lineno, tok))
            return
        span = b - a
        if span > range_span_limit:
            issues.append("第 %d 行索引条目范围跨度过大：%s（跨度 %d，上限 %d）"
                          % (lineno, tok, span, range_span_limit))
            return
        has_entry_mapping = True
        for n in range(a, b + 1):
            checked += 1
            referenced_nums.add(str(n))
            if str(n) not in entry_ok:
                issues.append("第 %d 行索引条目 %s 无对应标题" % (lineno, n))

    if ids_raw is not None:
        for tok in re.split(r"[,，、]", ids_raw):
            check_token(tok, ids_lineno)

    for lineno, line in enumerate(text.splitlines(), 1):
        refs = MD_REF_RE.findall(line)
        resolved = {}
        for ref in refs:
            hit = resolve_md(target, lib_dir, ref)
            checked += 1
            if hit is None:
                issues.append("第 %d 行引用的文件不存在：%s" % (lineno, ref))
            else:
                resolved[ref] = hit
                referenced_files.add(hit.resolve())

        # §N 章节引用：支持多目标与三段编号
        if "§" in line:
            targets = [resolved[ref] for ref in refs if ref in resolved]
            if not targets and fallback is not None:
                targets = [fallback]
            if not targets:
                skipped += len(SECTION_RE.findall(line))
            else:
                for num in SECTION_RE.findall(line):
                    checked += 1
                    referenced_nums.add(num)
                    if "." in num:
                        referenced_nums.add(num.split(".", 1)[0])
                    ok = any(
                        num in nums_of(t) or any(h.startswith(num + ".") for h in nums_of(t))
                        for t in targets)
                    if not ok:
                        issues.append("第 %d 行 §%s 在 %s 的标题中不存在" % (
                            lineno, num, "、".join(t.name for t in targets)))

        # 表格数字单元格（范围 + 逗号混合）
        if line.strip().startswith("|"):
            for cell in line.split("|"):
                cell = cell.strip()
                if not cell or not NUM_CELL_RE.match(cell):
                    continue
                for tok in re.split(r"[,，、]", cell):
                    check_token(tok, lineno)
            continue

        # 项目符号数字引用（含 条/强度/编号/条目 的列表行；先剔除计数与节号）
        stripped = line.lstrip()
        if stripped.startswith(("-", "*")) and any(
                k in line for k in ("条", "强度", "编号", "条目")):
            body = line
            if "：" in line:
                body = line.split("：", 1)[1]
            elif ":" in line:
                body = line.split(":", 1)[1]
            body = re.sub(r"\d+(?:\s*[–—\-~]\s*\d+)?\s*条", " ", body)
            body = re.sub(r"第\s*\d+(?:\.\d+)*\s*[节章]", " ", body)
            body = re.sub(r"\d+\s*天", " ", body)
            for mm in BULLET_REF_RE.finditer(body):
                for tok in re.split(r"[,，、]", mm.group(0)):
                    check_token(tok, lineno)

    if fallback is not None:
        referenced_files.add(fallback.resolve())

    # 反向：文件孤儿
    for p in topic_files:
        if p.resolve() not in referenced_files:
            warns.append("主题文件未被 00-索引.md 引用：%s" % p.name)

    # 反向：条目孤儿（仅条目映射模式）
    if mapping_mode == "章节":
        entry_mode = False
    elif mapping_mode == "编号":
        entry_mode = True
    elif ids_raw is not None:
        entry_mode = True
    else:
        entry_mode = has_entry_mapping
    coverage = {"skipped": False, "exempt": False}
    if entry_mode:
        for p in topic_files:
            for num, _block in entry_blocks(p):
                if not _num_covered(num, referenced_nums):
                    warns.append("%s 条目 %s 未被 00-索引.md 引用" % (p.name, num))
    else:
        coverage = {"skipped": True, "exempt": entry_reverse_exempt}
        if entry_reverse_exempt:
            notes.append("索引按章节/文件映射，已声明检查豁免：条目级反向，跳过条目级反向检查")
        else:
            notes.append("索引按章节/文件映射，跳过条目级反向检查"
                         "（可在头部声明 条目映射：编号 或 检查豁免：条目级反向；--strict 视为未覆盖）")

    # 元数据
    meta_issues, meta_warns = check_metadata(target, lib_dir, topic_files, stale_days)
    issues.extend(meta_issues)
    warns.extend(meta_warns)

    if skipped:
        notes.append("跳过 %d 处无法定位目标文档的章节引用" % skipped)
    return issues, warns, notes, checked, coverage


def main() -> int:
    p = argparse.ArgumentParser(description="check .agov/knowledge index references",
                                allow_abbrev=False)
    p.add_argument("--target", required=True, help="目标仓库根目录")
    p.add_argument("--stale-days", type=int, default=STALE_DAYS_DEFAULT,
                   help="验证日期超期告警阈值（天，默认 %d）" % STALE_DAYS_DEFAULT)
    p.add_argument("--strict", action="store_true",
                   help="把告警与未声明豁免的条目级反向跳过也视为失败（退出码 1）")
    args = p.parse_args()

    target = Path(args.target).expanduser().resolve()
    kdir = target / ".agov" / "knowledge"
    if not kdir.is_dir():
        print("未找到 .agov/knowledge：%s" % kdir)
        return 0

    print("提示：硬契约单一真源——知识库只引用 .agov/docs 的 D/T 编号，不复制项目数值/协议字段；项目侧重复契约清理归项目侧。")
    libs = [d for d in sorted(kdir.iterdir()) if d.is_dir() and not d.name.startswith("_")]
    total_issues, total_warns = 0, 0

    t_issues, t_warns, t_notes, t_count = check_triggers(target)
    total_issues += len(t_issues)
    total_warns += len(t_warns)
    if t_issues:
        print("FAIL  triggers.json")
        for item in t_issues:
            print("      - %s" % item)
    elif (kdir / "triggers.json").is_file():
        print("PASS  triggers.json（声明 %d 个库）" % t_count)
    for note in t_notes:
        print("      · %s" % note)
    for w in t_warns:
        print("      ! %s" % w)

    if not libs:
        print("没有正式知识库（跳过）")
        if total_issues:
            print("\n%d 处校验失败，请修正 triggers.json" % total_issues)
            return 1
        if total_warns and args.strict:
            print("\n%d 条告警（--strict 视为失败）" % total_warns)
            return 1
        if total_warns:
            print("\n全部通过（%d 条告警，请人工复核）" % total_warns)
        return 0

    skipped_libs = []
    undeclared_skips = []
    for lib in libs:
        issues, warns, notes, checked, coverage = check_lib(target, lib, args.stale_days)
        total_warns += len(warns)
        if coverage.get("skipped"):
            skipped_libs.append(lib.name)
            if not coverage.get("exempt"):
                undeclared_skips.append(lib.name)
        if issues:
            total_issues += len(issues)
            print("FAIL  %s" % lib.name)
            for item in issues:
                print("      - %s" % item)
        else:
            print("PASS  %s（校验 %d 项引用）" % (lib.name, checked))
        for note in notes:
            print("      · %s" % note)
        for w in warns:
            print("      ! %s" % w)

    coverage_txt = ""
    if skipped_libs:
        coverage_txt = "；条目级反向未覆盖：%s" % "、".join(skipped_libs)
        if undeclared_skips:
            coverage_txt += "（未声明豁免：%s）" % "、".join(undeclared_skips)
    if total_issues:
        print("\n%d 处校验失败，请修正 00-索引.md、triggers.json、补齐条目或更新验证依据"
              % total_issues)
        return 1
    if args.strict and total_warns:
        print("\n%d 条告警（--strict 视为失败）" % total_warns)
        if undeclared_skips:
            print("未覆盖失败：以下库按章节/文件映射跳过条目级反向检查且未声明 检查豁免：条目级反向：%s"
                  % "、".join(undeclared_skips))
        return 1
    if args.strict and undeclared_skips:
        print("\n未覆盖失败：以下库按章节/文件映射跳过条目级反向检查且未声明 检查豁免：条目级反向：%s"
              % "、".join(undeclared_skips))
        return 1
    if total_warns:
        print("\n全部通过（%d 条告警，请人工复核%s）" % (total_warns, coverage_txt))
    elif coverage_txt:
        print("\n全部通过%s" % coverage_txt)
    else:
        print("\n全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
