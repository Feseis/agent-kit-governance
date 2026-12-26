#!/usr/bin/env python3
"""会话挂起账本：记录未落盘的遗留项、延后取舍、占位入口、已知限制、框架缺陷与被阻塞验证。

用法：
  python .agov/hook/pending.py add --kind proposed --text "..." [--text-file 文件]
      [--target ...] [--session ID] [--owner 归属] [--batch 批次]
  python .agov/hook/pending.py list [--json] [--all]
  python .agov/hook/pending.py resolve P-001 --ref T-005 [--session ID] [--takeover]
  python .agov/hook/pending.py drop P-001 --reason "..." [--session ID] [--takeover]

类型：proposed（plan 阶段待转正暂存，build 用 ai_doc.py promote-pending 转 T-xxx；旧 todo 兼容映射）、
deferred/placeholder/limit/defect/blocked-check。resolve 必须带非空 --ref。
归属：记录带 session_id/owner/batch；--session 缺省取环境变量 AGENT_GOVERNANCE_SESSION_ID，
owner 缺省取 AGENT_GOVERNANCE_OWNER 或回填 session_id，batch 缺省取 AGENT_GOVERNANCE_BATCH。
旧记录缺这些字段按空值兼容（可关闭）；已有 session_id 的记录只允许同会话关闭，
跨会话（含无会话调用）默认拒绝，确需接管时显式加 --takeover。
存储：状态目录下的 pending.jsonl（默认 <repo>/.git/agent-governance/，非 git 回落 .agov/state/）。
只追加事件，不改仓库、文档库或业务文件；plan 下只允许 add/list，resolve/drop 由 gate 限制在 build。
"""
from __future__ import annotations

import argparse
import errno
import json
import os
import re
import sys
import time
from contextlib import contextmanager

import _common as C

PENDING_NAME = "pending.jsonl"
KINDS = ("proposed", "deferred", "placeholder", "limit", "defect", "blocked-check")
KIND_ALIASES = {"todo": "proposed"}      # 旧调用兼容：todo 统一归为 plan 暂存 proposed
PENDING_LOCK_TIMEOUT = 5.0
MAX_OPEN = C.limit("pending_max_open")
MAX_TEXT = C.limit("pending_max_text")
MAX_TARGET = C.limit("pending_max_target")
SESSION_ENV = "AGENT_GOVERNANCE_SESSION_ID"
OWNER_ENV = "AGENT_GOVERNANCE_OWNER"
BATCH_ENV = "AGENT_GOVERNANCE_BATCH"
ID_RE = re.compile(r"^P-\d{3,}$")


def _clean(value, max_len: int, label: str, required: bool = True) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if required and not text:
        raise ValueError("%s 不能为空" % label)
    if len(text) > max_len:
        raise ValueError("%s 过长（实际 %d 字，上限 %d 字）" % (label, len(text), max_len))
    return text


def _meta(value, env_name: str) -> str:
    """归属元数据（会话/归属/批次）：显式参数优先，缺省读约定环境变量。"""
    raw = value if value is not None else os.environ.get(env_name, "")
    return re.sub(r"\s+", " ", str(raw or "")).strip()


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _os_detail(exc: OSError) -> str:
    bits = [type(exc).__name__]
    if getattr(exc, "errno", None) is not None:
        bits.append("errno=%s" % exc.errno)
    if getattr(exc, "winerror", None) is not None:
        bits.append("winerror=%s" % exc.winerror)
    return " ".join(bits)


def _try_lock(fh) -> None:
    """尝试对已打开的锁文件加非阻塞排他锁；失败抛 OSError。"""
    if os.name == "nt":
        import msvcrt
        fh.seek(0)
        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)


