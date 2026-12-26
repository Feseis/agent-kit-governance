"""安装自检：确认 hook 真的接上了，而不是只拷了文件。

用法：
  python .agov/hook/doctor.py
  python .agov/hook/doctor.py --last 10
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path

import _common as C
import mode
import host_runtime
import pending as pending_store
import proc_guard
import trigger_digest as TD


AGENTS_MAX_CHARS = 8000
HOST_COVERAGE_NOTES = (
    (".trae/hooks.json",
     "Trae：DeleteFile 不触发 PreToolUse（删除红线与 plan 写保护需宿主权限审批兜底）；"
     "接入后按 .agov/hook/README.md「宿主工具覆盖检查」逐项探针"),
    (".codex/hooks.json",
     "Codex：apply_patch 覆盖依赖宿主版本；/hooks 命令串变化会静默失效；hook 脚本/解释器缺失时命令可能以非 2 退出导致 fail-open；未覆盖时靠审批/沙箱；"
     "接入后按 .agov/hook/README.md「宿主工具覆盖检查」逐项探针，并用 feedback.py summary 看未触发/未覆盖/记录丢失/宿主异常"),
    (".codebuddy/settings.json",
     "WorkBuddy：hooks 位于用户级 settings.json 的 hooks 键（$WORKBUDDY_CONFIG_DIR 优先，回落 ~/.workbuddy-ai 与 ~/.workbuddy；兼容旧项目级 .codebuddy/settings.json）；PreToolUse 工具覆盖需按 .agov/hook/README.md「宿主工具覆盖检查」逐项探针；宿主对 hook 超时/启动失败会阻断，脚本非 0/非 2 退出可能 fail-open，未覆盖工具靠宿主沙箱/审批兜底"),
    (".pi/extensions/agent-governance.ts",
     "pi：项目级扩展位于 .pi/extensions/（属 project trust 资源，未信任时不加载——无判定也无审计）；扩展是薄传输层，脚本/解释器缺失、超时（30 秒）与异常一律 fail-closed 阻断；tool_call 含嵌套调用，codemode 与 mcp__* 在 plan 仍按未知拒绝；未覆盖工具靠宿主沙箱/审批兜底；接入后按 .agov/hook/README.md「宿主工具覆盖检查」逐项探针"),
)


def _line(label: str, value: str) -> None:
    print("%-12s %s" % (label, value))


def limits_view(cfg: dict = None) -> tuple:
    """返回 (生效限制映射, 被 config limits 合法覆盖的键列表)。"""
    cfg = cfg if isinstance(cfg, dict) else C.load_config()
    effective, overridden = {}, []
    for name, default in C.LIMITS.items():
        value = C.limit(name, cfg)
        effective[name] = value
        if value != default:
            overridden.append(name)
    return effective, overridden


def limits_line(cfg: dict = None) -> str:
    effective, overridden = limits_view(cfg)
    marked = set(overridden)
    return "；".join("%s=%d%s" % (name, value, "（配置覆盖）" if name in marked else "")
                    for name, value in effective.items())


def _workbuddy_settings_paths() -> list:
    """WorkBuddy 用户级 settings.json 候选路径（与 install.py 同源）。"""
    configured = os.environ.get("WORKBUDDY_CONFIG_DIR", "").strip()
    if configured:
        return [Path(configured).expanduser() / "settings.json"]
    home = Path.home()
    existing = [home / name / "settings.json"
                for name in (".workbuddy-ai", ".workbuddy") if (home / name).is_dir()]
    if existing:
        return existing
    return [home / ".workbuddy" / "settings.json"]


def _workbuddy_configured() -> bool:
    """任一用户级 settings.json 可读且含 gate.py 视为已配置。"""
    for path in _workbuddy_settings_paths():
        try:
            if path.is_file() and "gate.py" in path.read_text(encoding="utf-8", errors="replace"):
                return True
        except OSError:
            continue
    return False


def host_coverage(root) -> list:
    """按宿主配置文件存在性给出静态覆盖提醒；只读，不探测宿主进程。"""
    root = Path(root)
    out = []
    for rel, text in HOST_COVERAGE_NOTES:
        if rel == ".codebuddy/settings.json":
            if (root / rel).is_file() or _workbuddy_configured():
                out.append(text)
        elif (root / rel).is_file():
            out.append(text)
    return out


# 四宿主多代理（子任务）血缘能力矩阵：只列已实测/待探针/未知，不推断（D-065，T-053）
MULTIAGENT_MATRIX = (
    ("pi", "已实测", "env AGENT_GOVERNANCE_SESSION_ID → parent_session_id → delegated 槽"),
    ("codex", "待探针", "存在 SubagentStart 事件；父会话/子代理标识字段未知"),
    ("workbuddy", "已实测", "子代理工具调用触发 PreToolUse 并沿用父 session 槽（继承父模式，无独立子槽）；事件无 parent_session_id/agent_id 字段，模板未订阅 SubagentStart"),
    ("trae", "待探针", "模板缺 SubagentStart/PostToolUse；父子血缘字段未知"),
)


def multiagent_matrix() -> list:
    """返回四宿主多代理血缘能力矩阵（宿主, 证据状态, 说明）。"""
    return list(MULTIAGENT_MATRIX)



def prompt_evidence(slots, now, window):
    """仅报告宿主标记的消息槽，旧槽与手工槽不能证明宿主已接通。"""
    times = [s["ts"] for s in slots if s.get("host_prompt") is True
             and isinstance(s.get("ts"), (float, int)) and 0 < s["ts"] <= now]
    if not times:
        return "未确认（无宿主消息槽，旧版槽需新消息刷新）"
    age = (now - max(times)) / 60
    return "%s，%.1f 分钟前（不证明宿主已消费上下文）" % (
        "已观察到消息事件" if age <= window else "仅有窗口外记录", age)


def agents_issues(root: Path) -> list:
    """检查 AGENTS.md 的形态（字符预算/占位符/禁用章节）。"""
    path = Path(root) / "AGENTS.md"
    if not path.exists():
        return ["未找到 AGENTS.md"]
    text = path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    issues = []
    if len(text) > AGENTS_MAX_CHARS:
        issues.append("超过字符预算 %d：%d 字符（细则迁往 .agov/docs 或 references）"
                      % (AGENTS_MAX_CHARS, len(text)))
    placeholders = sorted(set(re.findall(r"\{\{[^}]+\}\}", text)))
    if placeholders:
        issues.append("残留占位符：%s" % ", ".join(placeholders))
    bad_heads = [ln.strip() for ln in lines
                 if re.match(r"^##\s+", ln) and re.search(r"(状态|进度|概览)", ln)]
    if bad_heads:
        issues.append("含状态/进度/概览章节：%s" % "；".join(bad_heads))
    return issues


def _parse_since(text: str):
    t = (text or "").strip().replace(" ", "T")
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(t, fmt).strftime("%Y-%m-%dT%H:%M:%S")
        except ValueError:
            continue
    return None


def _audit_records(path: Path, since: str = "", rules: str = "") -> list:
    out = []
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except Exception:
            continue
        if not isinstance(rec, dict):
            continue
        if since and str(rec.get("ts") or "") < since:
            continue
        if rules and str(rec.get("rules") or "") != rules:
            continue
        out.append((line, rec))
    return out


def _audit_sources(sd: Path) -> list:
    """审计文件按旧→新排列：轮转文件 audit.1.jsonl 在前，当前 audit.jsonl 在后。"""
    base = Path(sd)
    return [p for p in (base / "audit.1.jsonl", base / C.AUDIT_NAME) if p.exists()]


def _all_audit_records(sd: Path, since: str = "", rules: str = "") -> list:
    """读轮转与当前两代审计；同一行重复出现时只计一次。"""
    out, seen = [], set()
    for path in _audit_sources(sd):
        for raw, rec in _audit_records(path, since, rules):
            if raw in seen:
                continue
            seen.add(raw)
            out.append((raw, rec))
    return out


def stats_data(sd: Path, since: str = "", rules: str = "") -> dict:
    """审计统计的结构化结果（--stats 与 --json 共用）。"""
    records = _all_audit_records(sd, since, rules)
    decisions = defaultdict(int)
    by_rule = defaultdict(int)
    by_rev = defaultdict(int)
    by_day = defaultdict(int)
    cross = defaultdict(int)
    for _raw, rec in records:
        d = rec.get("decision") or "unknown"
        decisions[d] += 1
        rev = rec.get("rules") or "(无指纹/旧规则层)"
        by_rev[rev] += 1
        day = str(rec.get("ts") or "")[:10] or "(无时间)"
        by_day[day] += 1
        if d in ("deny", "error"):
            rule = rec.get("rule") or "(无规则名)"
            by_rule[rule] += 1
            cross[(rev, rule)] += 1
    return {
        "total": len(records),
        "allow": decisions.get("allow", 0),
        "deny": decisions.get("deny", 0),
        "error": decisions.get("error", 0),
        "by_rule": dict(sorted(by_rule.items(), key=lambda kv: (-kv[1], kv[0]))),
        "by_rules": dict(sorted(by_rev.items(), key=lambda kv: (-kv[1], kv[0]))),
        "by_day": dict(sorted(by_day.items())),
        "denies_by_rules_rule": [
            {"rules": rev, "rule": rule, "count": n}
            for (rev, rule), n in sorted(cross.items(),
                                         key=lambda kv: (-kv[1], kv[0][0], kv[0][1]))
        ],
    }


def audit_stats(sd: Path, since: str = "", rules: str = "") -> int:
    if not _audit_sources(sd):
        print("还没有审计记录")
        return 0
    data = stats_data(sd, since, rules)
    scope = []
    if since:
        scope.append("自 %s" % since)
    if rules:
        scope.append("指纹 %s" % rules)
    print("审计统计：%d 条%s" % (
        data["total"], ("（%s）" % "，".join(scope)) if scope else ""))
    print("  放行 %d / 拒绝 %d / 异常 %d" % (
        data["allow"], data["deny"], data["error"]))
    if data["by_rule"]:
        print("按规则：")
        for rule, n in data["by_rule"].items():
            print("  %-24s %d" % (rule, n))
    if data["by_rules"]:
        current = C.rules_rev()
        print("按规则指纹：")
        for rev, n in data["by_rules"].items():
            tag = "（当前）" if rev == current else "（旧规则层）"
            print("  %-24s %d%s" % (rev, n, tag))
    if data["by_day"]:
        print("按日期：")
        for day, n in data["by_day"].items():
            print("  %-24s %d" % (day, n))
    if data["denies_by_rules_rule"]:
        print("按指纹×规则（拒绝/异常）：")
        for item in data["denies_by_rules_rule"]:
            print("  %-16s %-24s %d" % (item["rules"], item["rule"], item["count"]))
    return 0


def _segments_of(cmd: str, P) -> list:
    """引号感知分段（委托 cmd_policy/shell_lex）；失败返回空列表。"""
    try:
        segs = P.split_segments(cmd)
    except Exception:
        return []
    return [str(s).strip() for s in (segs or []) if str(s).strip()]


def _cmd_shape(cmd: str) -> str:
    """命令形态：跳过前导 cd/赋值段后的首个动词（小写），用于拒绝聚类。"""
    text = (cmd or "").strip()
    if not text:
        return "(无命令)"
    try:
        import cmd_policy as P
        parts = _segments_of(text, P)
    except Exception:
        parts = []
    if not parts:
        parts = [p.strip() for p in re.split(r"\|\||&&|[|;\n]", text) if p.strip()]
    for seg in parts:
        m = re.match(r"([A-Za-z_][\w.-]*)", seg)
        verb = m.group(1).lower() if m else ""
        if verb in ("cd", "pushd", "set-location", "sl") or re.match(
                r"^[A-Za-z_][A-Za-z0-9_]*=", seg):
            continue
        return verb or seg[:24]
    return "(无命令)"


def _readonly_lead(cmd: str) -> bool:
    """整条命令（跳过前导 cd/赋值）是否各段都落在只读白名单，用于标记误拒候选。"""
    text = (cmd or "").strip()
    if not text or "$(" in text or "`" in text:
        return False
    if re.search(r"(?im)(^|[;&|]\s*)(for|if|while|until|switch|function|try|catch)\b",
                 text):
        return False
    try:
        import cmd_policy as P
    except Exception:
        return False
    write_words = r"(?i)\b(remove-item|rm|del|erase|set-content|out-file|add-content|clear-content|move-item|copy-item|new-item|mkdir|rename-item|tee-object|sed\s+-i)\b"
    if re.search(write_words, text):
        return False
    extra_verbs = {"sort", "uniq", "find", "javap", "foreach-object"}
    extra_git = {"check-ignore"}
    parts = _segments_of(text, P)
    if not parts:
        return False
    for seg in parts:
        m = re.match(r"([A-Za-z_][\w.-]*)(.*)", seg, re.S)
        if not m:
            return False
        verb = m.group(1).lower()
        rest = m.group(2)
        if verb in ("cd", "pushd", "set-location", "sl") or re.match(
                r"^[A-Za-z_][A-Za-z0-9_]*=", seg):
            continue
        if verb == "git":
            words = [t for t in rest.split() if not t.startswith("-")]
            if not (words and (words[0].lower() in P.GIT_READ_SUBCMDS
                               or words[0].lower() in extra_git)):
                return False
        elif verb == "xargs":
            words = [t for t in rest.split() if not t.startswith("-")]
            if not (words and (words[0].lower() in P.READ_SIMPLE
                               or words[0].lower() in extra_verbs)):
                return False
        elif verb == "find":
            if re.search(r"(?i)(-delete|-exec\s+(rm|del|remove-item))", rest):
                return False
        elif verb == "sed":
            if any(t == "-i" or t.startswith("--in-place") for t in rest.split()):
                return False
        elif verb not in P.READ_SIMPLE and verb not in extra_verbs:
            return False
    return True


def denies_data(sd: Path, since: str = "", rules: str = "", last: int = 20,
                group: bool = False) -> dict:
    """拒绝/异常记录的结构化结果（--denies 与 --json 共用）。"""
    records = [(raw, rec) for raw, rec in _all_audit_records(sd, since, rules)
               if rec.get("decision") in ("deny", "error")]
    shown = records[-last:] if last > 0 else records
    items = []
    for _raw, rec in shown:
        items.append({
            "ts": rec.get("ts") or "", "decision": rec.get("decision") or "",
            "rule": rec.get("rule") or "", "rules": rec.get("rules") or "",
            "mode": rec.get("mode") or "", "tool": rec.get("tool") or "",
            "cmd": rec.get("cmd") or "", "reason": rec.get("reason") or "",
        })
    out = {"total": len(records), "records": items}
    if group:
        by_rule = defaultdict(int)
        by_rev = defaultdict(int)
        by_shape = defaultdict(int)
        suspects = []
        for _raw, rec in records:
            rule = rec.get("rule") or "(无规则名)"
            by_rule[rule] += 1
            by_rev[rec.get("rules") or "(无指纹/旧规则层)"] += 1
            cmd = rec.get("cmd") or ""
            by_shape[_cmd_shape(cmd)] += 1
            if rule in ("R-PLAN-SHELL", "R-PLAN-CMD") and _readonly_lead(cmd):
                suspects.append({
                    "ts": rec.get("ts") or "", "rule": rule,
                    "rules": rec.get("rules") or "", "cmd": cmd[:160],
                })
        out["group"] = {
            "by_rule": dict(sorted(by_rule.items(), key=lambda kv: (-kv[1], kv[0]))),
            "by_rules": dict(sorted(by_rev.items(), key=lambda kv: (-kv[1], kv[0]))),
            "by_shape": dict(sorted(by_shape.items(), key=lambda kv: (-kv[1], kv[0]))),
            "readonly_suspects": suspects,
        }
    return out


def audit_denies(sd: Path, since: str = "", rules: str = "", last: int = 20,
                 group: bool = False) -> int:
    if not _audit_sources(sd):
        print("还没有审计记录")
        return 0
    data = denies_data(sd, since, rules, last, group)
    if not data["total"]:
        print("无拒绝/异常记录")
        return 0
    if group:
        g = data["group"]
        print("拒绝/异常聚合：%d 条" % data["total"])
        print("按规则：")
        for rule, n in g["by_rule"].items():
            print("  %-24s %d" % (rule, n))
        print("按规则指纹：")
        for rev, n in g["by_rules"].items():
            print("  %-24s %d" % (rev, n))
        print("按命令形态：")
        for shape, n in g["by_shape"].items():
            print("  %-24s %d" % (shape, n))
        suspects = g["readonly_suspects"]
        print("只读命令误拒候选：%d 条" % len(suspects))
        for item in suspects:
            print("  %s | %s | %s | %s" % (
                item["ts"], item["rule"], item["rules"] or "(无指纹)", item["cmd"]))
        return 0
    shown = data["records"]
    print("拒绝/异常记录：过滤后 %d 条，显示 %d 条" % (data["total"], len(shown)))
    for rec in shown:
        print("  %s | %s | %s | mode=%s | rules=%s" % (
            rec["ts"] or "-", rec["decision"] or "-",
            rec["rule"] or "-", rec["mode"] or "-",
            rec["rules"] or "(无指纹)"))
        if rec["reason"]:
            print("      reason: %s" % rec["reason"])
        if rec["cmd"]:
            print("      cmd: %s" % rec["cmd"])
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description="agent-governance doctor", allow_abbrev=False)
    p.add_argument("--last", type=int, default=None, help="显示最近几条审计（默认 5；--denies 默认 20）")
    p.add_argument("--window", type=int, default=10,
                   help="审计新鲜度窗口（分钟），超过即判定 hook 未接线")
    p.add_argument("--stats", action="store_true",
                   help="只输出审计统计（放行/拒绝/按规则/按规则指纹计数）")
    p.add_argument("--denies", action="store_true",
                   help="列出拒绝/异常记录（可与 --stats/--since/--rules/--last 组合）")
    p.add_argument("--since", default="",
                   help="只看该时间之后的记录：YYYY-MM-DD[THH:MM[:SS]]")
    p.add_argument("--rules", default="", help="只匹配该规则指纹（audit.rules）")
    p.add_argument("--diagnostic", action="store_true",
                   help="只读输出版本化宿主证据；空值表示未知")
    p.add_argument("--feedback", action="store_true",
                   help="只读输出自反馈事件摘要与四类诊断（未触发/未覆盖/记录丢失/宿主异常）")
    p.add_argument("--group", action="store_true",
                   help="按规则/指纹/命令形态聚合拒绝记录，并标出只读命令误拒候选（配合 --denies）")
    p.add_argument("--json", dest="as_json", action="store_true",
                   help="以 JSON 输出 --stats/--denies 结果")
    args = p.parse_args()

    since = ""
    if args.since:
        since = _parse_since(args.since)
        if not since:
            print("[doctor] --since 格式应为 YYYY-MM-DD 或 YYYY-MM-DDTHH:MM[:SS]",
                  file=sys.stderr)
            return 2
    if args.diagnostic:
        state, origin = C.state_location()
        current = state / C.AUDIT_NAME
        paths = (state / "audit.1.jsonl", current)
        status = "absent"
        records = []
        try:
            for audit_path in paths:
                if audit_path.is_file():
                    status = "read"
                records.extend(rec for _, rec in _audit_records(audit_path, since, args.rules))
        except OSError:
            status = "unreadable"
        evidence = host_runtime.diagnostics(records)
        limit = 5 if args.last is None else args.last
        if limit > 0:
            evidence = {key: value[-limit:] for key, value in evidence.items()}
        import feedback as feedback_mod
        cfg = C.load_config()
        effective_limits, _overridden = limits_view(cfg)
        print(json.dumps({
            "version": 1, "doctor_python": sys.executable,
            "state": {"path": str(state), "source": origin, "audit": status, "writable": None},
            "feedback": {"enabled": cfg.get("feedback_enabled") is not False,
                         "files": len(feedback_mod.event_files()),
                         "events": len(feedback_mod.load_events(since))},
            "limits": effective_limits,
            "coverage_notes": host_coverage(C.repo_root()), "evidence": evidence,
            "multiagent": [{"host": h, "state": st, "detail": d}
                            for h, st, d in multiagent_matrix()],
            "commands": ["python -X utf8 .agov/hook/doctor.py --stats --denies",
                         "python -X utf8 .agov/hook/doctor.py --feedback",
                         "python -X utf8 .agov/hook/pending.py list"],
        }, ensure_ascii=False, indent=2))
        return 0
    if args.feedback:
        import feedback as feedback_mod
        return feedback_mod.cmd_summary(argparse.Namespace(since=since))
    if args.stats or args.denies:
        sd_stats = C.state_dir(create=False)
        last = 20 if args.last is None else args.last
        if args.as_json:
            out = {}
            if args.stats:
                out["stats"] = stats_data(sd_stats, since=since, rules=args.rules)
            if args.denies:
                out["denies"] = denies_data(sd_stats, since=since, rules=args.rules,
                                            last=last, group=args.group)
            print(json.dumps(out, ensure_ascii=False, indent=2))
            return 0
        if args.stats:
            audit_stats(sd_stats, since=since, rules=args.rules)
        if args.denies:
            audit_denies(sd_stats, since=since, rules=args.rules,
                         last=last, group=args.group)
        return 0

    ok = True

    _line("python", "%s (%d.%d)" % (sys.executable or "?", sys.version_info.major,
                                    sys.version_info.minor))
    if sys.version_info < (3, 9):
        _line("错误", "需要 Python 3.9+")
        ok = False

    root = C.repo_root()
    _line("repo", str(root))
    _line("规则指纹", C.rules_rev() or "未知")
    trig = TD.render_root(root)
    if trig.get("text"):
        _line("触发摘要", "档位 %s；%d/%d 字；hint 完整 %d / 截断 %d / 省略 %d（共 %d）" % (
            trig.get("detail"), trig.get("length", 0), trig.get("budget", 0),
            trig.get("hint_full", 0), trig.get("hint_truncated", 0),
            trig.get("hint_omitted", 0), trig.get("hint_total", 0)))
        if trig.get("hint_truncated_ids") or trig.get("hint_omitted_ids"):
            _line("", "hint 未完整：截断 %s；省略 %s" % (
                "、".join(trig.get("hint_truncated_ids") or []) or "无",
                "、".join(trig.get("hint_omitted_ids") or []) or "无"))
        _line("", trig["text"])
    else:
        _line("触发摘要", "未配置 triggers.json（无注入；原因：%s）" % trig.get("detail"))

    if (root / "AGENTS.md").exists():
        issues = agents_issues(root)
        _line("AGENTS.md", "通过" if not issues else "不通过：%s" % "；".join(issues))
        if issues:
            ok = False
    else:
        _line("AGENTS.md", "未找到（跳过形态检查）")

    sd, source = C.state_location()
    _line("state", "%s（来源 %s，写入能力需实际证据）" % (sd, source))

    cfg = C.load_config()
    _line("config", json.dumps({k: cfg.get(k) for k in
                                ("mode_ttl_min", "allow_network", "protected_paths",
                                 "proc_nopid_stale_hours", "proc_retention_days")},
                               ensure_ascii=False))
    _line("限制", limits_line(cfg))
    coverage = host_coverage(root)
    if coverage:
        _line("宿主覆盖", coverage[0])
        for note in coverage[1:]:
            _line("", note)
    _line("多代理", "；".join("%s=%s" % (h, st) for h, st, _ in multiagent_matrix()))
    for host, state, detail in multiagent_matrix():
        _line("", "%s：%s（%s）" % (host, state, detail))

    manual = C.load_mode(C.MANUAL_SESSION)
    slots = C.list_modes()
    _line("消息事件", prompt_evidence(slots, time.time(), args.window))
    pending_text, brief, triggers = mode._pending_summary(), mode._brief_summary(root), trig.get("text", "")
    for name in ("plan", "build"):
        _line("注入字符 " + name, "固定 %d / 常规 %d / 首轮 %d（按当前数据估算）" % (
            len(mode.render_context(name)),
            len(mode.render_context(name, pending_text, "", triggers)),
            len(mode.render_context(name, pending_text, brief, triggers))))
    ttl = float(cfg.get("mode_ttl_min") or 0)
    if not manual and not slots:
        _line("mode", "无状态（按 plan 处理）")
    else:
        if manual:
            age = int(time.time() - float(manual.get("ts") or 0))
            if ttl <= 0:
                state_txt = "不限时（下一条用户消息重判）"
            else:
                state_txt = ("已超过 %d 分钟上限" % int(ttl) if age > ttl * 60
                             else "在 %d 分钟上限内" % int(ttl))
            _line("mode", "manual=%s，设置于 %d 秒前，%s" % (
                manual.get("mode"), age, state_txt))
        else:
            _line("mode", "会话槽 %d 个 / 上限 %d（manual 无）" % (
                len(slots), C.limit("mode_max_slots")))
        for st in slots[:5]:
            age = int(time.time() - float(st.get("ts") or 0))
            _line("会话", "%s %s，%d 秒前" % (
                str(st.get("session_id") or "")[:16], st.get("mode"), age))
        if len(slots) > 5:
            _line("", "其余 %d 个会话槽略" % (len(slots) - 5))
        if (C.state_dir(create=False) / C.MODE_NAME).exists():
            _line("提示", "发现旧状态 mode.json，已忽略；mode.py reset 可清理")

    items = proc_guard.pending(save=False)
    running = [i for i in items if i.get("alive") is True]
    confirm = [i for i in items if i.get("alive") is None and not i.get("stale")]
    stale = [i for i in items if i.get("stale")]
    _line("进程", "%d 运行中 / %d 待确认 / %d 过期无 pid（已忽略）" % (
        len(running), len(confirm), len(stale)))
    if confirm:
        _line("提示", "%d 个进程登记待人工确认，请用 proc_guard.py check --read-only 核对（--strict 计入残留）" % len(confirm))
    if stale:
        _line("提示", "%d 个过期无 pid 登记已忽略；人工终端执行 py -3 .agov/hook/proc_guard.py clear --stale 清理（下次登记长时进程时也会自动清理）" % len(stale))

    try:
        pending_items = pending_store.open_items()
    except (OSError, ValueError) as exc:
        _line("挂起项", "无法读取：%s" % exc)
        ok = False
        pending_items = None
    pending_stale = []
    now_ts = time.time()
    for it in pending_items or []:
        try:
            ts = datetime.strptime(it.get("ts") or "", "%Y-%m-%dT%H:%M:%S")
            if now_ts - ts.timestamp() > pending_store.PENDING_STALE_DAYS * 86400:
                pending_stale.append(it)
        except Exception:
            pass
    if pending_items == []:
        _line("挂起项", "无")
    elif pending_items:
        stale_ids = {it.get("id") for it in pending_stale}
        _line("挂起项", "%d 项未关闭 / %d 项陈旧（>%d 天）" % (
            len(pending_items), len(pending_stale), pending_store.PENDING_STALE_DAYS))
        for it in pending_items[:5]:
            mark = " [陈旧]" if it.get("id") in stale_ids else ""
            _line("", "%s[%s]%s %s" % (
                it.get("id"), it.get("kind"), mark, it.get("text") or ""))
        if len(pending_items) > 5:
            _line("", "其余 %d 项见 py -3 .agov/hook/pending.py list" % (
                len(pending_items) - 5))

    audit_path = sd / C.AUDIT_NAME
    if audit_path.exists():
        recs = _audit_records(audit_path, since, args.rules)
        _line("审计", "%d 条%s" % (
            len(recs), "（已按条件过滤）" if (since or args.rules) else ""))
        display_last = 5 if args.last is None else max(1, args.last)
        for raw, _rec in recs[-display_last:]:
            print("  " + raw)
        newest = None
        newest_host = None
        for _raw, rec in recs:
            try:
                ts = datetime.strptime(rec.get("ts", ""), "%Y-%m-%dT%H:%M:%S")
            except Exception:
                continue
            if newest is None or ts > newest:
                newest = ts
            if rec.get("host") and (newest_host is None or ts > newest_host):
                newest_host = ts
        if newest is None:
            _line("提示", "审计里没有可解析的时间戳")
        elif newest_host is None:
            _line("最近判定", "%.1f 分钟前，但全部来自手工调用" % (
                (datetime.now() - newest).total_seconds() / 60))
            _line("提示", "没有宿主调用记录：Hook 很可能没启用（或命令串改过导致信任失效），")
            _line("", "Trae：设置 > Hooks 启用项目 Hook 并信任目录；Codex：/hooks 浏览并信任；WorkBuddy：确认 hooks 已加载（/hooks 审核、新会话确认）")
            ok = False
        else:
            age_min = (datetime.now() - newest_host).total_seconds() / 60
            fresh = age_min <= args.window
            _line("最近判定", "%.1f 分钟前（窗口 %d 分钟）" % (age_min, args.window))
            if not fresh:
                _line("提示", "窗口内没有宿主调用：Hook 可能被停用，")
                _line("", "Trae 看 设置 > Hooks 开关；Codex 看 /hooks 是否仍是 trusted；"
                          "WorkBuddy 新会话/重启后确认 hooks 被加载，doctor 看 host 调用记录")
                ok = False
    else:
        _line("审计", "还没有记录")
        _line("提示", "核对宿主是否已信任并触发 hook，或审计能否写入状态目录；"
                      "WorkBuddy 确认 hooks 已加载（/hooks 审核、新会话确认）")
        ok = False

    print("\n判定：%s" % ("通过" if ok else "未通过，先按上面的提示排查"))
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
