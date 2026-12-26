"""摩擦指标：只读聚合 feedback 事件流（可选对照 audit 文件），输出 Markdown 或 JSON。

口径与边界：
- 仅读 `events-*.jsonl`（`--events-dir` 指向含该文件的目录，默认仓库 `.agov/state/feedback`）；
  不写任何文件、不修改状态目录；`--audit` 可多次给出，仅做只读对照。
- 只统计 `decision` 为 allow/deny 的决策事件（当前即 `kind=policy`）；旧事件缺字段时归入
  「(未记录)」并在数据缺口单列，无法归属的指标用 null 表示，不写假 0。
- 拒绝率 = deny / (allow + deny)；按 `mode`、`adapter`、`rule` 分组。`rule` 缺失时回退
  `rules`；若 `rules` 是 12 位及以上的十六进制串则视为规则指纹，不当作规则名。
- 只读命令误拒候选：仅按 deny 记录的 `rule`/`reason`/`cmd`/`cmd_full`/`cmd_digest` 文本
  做形态匹配，含明显写入特征时剔除；输出只是「候选」，不判定误拒，需人工核对。
- deny 后重试：按同一 `session` 中首次 deny 之后的后续决策事件统计；无 session 的事件
  不可归属，单列缺口；后续 allow 的 mode 与 deny 不同记为疑似「授权后放行（模式切换）」，
  不等同于同一条命令重试。

用法：
  py -3 evaluation/friction_metrics.py [--events-dir DIR] [--audit PATH]... [--json]
退出码：
  0 正常输出报告（含无事件、空目录、空文件、坏 JSON 行、缺字段等已在报告中标注的数据缺口）
  2 输入不可读（显式 --events-dir 不存在/不是目录，或 --audit 文件不存在/不可读）
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_EVENTS_DIR = ROOT / ".agov" / "state" / "feedback"
MISSING = "(未记录)"
FINGERPRINT_RE = re.compile(r"^[0-9a-f]{12,64}$")

# 只读形态提示：命中任一即视为候选（保守列出，不判定误拒）
READONLY_HINTS = (
    ("git-read", re.compile(
        r"\bgit\s+(?:-C\s+\S+\s+)?(?:status|log|diff|show|branch|rev-parse|ls-files|blame|"
        r"grep|describe|stash\s+list|check-ignore|show-ref|shortlog|reflog)\b", re.I)),
    ("dir-list", re.compile(r"\b(?:ls|dir|pwd|get-childitem)\b", re.I)),
    ("file-read", re.compile(r"\b(?:cat|head|tail|wc|less|more|type|get-content)\b", re.I)),
    ("search", re.compile(r"\b(?:grep|egrep|fgrep|rg|ag|findstr|select-string)\b", re.I)),
    ("text-process", re.compile(r"\b(?:awk|sed\s+-n|cut|sort|uniq|tr|jq|iconv)\b", re.I)),
    ("find-read", re.compile(r"\bfind\b", re.I)),
    ("readonly-script", re.compile(
        r"\b(?:selftest(?:_docs)?\.py|replay_audit\.py|friction_metrics\.py|doctor\.py|"
        r"check_knowledge\.py|compileall|"
        r"pending\.py\s+list|feedback\.py\s+(?:summary|status|denies)|"
        r"ai_doc\.py\s+(?:--read-only|get|search|brief|check))\b", re.I)),
    ("ai-doc-readonly", re.compile(r"\bai_doc\.py[^\n|;&]*--read-only\b", re.I)),
)

# 明显写入/破坏特征：出现即不算只读候选
WRITE_MARKERS = (
    re.compile(r"(?:^|[^<>=])>>?(?![&=])", re.I),          # 重定向 > / >>（排除 2>&1）
    re.compile(r"\bsed\b[^|;&\n]*\s-i\b", re.I),
    re.compile(r"\bperl\b[^|;&\n]*\s-i\b", re.I),
    re.compile(r"\b(?:rm|mv|cp|mkdir|rmdir|touch|chmod|chown|ln|tee|truncate|dd|kill|pkill)\b", re.I),
    re.compile(r"\bgit\s+(?:push|commit|add|apply|checkout|reset|clean|merge|rebase|tag|"
               r"fetch|pull|init|config|stash\s+(?:pop|drop|apply))\b", re.I),
    re.compile(r"\b(?:curl|wget|invoke-webrequest|npm|yarn|pnpm|pip|pip3|choco|winget|apt|brew)\b", re.I),
    re.compile(r"\b(?:python|py)(?:\d+)?\b[^|;&\n]*\b(?:install|setup\.py)\b", re.I),
    re.compile(r"\bfind\b[^|;&\n]*\s-(?:delete|exec|execdir|ok)\b", re.I),
    re.compile(r"\b(?:set-content|out-file|remove-item|new-item|move-item|copy-item|add-content)\b", re.I),
    re.compile(r"\bsqlite3\b", re.I),
    re.compile(r"\bsystem\s*\(", re.I),
    re.compile(r"\b(?:open|write_text|write_bytes)\s*\(", re.I),
)


class FrictionInputError(Exception):
    """显式输入不可读（路径不存在或不是预期类型），CLI 以退出码 2 结束。"""


def _short(text: object, limit: int = 160) -> str:
    """把任意值压成单行短文本，便于展示。"""
    s = " ".join(str(text or "").split())
    return s if len(s) <= limit else s[: limit - 1] + "…"


def _cell(text: object) -> str:
    """Markdown 表格单元格转义。"""
    return _short(text).replace("|", "\\|").replace("`", "'")


def _pct(rate) -> str:
    """比例格式化为百分比；None 显示数据缺口。"""
    if rate is None:
        return "—（缺口）"
    return "%.2f%%" % (rate * 100)


def _read_jsonl(path: Path) -> tuple:
    """读取 JSONL，返回 (对象记录列表, 坏行数)；只跳过坏行，不抛出解析异常。"""
    records = []
    bad = 0
    text = path.read_text(encoding="utf-8", errors="replace")
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except Exception:
            bad += 1
            continue
        if isinstance(rec, dict):
            records.append(rec)
        else:
            bad += 1
    return records, bad


def _is_decision(rec: dict) -> bool:
    """是否决策事件（allow/deny）。"""
    return str(rec.get("decision") or "").strip().lower() in ("allow", "deny")


def _decision(rec: dict) -> str:
    return str(rec.get("decision") or "").strip().lower()


def _norm_field(rec: dict, key: str) -> str:
    """取字符串字段，缺失或空白返回空串。"""
    val = rec.get(key)
    return val.strip() if isinstance(val, str) else ""


def _rule_of(rec: dict) -> tuple:
    """返回 (规则名, 规则指纹)；rule 缺失回退 rules，16 进制指纹不当作规则名。"""
    rule = _norm_field(rec, "rule")
    if rule:
        return rule, ""
    raw = rec.get("rules")
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return "", ""
        if FINGERPRINT_RE.fullmatch(s.lower()):
            return "", s
        return s, ""
    if isinstance(raw, list):
        names, fps = [], []
        for item in raw:
            if not isinstance(item, str):
                continue
            s = item.strip()
            if not s:
                continue
            if FINGERPRINT_RE.fullmatch(s.lower()):
                fps.append(s)
            else:
                names.append(s)
        return "+".join(names), (fps[0] if fps else "")
    return "", ""


def collect_event_files(events_dir: Path) -> list:
    """列出事件目录下的事件文件（events-*.jsonl）。"""
    return sorted(events_dir.glob("events-*.jsonl"))


def load_feedback(events_dir: Path) -> dict:
    """读取事件目录，返回事件列表（附带文件来源）与读取缺口统计。"""
    files = collect_event_files(events_dir)
    events = []
    bad_lines = 0
    unreadable = []
    empty_files = 0
    for path in files:
        try:
            records, bad = _read_jsonl(path)
        except OSError:
            unreadable.append(path.name)
            continue
        bad_lines += bad
        if not records:
            empty_files += 1
        for idx, rec in enumerate(records):
            events.append((path.name, idx, rec))
    return {"files": [p.name for p in files], "events": events, "bad_lines": bad_lines,
            "unreadable_files": unreadable, "empty_files": empty_files}


def _deny_rate(deny: int, decisions: int):
    """拒绝率（0–1）；无决策返回 None。"""
    return round(deny / decisions, 4) if decisions else None


def _group(records: list, key_fn) -> dict:
    """按 key_fn 分组统计决策数与拒绝率，按拒绝数、决策数、名称排序。"""
    buckets = defaultdict(lambda: {"decisions": 0, "allow": 0, "deny": 0})
    for rec in records:
        key = key_fn(rec)
        b = buckets[key]
        b["decisions"] += 1
        if _decision(rec) == "deny":
            b["deny"] += 1
        else:
            b["allow"] += 1
    out = {}
    for key in sorted(buckets, key=lambda k: (-buckets[k]["deny"], -buckets[k]["decisions"], str(k))):
        b = buckets[key]
        out[str(key)] = {
            "decisions": b["decisions"],
            "allow": b["allow"],
            "deny": b["deny"],
            "deny_rate": _deny_rate(b["deny"], b["decisions"]),
        }
    return out


def scan_readonly_candidates(denies: list) -> dict:
    """从 deny 记录中按只读形态保守列出误拒候选（不判定误拒）。"""
    items = []
    missing_cmd = 0
    skipped_write = 0
    for rec in denies:
        texts = [rec.get(k) for k in ("rule", "reason", "cmd", "cmd_full", "cmd_digest")
                 if isinstance(rec.get(k), str) and rec.get(k).strip()]
        if not any(isinstance(rec.get(k), str) and rec.get(k).strip()
                   for k in ("cmd", "cmd_full", "cmd_digest")):
            missing_cmd += 1
        if not texts:
            continue
        blob = " ; ".join(str(t) for t in texts)
        forms = [label for label, rx in READONLY_HINTS if rx.search(blob)]
        if not forms:
            continue
        if any(rx.search(blob) for rx in WRITE_MARKERS):
            skipped_write += 1
            continue
        rule, fp = _rule_of(rec)
        raw_rules = _norm_field(rec, "rules")
        if not fp and raw_rules and FINGERPRINT_RE.fullmatch(raw_rules.lower()):
            fp = raw_rules
        cmd = rec.get("cmd_full") or rec.get("cmd") or rec.get("cmd_digest") or ""
        items.append({
            "ts": _norm_field(rec, "ts"),
            "session": _norm_field(rec, "session"),
            "adapter": _norm_field(rec, "adapter"),
            "mode": _norm_field(rec, "mode"),
            "tool": _norm_field(rec, "tool"),
            "rule": rule,
            "rules_fingerprint": fp,
            "reason": _short(rec.get("reason"), 120),
            "cmd": _short(cmd, 160),
            "matched_forms": forms,
        })
    items.sort(key=lambda x: (x["ts"], x["session"], x["rule"]))
    return {
        "note": "仅按 deny 记录的 rule/reason/cmd/cmd_full/cmd_digest 文本做只读形态匹配，"
                "含明显写入特征（重定向、sed -i、rm、git push 等）已剔除；结果只是候选，"
                "不判定误拒，需结合规则语义人工核对。",
        "count": len(items),
        "denies_without_command": missing_cmd,
        "denies_skipped_write_shape": skipped_write,
        "items": items,
    }


def retry_after_deny(decisions: list) -> dict:
    """统计同一 session 中首次 deny 之后的后续决策（重试/疑似授权后放行）。"""
    deny_events = sum(1 for r in decisions if _decision(r) == "deny")
    deny_with_session = 0
    sessions = defaultdict(list)
    for rec in decisions:
        sess = _norm_field(rec, "session")
        if _decision(rec) == "deny" and sess:
            deny_with_session += 1
        if sess:
            sessions[sess].append(rec)
    deny_without_session = deny_events - deny_with_session
    note = ("口径：同一 session 内首次 deny 之后的后续 allow/deny 决策事件；后续 allow 的 mode "
            "与 deny 不同记为疑似授权后放行（模式切换），不等同于对同一条命令的重试；"
            "缺 session 的事件不可归属。")

    if deny_events == 0:
        return {
            "status": "无拒绝事件" if decisions else "无决策事件",
            "deny_events": deny_events,
            "deny_events_with_session": 0,
            "deny_events_without_session": 0,
            "session_coverage": None,
            "sessions_with_deny": 0 if decisions else None,
            "sessions_with_subsequent_decision": 0 if decisions else None,
            "subsequent_events_after_first_deny": 0 if decisions else None,
            "subsequent_allow": 0 if decisions else None,
            "subsequent_deny": 0 if decisions else None,
            "subsequent_allow_mode_changed": 0 if decisions else None,
            "subsequent_allow_same_mode": 0 if decisions else None,
            "subsequent_allow_auth_sources": {},
            "note": note + (" 事件中存在无决策事件，计数为 0 表示已读事件内无拒绝。" if decisions
                            else " 无决策事件，未计算。"),
        }
    if deny_with_session == 0:
        return {
            "status": "数据缺口",
            "deny_events": deny_events,
            "deny_events_with_session": 0,
            "deny_events_without_session": deny_without_session,
            "session_coverage": 0.0,
            "sessions_with_deny": None,
            "sessions_with_subsequent_decision": None,
            "subsequent_events_after_first_deny": None,
            "subsequent_allow": None,
            "subsequent_deny": None,
            "subsequent_allow_mode_changed": None,
            "subsequent_allow_same_mode": None,
            "subsequent_allow_auth_sources": None,
            "note": note + " 全部 deny 事件缺 session 字段，无法统计后续重试。",
        }

    sessions_with_deny = 0
    sessions_with_subsequent = 0
    subseq_total = subseq_allow = subseq_deny = 0
    mode_changed = same_mode = 0
    auth = Counter()
    for recs in sessions.values():
        first_idx = next((i for i, r in enumerate(recs) if _decision(r) == "deny"), None)
        if first_idx is None:
            continue
        sessions_with_deny += 1
        deny_mode = _norm_field(recs[first_idx], "mode")
        after = recs[first_idx + 1:]
        if after:
            sessions_with_subsequent += 1
        for rec in after:
            subseq_total += 1
            if _decision(rec) == "allow":
                subseq_allow += 1
                allow_mode = _norm_field(rec, "mode")
                if deny_mode and allow_mode and allow_mode != deny_mode:
                    mode_changed += 1
                else:
                    same_mode += 1
                auth[_norm_field(rec, "auth_source") or MISSING] += 1
            else:
                subseq_deny += 1
    return {
        "status": "已统计" if deny_without_session == 0 else "部分缺口",
        "deny_events": deny_events,
        "deny_events_with_session": deny_with_session,
        "deny_events_without_session": deny_without_session,
        "session_coverage": round(deny_with_session / deny_events, 4),
        "sessions_with_deny": sessions_with_deny,
        "sessions_with_subsequent_decision": sessions_with_subsequent,
        "subsequent_events_after_first_deny": subseq_total,
        "subsequent_allow": subseq_allow,
        "subsequent_deny": subseq_deny,
        "subsequent_allow_mode_changed": mode_changed,
        "subsequent_allow_same_mode": same_mode,
        "subsequent_allow_auth_sources": dict(sorted(auth.items(), key=lambda kv: (-kv[1], kv[0]))),
        "note": note + (" 其中 %d 条 deny 缺 session，未纳入归属。" % deny_without_session
                        if deny_without_session else ""),
    }


def load_audit(paths: list) -> dict:
    """只读读取可选 audit 文件并给出对照摘要；显式路径不可读时抛 FrictionInputError。"""
    records = []
    bad = 0
    for p in paths:
        path = Path(p)
        if not path.is_file():
            raise FrictionInputError("audit 文件不存在：%s" % path)
        try:
            recs, bad_n = _read_jsonl(path)
        except OSError as exc:
            raise FrictionInputError("audit 文件不可读：%s（%s）" % (path, exc))
        bad += bad_n
        records.extend(recs)
    return {"files": [str(p) for p in paths], "records": records, "bad_lines": bad}


def _audit_call(rec: dict) -> str:
    """取 audit 记录的调用标识。"""
    runtime = rec.get("runtime")
    if isinstance(runtime, dict) and runtime.get("call"):
        return str(runtime["call"])
    return _norm_field(rec, "call")


def audit_summary(audit_raw: dict, decisions: list) -> dict:
    """生成 audit 对照摘要（决策分布、deny 规则、与事件 call 的交集）。"""
    records = audit_raw["records"]
    decision_counts = Counter()
    denies_by_rule = Counter()
    audit_deny_calls = set()
    audit_calls = set()
    calls_seen = 0
    for rec in records:
        dec = str(rec.get("decision") or "").strip().lower()
        decision_counts[dec or MISSING] += 1
        call = _audit_call(rec)
        if call:
            calls_seen += 1
            audit_calls.add(call)
        if dec == "deny":
            rule, fp = _rule_of(rec)
            denies_by_rule[rule or (("指纹:" + fp) if fp else MISSING)] += 1
            if call:
                audit_deny_calls.add(call)
    event_calls = set()
    event_deny_calls = set()
    events_with_call = 0
    for rec in decisions:
        call = _norm_field(rec, "call")
        if call:
            events_with_call += 1
            event_calls.add(call)
            if _decision(rec) == "deny":
                event_deny_calls.add(call)
    matched_audit_deny_calls = audit_deny_calls & event_calls
    return {
        "files": audit_raw["files"],
        "records": len(records),
        "bad_lines": audit_raw["bad_lines"],
        "decision_counts": dict(sorted(decision_counts.items())),
        "denies_by_rule": dict(sorted(denies_by_rule.items(), key=lambda kv: (-kv[1], kv[0]))),
        "records_with_call": calls_seen,
        "feedback_events_with_call": events_with_call,
        "matched_calls": len(audit_calls & event_calls),
        "audit_deny_calls": len(audit_deny_calls),
        "audit_deny_calls_matched_by_events": len(matched_audit_deny_calls),
        "feedback_deny_calls_matched_by_audit": len(event_deny_calls & audit_deny_calls),
        "note": "audit 仅作对照：事件缺 call 字段时无法与 audit 逐条核对；"
                "audit 的 auth 等字段不参与指标计算。",
    }


def build_report(events_dir: Path, explicit_dir: bool, events_raw: dict,
                 audit_raw) -> dict:
    """汇总全部分组、候选与缺口，返回稳定字段的 JSON 报告。"""
    events = events_raw["events"]
    decisions = []
    other_kinds = Counter()
    for _fname, _idx, rec in events:
        if _is_decision(rec):
            decisions.append(rec)
        else:
            other_kinds[str(rec.get("kind") or MISSING)] += 1

    files_found = len(events_raw["files"])
    has_data = files_found > 0 and len(events) > 0
    gap_notes = []
    if files_found == 0:
        gap_notes.append("事件目录中未找到 events-*.jsonl：%s%s" % (
            events_dir, "（默认目录）" if not explicit_dir else ""))
        gap_notes.append("无 feedback 事件可聚合，所有指标为数据缺口占位，不表示 0 拒绝。")
    elif len(events) == 0:
        gap_notes.append("事件文件存在但无有效记录（空文件或全部为坏行），指标为数据缺口占位。")
    if events_raw["unreadable_files"]:
        gap_notes.append("事件文件不可读：%s" % "、".join(events_raw["unreadable_files"]))
    if events_raw["bad_lines"]:
        gap_notes.append("跳过坏 JSON 行 %d 行。" % events_raw["bad_lines"])
    if events_raw["empty_files"] and len(events) > 0:
        gap_notes.append("空事件文件 %d 个。" % events_raw["empty_files"])

    missing = {
        "decisions_missing_mode": sum(1 for r in decisions if not _norm_field(r, "mode")),
        "decisions_missing_adapter": sum(1 for r in decisions if not _norm_field(r, "adapter")),
        "decisions_missing_session": sum(1 for r in decisions if not _norm_field(r, "session")),
    }
    denies = [r for r in decisions if _decision(r) == "deny"]
    missing_rule_denies = [r for r in denies if not _rule_of(r)[0]]
    missing["denies_missing_rule"] = len(missing_rule_denies)
    missing["denies_missing_command"] = sum(
        1 for r in denies
        if not any(_norm_field(r, k) for k in ("cmd", "cmd_full", "cmd_digest", "reason")))
    for key, val in missing.items():
        if val:
            gap_notes.append("缺字段：%s = %d 条（归入 %s 或不可归属，未按 0 处理）。" % (
                key, val, MISSING))

    fingerprints = Counter()
    for rec in decisions:
        _, fp = _rule_of(rec)
        if not fp:
            raw = _norm_field(rec, "rules")
            if FINGERPRINT_RE.fullmatch(raw.lower()):
                fp = raw
        if fp:
            fingerprints[fp] += 1

    def rule_key(rec: dict) -> str:
        name, fp = _rule_of(rec)
        if name:
            return name
        raw = _norm_field(rec, "rules")
        if FINGERPRINT_RE.fullmatch(raw.lower()):
            return "指纹:" + raw
        return MISSING

    if has_data:
        summary = {
            "has_data": True,
            "decisions": len(decisions),
            "allow": sum(1 for r in decisions if _decision(r) == "allow"),
            "deny": len(denies),
            "deny_rate": _deny_rate(len(denies), len(decisions)),
        }
        by_mode = _group(decisions, lambda r: _norm_field(r, "mode") or MISSING)
        by_adapter = _group(decisions, lambda r: _norm_field(r, "adapter") or MISSING)
        by_rule = _group(decisions, rule_key)
        candidates = scan_readonly_candidates(denies)
        retry = retry_after_deny(decisions)
    else:
        summary = {"has_data": False, "decisions": None, "allow": None, "deny": None,
                   "deny_rate": None}
        by_mode = {}
        by_adapter = {}
        by_rule = {}
        candidates = {
            "note": "无有效 feedback 事件，未扫描只读命令误拒候选（数据缺口）。",
            "count": None,
            "denies_without_command": None,
            "denies_skipped_write_shape": None,
            "items": [],
        }
        retry = {
            "status": "数据缺口",
            "deny_events": None,
            "deny_events_with_session": None,
            "deny_events_without_session": None,
            "session_coverage": None,
            "sessions_with_deny": None,
            "sessions_with_subsequent_decision": None,
            "subsequent_events_after_first_deny": None,
            "subsequent_allow": None,
            "subsequent_deny": None,
            "subsequent_allow_mode_changed": None,
            "subsequent_allow_same_mode": None,
            "subsequent_allow_auth_sources": None,
            "note": "无有效 feedback 事件，无法统计 deny 后重试（数据缺口，非 0）。",
        }

    report = {
        "version": 1,
        "events_dir": str(events_dir),
        "events_dir_explicit": bool(explicit_dir),
        "files": events_raw["files"],
        "summary": summary,
        "other_kind_counts": dict(sorted(other_kinds.items(), key=lambda kv: (-kv[1], kv[0]))),
        "by_mode": by_mode,
        "by_adapter": by_adapter,
        "by_rule": by_rule,
        "rules_fingerprints": dict(sorted(fingerprints.items(), key=lambda kv: (-kv[1], kv[0]))),
        "readonly_deny_candidates": candidates,
        "retry_after_deny": retry,
        "audit": audit_summary(audit_raw, decisions) if audit_raw else None,
        "data_gaps": {
            "files_found": files_found,
            "bad_lines": events_raw["bad_lines"],
            "unreadable_files": events_raw["unreadable_files"],
            "empty_files": events_raw["empty_files"],
            **missing,
            "denies_without_command": (candidates.get("denies_without_command")
                                       if has_data else None),
            "notes": gap_notes,
        },
    }
    return report


def _table(headers: list, rows: list) -> list:
    """生成 Markdown 表格行。"""
    lines = ["| " + " | ".join(headers) + " |",
             "|" + "|".join(["---"] * len(headers)) + "|"]
    for row in rows:
        lines.append("| " + " | ".join(str(c) for c in row) + " |")
    return lines


def render_markdown(report: dict) -> str:
    """把报告渲染为中文 Markdown。"""
    s = report["summary"]
    lines = ["# 摩擦指标报告（只读聚合）", ""]
    lines.append("- 事件目录：`%s`%s" % (report["events_dir"],
                                     "" if report["events_dir_explicit"] else "（默认）"))
    lines.append("- 事件文件：%d 个%s；坏行：%d" % (
        len(report["files"]), ("（" + "、".join(report["files"]) + "）") if report["files"] else "",
        report["data_gaps"]["bad_lines"]))
    lines.append("- 口径：只读统计 `decision=allow/deny` 的决策事件；拒绝率 = deny/(allow+deny)；"
                 "缺失字段在「数据缺口」单列，不可归属指标用 null/— 表示，不写假 0。")
    lines.append("")
    lines.append("## 汇总")
    lines.append("")
    if s["has_data"]:
        lines.extend(_table(["指标", "值"], [
            ["决策事件", s["decisions"]],
            ["allow", s["allow"]],
            ["deny", s["deny"]],
            ["拒绝率", _pct(s["deny_rate"])],
        ]))
    else:
        lines.append("**数据缺口**：无有效 feedback 事件，未计算决策与拒绝率（并非 0 拒绝）。")
    lines.append("")

    def _group_section(title: str, groups: dict, first_col: str, with_share: bool = False):
        lines.append("## " + title)
        lines.append("")
        if not groups:
            lines.append("—（无数据）")
            lines.append("")
            return
        headers = [first_col, "决策", "allow", "deny", "拒绝率"]
        rows = []
        total_deny = sum(v["deny"] for v in groups.values())
        for name, v in groups.items():
            row = [name, v["decisions"], v["allow"], v["deny"], _pct(v["deny_rate"])]
            if with_share:
                row.append(_pct(v["deny"] / total_deny) if total_deny else "—")
            rows.append(row)
        if with_share:
            headers.append("占拒绝比")
        lines.extend(_table(headers, rows))
        lines.append("")

    _group_section("按 mode 拒绝率", report["by_mode"], "mode")
    _group_section("按 adapter 拒绝率", report["by_adapter"], "adapter")
    _group_section("按 rule 拒绝计数（deny 为主；rule 缺失回退 rules，指纹单列）",
                   report["by_rule"], "rule", with_share=True)
    if report["rules_fingerprints"]:
        lines.append("规则指纹分布（决策事件计数）：")
        lines.extend("  - %s：%d" % (fp, n) for fp, n in report["rules_fingerprints"].items())
        lines.append("")

    cand = report["readonly_deny_candidates"]
    lines.append("## 只读命令误拒候选")
    lines.append("")
    lines.append("仅形态候选，不判定误拒：" + cand["note"])
    lines.append("")
    if cand["count"] is None:
        lines.append("—（数据缺口）")
    elif cand["count"] == 0:
        lines.append("无候选（deny 中未命中只读形态）。")
    else:
        lines.append("候选 **%d** 条（另有缺命令字段的 deny %d 条、命中只读形态但含写入特征被剔除 %d 条）：" % (
            cand["count"], cand["denies_without_command"] or 0, cand["denies_skipped_write_shape"] or 0))
        lines.append("")
        headers = ["时间", "会话", "规则", "模式", "命中形态", "原因/命令摘要"]
        rows = []
        for it in cand["items"]:
            rows.append([
                _cell(it["ts"] or "—"), _cell(it["session"] or "—"), _cell(it["rule"] or "—"),
                _cell(it["mode"] or "—"), _cell(",".join(it["matched_forms"])),
                _cell((it["reason"] + " ｜ " if it["reason"] else "") + (it["cmd"] or "—")),
            ])
        lines.extend(_table(headers, rows))
    lines.append("")

    r = report["retry_after_deny"]
    lines.append("## deny 后重试 / 授权后放行")
    lines.append("")
    lines.append("状态：%s；%s" % (r.get("status") or "—", r.get("note") or ""))
    lines.append("")
    if report["summary"]["has_data"]:
        lines.extend(_table(["指标", "值"], [
            ["deny 事件", r.get("deny_events")],
            ["有 session 的 deny", r.get("deny_events_with_session")],
            ["缺 session 的 deny", r.get("deny_events_without_session")],
            ["session 覆盖率", _pct(r.get("session_coverage"))],
            ["有 deny 的会话数", r.get("sessions_with_deny")],
            ["deny 后有后续决策的会话", r.get("sessions_with_subsequent_decision")],
            ["首次 deny 后后续决策事件", r.get("subsequent_events_after_first_deny")],
            ["其中后续 allow", r.get("subsequent_allow")],
            ["其中后续 deny", r.get("subsequent_deny")],
            ["后续 allow 模式切换（疑似授权后放行）", r.get("subsequent_allow_mode_changed")],
            ["后续 allow 同模式", r.get("subsequent_allow_same_mode")],
            ["后续 allow 的 auth_source", json.dumps(
                r.get("subsequent_allow_auth_sources"), ensure_ascii=False)],
        ]))
    else:
        lines.append("—（数据缺口，未计算）")
    lines.append("")

    lines.append("## 可选 audit 对照")
    lines.append("")
    a = report.get("audit")
    if not a:
        lines.append("未提供 `--audit`（不参与本次指标，属可选输入）。")
    else:
        lines.append("对照文件：%s；记录 %d 条，坏行 %d 条。" % (
            "、".join(a["files"]), a["records"], a["bad_lines"]))
        lines.append("")
        lines.extend(_table(["指标", "值"], [
            ["audit 决策分布", json.dumps(a["decision_counts"], ensure_ascii=False)],
            ["audit deny 按规则", json.dumps(a["denies_by_rule"], ensure_ascii=False)],
            ["audit 有 call 的记录", a["records_with_call"]],
            ["事件中有 call 的决策", a["feedback_events_with_call"]],
            ["audit deny call 数", a["audit_deny_calls"]],
            ["audit deny call 被事件命中", a["audit_deny_calls_matched_by_events"]],
            ["事件 deny call 被 audit 命中", a["feedback_deny_calls_matched_by_audit"]],
        ]))
        lines.append("")
        lines.append(a["note"])
    lines.append("")

    lines.append("## 数据缺口")
    lines.append("")
    gaps = report["data_gaps"]
    lines.append("- 事件文件 %d 个；坏行 %d；空文件 %d；不可读 %s" % (
        gaps["files_found"], gaps["bad_lines"], gaps["empty_files"],
        "、".join(gaps["unreadable_files"]) or "无"))
    lines.append("- 决策缺字段：mode %d｜adapter %d｜session %d｜deny 缺 rule %d｜deny 缺命令文本 %s" % (
        gaps["decisions_missing_mode"], gaps["decisions_missing_adapter"],
        gaps["decisions_missing_session"], gaps["denies_missing_rule"],
        "—" if gaps["denies_without_command"] is None else gaps["denies_without_command"]))
    if gaps["notes"]:
        lines.append("- 说明：")
        lines.extend("  - " + n for n in gaps["notes"])
    else:
        lines.append("- 说明：无")
    lines.append("")
    return "\n".join(lines)


def main(argv: list = None) -> int:
    """CLI 入口：解析参数、只读聚合、输出 Markdown 或 JSON。"""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(
        description="摩擦指标：只读聚合 feedback 事件流（可选 audit 对照）")
    parser.add_argument("--events-dir", type=Path, default=None,
                        help="含 events-YYYY-MM-DD.jsonl 的目录（默认仓库 .agov/state/feedback）")
    parser.add_argument("--audit", action="append", default=[],
                        help="可选 audit.jsonl 路径，可多次给出，仅只读对照")
    parser.add_argument("--json", action="store_true", help="输出 JSON（字段稳定）而非 Markdown")
    args = parser.parse_args(argv)

    explicit_dir = args.events_dir is not None
    events_dir = args.events_dir if explicit_dir else DEFAULT_EVENTS_DIR
    events_raw = None
    if explicit_dir:
        if not events_dir.exists() or not events_dir.is_dir():
            print("读取失败：--events-dir 不存在或不是目录：%s" % events_dir, file=sys.stderr)
            return 2
    try:
        if events_dir.is_dir():
            events_raw = load_feedback(events_dir)
        else:
            events_raw = {"files": [], "events": [], "bad_lines": 0,
                          "unreadable_files": [], "empty_files": 0}
        audit_raw = load_audit(args.audit) if args.audit else None
    except FrictionInputError as exc:
        print("读取失败：%s" % exc, file=sys.stderr)
        return 2
    except OSError as exc:
        print("读取失败：%s" % exc, file=sys.stderr)
        return 2

    report = build_report(events_dir.resolve(), explicit_dir, events_raw, audit_raw)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(render_markdown(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