@contextmanager
def _writing():
    """同一账本的读改写共用内核锁。文件保留，进程退出会自动释放锁。

    分阶段报告：打开锁文件失败（权限/占用/只读目录）与加锁竞争超时给出不同提示，
    保留 errno/winerror 与锁路径，并明确是否值得重试。
    """
    lock = C.state_dir(create=True) / (PENDING_NAME + ".lock")
    fh = None
    for attempt in range(3):
        try:
            fh = lock.open("a+b")
            break
        except OSError as exc:
            if attempt < 2 and isinstance(exc, (BlockingIOError, PermissionError)):
                time.sleep(0.05)
                continue
            raise ValueError(
                "挂起账本锁文件无法打开（%s）：%s；多为状态目录权限/只读/杀软占用，"
                "重试通常无效，请人工检查或修复权限" % (_os_detail(exc), lock)) from exc
    try:
        deadline = time.monotonic() + PENDING_LOCK_TIMEOUT
        while True:
            try:
                _try_lock(fh)
                break
            except OSError as exc:
                eno = getattr(exc, "errno", None)
                win = getattr(exc, "winerror", None)
                contention = (isinstance(exc, BlockingIOError)
                              or eno in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK)
                              or win in (33, 36))
                if not contention:
                    raise ValueError(
                        "挂起账本加锁失败（%s）：%s；非锁竞争，请检查状态目录/文件系统，重试无效"
                        % (_os_detail(exc), lock)) from exc
                if time.monotonic() >= deadline:
                    raise ValueError(
                        "挂起账本被其他进程占用：等待 %.1fs 未获得文件锁（%s；%s）；"
                        "可能有并发 pending.py 写入，可稍后重试" % (
                            PENDING_LOCK_TIMEOUT, lock, _os_detail(exc))) from exc
                time.sleep(0.02)
        # 关闭文件释放锁，不删除锁文件，避免另一个写者拿到不同的锁。
        yield
    finally:
        fh.close()


def _load_events():
    path = C.state_dir(create=False) / PENDING_NAME
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return path, []
    events, seen = [], set()
    for n, line in enumerate(raw.split("\n"), 1):
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except ValueError as exc:
            raise ValueError("挂起账本第 %d 行损坏，请人工核对" % n) from exc
        if (not isinstance(rec, dict) or rec.get("ev") not in ("add", "resolve", "drop")
                or not ID_RE.fullmatch(str(rec.get("id", "")))):
            raise ValueError("挂起账本第 %d 行格式异常，请人工核对" % n)
        if rec["ev"] == "add":
            if rec["id"] in seen:
                raise ValueError("挂起账本第 %d 行重复编号 %s，请人工核对" % (n, rec["id"]))
            seen.add(rec["id"])
        events.append(rec)
    return path, events


def _fold(events: list):
    items, order = {}, []
    for ev in events:
        if ev.get("ev") == "add":
            pid = str(ev.get("id") or "")
            if not pid or pid in items:
                continue
            items[pid] = {
                "id": pid,
                "kind": KIND_ALIASES.get(str(ev.get("kind") or ""), str(ev.get("kind") or "")),
                "text": str(ev.get("text") or ""),
                "target": str(ev.get("target") or ""),
                "ts": str(ev.get("ts") or ""),
                "session_id": str(ev.get("session_id") or ""),
                "owner": str(ev.get("owner") or ""),
                "batch": str(ev.get("batch") or ""),
                "status": "open",
                "ref": "",
                "reason": "",
                "closed_by": "",
                "takeover": False,
            }
            order.append(pid)
        elif ev.get("ev") in ("resolve", "drop"):
            pid = str(ev.get("id") or "")
            item = items.get(pid)
            if not item or item["status"] != "open":
                continue
            item["status"] = "resolved" if ev.get("ev") == "resolve" else "dropped"
            item["ref"] = str(ev.get("ref") or "")
            item["reason"] = str(ev.get("reason") or "")
            item["closed_by"] = str(ev.get("session_id") or "")
            item["takeover"] = bool(ev.get("takeover"))
    return items, order


def list_items(include_closed: bool = False) -> list:
    _path, events = _load_events()
    items, order = _fold(events)
    out = []
    for pid in order:
        item = items[pid]
        if include_closed or item["status"] == "open":
            out.append(dict(item))
    return out


def open_items() -> list:
    return list_items(False)


def _append(rec: dict) -> None:
    path = C.state_dir(create=True) / PENDING_NAME
    with path.open("a+b") as fh:
        prefix = b""
        if fh.tell():
            fh.seek(-1, os.SEEK_END)
            if fh.read(1) != b"\n":
                prefix = b"\n"
        fh.write(prefix + json.dumps(rec, ensure_ascii=False).encode("utf-8") + b"\n")
        fh.flush()
        os.fsync(fh.fileno())


def _next_id(events: list) -> str:
    max_n = 0
    for ev in events:
        if ev.get("ev") == "add":
            m = re.match(r"^P-(\d+)$", str(ev.get("id") or ""))
            if m:
                max_n = max(max_n, int(m.group(1)))
    return "P-%03d" % (max_n + 1)


