"""Codex 的只读宿主事件适配与证据归并。"""
from __future__ import annotations

import argparse
import json
import sys

import _common as C


PROBES = ("PermissionRequest", "PostToolUse", "SubagentStart", "SessionStart")


def observation(event, phase):
    metadata = C.event_metadata(event, phase)
    row = {"tool": event.get("tool_name") or "", "rules": C.rules_rev(), "host": True,
           "session": C.sha12(event["session_id"]) if C.event_id(event, "session_id") else "",
           "runtime": metadata}
    if phase == "PermissionRequest":
        metadata["approval"] = "requested"
        result = event.get("approval") or event.get("decision") or event.get("approved")
        if isinstance(result, bool):
            metadata["approval_result"] = "approved" if result else "denied"
            metadata["approval_len"] = len(metadata["approval_result"])
        elif isinstance(result, str) and result.strip():
            raw = result.strip()
            metadata["approval_result"] = raw[:C.limit("approval_result_max")]
            metadata["approval_len"] = len(raw)
        else:
            metadata["approval_result"] = None
            metadata["approval_len"] = None
    if phase == "PostToolUse":
        result = event.get("tool_response")
        code = result.get("exit_code") if isinstance(result, dict) else None
        metadata["execution"] = "reported" if "tool_response" in event else None
        metadata["exit_code"] = code if type(code) is int else None
    return row


def diagnostics(records):
    """同一调用可靠关联。无调用标识的事件仍可观察。"""
    calls, unlinked = {}, []
    for record in records:
        meta = record.get("runtime")
        if not isinstance(meta, dict) or meta.get("version") != 1:
            unlinked.append({"phase": "legacy", "rule": record.get("decision")})
            continue
        entry = {"phase": meta.get("phase"), "tool": record.get("tool"),
                 "adapter": meta.get("adapter"), "python": meta.get("python"),
                 "state_source": meta.get("state_source"),
                 "permission_mode": meta.get("permission_mode"), "at": record.get("ts")}
        call = meta.get("call")
        slot = calls.setdefault(call, {"id": call, "policy": None, "approval": None,
                                      "execution": None, "observations": []}) if call else None
        if slot is not None:
            slot["observations"].append(entry)
        else:
            unlinked.append({**entry, "rule": record.get("decision"), "approval": meta.get("approval")})
        if slot is not None and meta.get("phase") == "policy":
            observed = {key: record.get(key) for key in ("decision", "rule")}
            if slot["policy"] is not None and slot["policy"] != observed:
                slot["policy"] = {"decision": "conflict", "rule": None}
            else:
                slot["policy"] = observed
        if slot is not None and meta.get("phase") == "PostToolUse":
            slot["execution"] = {"observation": meta.get("execution"), "exit_code": meta.get("exit_code")}
        if slot is not None and meta.get("approval"):
            slot["approval"] = {"request": meta["approval"],
                                "result": meta.get("approval_result")}
    return {"calls": list(calls.values()), "unlinked": unlinked}


def main() -> int:
    parser = argparse.ArgumentParser(description="记录 Codex 宿主观察")
    parser.add_argument("event", choices=PROBES)
    args = parser.parse_args()
    C.hook_begin("host_runtime")
    try:
        event = C.read_event()
        C.hook_bind("host_runtime", event)
        if not C.codex_active() or C.event_id(event, "hook_event_name") != args.event:
            return 0
        if args.event == "SessionStart" and event.get("source") != "compact":
            return 0
        row = observation(event, args.event)
        try:
            failure = C.audit(row)
        except (OSError, ValueError) as exc:
            failure = "宿主观察状态不可用（%s）" % type(exc).__name__
        meta = row.get("runtime") or {}
        C.feedback_write("observe", adapter=meta.get("adapter"), phase=args.event,
                         tool=row.get("tool"), call=meta.get("call"),
                         session=row.get("session") or None, rules=row.get("rules"),
                         approval=meta.get("approval"), approval_result=meta.get("approval_result"),
                         approval_len=meta.get("approval_len"),
                         execution=meta.get("execution"), exit_code=meta.get("exit_code"))
        output = {"systemMessage": failure} if failure else {}
        if args.event in ("SubagentStart", "SessionStart"):
            import mode
            summary = "工作区只读摘要。权限由当前轮的规则和宿主决定。"
            brief = mode._brief_summary()
            triggers = mode._trigger_summary()
            if brief or triggers:
                summary += "\n" + "\n".join(filter(None, (brief, triggers)))
            output["hookSpecificOutput"] = {"hookEventName": args.event, "additionalContext": summary}
        if output:
            print(json.dumps(output, ensure_ascii=False))
        return 0
    finally:
        C.hook_end("host_runtime")


if __name__ == "__main__":
    sys.exit(main())
