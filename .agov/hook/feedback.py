"""自反馈事件流：本地静默记录使用数据，供只读聚合与导出分析。

事件写入由 `_common.feedback_write` 完成（判定热路径不 import 本模块），
文件位于 `<state_dir>/feedback/events-YYYY-MM-DD.jsonl`，默认记录脱敏摘要与用户消息上下文
（`feedback_capture_prompt` 可关）；默认开启，可在 `config.json` 用 `feedback_enabled: false` 关闭。

用法：
  python .agov/hook/feedback.py summary [--since YYYY-MM-DD[THH:MM]] [--json]
  python .agov/hook/feedback.py status
  python .agov/hook/feedback.py export --out <文件> [--include-cmd] [--include-context]
  python .agov/hook/feedback.py denies [--since ...] [--group] [--json]

summary/status 为只读；export 写文件，plan 下需 build 或人工终端执行。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from collections import defaultdict
from pathlib import Path

import _common as C

SCHEMA_VERSION = 2


def event_files() -> list:
    base = C.state_dir(create=False) / C.FEEDBACK_DIR
    if not base.is_dir():
        return []
    return sorted(base.glob("events-*.jsonl"))


def load_events(since: str = "") -> list:
    out = []
    for path in event_files():
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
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
            out.append(rec)
    return out


def audit_snapshot() -> dict:
    """读取全部审计代（archive + audit.1 + audit.jsonl）：是否读到、最早 ts、调用标识与宿主审计时间。"""
    calls, host_times, times = set(), [], []
    found = False
    files = []
    sd = C.state_dir(create=False)
    paths = list(sd.glob("audit-*.jsonl")) + [sd / "audit.1.jsonl", sd / C.AUDIT_NAME]
    seen_lines = set()
    for path in paths:
        if not path.is_file():
            continue
        found = True
        files.append(path.name)
        try:
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                if not line.strip() or line in seen_lines:
                    continue
                seen_lines.add(line)
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                if not isinstance(rec, dict):
                    continue
                ts = str(rec.get("ts") or "")
                if ts:
                    times.append(ts)
                if rec.get("host") is True and ts:
                    host_times.append(ts)
                meta = rec.get("runtime")
                if isinstance(meta, dict) and meta.get("call"):
                    calls.add(meta["call"])
        except OSError:
            continue
    return {"has_audit": found, "start": min(times) if times else "",
            "calls": calls, "host_times": host_times, "files": files}


def diagnose(events: list, audit: dict = None) -> dict:
    """按四类原因归因：未触发、工具未覆盖、记录丢失、过期未核对、宿主异常。

    lost 只统计 audit 全代窗口内（ts >= 最早 audit 时间）仍查不到对应 call 的事件；
    窗口外或无法核对（无 audit 文件/无有效 ts）记入 expired，并按天/规则指纹给出滚动摘要。
    缺 call 字段的 policy 事件（宿主未给 tool_use_id 等）只记缺口，不计丢失/过期。
    """
    prompts = [e for e in events if e.get("kind") == "prompt"]
    policies = [e for e in events if e.get("kind") == "policy"]
    observes = [e for e in events if e.get("kind") == "observe"]
    errors = [e for e in events if e.get("kind") == "error"]
    snap = audit if isinstance(audit, dict) else audit_snapshot()
    out = {"untriggered": 0, "uncovered": [], "lost": 0, "expired": 0,
           "host_errors": [], "expired_by_day": {}, "expired_by_rules": {},
           "expired_reasons": {}, "policy_missing_call": 0}
    latest_prompt = max((str(e.get("ts") or "") for e in prompts), default="")
    if (prompts and not policies and latest_prompt and snap.get("has_audit")
            and any(t > latest_prompt for t in snap.get("host_times") or [])):
        out["untriggered"] = 1
    policy_calls = {e.get("call") for e in policies if e.get("call")}
    out["policy_missing_call"] = sum(1 for e in policies if not e.get("call"))
    for obs in observes:
        if (obs.get("phase") == "PostToolUse" and obs.get("call")
                and obs.get("call") not in policy_calls):
            out["uncovered"].append({"tool": obs.get("tool"), "call": obs.get("call")})
    call_info = {}
    for e in policies:
        call = e.get("call")
        if call:
            ts = str(e.get("ts") or "")
            prev = call_info.get(call)
            if prev is None or ts > prev[0]:
                call_info[call] = (ts, e.get("rules") or "(无指纹)")
    if call_info:
        known = snap.get("calls") or set()
        start = str(snap.get("start") or "")
        if not snap.get("has_audit") or not start:
            reason = "no_audit" if not snap.get("has_audit") else "no_audit_window_start"
            for call, (ts, rev) in call_info.items():
                if call in known:
                    continue
                out["expired"] += 1
                out["expired_reasons"][reason] = out["expired_reasons"].get(reason, 0) + 1
                day = ts[:10] or "(无时间)"
                out["expired_by_day"][day] = out["expired_by_day"].get(day, 0) + 1
                out["expired_by_rules"][rev] = out["expired_by_rules"].get(rev, 0) + 1
        else:
            for call, (ts, rev) in call_info.items():
                if call in known:
                    continue
                if ts and ts >= start:
                    out["lost"] += 1
                else:
                    out["expired"] += 1
                    reason = "before_audit_window" if ts else "missing_ts"
                    out["expired_reasons"][reason] = out["expired_reasons"].get(reason, 0) + 1
                    day = ts[:10] or "(无时间)"
                    out["expired_by_day"][day] = out["expired_by_day"].get(day, 0) + 1
                    out["expired_by_rules"][rev] = out["expired_by_rules"].get(rev, 0) + 1
    out["host_errors"] = [{"ts": e.get("ts"), "kind": e.get("kind"),
                           "detail": e.get("detail")} for e in errors][-10:]
    return out


def _hook_timing(events: list) -> dict:
    """汇总 hook 开始/完成/耗时，暴露 30s 超时（缺字段的旧事件忽略，不误报）。"""
    try:
        timeout_ms = C.limit("hook_timeout_ms")
    except Exception:
        timeout_ms = 30000
    starts, finishes = {}, {}
    durations = []
    over = 0
    missing = 0
    for e in events:
        if e.get("kind") != "hook":
            continue
        hid = e.get("hook_id")
        phase = e.get("hook_phase")
        if not hid or not phase:
            missing += 1
            continue
        if phase == "start":
            starts[hid] = e
        elif phase == "finish":
            finishes[hid] = e
            ms = e.get("hook_elapsed_ms")
            if isinstance(ms, (int, float)) and not isinstance(ms, bool):
                durations.append(float(ms))
                limit_ms = e.get("hook_timeout_ms") if isinstance(e.get("hook_timeout_ms"), (int, float)) \
                    else timeout_ms
                if ms >= limit_ms:
                    over += 1
    unfinished = [starts[k] for k in starts if k not in finishes]
    durations_sorted = sorted(durations)
    return {
        "starts": len(starts),
        "finishes": len(finishes),
        "unfinished": len(unfinished),
        "unfinished_samples": [
            {"hook": e.get("hook"), "hook_id": e.get("hook_id"),
             "hook_started_at": e.get("hook_started_at"),
             "session": e.get("session")} for e in unfinished[-5:]],
        "over_timeout": over,
        "timeout_ms": timeout_ms,
        "max_ms": int(durations_sorted[-1]) if durations_sorted else 0,
        "avg_ms": round(sum(durations_sorted) / len(durations_sorted), 1) if durations_sorted else 0,
        "missing_fields": missing,
    }


def aggregate(events: list) -> dict:
    by_kind = defaultdict(int)
    prompts_by_mode = defaultdict(int)
    prompts_by_rule = defaultdict(int)
    policy_by_decision = defaultdict(int)
    policy_by_rule = defaultdict(int)
    tools = defaultdict(int)
    calls_by_session = defaultdict(int)
    hosts = defaultdict(int)
    by_day = defaultdict(int)
    by_day_rules = defaultdict(lambda: defaultdict(int))
    prompt_triggers = {"total": 0, "injected": 0, "not_injected": 0,
                       "unknown": 0, "len_total": 0, "len_max": 0}
    for e in events:
        kind = e.get("kind") or "unknown"
        by_kind[kind] += 1
        day = str(e.get("ts") or "")[:10] or "(无时间)"
        by_day[day] += 1
        if e.get("adapter"):
            hosts[e.get("adapter")] += 1
        if kind == "prompt":
            prompts_by_mode[e.get("mode") or "unknown"] += 1
            prompts_by_rule[e.get("rule") or "unknown"] += 1
            prompt_triggers["total"] += 1
            injected = e.get("triggers_injected")
            if injected is True:
                prompt_triggers["injected"] += 1
            elif injected is False:
                prompt_triggers["not_injected"] += 1
            else:
                prompt_triggers["unknown"] += 1
            tlen = e.get("triggers_len")
            if isinstance(tlen, int) and not isinstance(tlen, bool) and tlen >= 0:
                prompt_triggers["len_total"] += tlen
                prompt_triggers["len_max"] = max(prompt_triggers["len_max"], tlen)
        elif kind == "policy":
            policy_by_decision[e.get("decision") or "unknown"] += 1
            if e.get("decision") in ("deny", "error"):
                policy_by_rule[e.get("rule") or "(无规则名)"] += 1
            if e.get("tool"):
                tools[e.get("tool")] += 1
            if e.get("session"):
                calls_by_session[e.get("session")] += 1
        if kind in ("policy", "prompt"):
            rev = e.get("rules") or e.get("policy_rules") or "(无指纹)"
            by_day_rules[day][rev] += 1
    counts = sorted(calls_by_session.values())
    dist = {"1": 0, "2-5": 0, "6-10": 0, "11-20": 0, "21+": 0}
    for n in counts:
        if n <= 1:
            dist["1"] += 1
        elif n <= 5:
            dist["2-5"] += 1
        elif n <= 10:
            dist["6-10"] += 1
        elif n <= 20:
            dist["11-20"] += 1
        else:
            dist["21+"] += 1
    return {
        "schema": SCHEMA_VERSION,
        "events": len(events),
        "by_kind": dict(by_kind),
        "prompts_by_mode": dict(prompts_by_mode),
        "prompts_by_rule": dict(prompts_by_rule),
        "policy_by_decision": dict(policy_by_decision),
        "denies_by_rule": dict(policy_by_rule),
        "tools": dict(tools),
        "hosts": dict(sorted(hosts.items())),
        "calls_by_session": dict(sorted(calls_by_session.items())),
        "call_counts": {
            "sessions": len(counts),
            "calls": sum(counts),
            "avg": round(sum(counts) / len(counts), 1) if counts else 0,
            "max": counts[-1] if counts else 0,
            "distribution": dist,
        },
        "by_day": dict(sorted(by_day.items())),
        "by_day_rules": {day: dict(sorted(revs.items()))
                         for day, revs in sorted(by_day_rules.items())},
        "prompt_triggers": prompt_triggers,
        "hook_timing": _hook_timing(events),
        "diagnosis": diagnose(events),
    }


def _since_arg(text: str):
    t = (text or "").strip().replace(" ", "T")
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d"):
        try:
            return time.strftime("%Y-%m-%dT%H:%M:%S", time.strptime(t, fmt))
        except ValueError:
            continue
    return None


def cmd_summary(args) -> int:
    since = ""
    if args.since:
        since = _since_arg(args.since)
        if not since:
            print("[feedback] --since 格式应为 YYYY-MM-DD 或 YYYY-MM-DDTHH:MM[:SS]", file=sys.stderr)
            return 2
    events = load_events(since)
    info = aggregate(events)
    if getattr(args, "json", False):
        print(json.dumps(info, ensure_ascii=False))
        return 0
    print("自反馈摘要：%d 条事件%s" % (
        info["events"], ("（自 %s）" % since) if since else ""))
    print("  按类型：%s" % (json.dumps(info["by_kind"], ensure_ascii=False) if info["by_kind"] else "无"))
    if info.get("hosts"):
        print("  宿主：%s" % json.dumps(info["hosts"], ensure_ascii=False))
    if info["prompts_by_mode"]:
        print("  消息判定：%s" % json.dumps(info["prompts_by_mode"], ensure_ascii=False))
    if info["prompts_by_rule"]:
        print("  判定原因：%s" % json.dumps(info["prompts_by_rule"], ensure_ascii=False))
    if info["policy_by_decision"]:
        print("  工具判定：%s" % json.dumps(info["policy_by_decision"], ensure_ascii=False))
    if info["denies_by_rule"]:
        print("  拒绝规则：%s" % json.dumps(info["denies_by_rule"], ensure_ascii=False))
    if info["tools"]:
        print("  工具调用：%s" % json.dumps(info["tools"], ensure_ascii=False))
    cc = info.get("call_counts") or {}
    if cc.get("sessions"):
        print("  会话调用：%d 个会话 / %d 次调用，均值 %.1f，最大 %d；分布 %s" % (
            cc["sessions"], cc["calls"], cc["avg"], cc["max"],
            json.dumps(cc["distribution"], ensure_ascii=False)))
    diag = info["diagnosis"]
    print("  诊断：未触发=%d 工具未覆盖=%d 记录丢失=%d 过期未核对=%d 宿主异常=%d" % (
        diag["untriggered"], len(diag["uncovered"]), diag["lost"],
        diag.get("expired", 0), len(diag["host_errors"])))
    pt = info.get("prompt_triggers") or {}
    if pt.get("total"):
        print("  触发摘要注入：注入=%d 未注入=%d 未知=%d，长度合计=%d 最大=%d" % (
            pt.get("injected", 0), pt.get("not_injected", 0),
            pt.get("unknown", 0), pt.get("len_total", 0), pt.get("len_max", 0)))
    ht = info.get("hook_timing") or {}
    if ht.get("starts") or ht.get("finishes"):
        print("  hook 耗时：开始=%d 完成=%d 未完成=%d 最大=%dms 超时(%dms)=%d" % (
            ht.get("starts", 0), ht.get("finishes", 0), ht.get("unfinished", 0),
            ht.get("max_ms", 0), ht.get("timeout_ms", 30000), ht.get("over_timeout", 0)))
    if diag["uncovered"]:
        print("    未覆盖：%s" % json.dumps(diag["uncovered"][-5:], ensure_ascii=False))
    if diag["host_errors"]:
        print("    宿主异常：%s" % json.dumps(diag["host_errors"][-3:], ensure_ascii=False))
    if diag.get("expired_by_day"):
        print("    过期未核对按天：%s" % json.dumps(diag["expired_by_day"], ensure_ascii=False))
    if diag.get("expired_by_rules"):
        print("    过期未核对按规则指纹：%s" % json.dumps(
            diag["expired_by_rules"], ensure_ascii=False))
    if diag.get("expired_reasons"):
        print("    过期原因：%s" % json.dumps(diag["expired_reasons"], ensure_ascii=False))
    if diag.get("policy_missing_call"):
        print("    字段缺口：%d 条 policy 无 call（宿主未提供 session_id/tool_use_id 等；不计丢失）"
              % diag["policy_missing_call"])
    if diag["untriggered"]:
        print("    提示：有消息判定与宿主审计但无工具判定，检查 feedback 写入/版本")
    elif info["by_kind"].get("prompt") and not info["by_kind"].get("policy"):
        print("    提示：未观测到工具判定（若本轮未调用工具属正常；若确实调用了工具，再检查 /hooks 信任、hook 命令与脚本路径）")
    if diag["lost"]:
        print("    提示：有工具判定但 audit 无对应调用，检查审计轮转/写入失败")
    if diag.get("expired"):
        print("    提示：%d 条早于 audit 保留窗口或无法核对，已记过期未核对（不计丢失）" % diag["expired"])
    return 0


def audit_summary() -> dict:
    """只读汇总全部审计代（含归档）与滚动摘要；源缺失时明确标记。"""
    sd = C.state_dir(create=False)
    paths = sorted(sd.glob("audit-*.jsonl")) + [sd / "audit.1.jsonl", sd / C.AUDIT_NAME]
    seen, decisions = set(), defaultdict(int)
    by_rule, by_rules, by_day = defaultdict(int), defaultdict(int), defaultdict(int)
    by_day_rules = defaultdict(lambda: defaultdict(int))
    by_rules_rule = defaultdict(int)
    files, total = [], 0
    for path in paths:
        if not path.is_file():
            continue
        files.append(path.name)
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            if not line.strip() or line in seen:
                continue
            seen.add(line)
            try:
                rec = json.loads(line)
            except Exception:
                continue
            if not isinstance(rec, dict):
                continue
            total += 1
            d = rec.get("decision") or "unknown"
            decisions[d] += 1
            rev = rec.get("rules") or "(无指纹/旧规则层)"
            day = str(rec.get("ts") or "")[:10] or "(无时间)"
            by_rules[rev] += 1
            by_day[day] += 1
            by_day_rules[day][rev] += 1
            if d in ("deny", "error"):
                rule = rec.get("rule") or "(无规则名)"
                by_rule[rule] += 1
                by_rules_rule[(rev, rule)] += 1
    return {
        "available": bool(files),
        "files": files,
        "total": total,
        "allow": decisions.get("allow", 0),
        "deny": decisions.get("deny", 0),
        "error": decisions.get("error", 0),
        "by_rule": dict(sorted(by_rule.items(), key=lambda kv: (-kv[1], kv[0]))),
        "by_rules": dict(sorted(by_rules.items(), key=lambda kv: (-kv[1], kv[0]))),
        "by_day": dict(sorted(by_day.items())),
        "by_day_rules": {day: dict(sorted(revs.items()))
                         for day, revs in sorted(by_day_rules.items())},
        "by_rules_rule": [
            {"rules": rev, "rule": rule, "count": n}
            for (rev, rule), n in sorted(by_rules_rule.items(),
                                         key=lambda kv: (-kv[1], kv[0][0], kv[0][1]))],
        "rollup": C.audit_rollup(sd),
    }


def cmd_report(args) -> int:
    """只读输出 M-001 反馈数据底稿（Markdown），合并 audit + feedback 底稿并标注缺失源。"""
    since = ""
    if args.since:
        since = _since_arg(args.since)
        if not since:
            print("[feedback] --since 格式应为 YYYY-MM-DD 或 YYYY-MM-DDTHH:MM[:SS]",
                  file=sys.stderr)
            return 2
    events = load_events(since)
    info = aggregate(events)
    audit = audit_summary()
    feedback_files = [p.name for p in event_files()]
    missing = []
    if not feedback_files:
        missing.append("feedback 事件文件缺失")
    if not audit["available"]:
        missing.append("audit 审计文件缺失")
    sources = {"feedback": {"available": bool(feedback_files), "files": feedback_files},
               "audit": {"available": audit["available"], "files": audit["files"]},
               "missing": missing}
    if getattr(args, "json", False):
        print(json.dumps({"schema": SCHEMA_VERSION, "since": since, "summary": info,
                          "audit": audit, "sources": sources}, ensure_ascii=False))
        return 0
    print("# 使用反馈数据底稿（自动生成，只读）")
    print("")
    print("- 时间窗：%s" % (("自 %s" % since) if since else "全部"))
    print("- 数据源：反馈 %d 个文件；审计 %d 个文件；缺失源：%s" % (
        len(feedback_files), len(audit["files"]),
        "、".join(missing) if missing else "无"))
    print("- 事件数：%d" % info["events"])
    print("- 按类型：`%s`" % json.dumps(info["by_kind"], ensure_ascii=False))
    if info.get("hosts"):
        print("- 宿主：`%s`" % json.dumps(info["hosts"], ensure_ascii=False))
    if info["prompts_by_mode"]:
        print("- 消息判定：`%s`" % json.dumps(info["prompts_by_mode"], ensure_ascii=False))
    if info["prompts_by_rule"]:
        print("- 判定原因：`%s`" % json.dumps(info["prompts_by_rule"], ensure_ascii=False))
    if info["policy_by_decision"]:
        print("- 工具判定：`%s`" % json.dumps(info["policy_by_decision"], ensure_ascii=False))
    if info["denies_by_rule"]:
        print("- 拒绝规则：`%s`" % json.dumps(info["denies_by_rule"], ensure_ascii=False))
    if info["tools"]:
        print("- 工具调用：`%s`" % json.dumps(info["tools"], ensure_ascii=False))
    cc = info.get("call_counts") or {}
    if cc.get("sessions"):
        print("- 会话调用：%d 个会话 / %d 次调用，均值 %.1f，最大 %d；分布 `%s`" % (
            cc["sessions"], cc["calls"], cc["avg"], cc["max"],
            json.dumps(cc["distribution"], ensure_ascii=False)))
    pt = info.get("prompt_triggers") or {}
    if pt.get("total"):
        print("- 触发摘要注入：注入 %d / 未注入 %d / 未知 %d，长度合计 %d 最大 %d" % (
            pt.get("injected", 0), pt.get("not_injected", 0), pt.get("unknown", 0),
            pt.get("len_total", 0), pt.get("len_max", 0)))
    ht = info.get("hook_timing") or {}
    if ht.get("starts") or ht.get("finishes"):
        print("- hook 耗时：开始 %d / 完成 %d / 未完成 %d，最大 %dms，超时 %d" % (
            ht.get("starts", 0), ht.get("finishes", 0), ht.get("unfinished", 0),
            ht.get("max_ms", 0), ht.get("over_timeout", 0)))
    diag = info["diagnosis"]
    print("- 诊断：未触发=%d 工具未覆盖=%d 记录丢失=%d 过期未核对=%d 宿主异常=%d" % (
        diag["untriggered"], len(diag["uncovered"]), diag["lost"],
        diag.get("expired", 0), len(diag["host_errors"])))
    if diag.get("expired_by_day"):
        print("- 过期未核对按天：`%s`" % json.dumps(
            diag["expired_by_day"], ensure_ascii=False))
    if diag.get("expired_by_rules"):
        print("- 过期未核对按规则指纹：`%s`" % json.dumps(
            diag["expired_by_rules"], ensure_ascii=False))
    print("- 滚动摘要（按天/规则指纹；反馈）：`%s`" % json.dumps(
        info.get("by_day_rules") or {}, ensure_ascii=False))
    print("")
    print("## 审计底稿（合并 audit）")
    print("- 审计记录：%d 条（放行 %d / 拒绝 %d / 异常 %d）" % (
        audit["total"], audit["allow"], audit["deny"], audit["error"]))
    if audit["by_rule"]:
        print("- 审计拒绝规则：`%s`" % json.dumps(audit["by_rule"], ensure_ascii=False))
    if audit["by_rules"]:
        print("- 审计规则指纹：`%s`" % json.dumps(audit["by_rules"], ensure_ascii=False))
    if audit["by_day"]:
        print("- 审计按天：`%s`" % json.dumps(audit["by_day"], ensure_ascii=False))
    if audit["by_day_rules"]:
        print("- 审计按天/规则指纹滚动摘要：`%s`" % json.dumps(
            audit["by_day_rules"], ensure_ascii=False))
    if audit.get("rollup"):
        print("- 审计已轮转历史滚动摘要：`%s`" % json.dumps(
            audit["rollup"], ensure_ascii=False))
    print("")
    print("> 审计拒绝聚合与只读命令误拒候选另跑：")
    print("> `py -3 .agov/hook/doctor.py --stats --denies --group --since <时间窗>`")
    return 0


def cmd_status(_args) -> int:
    cfg = C.load_config()
    base = C.state_dir(create=False) / C.FEEDBACK_DIR
    files = event_files()
    total = 0
    for path in files:
        try:
            total += path.stat().st_size
        except OSError:
            pass
    print("反馈记录：%s" % ("开启" if cfg.get("feedback_enabled") is not False else "关闭"))
    print("  目录：%s（%s）" % (base, "存在" if base.is_dir() else "尚未创建"))
    print("  文件：%d 个，共 %d 字节" % (len(files), total))
    print("  保留：%s 天 / %s MB；命令摘要：%s；消息上下文：%s" % (
        cfg.get("feedback_retention_days"), cfg.get("feedback_max_mb"),
        "开启" if cfg.get("feedback_capture_cmd", True) else "关闭",
        "开启" if cfg.get("feedback_capture_prompt", True) else "关闭"))
    latest = ""
    for path in files:
        try:
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                if not line.strip():
                    continue
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                if isinstance(rec, dict) and str(rec.get("ts") or "") > latest:
                    latest = str(rec.get("ts") or "")
        except OSError:
            continue
    print("  最近事件：%s" % (latest or "无"))
    health = base / C.FEEDBACK_HEALTH_NAME
    if health.is_file():
        try:
            data = json.loads(health.read_text(encoding="utf-8"))
            print("  健康：写失败 %s 次，裁剪 %s 个文件/%s 字节，最近错误=%s" % (
                data.get("write_errors", 0), data.get("pruned_files", 0),
                data.get("pruned_bytes", 0), data.get("last_error") or "无"))
        except Exception:
            print("  健康：文件不可读")
    else:
        print("  健康：无写入失败/裁剪记录")
    return 0


def cmd_export(args) -> int:
    if not args.out:
        print("[feedback] export 需要 --out <文件>", file=sys.stderr)
        return 2
    since = ""
    if args.since:
        since = _since_arg(args.since)
        if not since:
            print("[feedback] --since 格式应为 YYYY-MM-DD 或 YYYY-MM-DDTHH:MM[:SS]", file=sys.stderr)
            return 2
    events = load_events(since)
    def _strip(rec):
        drop = {"cmd_digest", "cmd_full", "reason", "hint"}
        if not args.include_context:
            drop.add("prompt_text")
        return {k: v for k, v in rec.items() if k not in drop}
    if args.include_cmd:
        kept = [e if args.include_context else
                {k: v for k, v in e.items() if k != "prompt_text"} for e in events]
    else:
        kept = [_strip(e) for e in events]
    payload = {
        "schema": SCHEMA_VERSION,
        "exported_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "rules": C.rules_rev(),
        "summary": aggregate(events),
        "events": kept,
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print("已导出 %d 条事件到 %s" % (len(events), out))
    return 0


def _cmd_shape(cmd: str) -> str:
    """命令形态：跳过前导 cd/赋值后的首个动词（用于拒绝聚类）。"""
    text = (cmd or "").strip()
    if not text:
        return "(无命令)"
    parts = []
    try:
        import cmd_policy as P
        parts = [str(s).strip() for s in (P.split_segments(text) or []) if str(s).strip()]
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


def cmd_denies(args) -> int:
    """按规则/指纹/工具/原因/命令全文聚合拒绝事件，供误拒排查。"""
    since = ""
    if getattr(args, "since", ""):
        since = _since_arg(args.since)
        if not since:
            print("[feedback] --since 格式应为 YYYY-MM-DD 或 YYYY-MM-DDTHH:MM[:SS]",
                  file=sys.stderr)
            return 2
    events = load_events(since)
    den = [e for e in events if e.get("kind") == "policy"
           and e.get("decision") in ("deny", "error")]
    by_rule, by_fp, by_tool, by_reason = (defaultdict(int), defaultdict(int),
                                          defaultdict(int), defaultdict(int))
    by_shape, by_cmd_full, by_adapter, by_mode, by_day = (
        defaultdict(int), defaultdict(int), defaultdict(int), defaultdict(int),
        defaultdict(int))
    by_rules_rule = defaultdict(int)
    tracked = ("rule", "rules", "tool", "reason", "cmd_full", "cmd_digest",
               "session", "call")
    missing = {k: 0 for k in tracked}
    for e in den:
        rule = str(e.get("rule") or "")
        rev = str(e.get("rules") or "")
        tool = str(e.get("tool") or "")
        reason = str(e.get("reason") or e.get("rule") or "")
        by_rule[rule or "(无规则)"] += 1
        by_fp[rev or "(无指纹)"] += 1
        by_tool[tool or "(无工具)"] += 1
        by_reason[reason] += 1
        cmd = str(e.get("cmd_full") or e.get("cmd_digest") or "")
        by_shape[_cmd_shape(cmd)] += 1
        by_cmd_full[cmd or "(无命令)"] += 1
        by_adapter[str(e.get("adapter") or "(无宿主)")] += 1
        by_mode[str(e.get("mode") or "(无模式)")] += 1
        by_day[str(e.get("ts") or "")[:10] or "(无时间)"] += 1
        by_rules_rule[(rev or "(无指纹)", rule or "(无规则)")] += 1
        for k in tracked:
            v = e.get(k)
            if v is None or (isinstance(v, str) and not v.strip()):
                missing[k] += 1
    sorted_counts = lambda d: dict(sorted(d.items(), key=lambda kv: (-kv[1], str(kv[0]))))
    group = {
        "by_rule": sorted_counts(by_rule),
        "by_fingerprint": sorted_counts(by_fp),
        "by_tool": sorted_counts(by_tool),
        "by_reason": sorted_counts(by_reason),
        "by_cmd_shape": sorted_counts(by_shape),
        "by_cmd_full": sorted_counts(by_cmd_full),
        "by_adapter": sorted_counts(by_adapter),
        "by_mode": sorted_counts(by_mode),
        "by_day": dict(sorted(by_day.items())),
        "by_rules_rule": [
            {"rules": rev, "rule": rule, "count": n}
            for (rev, rule), n in sorted(
                by_rules_rule.items(), key=lambda kv: (-kv[1], kv[0][0], kv[0][1]))
        ],
        "missing_fields": {k: v for k, v in missing.items() if v},
        "missing_field_notes": (
            "缺失字段仅记缺口不猜测：Trae/pi 等缺 tool_use_id 时 call 为空属正常，不计丢失"
            if missing.get("call") or missing.get("reason") else ""),
    }
    summary = {
        "schema": SCHEMA_VERSION,
        "since": since,
        "events": len(events),
        "denies": len(den),
        "by_rule": group["by_rule"],
        "by_fingerprint": group["by_fingerprint"],
        "by_tool": group["by_tool"],
        "by_reason": group["by_reason"],
        "by_cmd_shape": group["by_cmd_shape"],
        "field_gaps": group["missing_fields"],
        "recent": [
            {k: e.get(k) for k in ("ts", "adapter", "session", "rules", "tool", "mode",
                                   "rule", "reason", "reason_len", "hint", "hint_len",
                                   "cmd_full", "cmd_digest", "cmd_len", "call")
             if e.get(k) is not None}
            for e in den[-30:]
        ],
    }
    if getattr(args, "group", False):
        summary["group"] = group
    if getattr(args, "json", False):
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0
    print("拒绝聚合：%d 条拒绝 / %d 条事件%s" % (
        summary["denies"], summary["events"], ("（自 %s）" % since) if since else ""))
    print("  按规则：%s" % json.dumps(summary["by_rule"], ensure_ascii=False))
    print("  按指纹：%s" % json.dumps(summary["by_fingerprint"], ensure_ascii=False))
    print("  按工具：%s" % json.dumps(summary["by_tool"], ensure_ascii=False))
    print("  按原因：%s" % json.dumps(summary["by_reason"], ensure_ascii=False))
    if getattr(args, "group", False):
        print("  按命令形态：%s" % json.dumps(group["by_cmd_shape"], ensure_ascii=False))
        print("  按规则×指纹：%s" % json.dumps(group["by_rules_rule"], ensure_ascii=False))
        print("  按宿主：%s" % json.dumps(group["by_adapter"], ensure_ascii=False))
        print("  按模式：%s" % json.dumps(group["by_mode"], ensure_ascii=False))
        print("  按天：%s" % json.dumps(group["by_day"], ensure_ascii=False))
        top_cmd = sorted(group["by_cmd_full"].items(), key=lambda kv: (-kv[1], kv[0]))[:10]
        for cmd, n in top_cmd:
            print("  命令 x%d：%s" % (n, str(cmd).replace("\n", " ")[:200]))
        if group["missing_fields"]:
            print("  字段缺口：%s" % json.dumps(group["missing_fields"], ensure_ascii=False))
            if group["missing_field_notes"]:
                print("    说明：%s" % group["missing_field_notes"])
    for e in summary["recent"][-15:]:
        cmd = e.get("cmd_full") or e.get("cmd_digest") or ""
        print("  %s | %s | %s | %s | %s" % (
            e.get("ts"), e.get("rules"), e.get("tool"), e.get("rule"),
            str(cmd).replace("\n", " ")[:160]))
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description="agent-governance 自反馈事件流", allow_abbrev=False)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("summary", help="只读聚合摘要与四类诊断")
    s.add_argument("--since", default="")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_summary)
    st = sub.add_parser("status", help="只读查看反馈记录状态")
    st.set_defaults(func=cmd_status)
    rp = sub.add_parser("report", help="只读输出 M-001 反馈数据底稿（Markdown）")
    rp.add_argument("--since", default="")
    rp.add_argument("--json", action="store_true")
    rp.set_defaults(func=cmd_report)
    e = sub.add_parser("export", help="导出事件（默认不含命令摘要/上下文）")
    e.add_argument("--out", required=True)
    e.add_argument("--since", default="")
    e.add_argument("--include-cmd", dest="include_cmd", action="store_true")
    e.add_argument("--include-context", dest="include_context", action="store_true")
    e.set_defaults(func=cmd_export)
    dn = sub.add_parser("denies", help="只读聚合拒绝事件")
    dn.add_argument("--since", default="")
    dn.add_argument("--group", action="store_true")
    dn.add_argument("--json", action="store_true")
    dn.set_defaults(func=cmd_denies)
    args = p.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