@_writing()
def add_item(kind: str, text: str, target: str = "", session_id: str = None,
             owner: str = None, batch: str = None) -> dict:
    kind = KIND_ALIASES.get(str(kind or "").strip(), str(kind or "").strip())
    if kind not in KINDS:
        raise ValueError("kind 必须是 %s 之一（旧 todo 兼容映射为 proposed）" % "/".join(KINDS))
    max_text = C.limit("pending_max_text")
    max_target = C.limit("pending_max_target")
    max_open = C.limit("pending_max_open")
    text = _clean(text, max_text, "text")
    target = _clean(target, max_target, "target", required=False)
    session_id = _meta(session_id, SESSION_ENV)
    owner = _meta(owner, OWNER_ENV) or session_id
    batch = _meta(batch, BATCH_ENV)
    _path, events = _load_events()
    items, _ = _fold(events)
    open_count = sum(i["status"] == "open" for i in items.values())
    if open_count >= max_open:
        raise ValueError("挂起项已达上限 %d（当前 %d），请先在 build 轮 drain" % (max_open, open_count))
    rec = {
        "ev": "add",
        "id": _next_id(events),
        "kind": kind,
        "text": text,
        "target": target,
        "ts": _now(),
        "session_id": session_id,
        "owner": owner,
        "batch": batch,
    }
    _append(rec)
    return {k: rec[k] for k in ("id", "kind", "text", "target", "ts",
                                "session_id", "owner", "batch")}


@_writing()
def _close(pid: str, ev: str, ref: str = "", reason: str = "",
           session_id: str = None, takeover: bool = False) -> dict:
    pid = str(pid or "").strip()
    caller = _meta(session_id, SESSION_ENV)
    _path, events = _load_events()
    items, _order = _fold(events)
    item = items.get(pid)
    if not item or item["status"] != "open":
        raise ValueError("未找到打开状态的挂起项：%s" % pid)
    owner_sid = str(item.get("session_id") or "")
    if owner_sid and owner_sid != caller and not takeover:
        raise ValueError(
            "挂起项 %s 归属会话 %s，当前会话 %s；跨会话关闭被拒绝，"
            "确认接管请显式加 --takeover（API 传 takeover=True）"
            % (pid, owner_sid, caller or "（无会话）"))
    rec = {"ev": ev, "id": pid, "ts": _now(), "session_id": caller}
    if takeover:
        rec["takeover"] = True
    if ev == "resolve":
        rec["ref"] = _clean(ref, 80, "ref（无引用请改用 drop --reason）")
    else:
        rec["reason"] = _clean(reason, C.limit("pending_max_text"), "reason")
    _append(rec)
    item = dict(item)
    item["status"] = "resolved" if ev == "resolve" else "dropped"
    item["ref"] = rec.get("ref", "")
    item["reason"] = rec.get("reason", "")
    item["closed_by"] = caller
    item["takeover"] = bool(takeover)
    return item


def resolve_item(pid: str, ref: str = "", session_id: str = None,
                 takeover: bool = False) -> dict:
    return _close(pid, "resolve", ref=ref, session_id=session_id, takeover=takeover)


def drop_item(pid: str, reason: str, session_id: str = None,
              takeover: bool = False) -> dict:
    return _close(pid, "drop", reason=reason, session_id=session_id, takeover=takeover)


PENDING_STALE_DAYS = 7


def summary(limit: int = 3, max_chars: int = 220) -> str:
    """给 mode.py 注入用的紧凑摘要：预算内无损列项，放不下才截短并报总数。

    顺序：全部全文（放得下）→ 全部「P-xxx[kind]」短标签（不丢编号）→ 前缀 + 等共 N 项。
    """
    items = open_items()
    if not items:
        return ""
    total = len(items)
    tail = "（完整：py -3 .agov/hook/pending.py list）"
    prefix = "挂起账本 %d 项：" % total

    def full_label(item):
        label = "%s[%s] %s" % (item["id"], item["kind"], item["text"])
        if item.get("target"):
            label += "→" + item["target"]
        return label

    full_body = "；".join(full_label(i) for i in items)
    if len(prefix + full_body + tail) <= max_chars:
        return prefix + full_body + tail
    target_max = max(1, C.limit("pending_max_target"))

    def compact_label(item):
        label = "%s[%s]" % (item["id"], item["kind"])
        if item.get("target"):
            target = item["target"]
            if len(target) > target_max:
                target = target[:target_max - 1] + "…"
            label += "→" + target
        return label

    compact = [compact_label(i) for i in items]
    compact_body = "、".join(compact)
    if len(prefix + compact_body + tail) <= max_chars:
        return prefix + compact_body + tail

    if total <= limit:
        parts, used = [], 0
        for item in items:
            label = full_label(item)
            if used + len(label) + 1 > max_chars:
                if not parts:
                    label = label[:max(20, max_chars - 20)] + "…"
                else:
                    break
            parts.append(label)
            used += len(label) + 1
        body = "；".join(parts)
        if len(parts) < total:
            body += "；等共 %d 项" % total
        return prefix + body + tail

    room = max(20, max_chars - len(prefix) - len(tail) - 8)
    parts, used = [], 0
    for label in compact:
        if used + len(label) + 1 > room:
            break
        parts.append(label)
        used += len(label) + 1
    body = "、".join(parts) if parts else compact[0][:room]
    if len(parts) < total:
        body += "…等共 %d 项" % total
    return prefix + body + tail


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="session open-items ledger",
                                allow_abbrev=False)
    sub = p.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("add", allow_abbrev=False)
    a.add_argument("--kind", required=True, choices=KINDS + tuple(KIND_ALIASES))
    a.add_argument("--text", default="")
    a.add_argument("--text-file", default="")
    a.add_argument("--target", default="")
    a.add_argument("--session", default=None,
                   help="登记会话（默认 AGENT_GOVERNANCE_SESSION_ID）")
    a.add_argument("--owner", default=None,
                   help="归属标识（默认 AGENT_GOVERNANCE_OWNER 或会话）")
    a.add_argument("--batch", default=None,
                   help="批次标识（默认 AGENT_GOVERNANCE_BATCH）")

    l = sub.add_parser("list", allow_abbrev=False)
    l.add_argument("--json", action="store_true")
    l.add_argument("--all", action="store_true")

    r = sub.add_parser("resolve", allow_abbrev=False)
    r.add_argument("id")
    r.add_argument("--ref", default="")
    r.add_argument("--session", default=None,
                   help="当前会话（默认 AGENT_GOVERNANCE_SESSION_ID）")
    r.add_argument("--takeover", action="store_true",
                   help="确认接管并关闭其他会话登记的挂起项")

    d = sub.add_parser("drop", allow_abbrev=False)
    d.add_argument("id")
    d.add_argument("--reason", required=True)
    d.add_argument("--session", default=None,
                   help="当前会话（默认 AGENT_GOVERNANCE_SESSION_ID）")
    d.add_argument("--takeover", action="store_true",
                   help="确认接管并放弃其他会话登记的挂起项")
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.cmd == "add":
            text = args.text
            if args.text_file:
                with open(args.text_file, encoding="utf-8", errors="replace") as fh:
                    text = fh.read()
            if not (text or "").strip():
                raise ValueError("add 需要非空 --text 或 --text-file")
            item = add_item(args.kind, text, args.target, session_id=args.session,
                            owner=args.owner, batch=args.batch)
            print("%s 已登记（%s）" % (item["id"], item["kind"]))
            return 0
        if args.cmd == "list":
            items = list_items(include_closed=bool(args.all))
            if args.json:
                print(json.dumps(items, ensure_ascii=False, indent=2))
                return 0
            if not items:
                print("挂起账本为空")
                return 0
            for item in items:
                extra = []
                if item.get("target"):
                    extra.append("目标：" + item["target"])
                if item.get("status") != "open":
                    extra.append("状态：" + item["status"])
                    if item.get("ref"):
                        extra.append("编号：" + item["ref"])
                    if item.get("reason"):
                        extra.append("原因：" + item["reason"])
                tail = "（%s）" % "；".join(extra) if extra else ""
                print("%s [%s] %s%s" % (item["id"], item["kind"], item["text"], tail))
            return 0
        if args.cmd == "resolve":
            item = resolve_item(args.id, args.ref, session_id=args.session,
                                takeover=args.takeover)
            print("%s 已关闭（ref=%s）" % (item["id"], item.get("ref") or "-"))
            return 0
        item = drop_item(args.id, args.reason, session_id=args.session,
                         takeover=args.takeover)
        print("%s 已放弃（%s）" % (item["id"], item.get("reason") or "-"))
        return 0
    except (OSError, ValueError) as exc:
        print("[pending] %s" % exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
