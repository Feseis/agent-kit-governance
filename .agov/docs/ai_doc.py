#!/usr/bin/env python3
"""结构化文档库。

DB 是工作真源，dump 是 git 可见层，backup 是灾备快照。
只用标准库：sqlite3 / argparse / json / pathlib。

常用：
  python .agov/docs/ai_doc.py new  --kind decision --title "标题"
  python .agov/docs/ai_doc.py get  D-001 [D-002 ...] [--format md|json|text] [--section 背景]
  python .agov/docs/ai_doc.py search 关键词 [--kind decision] [--status 生效]
  python .agov/docs/ai_doc.py check              # 结构校验，默认不执行 verify
  python .agov/docs/ai_doc.py check --doc D-001  # 单条收尾校验（编号/引用/状态/导出同步）
  python .agov/docs/ai_doc.py check --verify     # 同时执行 verify 命令（人工终端/CI）
  python .agov/docs/ai_doc.py --read-only check  # 只读：不建库、不写库、不执行 verify
  python .agov/docs/ai_doc.py --read-only brief  # 会话启动视图：待办/近期更新/入口
  python .agov/docs/ai_doc.py dump
  python .agov/docs/ai_doc.py export             # md 镜像 + docs.json + index.html 阅读层
  python .agov/docs/ai_doc.py sync [--quiet]     # 一次刷新 dump + export + 已启用的 .agov/view
  python .agov/docs/ai_doc.py remap-anchor --map 旧路径=新路径 [--dry-run]
  python .agov/docs/ai_doc.py new --kind decision --title "标题" --section-file 决策=body.md
  python .agov/docs/ai_doc.py edit D-001 --section 决策 --from-file -   # 从 stdin 读正文
  python .agov/docs/ai_doc.py edit D-001 --rename-section 旧名=新名 --delete-section 名称
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import shlex
import sqlite3
import subprocess
import sys
import tempfile
from collections import defaultdict
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path

try:
    from . import retrieval as R
    from . import status_model as SM
except ImportError:
    import retrieval as R
    import status_model as SM

ROOT = Path(__file__).resolve().parents[2]
DOCS = ROOT / ".agov" / "docs"
DB = DOCS / "docs.db"
DUMP = DOCS / "docs.dump.sql"
BACKUP_DIR = DOCS / "backup"

PREFIX = {"decision": "D", "todo": "T", "spec": "S",
          "manual": "M", "draft": "R", "archive": "A"}
KIND_BY_PREFIX = {v: k for k, v in PREFIX.items()}
STATUS = list(SM.STATUS_ORDER)
READINESS = list(SM.READINESS_ORDER)
LOCK_TIMEOUT = 15.0                 # 秒；写锁等待上限，超时给中文提示
TODO_WARN_ITEMS = 8                 # 待办过载告警：列表子项数阈值
TODO_WARN_CHARS = 1500              # 待办过载告警：正文总字数阈值
PATH_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_.\-/\\])([A-Za-z0-9_.\-]+(?:[\\/][A-Za-z0-9_.\-\u4e00-\u9fff]+)+[\\/]?)")
FENCED_BLOCK_RE = re.compile(r"```.*?```|~~~.*?~~~", re.S)
REQUIRED = {
    "decision": ["背景", "决策"],
    "todo": ["目标", "验收"],
    "spec": ["条目"],
    "manual": ["步骤"],
    "draft": [],
    "archive": [],
}
PLACEHOLDER = "（待补充）"

DOC_DDL = """
CREATE TABLE IF NOT EXISTS doc (
  id TEXT PRIMARY KEY,
  kind TEXT NOT NULL CHECK(kind IN ('decision','todo','spec','manual','draft','archive')),
  title TEXT NOT NULL,
  status TEXT NOT NULL CHECK(status IN ('生效','待办','已完成','搁置','已废弃','已删除')),
  seq INTEGER,
  created TEXT NOT NULL,
  updated TEXT NOT NULL,
  supersedes TEXT,
  deleted_at TEXT,
  anchor TEXT,
  verify TEXT,
  readiness TEXT
);
"""

DDL = DOC_DDL + """
CREATE TABLE IF NOT EXISTS section (
  doc_id TEXT NOT NULL, seq INTEGER NOT NULL, kind TEXT NOT NULL,
  heading TEXT, body TEXT NOT NULL, PRIMARY KEY(doc_id, seq)
);
CREATE TABLE IF NOT EXISTS link (
  from_id TEXT NOT NULL, to_id TEXT NOT NULL,
  rel TEXT NOT NULL CHECK(rel IN ('cites','supersedes','blocks','part_of','implements')),
  origin TEXT NOT NULL DEFAULT 'manual' CHECK(origin IN ('manual','mention')),
  PRIMARY KEY(from_id, to_id, rel)
);
CREATE TABLE IF NOT EXISTS rev (
  doc_id TEXT NOT NULL, rev INTEGER NOT NULL, ts TEXT NOT NULL,
  op TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(doc_id, rev)
);
CREATE TABLE IF NOT EXISTS check_result (
  run_at TEXT NOT NULL, rule TEXT NOT NULL, target TEXT,
  ok INTEGER NOT NULL, detail TEXT
);
"""

TABLES = ["doc", "section", "link", "rev"]   # check_result 是运行telemetry，不进 dump
RO_CMDS = {"search", "get", "list", "graph", "check", "brief", "remap-anchor"}   # --read-only 允许的子命令
EXPORT_INDEX = "00-索引.md"
VIEW_JSON = "docs.json"
VIEW_HTML = "index.html"
VIEW_SCHEMA_VERSION = 1
DATA_PLACEHOLDER = "__AGENT_DOCS_DATA_JSON__"
SEARCH_WEIGHTS = (14, 8, 4, 1)
SEARCH_ID_EXACT = 1000
SEARCH_SPEC = {
    "id_exact": SEARCH_ID_EXACT,
    "weights": {"id": SEARCH_WEIGHTS[0], "title": SEARCH_WEIGHTS[1],
                "headings": SEARCH_WEIGHTS[2], "body": SEARCH_WEIGHTS[3]},
    "partial": True,
}
PREVIEW_TEMPLATE = Path(__file__).resolve().parent / "preview_template.html"
PUBLISH_RECORD = ".snapshot.json"
DELIVERY_STAGES = {"preview": "已出样", "isolated": "已隔离保存", "saved": "正式已保存"}
COLUMNS = {
    "doc": ["id", "kind", "title", "status", "seq", "created", "updated", "supersedes",
            "deleted_at", "anchor", "verify", "readiness"],
    "section": ["doc_id", "seq", "kind", "heading", "body"],
    "link": ["from_id", "to_id", "rel", "origin"],
    "rev": ["doc_id", "rev", "ts", "op", "payload"],
    "check_result": ["run_at", "rule", "target", "ok", "detail"],
}


# ------------------------------------------------------------------ 基础

def today() -> str:
    return date.today().isoformat()


def is_date(value) -> bool:
    try:
        datetime.strptime(str(value), "%Y-%m-%d")
        return True
    except Exception:
        return False


def connect(read_only: bool = False) -> sqlite3.Connection:
    """read_only=True 时用 SQLite 的 mode=ro 打开：不建目录、不建库、不写 DDL。"""
    if read_only:
        if not DB.exists():
            raise FileNotFoundError(str(DB))
        conn = sqlite3.connect("%s?mode=ro" % DB.as_uri(), uri=True, timeout=LOCK_TIMEOUT)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=%d" % int(LOCK_TIMEOUT * 1000))
        return conn
    DOCS.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB, timeout=LOCK_TIMEOUT)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=%d" % int(LOCK_TIMEOUT * 1000))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(DDL)
    migrate(conn)
    return conn


def open_conn(args) -> sqlite3.Connection:
    """只读子命令一律走 mode=ro，不产生建库副作用；写命令才用可写连接。"""
    if bool(getattr(args, "read_only", False)):
        return connect(read_only=True)
    return connect(read_only=False)


def open_read_conn(args) -> sqlite3.Connection:
    conn = connect(read_only=True)
    conn.execute("BEGIN")
    return conn


def open_publish_conn() -> sqlite3.Connection:
    """用现有 DB 的写锁串行化发布，锁定后才读取输入，不触发迁移。"""
    conn = sqlite3.connect("%s?mode=rw" % DB.as_uri(), uri=True, timeout=LOCK_TIMEOUT)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=%d" % int(LOCK_TIMEOUT * 1000))
    return conn


def _no_db() -> int:
    print("数据库不存在：%s（先运行 ai_doc.py new 或 load）" % DB, file=sys.stderr)
    return 2


def locked_error(exc) -> str:
    """写锁冲突的统一中文提示；非锁错误返回空串由调用方原样处理。"""
    text = str(exc).lower()
    if "locked" in text or "busy" in text:
        return ("文档库正被其他进程占用（写锁等待 %g 秒超时）：请稍后重试，"
                "或检查是否有其他 agent 正在写 docs.db" % LOCK_TIMEOUT)
    return ""


def migrate(conn) -> None:
    """老库补列与状态模型迁移：不丢数据，可重复执行。"""
    conn.execute("BEGIN IMMEDIATE")
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(doc)")}
        for name in ("anchor", "verify", "readiness"):
            if name not in cols:
                conn.execute("ALTER TABLE doc ADD COLUMN %s TEXT" % name)
        if "origin" not in {r[1] for r in conn.execute("PRAGMA table_info(link)")}:
            conn.execute("ALTER TABLE link ADD COLUMN origin TEXT NOT NULL DEFAULT 'manual' "
                         "CHECK(origin IN ('manual','mention'))")
        row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='doc'").fetchone()
        if row and "已完成" not in (row[0] or ""):
            _rebuild_doc_table(conn)
        _migrate_statuses(conn)
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def _rebuild_doc_table(conn) -> None:
    """SQLite 无法直接改 CHECK：重命名旧表、按新 DDL 建表、拷贝数据、删旧表。"""
    conn.execute("ALTER TABLE doc RENAME TO doc_legacy")
    conn.execute(DOC_DDL.strip())
    columns = ",".join(COLUMNS["doc"])
    conn.execute("INSERT INTO doc(%s) SELECT %s FROM doc_legacy" % (columns, columns))
    conn.execute("DROP TABLE doc_legacy")


def _migrate_statuses(conn) -> None:
    """把旧模型里已完成待办借用的「生效」迁到「已完成」，并回填 deleted_at。"""
    migrated = rows(conn, "SELECT id FROM doc WHERE kind='todo' AND status='生效' ORDER BY id")
    for item in migrated:
        conn.execute("UPDATE doc SET status='已完成' WHERE id=?", (item["id"],))
        add_rev(conn, item["id"], "status", {"status": "已完成", "migrated_from": "生效"})
    conn.execute("UPDATE doc SET deleted_at=updated WHERE status='已删除' "
                 "AND (deleted_at IS NULL OR deleted_at='')")
    conn.execute("UPDATE doc SET deleted_at=NULL WHERE status!='已删除' AND deleted_at IS NOT NULL")


def rows(conn, sql, args=()) -> list:
    return [dict(r) for r in conn.execute(sql, args).fetchall()]


def one(conn, sql, args=()):
    r = conn.execute(sql, args).fetchone()
    return dict(r) if r else None


def document_records(conn):
    docs = {doc["id"]: doc for doc in rows(conn, "SELECT * FROM doc ORDER BY id")}
    sections = rows(conn, "SELECT * FROM section ORDER BY doc_id,seq")
    links = rows(conn, "SELECT * FROM link ORDER BY from_id,to_id,rel")
    return docs, sections, links


def sync_mentions(conn):
    docs, sections, links = document_records(conn)
    desired = R.mention_pairs(docs, sections, links)
    stored = R.mention_persisted(links)
    conn.executemany("DELETE FROM link WHERE from_id=? AND to_id=? AND rel='cites' AND origin='mention'",
                     sorted(stored - desired))
    conn.executemany("INSERT INTO link(from_id,to_id,rel,origin) VALUES(?,?,'cites','mention')",
                     sorted(desired - stored))


def add_rev(conn, doc_id: str, op: str, payload: dict) -> None:
    n = conn.execute("SELECT COALESCE(MAX(rev),0)+1 FROM rev WHERE doc_id=?",
                     (doc_id,)).fetchone()[0]
    conn.execute("INSERT INTO rev(doc_id,rev,ts,op,payload) VALUES(?,?,?,?,?)",
                 (doc_id, n, datetime.now().isoformat(timespec="seconds"), op,
                  json.dumps(payload, ensure_ascii=False)))


def delivery_events(records):
    """只识别版本与结构明确的交付修订，返回可诊断的无效记录。"""
    accepted, events, invalid = {}, [], []
    for row in records:
        op = row["op"]
        if op not in ("delivery", "accept-delivery"):
            continue
        try:
            event = json.loads(row["payload"])
            if not isinstance(event, dict) or event.get("version") != 1:
                raise ValueError("版本未知")
            if not isinstance(event.get("evidence"), str) or not event["evidence"].strip():
                raise ValueError("缺少证据")
            if op == "delivery":
                if (R.route_path_error(event.get("path")) or event.get("stage") not in DELIVERY_STAGES
                        or not isinstance(event.get("artifact_version"), str)
                        or not event["artifact_version"].strip()
                        or event.get("reviewer") not in (None, "user")
                        or not isinstance(event.get("checks"), list)
                        or any(not isinstance(check, str) for check in event["checks"])):
                    raise ValueError("交付字段无效")
                accepted[row["doc_id"], row["rev"]] = event.get("reviewer") == "user"
            elif not accepted.get((row["doc_id"], event.get("delivery_rev"))):
                raise ValueError("验收没有对应的交付修订")
            events.append((row, event))
        except (TypeError, ValueError) as exc:
            invalid.append((row["doc_id"], row["rev"], str(exc)))
    return events, invalid


def delivery_views(records) -> dict:
    """按任务和路径读取最新交付，验收绑定到同一条交付修订。"""
    latest, accepted = {}, {}
    events, _invalid = delivery_events(records)
    for row, event in events:
        doc_id = row["doc_id"]
        if row["op"] == "delivery":
            latest[doc_id, repo_path(event["path"])] = {
                **event, "rev": row["rev"], "at": row["ts"], "task": doc_id,
            }
        else:
            accepted[doc_id, event["delivery_rev"]] = {
                "evidence": event["evidence"], "at": row["ts"], "rev": row["rev"],
            }
    result = defaultdict(list)
    for entry in latest.values():
        entry["acceptance"] = accepted.get((entry["task"], entry["rev"]))
        result[entry["task"]].append(entry)
    return {key: sorted(value, key=lambda item: item["rev"], reverse=True)
            for key, value in result.items()}


def cmd_deliver(args) -> int:
    task = normalize_id(args.task)
    evidence = args.evidence.strip()
    if not evidence:
        print("交付和验收均需填写证据", file=sys.stderr)
        return 2
    if args.accept is None:
        error = R.route_path_error(args.path)
        version = (args.artifact_version or "").strip()
        if error or not version or args.path in (".", "./"):
            print("交付需要仓库内产物路径和具体版本", file=sys.stderr)
            return 2
        path = args.path.replace("\\", "/").removeprefix("./")
        event = {"version": 1, "path": path, "artifact_version": version,
                 "stage": args.stage, "checks": args.check, "reviewer": args.reviewer,
                 "evidence": evidence}
        op = "delivery"
    else:
        if args.path or args.artifact_version or args.check or args.reviewer:
            print("验收通过交付修订引用产物，附用户明确的确认凭据", file=sys.stderr)
            return 2
        event = {"version": 1, "delivery_rev": args.accept, "evidence": evidence}
        op = "accept-delivery"
    if not DB.is_file():
        return _no_db()
    with closing(connect()) as conn:
        conn.execute("BEGIN IMMEDIATE")
        if not one(conn, "SELECT id FROM doc WHERE id=?", (task,)):
            print("任务文档不存在：%s" % task, file=sys.stderr)
            return 2
        if args.accept is not None:
            source = one(conn, "SELECT payload FROM rev WHERE doc_id=? AND rev=? AND op='delivery'",
                         (task, args.accept))
            if not source or json.loads(source["payload"]).get("reviewer") != "user":
                print("用户验收必须引用本任务中由用户验收的交付修订", file=sys.stderr)
                return 2
        previous = one(conn, "SELECT rev,payload FROM rev WHERE doc_id=? AND op=? ORDER BY rev DESC LIMIT 1",
                       (task, op))
        if not previous or json.loads(previous["payload"]) != event:
            add_rev(conn, task, op, event)
            previous = one(conn, "SELECT MAX(rev) AS rev FROM rev WHERE doc_id=?", (task,))
        conn.commit()
        sync_derivatives(conn, include_dump=True)
    print("%s rev %s" % (task, previous["rev"]))
    return 0


def sql_lit(value) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, (int, float)):
        return str(value)
    return "'" + str(value).replace("'", "''") + "'"


def dump_body(conn) -> list:
    """生成确定性的 dump 正文（不含时间戳头），供写出与一致性校验共用。"""
    lines = ["PRAGMA foreign_keys=OFF;", "BEGIN TRANSACTION;"]
    for t in TABLES:
        lines.append("DROP TABLE IF EXISTS %s;" % t)
    lines.extend(DDL.strip().splitlines())
    orders = {"doc": "id", "section": "doc_id,seq", "link": "from_id,to_id,rel",
              "rev": "doc_id,rev"}
    for t in TABLES:
        cols = COLUMNS[t]
        present = {r[1] for r in conn.execute("PRAGMA table_info(%s)" % t)}
        exprs = []
        for col in cols:
            if t == "link" and col == "origin" and col not in present:
                exprs.append("'manual'")
            elif col in present:
                exprs.append(col)
            else:
                exprs.append("NULL")        # 老库缺新列：按空值导出，避免只读校验崩溃
        sql = "SELECT %s FROM %s ORDER BY %s" % (",".join(exprs), t, orders[t])
        for r in conn.execute(sql).fetchall():
            vals = ",".join(sql_lit(r[i]) for i in range(len(cols)))
            lines.append("INSERT INTO %s(%s) VALUES(%s);" % (t, ",".join(cols), vals))
    lines.append("COMMIT;")
    return lines


def write_text_lf(path: Path, text: str) -> None:
    """统一以 LF 原子写出文本（Windows 也不产生 CRLF），避免半截文件。"""
    path = Path(path)
    if path.is_file() and not path.is_symlink() and path.read_bytes() == text.encode("utf-8"):
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp.%d" % os.getpid())
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def dump_db(conn, path: Path = None) -> Path:
    path = Path(path) if path else DUMP
    lines = ["-- agent docs dump"]
    lines.extend(dump_body(conn))
    write_text_lf(path, "\n".join(lines) + "\n")
    return path


def normalize_id(doc_id: str) -> str:
    return (doc_id or "").strip().upper()


# ------------------------------------------------------------------ 渲染

def render_md(doc: dict, sections: list, links: list) -> str:
    out = ["# %s %s" % (doc["id"], doc["title"]), ""]
    out.append("- 状态：%s" % doc["status"])
    if doc.get("readiness"):
        out.append("- 就绪度：%s" % doc["readiness"])
    out.append("- 创建：%s" % doc["created"])
    out.append("- 更新：%s" % doc["updated"])
    if doc.get("supersedes"):
        out.append("- 替代：%s" % doc["supersedes"])
    if doc.get("anchor"):
        out.append("- 锚点：%s" % doc["anchor"])
    if doc.get("verify"):
        out.append("- 校验：`%s`" % doc["verify"])
    if links:
        related = ", ".join("%s(%s)" % (l["to_id"], l["rel"]) for l in links)
        out.append("- 相关：%s" % related)
    for s in sections:
        out.append("")
        out.append("## %s" % (s.get("heading") or s["kind"]))
        out.append(s["body"])
    return "\n".join(out) + "\n"


def _age_days(updated: str) -> int:
    try:
        d = date.fromisoformat(str(updated))
    except Exception:
        return -1
    return max(0, (date.today() - d).days)


def _pending_state_dir(root=None) -> Path:
    root = Path(root or ROOT)
    runtime = root / ".agov" / "hook" / "_common.py"
    if runtime.is_file():
        spec = importlib.util.spec_from_file_location("_agentkit_state_reader", runtime)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        if hasattr(module, "state_location"):
            return module.state_location(root)[0]
    env = os.environ.get("AGENT_GOVERNANCE_STATE")
    if env:
        return Path(env)
    dot = root / ".git"
    if dot.is_dir():
        return dot / "agent-governance"
    if dot.is_file():
        try:
            line = dot.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            line = ""
        if line.lower().startswith("gitdir:"):
            path = Path(line.split(":", 1)[1].strip())
            return (path if path.is_absolute() else root / path) / "agent-governance"
    return root / ".agov" / "state"


def read_pending(root=None):
    """读取状态目录 pending.jsonl，折叠出 open 项；不创建目录。"""
    try:
        path = _pending_state_dir(root) / "pending.jsonl"
        raw = path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return [], ""
    except (ImportError, OSError, ValueError) as exc:
        return [], "挂起账本读取失败：%s" % exc
    items, order = {}, []
    for n, line in enumerate(raw.splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            return [], "挂起账本第 %d 行损坏" % n
        if not isinstance(rec, dict) or rec.get("ev") not in ("add", "resolve", "drop"):
            return [], "挂起账本第 %d 行格式异常" % n
        pid = str(rec.get("id") or "")
        if rec["ev"] == "add":
            if not pid or pid in items:
                return [], "挂起账本第 %d 行编号异常" % n
            items[pid] = {"id": pid, "kind": str(rec.get("kind") or ""),
                          "text": str(rec.get("text") or ""),
                          "target": str(rec.get("target") or ""), "status": "open"}
            order.append(pid)
        else:
            item = items.get(pid)
            if item and item["status"] == "open":
                item["status"] = "resolved" if rec["ev"] == "resolve" else "dropped"
    return [items[pid] for pid in order if items[pid]["status"] == "open"], ""


def pending_label(item):
    label = "%s[%s] %s" % (item["id"], item["kind"], item["text"])
    if item.get("target"):
        label += "→" + item["target"]
    return label


def _task_commands(root):
    root = Path(root)
    cmds = []
    agents = root / "AGENTS.md"
    if agents.is_file():
        for line in agents.read_text(encoding="utf-8", errors="replace").splitlines():
            stripped = line.strip()
            if not stripped.startswith("|") or stripped.count("|") < 3:
                continue
            cells = [c.strip() for c in stripped.strip("|").split("|")]
            if len(cells) < 2:
                continue
            purpose = cells[0]
            if not any(k in purpose for k in ("校验", "测试", "回归", "编译", "检查")):
                continue
            for cmd in re.findall(r"`([^`]+)`", " ".join(cells[1:])):
                cmd = cmd.strip()
                if cmd and cmd not in cmds:
                    cmds.append(cmd)
    if not cmds:
        if (root / ".agov" / "docs" / "ai_doc.py").is_file():
            cmds.append("py -3 .agov/docs/ai_doc.py --read-only check")
        if (root / ".agov" / "hook" / "selftest.py").is_file():
            cmds.append("py -3 .agov/hook/selftest.py")
        if (root / ".agov" / "docs" / "selftest_docs.py").is_file():
            cmds.append("py -3 .agov/docs/selftest_docs.py")
    return cmds[:8]


def _related_pending(items, task, path, doc_ids):
    if not items:
        return []
    tokens = [x.casefold() for x in (task or "").split() if x.strip()]
    key = repo_path(path) if path else ""
    out = []
    for item in items:
        target = str(item.get("target") or "")
        text = str(item.get("text") or "")
        hay = (target + " " + text).casefold()
        if target and target in doc_ids:
            out.append(item)
        elif key and target and (repo_path(target) == key or repo_path(target).startswith(key + "/")):
            out.append(item)
        elif tokens and any(t in hay for t in tokens):
            out.append(item)
    return out


def table_columns(conn, table: str = "doc") -> set:
    """读取表列名；老库缺新列时供只读命令降级，不触发写迁移。"""
    try:
        return {r[1] for r in conn.execute("PRAGMA table_info(%s)" % table)}
    except sqlite3.Error:
        return set()


def brief_data(conn, days: int = 7, limit: int = 8) -> dict:
    """会话启动视图的数据（brief 与 export/00-索引.md 共用的派生逻辑）。"""
    ready_col = "readiness" if "readiness" in table_columns(conn) else "NULL AS readiness"
    docs = rows(conn, "SELECT id,kind,title,status,updated,created,%s FROM doc ORDER BY id"
                % ready_col)
    todos = [d for d in docs if d["kind"] == "todo" and d["status"] == "待办"]
    order = {value: i for i, value in enumerate(READINESS)}
    todos.sort(key=lambda d: (order.get(d.get("readiness"), len(READINESS)),
                              d.get("updated") or "", d["id"]))
    readiness_counts = {}
    for value in READINESS:
        count = sum(1 for d in todos if d.get("readiness") == value)
        if count:
            readiness_counts[value] = count
    unlabeled = sum(1 for d in todos if not d.get("readiness"))
    if unlabeled:
        readiness_counts["未标注"] = unlabeled
    stats = compute_stats(docs)
    held = stats["held"]
    cutoff = (date.today() - timedelta(days=days)).isoformat()
    recent = [d for d in docs
              if d.get("status") in SM.RECENT_STATUSES
              and (d.get("updated") or "") >= cutoff]
    recent.sort(key=lambda d: (d.get("updated") or "", d["id"]), reverse=True)
    counts, latest = {}, {}
    for d in recent:
        k = d["kind"]
        counts[k] = counts.get(k, 0) + 1
        latest.setdefault(k, d["id"])
    shown = todos[:limit] if limit else todos
    todo_items = [{"id": d["id"], "status": d["status"], "updated": d["updated"],
                   "title": d["title"], "readiness": d.get("readiness") or "",
                   "age_days": _age_days(d["updated"])}
                  for d in shown]
    recent_docs = [{"id": d["id"], "kind": d["kind"], "status": d["status"],
                    "updated": d["updated"], "title": d["title"]}
                   for d in (recent[:limit] if limit else recent)]
    pending_items, pending_error = read_pending()
    return {
        "date": today(),
        "project": ROOT.name,
        "todos": todo_items,
        "todos_total": len(todos),
        "readiness_counts": readiness_counts,
        "held": held,
        "held_all": stats["held_all"],
        "completed": stats["completed"],
        "pending": pending_items,
        "pending_error": pending_error,
        "derived": derived_issues(conn),
        "recent": {"days": days, "counts": counts, "latest": latest,
                   "docs": recent_docs},
        "next_steps": [
            "详情：ai_doc.py --read-only get <编号>",
            "约定入口：AGENTS.md；知识库：.agov/knowledge/<库>/00-索引.md",
            "结构校验：ai_doc.py --read-only check",
        ],
    }


def render_brief(data: dict) -> str:
    def todo_text(t):
        age = t.get("age_days", -1)
        tag = "%s,%dd" % (t["updated"], age) if age >= 0 else str(t["updated"])
        ready = ("[%s]" % t["readiness"]) if t.get("readiness") else ""
        return "%s(%s)%s %s" % (t["id"], tag, ready, t["title"])

    lines = ["[.agov/docs] %s %s（只读 brief）" % (data["project"], data["date"])]
    todos = data["todos"]
    if todos:
        more = ("；…等 %d 条（--limit N 可调或 --all 全量）" % data["todos_total"]
                if data["todos_total"] > len(todos) else "")
        lines.append("待办 %d：%s%s" % (
            data["todos_total"], "；".join(todo_text(t) for t in todos), more))
    else:
        lines.append("待办 0")
    readiness_counts = data.get("readiness_counts") or {}
    if readiness_counts:
        lines.append("就绪度：" + "、".join(
            "%s %d" % (key, value) for key, value in readiness_counts.items()))
    derived = data.get("derived") or []
    if derived:
        parts = []
        for item in derived:
            if item.get("error"):
                parts.append("%s 无法核对（%s）" % (item["label"], item["error"]))
            else:
                parts.append("%s %d 个文件过期（运行 py -3 .agov/docs/%s）"
                             % (item["label"], item["count"], item["command"]))
        lines.append("派生过期：" + "；".join(parts))
    held_all = data.get("held_all", data["held"])
    if held_all != data["held"]:
        lines.append("搁置 %d（其中待办 %d，仅计数）" % (held_all, data["held"]))
    else:
        lines.append("搁置 %d（仅计数）" % data["held"])
    if data.get("completed"):
        lines.append("已完成 %d（仅计数）" % data["completed"])
    if data.get("pending_error"):
        lines.append("挂起账本异常：%s" % data["pending_error"])
    elif data.get("pending"):
        shown = data["pending"][:8]
        more = "；…等共 %d 项" % len(data["pending"]) if len(data["pending"]) > len(shown) else ""
        lines.append("挂起 %d：%s%s" % (
            len(data["pending"]), "；".join(pending_label(i) for i in shown), more))
    recent = data["recent"]
    counts = recent.get("counts") or {}
    latest = recent.get("latest") or {}
    kind_names = SM.KIND_LABELS
    parts = []
    for k in ("decision", "spec", "todo", "manual", "draft", "archive"):
        if counts.get(k):
            parts.append("%s %d（最新 %s）" % (kind_names[k], counts[k], latest.get(k, "")))
    lines.append("近 %d 天：%s" % (recent["days"], "、".join(parts) if parts else "无更新"))
    if recent.get("docs"):
        lines.append("最近更新：" + "；".join(
            "%s %s" % (d["id"], d["title"]) for d in recent["docs"]))
    lines.append("下一步：" + "；".join(data["next_steps"]))
    return "\n".join(lines) + "\n"


def render_index(docs: list) -> str:
    """只导出稳定字段，随日期变化的停留天数由 brief 实时计算。"""
    by_kind = defaultdict(list)
    for d in docs:
        by_kind[d["kind"]].append(d)
    stats = compute_stats(docs)
    lines = ["# .agov/docs 索引（自动生成，勿手改）", ""]
    lines.append("- 文档总数：%d（非历史 %d / 历史 %d）" % (
        stats["total"], stats["active"], stats["historical"]))
    lines.append("- 状态分布：%s" % " / ".join(
        "%s %d" % (status, stats["by_status"][status])
        for status in STATUS if stats["by_status"].get(status)))
    lines.append("- 生成方式：`ai_doc.py export`；修改请走 `ai_doc.py new/edit/set` 后重跑 export。")
    lines.append("")

    def section(title, items):
        lines.append("## %s" % title)
        if not items:
            lines.append("（无）")
        for d in items:
            lines.append("- [%s](%s.md) %s（更新 %s）" % (
                d["id"], d["id"], d["title"], d["updated"]))
        lines.append("")

    section("生效决策", [d for d in by_kind["decision"] if d["status"] == "生效"])
    section("生效规范", [d for d in by_kind["spec"] if d["status"] == "生效"])
    todos = [d for d in by_kind["todo"] if d["status"] == "待办"]
    todos.sort(key=lambda d: (d.get("updated") or "", d["id"]))
    section("待办", todos)
    recent = [d for d in docs if d["status"] in SM.RECENT_STATUSES]
    recent.sort(key=lambda d: (d.get("updated") or "", d["id"]), reverse=True)
    section("最近更新", recent[:10])
    return "\n".join(lines).rstrip("\n") + "\n"


def load_doc(conn, doc_id: str):
    doc = one(conn, "SELECT * FROM doc WHERE id=?", (normalize_id(doc_id),))
    if not doc:
        return None, [], []
    sections = rows(conn, "SELECT * FROM section WHERE doc_id=? ORDER BY seq", (doc["id"],))
    links = [link for link in rows(conn, "SELECT * FROM link WHERE from_id=? ORDER BY rel,to_id", (doc["id"],))
             if link.get("origin", "manual") == "manual"]
    return doc, sections, links


# ------------------------------------------------------------------ 子命令

def compute_stats(docs) -> dict:
    """唯一统计口径：非历史/历史、待办/已完成/搁置分开，避免同标签两个数。"""
    by_kind, by_status = defaultdict(int), defaultdict(int)
    matrix = defaultdict(lambda: defaultdict(int))
    total = 0
    for doc in docs:
        total += 1
        by_kind[doc["kind"]] += 1
        by_status[doc["status"]] += 1
        matrix[doc["kind"]][doc["status"]] += 1
    status_counts = {status: by_status[status] for status in STATUS if by_status.get(status)}
    historical = sum(status_counts.get(status, 0) for status in SM.HISTORICAL_STATUS)
    return {
        "total": total,
        "active": total - historical,
        "effective": status_counts.get("生效", 0),
        "pending": matrix.get("todo", {}).get("待办", 0),
        "todos": matrix.get("todo", {}).get("待办", 0),
        "completed": matrix.get("todo", {}).get("已完成", 0),
        "held": matrix.get("todo", {}).get("搁置", 0),
        "held_all": status_counts.get("搁置", 0),
        "historical": historical,
        "archived": historical,
        "by_kind": dict(sorted(by_kind.items())),
        "by_status": status_counts,
        "by_kind_status": {kind: dict(sorted(statuses.items()))
                           for kind, statuses in sorted(matrix.items())},
    }


def view_data_from_records(docs, section_rows, links, rev_rows) -> dict:
    """docs.json 的确定性数据；读取和预览共用同一批记录。"""
    sections = defaultdict(list)
    for s in section_rows:
        sections[s["doc_id"]].append({
            "seq": s["seq"], "kind": s["kind"],
            "heading": s["heading"], "body": s["body"],
        })
    relations = R.relations(docs, section_rows, links)
    revs = defaultdict(list)
    for r in rev_rows:
        revs[r["doc_id"]].append({"rev": r["rev"], "ts": r["ts"], "op": r["op"]})
    deliveries = delivery_views(rev_rows)
    items = []
    for doc in docs.values():
        item = {
            "id": doc["id"], "kind": doc["kind"], "title": doc["title"],
            "status": doc["status"], "seq": doc["seq"],
            "created": doc["created"], "updated": doc["updated"],
            "supersedes": doc.get("supersedes"), "deleted_at": doc.get("deleted_at"),
            "anchor": doc.get("anchor") or "", "verify": doc.get("verify") or "",
            "readiness": doc.get("readiness") or "",
            "sections": sections.get(doc["id"], []),
            **relations[doc["id"]],
            "revs": revs.get(doc["id"], []),
        }
        if doc["id"] in deliveries:
            item["deliveries"] = deliveries[doc["id"]]
        items.append(item)
    return {"schema_version": VIEW_SCHEMA_VERSION, "status_model": SM.model_metadata(),
            "stats": compute_stats(docs.values()), "docs": items}


def build_view_data(conn) -> dict:
    """开放数据契约（docs.json 与查看页共用）：只读、确定性、不含易变时间戳。"""
    docs, section_rows, links = document_records(conn)
    rev_rows = rows(conn, "SELECT doc_id,rev,ts,op,payload FROM rev ORDER BY doc_id,rev")
    return view_data_from_records(docs, section_rows, links, rev_rows)


def embed_json(data) -> str:
    """内嵌 JSON 到 <script>：转义 < > & 与行分隔符，避免正文提前闭合标签。"""
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return (text.replace("&", "\\u0026").replace("<", "\\u003c")
            .replace(">", "\\u003e").replace("\u2028", "\\u2028")
            .replace("\u2029", "\\u2029"))


BRIEF_SUMMARY_MAX_DEFAULT = 400


def _positive_limit(value):
    """config limits 覆盖值归一为正整数；非数字/布尔/非正数/非整数小数返回 None。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")) or not value.is_integer():
            return None
        value = int(value)
    return value if isinstance(value, int) and value > 0 else None


def brief_summary_limit(root=None) -> int:
    """新会话摘要截断上限：与 hook LIMITS.brief_max 单一真源（状态目录 config.json 的
    limits.brief_max 可覆盖）；规则层不可用时回退 BRIEF_SUMMARY_MAX_DEFAULT。"""
    root = Path(root or ROOT)
    runtime = root / ".agov" / "hook" / "_common.py"
    if runtime.is_file():
        try:
            spec = importlib.util.spec_from_file_location("_agentkit_limit_reader", runtime)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            if hasattr(module, "limit"):
                value = module.limit("brief_max")
            else:
                limits = getattr(module, "LIMITS", None)
                value = limits.get("brief_max") if isinstance(limits, dict) else None
            limit = _positive_limit(value)
            if limit is not None:
                return limit
        except Exception:
            pass
    try:
        config = json.loads((_pending_state_dir(root) / "config.json").read_text(encoding="utf-8"))
    except Exception:
        config = None
    overrides = config.get("limits") if isinstance(config, dict) else None
    if isinstance(overrides, dict):
        limit = _positive_limit(overrides.get("brief_max"))
        if limit is not None:
            return limit
    return BRIEF_SUMMARY_MAX_DEFAULT


def brief_summary_from_index(text: str) -> str:
    """与 .agov/hook/mode.py 的首轮摘要解析保持一致；hook 受保护，此处提供文本入口。"""
    sections, cur, meta = {}, None, ""
    for line in (text or "").splitlines():
        s = line.strip()
        if s.startswith("## "):
            cur = s[3:].strip()
            sections[cur] = []
            continue
        if not s:
            continue
        if s.startswith("- 文档总数"):
            meta = s[2:].strip()
        if cur is not None:
            sections[cur].append(s)

    def items(name):
        out = []
        for line in sections.get(name, []):
            if not line.startswith("- "):
                continue
            m = re.match(r"^- \[([A-Z]-\d+)\]\([^)]+\)\s*(.+?)(?:（更新.*)?$", line)
            out.append("%s %s" % (m.group(1), m.group(2).strip()) if m else line[2:].strip())
        return out

    todos = items("待办")
    decisions = len(items("生效决策"))
    specs = len(items("生效规范"))
    recent = items("最近更新")[:3]
    if not (meta or todos or decisions or specs or recent):
        return ""
    parts = []
    if meta:
        parts.append(meta)
    if todos:
        shown = "；".join(todos[:5])
        more = "…等%d" % len(todos) if len(todos) > 5 else ""
        parts.append("待办 %d：%s%s" % (len(todos), shown, more))
    elif "待办" in sections:
        parts.append("待办 0")
    if decisions or specs:
        parts.append("生效决策 %d / 规范 %d" % (decisions, specs))
    if recent:
        parts.append("最近：" + "；".join(recent))
    return ("新会话摘要（来自 export/00-索引.md）：" + " | ".join(parts))[:brief_summary_limit()]


def preview_context(index_text=None) -> dict:
    """使用已安装的提示渲染器，回放目标仓库的索引与触发摘要。"""
    hook = Path(__file__).resolve().parents[1] / "hook"
    if not (hook / "mode.py").is_file() or not (hook / "trigger_digest.py").is_file():
        return {"available": False}
    sys.path.insert(0, str(hook))
    try:
        import mode
        import trigger_digest
        triggers = trigger_digest.render_root(ROOT)
        if triggers.get("path"):
            triggers["path"] = ".agov/knowledge/triggers.json"
        brief = (brief_summary_from_index(index_text) if index_text is not None
                 else mode._brief_summary(ROOT))
        return {"available": True, "brief": brief, "triggers": triggers}
    finally:
        sys.path.pop(0)


def search_view_data(data, query, words, kind=None, status=None, include_archive=False,
                     partial=False, match_label=""):
    """在 docs.json 数据上检索；CLI search 和预览示例共用。"""
    hits = []
    for doc in data["docs"]:
        if kind and doc["kind"] != kind:
            continue
        if status and doc["status"] != status:
            continue
        if not status and not include_archive and doc["status"] in R.HISTORICAL_STATUS:
            continue
        ident = doc["id"].casefold()
        candidates = doc.get("sections") or []
        headings = " ".join((s.get("heading") or s.get("kind") or "") for s in candidates).casefold()
        bodies = " ".join(s.get("body") or "" for s in candidates).casefold()
        fields = (ident, doc["title"].casefold(), headings, bodies)
        weights = SEARCH_WEIGHTS

        def word_hit(word):
            exact = max((weight for field, weight in zip(fields, weights) if word in field),
                        default=0)
            if exact:
                return exact
            if partial:
                grams = R.cjk_bigrams(word)
                if grams and any(g in field for field in fields for g in grams):
                    return 1
            return 0

        matches = [word_hit(word) for word in words]
        if not words or not all(matches):
            continue
        score = sum(matches)
        if query.strip().casefold() == ident:
            score += SEARCH_ID_EXACT

        def section_score(section):
            heading = (section.get("heading") or section.get("kind") or "").casefold()
            body = (section.get("body") or "").casefold()
            total = 0
            for word in words:
                if word in heading:
                    total += 3
                elif word in body:
                    total += 1
                elif partial:
                    grams = R.cjk_bigrams(word)
                    if grams and any(g in heading or g in body for g in grams):
                        total += 1
            return total

        section = max(candidates, key=section_score, default=None)
        heading = (section.get("heading") or section.get("kind")) if section else ""
        evidence = (section.get("body") or "") if section and section_score(section) else doc["title"]
        hit = {"source": "docs", "id": doc["id"], "kind": doc["kind"],
               "status": doc["status"], "title": doc["title"], "updated": doc["updated"],
               "section": heading, "section_seq": section.get("seq") if section else None,
               "snippet": R.snippet(evidence, words),
               "superseded_by": doc.get("superseded_by", []),
               "replacement_heads": doc.get("replacement_heads", [])}
        if match_label:
            hit["match"] = match_label
        hits.append((score, hit))
    hits.sort(key=lambda item: (item[0], item[1]["updated"]), reverse=True)
    return hits


def preview_examples(data):
    candidates = [doc for doc in data["docs"]
                  if doc.get("mentions") and doc["status"] not in R.HISTORICAL_STATUS]
    example = max(candidates,
                  key=lambda doc: (doc["kind"] == "decision", doc["updated"], doc["seq"] or 0, doc["id"]),
                  default=None)
    if not example:
        return []
    doc_id = example["id"]
    hits = search_view_data(data, doc_id, R.query_words(doc_id))[:8]
    return [
        {"command": "ai_doc.py --read-only search %s --json --limit 8" % doc_id,
         "result": [hit for _, hit in hits]},
        {"command": "ai_doc.py --read-only graph %s" % doc_id, "result": graph_data(example, doc_id)},
    ]


def view_bundle(conn) -> dict:
    docs, section_rows, links = document_records(conn)
    rev_rows = rows(conn, "SELECT doc_id,rev,ts,op,payload FROM rev ORDER BY doc_id,rev")
    data = view_data_from_records(docs, section_rows, links, rev_rows)
    knowledge = R.knowledge_data(ROOT)
    context = preview_context(render_index(data["docs"]))
    examples = preview_examples(data)
    pending_items, pending_error = read_pending(ROOT)
    pending = {"items": pending_items, "error": pending_error}
    meta = {
        "project": ROOT.name,
        "data_as_of": max((doc.get("updated") or "" for doc in data["docs"]), default=""),
        "docs": len(data["docs"]),
        "active": data["stats"].get("active"),
        "historical": data["stats"].get("historical"),
        "search": SEARCH_SPEC,
    }
    snapshot = hashlib.sha256(
        embed_json([data, knowledge, context, examples, pending, meta]).encode("utf-8")).hexdigest()[:12]
    return {"snapshot": snapshot, "meta": meta, "pending": pending,
            "documentation": data, "knowledge": knowledge,
            "context": context, "examples": examples}


def render_preview_html(bundle) -> str:
    if not PREVIEW_TEMPLATE.is_file():
        raise FileNotFoundError("缺少预览模板：.agov/docs/%s" % PREVIEW_TEMPLATE.name)
    template = PREVIEW_TEMPLATE.read_text(encoding="utf-8")
    if DATA_PLACEHOLDER not in template:
        raise ValueError("预览模板缺少数据占位符：%s" % DATA_PLACEHOLDER)
    return template.replace(DATA_PLACEHOLDER, embed_json(bundle))


def preview_files(conn, bundle=None):
    bundle = bundle if bundle is not None else view_bundle(conn)
    data = bundle["documentation"]
    knowledge = bundle["knowledge"]
    yield "docs/docs.json", json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    yield "knowledge/knowledge.json", json.dumps(knowledge, ensure_ascii=False, indent=2) + "\n"
    for directory in ("docs", "knowledge"):
        route = "#/knowledge" if directory == "knowledge" else "#/docs"
        yield directory + "/index.html", (
            '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>agent-governance 预览</title>'
            '<script>location.replace("../index.html"+(location.hash||"%s"));</script>'
            '<a href="../index.html%s">打开 agent-governance 预览</a></html>\n' % (route, route))
    yield VIEW_HTML, render_preview_html(bundle)


def reading_files(conn, bundle=None):
    """导出与 R13 共用一次批量读取和相同的渲染顺序。"""
    bundle = bundle if bundle is not None else view_bundle(conn)
    data = bundle["documentation"]
    for doc in data["docs"]:
        links = sorted(doc["outgoing"], key=lambda link: (link["rel"], link["id"]))
        yield doc["id"] + ".md", render_md(doc, doc["sections"], [
            {"to_id": link["id"], "rel": link["rel"]} for link in links])
    yield EXPORT_INDEX, render_index(data["docs"])
    yield VIEW_JSON, json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    yield VIEW_HTML, render_preview_html(bundle)


def publish_data(bundle, files):
    return {"version": 1, "snapshot": bundle["snapshot"], "files": {
        name: hashlib.sha256(content.encode("utf-8")).hexdigest() for name, content in files.items()
    }}


def read_publication(directory):
    try:
        record = json.loads((directory / PUBLISH_RECORD).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(record, dict) or record.get("version") != 1:
        raise ValueError("发布记录版本或格式异常")
    return record


def publication_issues(directory, bundle, files):
    """比较内容和最后一次完成记录，兼容无记录的旧输出。"""
    differences = []
    for name, content in files.items():
        file = directory / name
        if not file.is_file():
            differences.append((name, "缺失"))
        elif file.read_text(encoding="utf-8", errors="replace") != content:
            differences.append((name, "与当前输入不一致"))
    record = read_publication(directory)
    if EXPORT_INDEX in files:
        for extra in sorted(directory.glob("*.md")):
            if extra.name not in files:
                differences.append((extra.name, "export 存在孤立镜像"))
    if record and record.get("state") != "complete":
        differences.append((PUBLISH_RECORD, "发布未完成"))
    elif record and record != {**publish_data(bundle, files), "state": "complete"}:
        differences.append((PUBLISH_RECORD, "当前快照与最后完成的发布记录不一致"))
    return differences, record


def derived_differences(conn) -> list:
    """检查已启用的 export 与 .agov/view 派生目录；供 check(R13) 与 brief 提示共用。"""
    export_dir, preview_dir = DOCS / "export", ROOT / ".agov" / "view"
    targets = [(export_dir, "", reading_files, "ai_doc.py export", "正式导出（export）"),
               (preview_dir, ".agov/view/", preview_files,
                "ai_doc.py export --view --out .agov/view", "本地预览（.agov/view）")]
    entries, bundle = [], None
    for directory, prefix, renderer, command, label in targets:
        if not directory.is_dir():
            continue
        entry = {"label": label, "prefix": prefix, "command": command,
                 "differences": [], "error": ""}
        try:
            if bundle is None:
                bundle = view_bundle(conn)
            files = dict(renderer(conn, bundle))
            differences, _record = publication_issues(directory, bundle, files)
            entry["differences"] = differences
        except (OSError, ValueError, ImportError) as exc:
            entry["error"] = str(exc)
        entries.append(entry)
    return entries


def derived_issues(conn) -> list:
    """brief 用的派生过期摘要：只保留有差异或无法核对的目录。"""
    out = []
    for entry in derived_differences(conn):
        if entry["differences"] or entry["error"]:
            out.append({"label": entry["label"], "count": len(entry["differences"]),
                        "command": entry["command"], "error": entry["error"]})
    return out


def publish(directory, bundle, files) -> None:
    """记录写入开始，逐文件原子替换，完整后才确认该目标。"""
    directory = Path(directory).resolve()
    paths = {name: directory / name for name in (*files, PUBLISH_RECORD)}
    for name, path in paths.items():
        if path.is_symlink() or not path.parent.resolve().is_relative_to(directory):
            raise ValueError("发布路径不在输出目录内：%s" % name)
    data = publish_data(bundle, files)
    marker = paths[PUBLISH_RECORD]
    complete = {**data, "state": "complete"}
    try:
        differences, previous = publication_issues(directory, bundle, files)
    except (ValueError, OSError):
        differences, previous = [(PUBLISH_RECORD, "无法读取")], {}
    if previous == complete and not differences:
        return
    last_complete = previous.get("snapshot") if previous.get("state") == "complete" else previous.get("previous")
    writing = {**data, "state": "writing", "previous": last_complete}
    write_text_lf(marker, json.dumps(writing, ensure_ascii=False, indent=2) + "\n")
    for name, content in files.items():
        write_text_lf(paths[name], content)
    write_text_lf(marker, json.dumps(complete, ensure_ascii=False, indent=2) + "\n")


def export_all(conn, out_dir: Path = None, bundle=None) -> tuple:
    out = Path(out_dir) if out_dir else DOCS / "export"
    bundle = bundle if bundle is not None else view_bundle(conn)
    files = dict(reading_files(conn, bundle))
    publish(out, bundle, files)
    return out, len(bundle["documentation"]["docs"])


def write_preview(conn, out_dir, bundle=None) -> Path:
    out = Path(out_dir).resolve()
    bundle = bundle if bundle is not None else view_bundle(conn)
    publish(out, bundle, dict(preview_files(conn, bundle)))
    return out


def skipped_sync_hint() -> None:
    """--no-dump 跳过派生同步时，仅对已启用的派生目录提示可能过期与重建命令。"""
    targets = []
    if (DOCS / "export").is_dir():
        targets.append("export")
    if (ROOT / ".agov" / "view").is_dir():
        targets.append(".agov/view")
    if targets:
        print("提示：--no-dump 已跳过派生同步，已启用派生目录（%s）可能过期；"
              "重建命令：py -3 .agov/docs/ai_doc.py sync" % "、".join(targets),
              file=sys.stderr)


def sync_derivatives(conn, *, include_dump) -> None:
    """文档已提交后的发布。每次读取一次输入，失败指出具体目标。"""
    conn.execute("BEGIN IMMEDIATE")
    try:
        targets = []
        if include_dump:
            targets.append((DUMP, lambda: dump_db(conn)))
        formal = DOCS / "export"
        preview = ROOT / ".agov" / "view"
        bundle = None
        if formal.is_dir() or preview.is_dir():
            try:
                bundle = view_bundle(conn)
            except (OSError, ValueError, ImportError) as exc:
                print("提示：无法读取导出和预览输入：%s" % exc, file=sys.stderr)
        if bundle is not None and formal.is_dir():
            targets.append((formal, lambda: export_all(conn, bundle=bundle)))
        if bundle is not None and preview.is_dir():
            targets.append((preview, lambda: write_preview(conn, preview, bundle)))
        for destination, write in targets:
            try:
                write()
            except (OSError, ValueError, ImportError) as exc:
                print("提示：%s 发布失败：%s" % (destination, exc), file=sys.stderr)
    finally:
        conn.rollback()


def parse_section_args(items) -> list:
    """解析 --section 名称=正文（可重复）：返回 [(名称, 正文)]，非法输入抛 ValueError。"""
    out, seen = [], set()
    for raw in items or []:
        text = str(raw or "")
        if "=" not in text:
            raise ValueError("--section 需为 名称=正文：%s" % text[:60])
        name, body = text.split("=", 1)
        name, body = name.strip(), body.strip()
        if not name or not body:
            raise ValueError("--section 名称与正文不能为空：%s" % text[:60])
        if name in seen:
            raise ValueError("--section 章节重复：%s" % name)
        seen.add(name)
        out.append((name, body))
    return out


def parse_section_file_args(items) -> list:
    """解析 --section-file 名称=路径（可重复）：读取 UTF-8 正文，非法输入抛 ValueError。"""
    out, seen = [], set()
    for raw in items or []:
        text = str(raw or "")
        if "=" not in text:
            raise ValueError("--section-file 需为 名称=路径：%s" % text[:60])
        name, path = text.split("=", 1)
        name, path = name.strip(), path.strip()
        if not name or not path:
            raise ValueError("--section-file 名称与路径不能为空：%s" % text[:60])
        if name in seen:
            raise ValueError("--section-file 章节重复：%s" % name)
        seen.add(name)
        p = Path(path)
        if not p.is_file():
            raise ValueError("章节正文文件不存在：%s" % path)
        try:
            body = p.read_text(encoding="utf-8").strip()
        except Exception as exc:
            raise ValueError("读取章节正文文件失败：%s（%s）" % (path, exc))
        if not body:
            raise ValueError("章节正文不能为空：%s" % name)
        out.append((name, body))
    return out


def check_status(kind: str, status: str) -> str:
    """校验状态值与类型匹配；返回错误文案，空串表示合法。"""
    if status not in STATUS:
        return "非法状态: %s（可选：%s）" % (status, "/".join(STATUS))
    if not SM.is_allowed(kind, status):
        return "状态与类型不匹配：%s（%s）可选：%s" % (
            status, kind, "/".join(SM.allowed_statuses(kind)))
    return ""


def check_readiness(kind: str, value) -> str:
    """校验待办就绪度；空值表示未标注。返回错误文案，空串表示合法。"""
    value = (value or "").strip()
    if not value:
        return ""
    if not SM.readiness_allowed(kind):
        return "就绪度仅适用于待办（todo）：%s" % kind
    if not SM.is_allowed_readiness(value):
        return "非法就绪度：%s（可选：%s）" % (value, "/".join(READINESS))
    return ""


def create_doc(conn, kind: str, title: str, status: str = None,
               sections=None, anchor: str = None, verify: str = None,
               readiness: str = None) -> str:
    """在已有连接上新建条目（编号分配 + 必填段占位 + 给定段 + 单条 create rev）。"""
    prefix = PREFIX[kind]
    seq = conn.execute("SELECT COALESCE(MAX(seq),0)+1 FROM doc WHERE id LIKE ?",
                       (prefix + "-%",)).fetchone()[0]
    doc_id = "%s-%03d" % (prefix, seq)
    d = today()
    status = status or SM.default_status(kind)
    conn.execute(
        "INSERT INTO doc(id,kind,title,status,seq,created,updated,readiness) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (doc_id, kind, title, status, seq, d, d, (readiness or "").strip() or None))
    provided = dict(sections or [])
    ordered = [(name, provided.get(name, PLACEHOLDER)) for name in REQUIRED[kind]]
    ordered += [(name, body) for name, body in (sections or [])
                if name not in REQUIRED[kind]]
    for i, (name, body) in enumerate(ordered, start=1):
        conn.execute("INSERT INTO section(doc_id,seq,kind,heading,body) VALUES(?,?,?,?,?)",
                     (doc_id, i, name, name, body))
    payload = {"title": title, "kind": kind, "status": status}
    if readiness:
        payload["readiness"] = readiness
    if sections:
        payload["sections"] = [name for name, _ in sections]
    add_rev(conn, doc_id, "create", payload)
    if anchor or verify:
        conn.execute("UPDATE doc SET anchor=?, verify=? WHERE id=?",
                     (anchor, verify, doc_id))
    return doc_id


def cmd_new(args) -> int:
    try:
        sections = parse_section_args(getattr(args, "section", None))
        file_sections = parse_section_file_args(getattr(args, "section_file", None))
        names = {name for name, _ in sections}
        dup = [name for name, _ in file_sections if name in names]
        if dup:
            raise ValueError("--section 与 --section-file 章节重复：%s" % "、".join(dup))
        sections = sections + file_sections
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    status = getattr(args, "status", None) or SM.default_status(args.kind)
    err = check_status(args.kind, status)
    if err:
        print(err, file=sys.stderr)
        return 2
    readiness = (getattr(args, "readiness", None) or "").strip() or None
    err = check_readiness(args.kind, readiness)
    if err:
        print(err, file=sys.stderr)
        return 2
    with closing(connect()) as conn:
        doc_id = create_doc(conn, args.kind, args.title, status=status,
                            sections=sections, anchor=args.anchor, verify=args.verify,
                            readiness=readiness)
        sync_mentions(conn)
        conn.commit()
        if not args.no_dump:
            sync_derivatives(conn, include_dump=True)
        else:
            skipped_sync_hint()
    print(doc_id)
    return 0


def _pending_state_path() -> Path:
    """当前仓库的挂起账本状态目录（与 .agov/hook/_common.state_location 同规则）。"""
    root = Path(ROOT).resolve()
    dot = root / ".git"
    if dot.is_dir():
        return dot / "agent-governance"
    if dot.is_file():
        try:
            line = dot.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            line = ""
        if line.lower().startswith("gitdir:"):
            p = Path(line.split(":", 1)[1].strip())
            return (p if p.is_absolute() else root / p) / "agent-governance"
    return root / ".agov" / "state"


def _pending_script() -> Path:
    here = Path(__file__).resolve()
    for cand in (Path(ROOT) / ".agov" / "hook" / "pending.py",
                 here.parents[1] / "hook" / "pending.py"):
        if cand.is_file():
            return cand
    return Path(ROOT) / ".agov" / "hook" / "pending.py"


def _pending_call(script: Path, state: Path, argv: list):
    env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8",
               AGENT_GOVERNANCE_STATE=str(state))
    proc = subprocess.run([sys.executable, "-X", "utf8", str(script)] + argv,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", env=env, timeout=60)
    return proc.returncode, proc.stdout.strip(), proc.stderr.strip()


def cmd_promote_pending(args) -> int:
    """把挂起账本的 proposed 项转正为 T-xxx 并自动 resolve --ref。"""
    script = _pending_script()
    if not script.is_file():
        print("缺少挂起账本脚本：%s" % script, file=sys.stderr)
        return 2
    state = _pending_state_path()
    code, out, err = _pending_call(script, state, ["list", "--json"])
    if code != 0:
        print("读取挂起账本失败：%s" % (err or out or "退出码 %d" % code), file=sys.stderr)
        return 2
    try:
        items = json.loads(out or "[]")
    except ValueError:
        print("挂起账本输出无法解析", file=sys.stderr)
        return 2
    open_items = {i["id"]: i for i in items
                  if i.get("status") == "open" and i.get("kind") in ("proposed", "todo")}
    ids = list(getattr(args, "id", None) or [])
    if ids:
        missing = [pid for pid in ids if pid not in open_items]
        if missing:
            print("不是可转正的 open proposed 项：%s" % "、".join(missing), file=sys.stderr)
            return 2
        selected = [open_items[pid] for pid in ids]
    else:
        selected = [i for i in items
                    if i.get("status") == "open" and i.get("kind") in ("proposed", "todo")]
    if not selected:
        print("没有待转正的 proposed 项")
        return 0
    created = []
    with closing(connect()) as conn:
        for item in selected:
            pid, text = item["id"], str(item.get("text") or "")
            target = str(item.get("target") or "")
            body = text
            if target:
                body += "\n\n目标路径：%s" % target
            body += "\n\n来源：挂起项 %s（proposed 转正）" % pid
            doc_id = create_doc(conn, "todo", text, status="待办",
                                sections=[("目标", body),
                                          ("验收", "待明确（由挂起项 %s 转正，需补充可验收标准）" % pid)],
                                anchor=target or None)
            created.append((pid, doc_id))
        sync_mentions(conn)
        conn.commit()
        if not getattr(args, "no_dump", False):
            sync_derivatives(conn, include_dump=True)
        else:
            skipped_sync_hint()
    failed = []
    for pid, doc_id in created:
        code, out, err = _pending_call(script, state, ["resolve", pid, "--ref", doc_id])
        if code != 0:
            failed.append("%s（%s）" % (pid, err or out or "退出码 %d" % code))
        else:
            print("%s -> %s" % (pid, doc_id))
    if failed:
        print("以下挂起项已建单但 resolve 失败，请人工核对：%s" % "、".join(failed),
              file=sys.stderr)
        return 1
    return 0


def doc_summary_data(doc, sections, relations):
    """get --summary 的摘要：优先决策/目标/条目/步骤段，再取首段非空正文。"""
    body = ""
    preferred = ("决策", "目标", "条目", "步骤")
    ordered = sorted(sections, key=lambda s: 0 if (s.get("heading") or s["kind"]) in preferred else 1)
    for section in ordered:
        text = " ".join((section.get("body") or "").split())
        if text:
            body = text
            break
    if len(body) > 320:
        body = body[:319] + "…"
    return {
        "id": doc["id"], "kind": doc["kind"], "title": doc["title"],
        "status": doc["status"], "updated": doc["updated"],
        "anchor": doc.get("anchor") or "", "verify": doc.get("verify") or "",
        "sections": [s.get("heading") or s["kind"] for s in sections],
        "summary": body, "relations": relations,
    }


def cmd_get(args) -> int:
    """读取一个或多个条目；多编号按输入顺序去重输出，任一缺失退出 2。"""
    raw_ids = args.id if isinstance(args.id, (list, tuple)) else [args.id]
    ids, seen = [], set()
    for item in raw_ids:
        key = normalize_id(item)
        if key and key not in seen:
            seen.add(key)
            ids.append(item)
    if not ids:
        ids = [args.id]
    multi = len(ids) > 1
    results, missing = [], []
    try:
        with closing(open_read_conn(args)) as conn:
            for doc_id in ids:
                doc, sections, links = load_doc(conn, doc_id)
                if not doc:
                    missing.append(doc_id)
                    continue
                relations = R.relations(*document_records(conn))[doc["id"]]
                if args.section:
                    sections = [s for s in sections
                                if (s.get("heading") or s["kind"]) == args.section]
                results.append((doc, sections, links, relations))
    except FileNotFoundError:
        return _no_db()
    if not results and missing:
        if not multi:
            print(json.dumps({"ok": False, "rule": "R-GET", "target": ids[0],
                              "hint": "编号不存在"}, ensure_ascii=False))
        else:
            for doc_id in missing:
                print("编号不存在: %s" % doc_id, file=sys.stderr)
        return 2
    summary = getattr(args, "summary", False)
    if args.format == "json":
        payloads = []
        for doc, sections, links, relations in results:
            payloads.append(doc_summary_data(doc, sections, relations) if summary
                            else {"doc": doc, "sections": sections, "links": links,
                                  "relations": relations})
        for doc_id in missing:
            payloads.append({"ok": False, "rule": "R-GET", "target": doc_id,
                             "hint": "编号不存在"})
        print(json.dumps(payloads if multi else payloads[0], ensure_ascii=False, indent=2))
    elif summary:
        for i, (doc, sections, _links, relations) in enumerate(results):
            if i:
                print()
            data = doc_summary_data(doc, sections, relations)
            print("%s %s（%s，%s，更新 %s）" % (
                data["id"], data["title"], data["kind"], data["status"], data["updated"]))
            if data["sections"]:
                print("章节：" + "、".join(data["sections"]))
            print("摘要：" + (data["summary"] or "（无正文）"))
            print_relationships(relations)
    elif args.format == "text":
        for i, (_doc, sections, _links, _relations) in enumerate(results):
            if i:
                print()
            for s in sections:
                print(s["body"])
    else:
        for i, (doc, sections, links, relations) in enumerate(results):
            if i:
                print()
            print(render_md(doc, sections, links), end="")
            print_relationships(relations)
    for doc_id in missing:
        print("编号不存在: %s" % doc_id, file=sys.stderr)
    return 2 if missing else 0


def print_relationships(relations):
    for key, label in (("mentions", "正文提及"), ("mentioned_by", "被正文提及"),
                       ("superseded_by", "被替代"), ("replacement_heads", "替代链末端")):
        values = relations[key]
        if values:
            identifiers = [item["id"] if isinstance(item, dict) else item for item in values]
            print("- %s：%s%s" % (label, "、".join(identifiers[:8]),
                                  "（共 %d 条）" % len(identifiers) if len(identifiers) > 8 else ""))


def _edit_in_editor(text: str) -> str:
    editor = os.environ.get("EDITOR") or os.environ.get("VISUAL")
    if not editor:
        editor = "notepad" if os.name == "nt" else "vi"
    with tempfile.NamedTemporaryFile("w+", suffix=".md", delete=False,
                                     encoding="utf-8") as fh:
        fh.write(text)
        path = fh.name
    try:
        subprocess.call(shlex.split(editor) + [path])
        return Path(path).read_text(encoding="utf-8")
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def _resolve_body(args, current: str) -> tuple:
    """取正文并校验来源互斥；返回 (body, error)。"""
    text = getattr(args, "text", None)
    from_file = getattr(args, "from_file", None)
    if text is not None and from_file:
        return "", "--text 与 --from-file 只能二选一"
    if text is not None:
        return str(text).strip(), None
    if from_file:
        if from_file == "-":
            try:
                return sys.stdin.read().strip(), None
            except Exception as exc:
                return "", "读取 stdin 失败：%s" % exc
        p = Path(from_file)
        if not p.is_file():
            return "", "正文文件不存在：%s" % from_file
        try:
            return p.read_text(encoding="utf-8").strip(), None
        except Exception as exc:
            return "", "读取正文文件失败：%s（%s）" % (from_file, exc)
    return _edit_in_editor(current).strip(), None


def parse_section_renames(items) -> list:
    """解析 --rename-section 旧名=新名（可重复）：返回 [(旧名, 新名)]，非法输入抛 ValueError。"""
    out, seen = [], set()
    for raw in items or []:
        text = str(raw or "")
        if "=" not in text:
            raise ValueError("--rename-section 需为 旧名=新名：%s" % text[:60])
        old, new = text.split("=", 1)
        old, new = old.strip(), new.strip()
        if not old or not new:
            raise ValueError("--rename-section 新旧名不能为空：%s" % text[:60])
        if old == new:
            raise ValueError("--rename-section 新旧名相同：%s" % old)
        if old in seen:
            raise ValueError("--rename-section 旧名重复：%s" % old)
        seen.add(old)
        out.append((old, new))
    return out


def parse_replace_args(items) -> list:
    """解析 --replace 旧文本=新文本（可重复）：返回 [(旧, 新)]，非法输入抛 ValueError。"""
    out = []
    for raw in items or []:
        text = str(raw or "")
        if "=" not in text:
            raise ValueError("--replace 需为 旧文本=新文本：%s" % text[:80])
        old, new = text.split("=", 1)
        if not old:
            raise ValueError("--replace 旧文本不能为空：%s" % text[:80])
        out.append((old, new))
    return out


def cmd_edit(args) -> int:
    """编辑章节：默认只更新已有章节；新建必须 --create（或 --after/--before 隐含）；
    --rename-section/--delete-section 批量重命名或删除章节（不能与正文编辑参数同用）。"""
    renames_raw = getattr(args, "rename_section", None) or []
    deletes_raw = getattr(args, "delete_section", None) or []
    replaces_raw = getattr(args, "replace", None) or []
    section = getattr(args, "section", None)
    if renames_raw or deletes_raw:
        if section or getattr(args, "text", None) or getattr(args, "from_file", None) \
                or getattr(args, "create", False) or getattr(args, "append", False) \
                or getattr(args, "after", None) or getattr(args, "before", None) \
                or replaces_raw:
            print("--rename-section/--delete-section 不能与 --section/--text/--from-file/"
                  "--create/--append/--after/--before/--replace 同用", file=sys.stderr)
            return 2
        try:
            renames = parse_section_renames(renames_raw)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        deletes = []
        for raw in deletes_raw:
            name = str(raw or "").strip()
            if not name:
                print("--delete-section 章节名不能为空", file=sys.stderr)
                return 2
            deletes.append(name)
        with closing(connect()) as conn:
            doc, sections, _ = load_doc(conn, args.id)
            if not doc:
                print("编号不存在: %s" % args.id, file=sys.stderr)
                return 2
            work = [dict(s) for s in sections]
            ops = []
            for old, new in renames:
                target = next((s for s in work
                               if (s.get("heading") or s["kind"]) == old), None)
                if target is None:
                    print("章节不存在：%s" % old, file=sys.stderr)
                    return 2
                if any((s.get("heading") or s["kind"]) == new for s in work):
                    print("章节已存在：%s" % new, file=sys.stderr)
                    return 2
                target["heading"] = new
                ops.append(("rename", target["seq"], old, new))
            required = REQUIRED.get(doc["kind"], [])
            for name in deletes:
                target = next((s for s in work
                               if (s.get("heading") or s["kind"]) == name), None)
                if target is None:
                    print("章节不存在：%s" % name, file=sys.stderr)
                    return 2
                if target["kind"] in required:
                    print("必填章节不可删除：%s（%s 需要 %s）"
                          % (name, doc["kind"], target["kind"]), file=sys.stderr)
                    return 2
                work.remove(target)
                ops.append(("delete", target["seq"], name, None))
            for op, seq, old, new in ops:
                if op == "rename":
                    conn.execute("UPDATE section SET heading=? WHERE doc_id=? AND seq=?",
                                 (new, doc["id"], seq))
                else:
                    conn.execute("DELETE FROM section WHERE doc_id=? AND seq=?",
                                 (doc["id"], seq))
            if any(op == "delete" for op, *_rest in ops):
                # 重排 seq 连续，避免缺口；两段式避免 (doc_id, seq) 主键冲突
                conn.execute("UPDATE section SET seq = seq + 1000 WHERE doc_id=?",
                             (doc["id"],))
                kept = [s for s in work]
                for layout_i, row in enumerate(sorted(kept, key=lambda s: s["seq"]), 1):
                    conn.execute("UPDATE section SET seq=? WHERE doc_id=? AND seq=?",
                                 (layout_i, doc["id"], row["seq"] + 1000))
            conn.execute("UPDATE doc SET updated=? WHERE id=?", (today(), doc["id"]))
            payload = {"renamed": [[a, b] for a, b in renames], "deleted": deletes}
            add_rev(conn, doc["id"], "update", payload)
            sync_mentions(conn)
            conn.commit()
            if not args.no_dump:
                sync_derivatives(conn, include_dump=True)
            else:
                skipped_sync_hint()
            for op, _seq, old, new in ops:
                if op == "rename":
                    print("已重命名 %s / %s -> %s" % (doc["id"], old, new))
                else:
                    print("已删除 %s / %s" % (doc["id"], old))
            return 0
    if replaces_raw:
        if not section:
            print("--replace 需要 --section 指定章节", file=sys.stderr)
            return 2
        if getattr(args, "text", None) or getattr(args, "from_file", None) \
                or getattr(args, "create", False) or getattr(args, "append", False) \
                or getattr(args, "after", None) or getattr(args, "before", None):
            print("--replace 不能与 --text/--from-file/--create/--append/--after/--before 同用",
                  file=sys.stderr)
            return 2
        try:
            replaces = parse_replace_args(replaces_raw)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        with closing(connect()) as conn:
            doc, sections, _ = load_doc(conn, args.id)
            if not doc:
                print("编号不存在: %s" % args.id, file=sys.stderr)
                return 2
            target = next((s for s in sections
                           if (s.get("heading") or s["kind"]) == section), None)
            if target is None:
                print("章节不存在：%s" % section, file=sys.stderr)
                return 2
            new_body = target["body"]
            for old, new in replaces:
                count = new_body.count(old)
                if count == 0:
                    print("未找到要替换的文本：%s" % old[:80], file=sys.stderr)
                    return 2
                if count > 1:
                    print("替换文本出现 %d 次（需唯一匹配）：%s" % (count, old[:80]),
                          file=sys.stderr)
                    return 2
                new_body = new_body.replace(old, new, 1)
            if new_body == target["body"]:
                print("未变更")
                return 0
            conn.execute("UPDATE section SET body=? WHERE doc_id=? AND seq=?",
                         (new_body, doc["id"], target["seq"]))
            conn.execute("UPDATE doc SET updated=? WHERE id=?", (today(), doc["id"]))
            add_rev(conn, doc["id"], "update",
                    {"section": section, "replaced": [[a, b] for a, b in replaces],
                     "body": new_body})
            sync_mentions(conn)
            conn.commit()
            if not args.no_dump:
                sync_derivatives(conn, include_dump=True)
            else:
                skipped_sync_hint()
            print("已替换 %s / %s（%d 处）" % (doc["id"], section, len(replaces)))
            return 0
    if not section:
        print("缺少 --section（或用 --rename-section/--delete-section）",
              file=sys.stderr)
        return 2
    with closing(connect()) as conn:
        doc, sections, _ = load_doc(conn, args.id)
        if not doc:
            print("编号不存在: %s" % args.id, file=sys.stderr)
            return 2
        after = getattr(args, "after", None)
        before = getattr(args, "before", None)
        create = bool(getattr(args, "create", False))
        append = bool(getattr(args, "append", False))
        if after and before:
            print("--after 与 --before 只能二选一", file=sys.stderr)
            return 2
        target = next((s for s in sections
                       if (s.get("heading") or s["kind"]) == args.section), None)
        if target is not None:
            if create:
                print("章节已存在：%s；不能与 --create 同用" % args.section,
                      file=sys.stderr)
                return 2
            if after or before:
                print("提示：章节已存在，--after/--before 位置被忽略", file=sys.stderr)
            if append:
                add_text, err = _resolve_body(args, "")
                if err:
                    print(err, file=sys.stderr)
                    return 2
                if not add_text:
                    print("追加正文不能为空", file=sys.stderr)
                    return 2
                new_body = (target["body"].rstrip() + "\n" + add_text).strip()
            else:
                new_body, err = _resolve_body(args, target["body"])
                if err:
                    print(err, file=sys.stderr)
                    return 2
            if not new_body or new_body == target["body"]:
                print("未变更")
                return 0
            conn.execute("UPDATE section SET body=? WHERE doc_id=? AND seq=?",
                         (new_body, doc["id"], target["seq"]))
            conn.execute("UPDATE doc SET updated=? WHERE id=?", (today(), doc["id"]))
            add_rev(conn, doc["id"], "update",
                    {"section": args.section, "body": new_body})
            sync_mentions(conn)
            conn.commit()
            if not args.no_dump:
                sync_derivatives(conn, include_dump=True)
            else:
                skipped_sync_hint()
            print("已更新 %s / %s" % (doc["id"], args.section))
            return 0
        if not (create or after or before):
            print("章节不存在：%s；新建请加 --create 或 --after/--before <章节>"
                  % args.section, file=sys.stderr)
            return 2
        if append:
            print("--append 只用于已有章节；新建请用 --create 或 --after/--before",
                  file=sys.stderr)
            return 2
        insert_seq = (sections[-1]["seq"] + 1) if sections else 1
        if after or before:
            anchor_name = after or before
            anchor = next((s for s in sections
                           if (s.get("heading") or s["kind"]) == anchor_name), None)
            if anchor is None:
                print("锚点章节不存在: %s" % anchor_name, file=sys.stderr)
                return 2
            anchor_seq = anchor["seq"]
            if after:
                insert_seq, shift_from = anchor_seq + 1, anchor_seq + 1
            else:
                insert_seq, shift_from = anchor_seq, anchor_seq
        new_body, err = _resolve_body(args, "")
        if err:
            print(err, file=sys.stderr)
            return 2
        if not new_body:
            print("新建章节正文不能为空", file=sys.stderr)
            return 2
        if after or before:
            # 两段式重排：先整体后移 1000，再回移 999，避免 (doc_id, seq) 主键冲突
            conn.execute("UPDATE section SET seq = seq + 1000 WHERE doc_id=? AND seq >= ?",
                         (doc["id"], shift_from))
            conn.execute("UPDATE section SET seq = seq - 999 WHERE doc_id=? AND seq >= ?",
                         (doc["id"], shift_from + 1000))
        conn.execute("INSERT INTO section(doc_id,seq,kind,heading,body) VALUES(?,?,?,?,?)",
                     (doc["id"], insert_seq, args.section, args.section, new_body))
        conn.execute("UPDATE doc SET updated=? WHERE id=?", (today(), doc["id"]))
        add_rev(conn, doc["id"], "update",
                {"section": args.section, "body": new_body})
        sync_mentions(conn)
        conn.commit()
        if not args.no_dump:
            sync_derivatives(conn, include_dump=True)
        else:
            skipped_sync_hint()
        print("已新建 %s / %s" % (doc["id"], args.section))
        return 0


def cmd_set(args) -> int:
    """修改字段/就绪度/审批记录；默认同步正文提及，--no-sync-mentions 可关闭。"""
    no_sync = bool(getattr(args, "no_sync_mentions", False))
    sync_wanted = not no_sync
    sync_flag = bool(getattr(args, "sync_mentions", False))
    if no_sync and sync_flag:
        print("--sync-mentions 与 --no-sync-mentions 只能二选一", file=sys.stderr)
        return 2
    fields = ("status", "supersedes", "title", "anchor", "verify", "readiness", "note")
    has_fields = any(getattr(args, name, None) is not None for name in fields)
    if not args.id:
        if has_fields:
            print("缺少文档编号", file=sys.stderr)
            return 2
        if not sync_wanted or not sync_flag:
            print("缺少文档编号", file=sys.stderr)
            return 2
        if not DB.exists():
            return _no_db()
        with closing(connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            sync_mentions(conn)
            conn.commit()
            if not args.no_dump:
                sync_derivatives(conn, include_dump=True)
            else:
                skipped_sync_hint()
        print("正文提及已同步")
        return 0
    with closing(connect()) as conn:
        doc, sections, _ = load_doc(conn, args.id)
        if not doc:
            print("编号不存在: %s" % args.id, file=sys.stderr)
            return 2
        sets, vals, changes = [], [], {}
        if args.status:
            if args.status not in STATUS:
                print("非法状态: %s（可选：%s）" % (args.status, "/".join(STATUS)), file=sys.stderr)
                return 2
            if not SM.is_allowed(doc["kind"], args.status):
                print("状态与类型不匹配：%s（%s）可选：%s" % (
                    args.status, doc["kind"], "/".join(SM.allowed_statuses(doc["kind"]))),
                    file=sys.stderr)
                return 2
            sets.append("status=?")
            vals.append(args.status)
            if args.status == "已删除":
                sets.append("deleted_at=COALESCE(deleted_at, ?)")
                vals.append(today())
            else:
                sets.append("deleted_at=NULL")
            changes["status"] = args.status
        if args.supersedes:
            sets.append("supersedes=?")
            vals.append(normalize_id(args.supersedes))
            changes["supersedes"] = normalize_id(args.supersedes)
        if args.title:
            sets.append("title=?")
            vals.append(args.title)
            changes["title"] = args.title
        if args.anchor is not None:
            sets.append("anchor=?")
            vals.append(args.anchor)
            changes["anchor"] = args.anchor
        if args.verify is not None:
            sets.append("verify=?")
            vals.append(args.verify)
            changes["verify"] = args.verify
        readiness = getattr(args, "readiness", None)
        if readiness is not None:
            value = readiness.strip()
            err = check_readiness(doc["kind"], value)
            if err:
                print(err, file=sys.stderr)
                return 2
            sets.append("readiness=?")
            vals.append(value or None)
            changes["readiness"] = value
        note = getattr(args, "note", None)
        if note is not None:
            note_text = note.strip()
            if not note_text:
                print("--note 内容不能为空", file=sys.stderr)
                return 2
            target = next((s for s in sections
                           if (s.get("heading") or s["kind"]) == "审批记录"), None)
            line = "- %s：%s" % (today(), note_text)
            if target:
                new_body = (target["body"].rstrip() + "\n" + line).strip()
                conn.execute("UPDATE section SET body=? WHERE doc_id=? AND seq=?",
                             (new_body, doc["id"], target["seq"]))
            else:
                seq = (sections[-1]["seq"] + 1) if sections else 1
                conn.execute(
                    "INSERT INTO section(doc_id,seq,kind,heading,body) VALUES(?,?,?,?,?)",
                    (doc["id"], seq, "审批记录", "审批记录", line))
            changes["note"] = note_text
        if not sets and "note" not in changes:
            if not sync_flag:
                print("没有要修改的字段", file=sys.stderr)
                return 2
        if sets:
            sets.append("updated=?")
            vals.append(today())
            vals.append(doc["id"])
            conn.execute("UPDATE doc SET %s WHERE id=?" % ",".join(sets), vals)
        elif "note" in changes:
            conn.execute("UPDATE doc SET updated=? WHERE id=?", (today(), doc["id"]))
        if sets or "note" in changes:
            add_rev(conn, doc["id"], "status" if sets else "update", changes)
        # 默认同步正文提及；--no-sync-mentions 时跳过。
        if sync_wanted:
            sync_mentions(conn)
        conn.commit()
        if not args.no_dump:
            sync_derivatives(conn, include_dump=True)
        else:
            skipped_sync_hint()
    print(json.dumps({"ok": True, "id": doc["id"], "changes": changes,
                      "mentions_synced": sync_wanted}, ensure_ascii=False))
    return 0


def cmd_link(args) -> int:
    with closing(connect()) as conn:
        src, dst = normalize_id(args.src), normalize_id(args.dst)
        for doc_id in (src, dst):
            if not one(conn, "SELECT id FROM doc WHERE id=?", (doc_id,)):
                print("编号不存在: %s" % doc_id, file=sys.stderr)
                return 2
        conn.execute("INSERT INTO link(from_id,to_id,rel) VALUES(?,?,?) "
                     "ON CONFLICT(from_id,to_id,rel) DO UPDATE SET origin='manual' WHERE origin='mention'",
                     (src, dst, args.rel))
        add_rev(conn, src, "link", {"to": dst, "rel": args.rel})
        sync_mentions(conn)
        conn.commit()
        if not args.no_dump:
            sync_derivatives(conn, include_dump=True)
        else:
            skipped_sync_hint()
    print("%s -%s-> %s" % (src, args.rel, dst))
    return 0


def search_documents(conn, query, words, kind=None, status=None, include_archive=False,
                     partial=False, match_label=""):
    return search_view_data(build_view_data(conn), query, words, kind, status, include_archive,
                            partial, match_label)


def _search_vocabulary(args, scope):
    """零命中建议词来源：文档标题/章节、知识库标题、triggers 别名与关键词。"""
    terms = []
    if scope != "knowledge":
        try:
            with closing(open_read_conn(args)) as conn:
                data = build_view_data(conn)
            for doc in data["docs"]:
                terms.append(doc.get("title") or "")
                for section in doc.get("sections") or []:
                    terms.append(section.get("heading") or "")
        except FileNotFoundError:
            pass
    if scope != "docs":
        try:
            kdata = R.knowledge_data(ROOT)
            for item in kdata["files"]:
                terms.append(Path(item["path"]).stem)
                for heading in item["headings"]:
                    terms.append(heading.get("heading") or "")
        except (OSError, UnicodeError):
            pass
        manifest = ROOT / ".agov" / "knowledge" / "triggers.json"
        if manifest.is_file():
            try:
                tdata = json.loads(manifest.read_text(encoding="utf-8"))
            except Exception:
                tdata = None
            if isinstance(tdata, dict):
                aliases = tdata.get("aliases")
                if isinstance(aliases, dict):
                    for key, values in aliases.items():
                        terms.append(str(key))
                        if isinstance(values, list):
                            terms.extend(str(v) for v in values if isinstance(v, str))
                for lib in tdata.get("libraries") or []:
                    if isinstance(lib, dict):
                        terms.append(str(lib.get("id") or ""))
                        terms.append(str(lib.get("hint") or ""))
    return [t for t in terms if t]


def cmd_search(args) -> int:
    scope = getattr(args, "scope", "docs")
    words = R.query_words(args.query)
    if not words or args.limit < 1:
        print("请提供关键词，--limit 至少为 1", file=sys.stderr)
        return 2
    aliases = R.alias_groups(ROOT)

    def run_docs(query_words, partial=False, label=""):
        with closing(open_read_conn(args)) as conn:
            return search_documents(conn, args.query, query_words, args.kind, args.status,
                                    getattr(args, "include_archive", False), partial, label)

    def run_knowledge(query_words, partial=False, label=""):
        return R.search_knowledge(R.knowledge_data(ROOT), query_words, partial, label)

    hits = []
    if scope != "knowledge":
        try:
            hits.extend(run_docs(words))
        except FileNotFoundError:
            if scope == "docs":
                return _no_db()
            print("数据库不存在，本次仅检索知识库", file=sys.stderr)
    if scope != "docs":
        try:
            hits.extend(run_knowledge(words))
        except (OSError, UnicodeError) as exc:
            print("知识库读取失败：%s" % exc, file=sys.stderr)
            return 2
    if not hits and aliases:
        for variant in R.alias_variants(words, aliases):
            if scope != "knowledge":
                try:
                    hits.extend(run_docs(variant, False, "别名扩展"))
                except FileNotFoundError:
                    pass
            if scope != "docs":
                try:
                    hits.extend(run_knowledge(variant, False, "别名扩展"))
                except (OSError, UnicodeError):
                    pass
            if hits:
                break
    if not hits:
        if scope != "knowledge":
            try:
                hits.extend(run_docs(words, True, "部分匹配"))
            except FileNotFoundError:
                pass
        if scope != "docs":
            try:
                hits.extend(run_knowledge(words, True, "部分匹配"))
            except (OSError, UnicodeError):
                pass
    hits.sort(key=lambda item: item[0], reverse=True)
    found = [hit for _, hit in hits[:args.limit]]
    if getattr(args, "json", False):
        print(json.dumps(found, ensure_ascii=False, indent=2))
    else:
        for hit in found:
            if hit["source"] == "knowledge":
                match = ("（%s）" % hit["match"]) if hit.get("match") else ""
                print("%s:%d\t%s\t%s%s" % (hit["path"], hit["line"], hit["section"],
                                           hit["snippet"], match))
                continue
            replacement = hit["replacement_heads"] or hit["superseded_by"]
            status = hit["status"] + ("（后继 %s）" % "、".join(replacement) if replacement else "")
            match = ("（%s）" % hit["match"]) if hit.get("match") else ""
            print("%s\t%s\t%s\t%s%s" % (hit["id"], status, hit["title"], hit["snippet"], match))
            print("  %s · %s · %s" % (hit["kind"], hit["updated"], hit["section"] or "标题"))
        print("提示：可用 --kind <类型> / --status <状态> 过滤；当前 scope=%s" % scope,
              file=sys.stderr)
    if not found:
        print("（无匹配）", file=sys.stderr)
        suggestions = R.suggest_words(args.query, _search_vocabulary(args, scope), limit=5)
        if suggestions:
            print("建议词：" + "、".join(suggestions), file=sys.stderr)
    return 0


def cmd_list(args) -> int:
    try:
        with closing(open_read_conn(args)) as conn:
            ready_col = "readiness" if "readiness" in table_columns(conn) else "NULL AS readiness"
            sql = "SELECT id,kind,title,status,updated,%s FROM doc WHERE 1=1" % ready_col
            params = []
            todo_default = args.kind == "todo" and args.status is None
            if args.kind:
                sql += " AND kind=?"
                params.append(args.kind)
            status = args.status
            if status is None and args.kind == "todo":
                status = "待办"
            if status:
                sql += " AND status=?"
                params.append(status)
            readiness = getattr(args, "readiness", None)
            if readiness:
                if ready_col == "readiness":
                    sql += " AND readiness=?"
                    params.append(readiness)
                else:
                    sql += " AND 0"
            if args.stale:
                sql += " AND updated < ?"
                params.append((date.today() - timedelta(days=args.stale)).isoformat())
            sql += " ORDER BY id"
            items = rows(conn, sql, params)
            held = completed = None
            if todo_default and not args.stale:
                held = one(conn, "SELECT COUNT(*) c FROM doc WHERE kind='todo' AND status='搁置'")["c"]
                completed = one(conn, "SELECT COUNT(*) c FROM doc WHERE kind='todo' AND status='已完成'")["c"]
    except FileNotFoundError:
        return _no_db()
    for d in items:
        tag = ("[%s] " % d["readiness"]) if d.get("readiness") else ""
        print("%s\t%s\t%s\t%s%s" % (d["id"], d["status"], d["updated"], tag, d["title"]))
    if held is not None:
        print("待办 %d 条；已完成 %d 条、搁置 %d 条（仅计数，不列明细）" % (
            len(items), completed, held))
    return 0


def cmd_graph(args) -> int:
    try:
        with closing(open_read_conn(args)) as conn:
            doc_id = normalize_id(args.id)
            data = R.relations(*document_records(conn)).get(doc_id)
            if data is None:
                print("编号不存在: %s" % args.id, file=sys.stderr)
                return 2
    except FileNotFoundError:
        return _no_db()
    print(json.dumps(graph_data(data, doc_id), ensure_ascii=False, indent=2))
    return 0


def graph_data(data, doc_id):
    outgoing = [{"from_id": doc_id, "to_id": edge["id"], "rel": edge["rel"], "origin": "manual"}
                for edge in data["outgoing"]]
    incoming = [{"from_id": edge["id"], "rel": edge["rel"], "origin": "manual"} for edge in data["incoming"]]
    keys = ("mentions", "mentioned_by", "supersedes_chain", "superseded_by", "replacement_heads")
    return {"id": doc_id, "outgoing": outgoing, "incoming": incoming, **{key: data[key] for key in keys}}


def anchors(doc):
    """查询与 R11 使用相同的锚点分隔规则。"""
    return [p.strip() for p in re.split(r"[;,]", doc.get("anchor") or "") if p.strip()]


def repo_path(value: str) -> str:
    """统一两种分隔符，按当前文件系统规则比较完整路径段。"""
    return os.path.normcase(os.path.normpath(value.replace("\\", "/"))).replace("\\", "/")


def strip_fenced_blocks(text: str) -> str:
    """去掉围栏代码块：其中的示例路径不参与 R18 正文路径告警。"""
    return FENCED_BLOCK_RE.sub("", text or "")


def path_tokens(text: str, *, include_dirs: bool = False) -> list:
    """提取正文/命令中的仓库相对路径候选（含扩展名的文件；可选目录）。"""
    out = []
    for match in PATH_TOKEN_RE.finditer(text or ""):
        raw = match.group(1).rstrip(".")
        if not raw or raw.startswith(("http", "www.")) or "://" in raw:
            continue
        token = raw.replace("\\", "/")
        if token.endswith("/"):
            core = token.rstrip("/")
            if include_dirs and core and "/" in core:
                out.append(token)
            continue
        last = token.rsplit("/", 1)[-1]
        if re.search(r"\.[A-Za-z0-9]{1,8}$", last):
            out.append(token)
    return out


def focus_data(conn, task, path, limit):
    """优先直接命中，路径检索再补一跳双向关联。只查证据，不执行条目命令。"""
    query = (path if path is not None else task).strip()
    if not query:
        raise ValueError("查询不能为空")
    docs, sections, links = document_records(conn)
    relations = R.relations(docs, sections, links)
    ranked = {}
    origins = {}
    if path is not None:
        key = repo_path(query)
        if key.startswith(("/", "../")) or key == ".." or re.match(r"^[A-Za-z]:", key):
            raise ValueError("请使用仓库内相对路径")
        for ident, doc in docs.items():
            paths = [repo_path(p) for p in anchors(doc)]
            if key in paths:
                ranked[ident] = (3, "精确锚点")
            elif any(key == "." or p == "." or p.startswith(key + "/") or
                     key.startswith(p + "/") for p in paths):
                ranked[ident] = (2, "同一路径段")
        direct = set(ranked)
        for src in sorted(direct):
            relation = relations[src]
            formal = [edge["id"] for edge in relation["outgoing"] + relation["incoming"]]
            if docs[src]["supersedes"]:
                formal.append(docs[src]["supersedes"])
            for dst in formal + relation["superseded_by"]:
                if dst in docs and (dst not in ranked or ranked[dst][0] < 1):
                    ranked[dst] = (1, "关联 " + src)
                    origins[dst] = "manual"
        for src in sorted(direct):
            for edge in relations[src]["mentions"] + relations[src]["mentioned_by"]:
                dst = edge["id"]
                if dst not in ranked:
                    ranked[dst] = (0, "正文提及 " + src)
                    origins[dst] = "mention"
    else:
        words = set(query.casefold().split())
        bodies = defaultdict(list)
        for s in sections:
            bodies[s["doc_id"]].append(s["body"] or "")
        for ident, doc in docs.items():
            if normalize_id(query) == ident:
                ranked[ident] = (100, "任务编号")
                continue
            fields = (doc["title"], doc["anchor"] or "", "\n".join(bodies[ident]))
            hits = [sum(w in field for w in words) for field in map(str.casefold, fields)]
            if any(hits):
                reason = "、".join(name for name, n in zip(("标题", "锚点", "正文"), hits) if n)
                ranked[ident] = (4 * hits[0] + 2 * hits[1] + hits[2], reason)

    latest = {}
    for r in rows(conn, "SELECT target,ok,run_at FROM check_result WHERE rowid IN "
                        "(SELECT MAX(rowid) FROM check_result WHERE rule='R12' GROUP BY target)"):
        latest[r["target"]] = {"ok": bool(r["ok"]), "at": r["run_at"]}
    result = {"notice": "文档是历史记录，当前行为请核对代码或运行证据。", "groups": {}}
    for status in STATUS:
        ids = [i for i in ranked if docs[i]["status"] == status]
        if not ids:
            continue
        ids.sort(key=lambda i: (ranked[i][0], docs[i]["updated"], i), reverse=True)
        items = []
        for ident in ids[:limit]:
            doc = docs[ident]
            paths = anchors(doc)
            items.append({"id": ident, "title": doc["title"], "updated": doc["updated"],
                          "match": ranked[ident][1], "verify": latest.get(ident),
                          "origin": origins.get(ident),
                          "superseded_by": relations[ident]["superseded_by"],
                          "replacement_heads": relations[ident]["replacement_heads"],
                          "anchors_ok": all((ROOT / p).exists() for p in paths) if paths else None})
        result["groups"][status] = {"total": len(ids), "items": items}
    pending_items, pending_error = read_pending()
    deliveries = delivery_views(rows(conn, "SELECT doc_id,rev,ts,op,payload FROM rev "
                                          "WHERE op IN ('delivery','accept-delivery') ORDER BY doc_id,rev"))
    result["deliveries"] = []
    for ident, entries in deliveries.items():
        for entry in entries:
            artifact = repo_path(entry["path"])
            matches_path = path is not None and (
                key == "." or artifact == key or artifact.startswith(key + "/") or
                key.startswith(artifact + "/"))
            if matches_path or ident in ranked:
                result["deliveries"].append(entry)
    result["deliveries"].sort(key=lambda item: (item["at"], item["task"], item["rev"]), reverse=True)
    result["deliveries"] = result["deliveries"][:limit]
    result["pending"] = pending_items
    result["pending_error"] = pending_error
    result["bootstrap"] = {
        **R.read_routes(ROOT, task, path),
        "pending": _related_pending(pending_items, task, path, set(ranked)),
        "commands": _task_commands(ROOT),
    }
    return result


def render_focus(data):
    lines = [data["notice"]]
    for status, group in data["groups"].items():
        warning = "请勿沿用 " if SM.is_historical(status) else ""
        lines.append("%s%s（显示 %d/%d）" % (warning, status, len(group["items"]), group["total"]))
        for d in group["items"]:
            anchor = {None: "无锚点", True: "锚点存在", False: "锚点缺失"}[d["anchors_ok"]]
            v = d["verify"]
            check = ("通过" if v["ok"] else "失败") + " " + v["at"] if v else "无记录"
            replacement = d["replacement_heads"] or d["superseded_by"]
            suffix = "；后继 " + "、".join(replacement) if replacement else ""
            lines.append("  %s %s（%s，%s，%s，verify %s%s）" %
                         (d["id"], d["title"], d["updated"], d["match"], anchor, check, suffix))
    for item in data.get("deliveries", []):
        result = DELIVERY_STAGES[item["stage"]]
        if item["acceptance"]:
            result += "，用户已验收（%s）" % item["acceptance"]["evidence"]
        elif item["reviewer"] == "user":
            result += "，效果由用户验收"
        lines.append("  %s rev %d %s @ %s（%s）" % (
            item["task"], item["rev"], item["path"], item["artifact_version"], result))
        lines.append("    交付证据 %s；已执行检查 %s" % (
            item["evidence"], "；".join(item["checks"]) or "无记录"))
    boot = data.get("bootstrap") or {}
    if boot.get("libraries"):
        lines.append("命中库：")
        for lib in boot["libraries"]:
            entry = "、".join(lib.get("entry") or []) or "无入口"
            hint = ("；" + lib["hint"]) if lib.get("hint") else ""
            lines.append("  %s → %s（%s%s）" % (lib["id"], entry, lib.get("match", ""), hint))
    for lib in boot.get("excluded", []):
        lines.append("排除库 %s（%s）" % (lib["id"], lib["match"]))
    if boot.get("error"):
        lines.append("知识路由：%s" % boot["error"])
    if boot.get("pending"):
        lines.append("相关挂起：" + "；".join(pending_label(i) for i in boot["pending"][:8]))
    if boot.get("commands"):
        lines.append("校验命令：" + "；".join(boot["commands"]))
    if data.get("pending_error"):
        lines.append("挂起账本异常：%s" % data["pending_error"])
    elif data.get("pending"):
        shown = data["pending"][:8]
        more = "；…等共 %d 项" % len(data["pending"]) if len(data["pending"]) > len(shown) else ""
        lines.append("挂起 %d：%s%s" % (
            len(data["pending"]), "；".join(pending_label(i) for i in shown), more))
    return "\n".join(lines if data["groups"] or data.get("deliveries") else lines + ["无匹配条目"]) + "\n"


def cmd_brief(args) -> int:
    """会话启动视图：只读、可 --json；无库明确报错，不建库。"""
    days = int(getattr(args, "days", 7))
    limit = int(getattr(args, "limit", 8))
    if getattr(args, "all", False):
        limit = 0
    if days < 0 or limit < 0:
        print("--days 必须 >= 0，--limit 必须 >= 0（0 表示全部）", file=sys.stderr)
        return 2
    task, path = getattr(args, "task", None), getattr(args, "path", None)
    focused = task is not None or path is not None
    if focused and limit == 0:
        limit = 10 ** 6
    try:
        with closing(open_read_conn(args)) as conn:
            data = (focus_data(conn, task, path, limit) if focused else
                    brief_data(conn, days=days, limit=limit))
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except FileNotFoundError:
        return _no_db()
    except sqlite3.OperationalError as exc:
        print(locked_error(exc) or "读取文档库失败：%s" % exc, file=sys.stderr)
        return 2
    if getattr(args, "json", False):
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        print(render_focus(data) if focused else render_brief(data), end="")
    return 0


def cmd_check(args) -> int:
    read_only = bool(getattr(args, "read_only", False))
    raw_doc = getattr(args, "doc", None)
    only_doc = normalize_id(raw_doc or "") or None
    if raw_doc is not None and not only_doc:
        print("--doc 需要文档编号", file=sys.stderr)
        return 2
    conn = open_read_conn(args) if read_only else connect()
    if not read_only:
        conn.execute("BEGIN IMMEDIATE")
    docs = rows(conn, "SELECT * FROM doc ORDER BY id")
    ids = {d["id"] for d in docs}
    if only_doc and only_doc not in ids:
        if not read_only:
            conn.rollback()
        conn.close()
        print("编号不存在：%s" % only_doc, file=sys.stderr)
        return 2

    def scoped(doc_id):
        """--doc 只核对目标条目及其关联；未指定时全库校验。"""
        return only_doc is None or doc_id == only_doc

    secs = defaultdict(list)
    for s in rows(conn, "SELECT * FROM section ORDER BY doc_id,seq"):
        secs[s["doc_id"]].append(s)
    revs = {r["doc_id"]: r["c"] for r in
            rows(conn, "SELECT doc_id,COUNT(*) c FROM rev GROUP BY doc_id")}
    failures = []
    warnings = []

    def fail(rule, target, detail):
        failures.append({"rule": rule, "target": target, "detail": detail})

    def warn(rule, target, detail):
        warnings.append({"rule": rule, "target": target, "detail": detail})

    _events, invalid_deliveries = delivery_events(rows(
        conn, "SELECT doc_id,rev,op,payload FROM rev WHERE op IN ('delivery','accept-delivery') "
              "ORDER BY doc_id,rev"))
    for task, revision, detail in invalid_deliveries:
        if scoped(task):
            fail("R16", task, "交付修订 %d：%s" % (revision, detail))

    for d in docs:
        if not scoped(d["id"]):
            continue
        m = re.match(r"^([A-Z])-(\d+)$", d["id"])
        if not m:
            fail("R1", d["id"], "编号格式不合法")
        elif d["seq"] != int(m.group(2)):
            fail("R1", d["id"], "seq 与编号不一致：%s vs %s" % (d["seq"], m.group(2)))
        if d["status"] not in STATUS:
            fail("R2", d["id"], "状态非法：%s" % d["status"])
        elif not SM.is_allowed(d["kind"], d["status"]):
            fail("R2", d["id"], "状态与类型不匹配：%s / %s（可选：%s；旧库运行 ai_doc.py set --sync-mentions 迁移）" % (
                d["kind"], d["status"], "/".join(SM.allowed_statuses(d["kind"]))))
        if not is_date(d["created"]) or not is_date(d["updated"]):
            fail("R3", d["id"], "日期格式非法")
        elif d["updated"] < d["created"]:
            fail("R3", d["id"], "updated 早于 created")
        bodies = {s["kind"]: (s["body"] or "").strip() for s in secs.get(d["id"], [])}
        for need in REQUIRED.get(d["kind"], []):
            if need not in bodies:
                fail("R4", d["id"], "缺 section：%s" % need)
            elif bodies[need] in ("", PLACEHOLDER):
                fail("R4", d["id"], "section 未填写：%s" % need)
        if revs.get(d["id"], 0) < 1:
            fail("R9", d["id"], "缺少 rev 记录")
        readiness = (d.get("readiness") or "").strip()
        if readiness:
            if not SM.readiness_allowed(d["kind"]):
                fail("R17", d["id"], "就绪度仅适用于待办（todo）：%s" % d["kind"])
            elif not SM.is_allowed_readiness(readiness):
                fail("R17", d["id"], "非法就绪度：%s（可选：%s）"
                     % (readiness, "/".join(READINESS)))

    obsolete = {d["id"] for d in docs if d["status"] in SM.HISTORICAL_STATUS}
    live = {d["id"] for d in docs if d["status"] == "生效"}
    stale, replacements = set(), {(d["id"], d["supersedes"]) for d in docs}
    links = rows(conn, "SELECT * FROM link")
    for l in links:
        if l["to_id"] not in ids:
            if scoped(l["from_id"]):
                fail("R5", l["from_id"], "引用不存在：%s" % l["to_id"])
            continue
        if l.get("origin", "manual") == "mention":
            continue
        if l["rel"] == "cites" and l["from_id"] in live and l["to_id"] in obsolete:
            stale.add((l["from_id"], l["to_id"]))
        if l["rel"] == "supersedes":
            replacements.add((l["from_id"], l["to_id"]))
    for src, dst in sorted(stale):
        if scoped(src) or dst == only_doc:
            fail("R14", src, "引用已废弃或已删除条目：%s" % dst)
    doc_map = {d["id"]: d for d in docs}
    all_sections = [s for rows_ in secs.values() for s in rows_]
    desired = R.mention_pairs(doc_map, all_sections, links)
    persisted = R.mention_persisted(links)
    for src, dst in sorted(desired - persisted):
        if not (scoped(src) or dst == only_doc):
            continue
        fail("R15", "%s->%s" % (src, dst),
             "正文提及未写入 link（运行 ai_doc.py set --sync-mentions）")
    for src, dst in sorted(persisted - desired):
        if not (scoped(src) or dst == only_doc):
            continue
        fail("R15", "%s->%s" % (src, dst),
             "link 中存在过期或多余的正文提及（运行 ai_doc.py set --sync-mentions）")
    for l in links:
        if l.get("origin") == "mention" and l["rel"] != "cites" and (
                scoped(l["from_id"]) or l["to_id"] == only_doc):
            fail("R15", "%s->%s" % (l["from_id"], l["to_id"]), "正文提及关系只允许 cites")
    if getattr(args, "review", False):
        mentions = R.mention_evidence(ids, (s for src in live for s in secs[src]))
        for src, dst in sorted(mentions):
            if dst in obsolete and (src, dst) not in stale and (src, dst) not in replacements \
                    and (scoped(src) or dst == only_doc):
                print("复核 R14 %s 正文提及 %s，可能是历史说明" % (src, dst))

    for d in docs:
        if not scoped(d["id"]):
            continue
        seen, cur = set(), d["id"]
        while True:
            nxt = next((x["supersedes"] for x in docs
                        if x["id"] == cur and x.get("supersedes")), None)
            if not nxt:
                break
            if nxt in seen or nxt == d["id"]:
                fail("R6", d["id"], "替代链成环")
                break
            seen.add(nxt)
            cur = nxt

    for d in docs:
        if not scoped(d["id"]):
            continue
        if d["status"] == "已废弃" and SM.requires_successor(d["kind"], d["status"]) and not any(x["supersedes"] == d["id"] for x in docs):
            fail("R7", d["id"], "已废弃但无后继条目")

    cutoff = (date.today() - timedelta(days=90)).isoformat()
    for d in docs:
        if not scoped(d["id"]):
            continue
        if d["status"] == "待办" and d["updated"] < cutoff:
            fail("R8", d["id"], "待办超 90 天未更新：%s" % d["updated"])

    has_rows = any(conn.execute("SELECT COUNT(*) FROM %s" % t).fetchone()[0] for t in TABLES)
    if not DUMP.exists():
        if has_rows:                     # 空库不要求 dump
            fail("R10", "dump", "缺少 dump：运行 ai_doc.py dump")
    else:
        raw = DUMP.read_text(encoding="utf-8", errors="replace").splitlines()
        actual = raw[1:] if raw and raw[0].startswith("-- agent docs dump") else raw
        expected = "\n".join(dump_body(conn)).splitlines()
        if actual != expected:           # 比内容而不是只比行数，避免内容和 dump 漂移
            fail("R10", "dump", "dump 与 DB 内容不一致，运行 ai_doc.py dump")

    for d in docs:
        if not scoped(d["id"]):
            continue
        missing = [p for p in anchors(d) if not (ROOT / p).exists()]
        if missing:
            fail("R11", d["id"], "锚点路径不存在：%s" % ", ".join(missing))

    for d in docs:
        if not scoped(d["id"]) or d["status"] in SM.HISTORICAL_STATUS:
            continue
        if d["kind"] == "todo" and d["status"] in ("已完成", "搁置"):
            continue
        missing_paths = []
        for s in secs.get(d["id"], []):
            for token in path_tokens(strip_fenced_blocks(s.get("body") or "")):
                if token in missing_paths:
                    continue
                segments = token.rstrip("/").split("/")
                if ".." in segments or token.startswith("releases/"):
                    continue
                # 斜杠并列的简写（如 mode.py/gate.py）不是路径
                if any(re.search(r"[^./]\.[A-Za-z0-9]{1,8}$", seg) for seg in segments[:-1]):
                    continue
                # 补丁是发布期临时产物，历史记录中消失属正常
                if token.endswith(".patch") or "YYYY" in token:
                    continue
                if not (ROOT / token).exists():
                    missing_paths.append(token)
        if missing_paths:
            shown = "、".join(missing_paths[:8])
            more = " 等 %d 个" % len(missing_paths) if len(missing_paths) > 8 else ""
            warn("R18", d["id"], "正文路径不存在：%s%s" % (shown, more))
        if d["kind"] == "todo" and d["status"] == "待办":
            total_chars = sum(len(s.get("body") or "") for s in secs.get(d["id"], []))
            items = sum(len(re.findall(r"(?m)^\s*(?:[-*]|\d+[.)])\s+", s.get("body") or ""))
                        for s in secs.get(d["id"], []))
            if items >= TODO_WARN_ITEMS or total_chars >= TODO_WARN_CHARS:
                warn("R19", d["id"], "待办过载：子项 %d / 正文 %d 字（阈值 %d / %d），建议拆分"
                     % (items, total_chars, TODO_WARN_ITEMS, TODO_WARN_CHARS))

    stale_derived = []
    for entry in derived_differences(conn):
        prefix, command, label = entry["prefix"], entry["command"], entry["label"]
        if entry["error"]:
            fail("R13", prefix or "export", "无法核对派生物：%s；运行 %s"
                 % (entry["error"], command))
            stale_derived.append((label, 0, command))
            continue
        for name, detail in entry["differences"]:
            fail("R13", prefix + name, "%s：运行 %s" % (detail, command))
        if entry["differences"]:
            stale_derived.append((label, len(entry["differences"]), command))

    pending = [d for d in docs if (d.get("verify") or "").strip() and scoped(d["id"])]
    verify_wanted = bool(getattr(args, "verify", False)) and not read_only
    if not read_only:
        conn.rollback()
    passed = []
    if verify_wanted:
        for d in pending:
            cmd = (d.get("verify") or "").strip()
            try:
                proc = subprocess.run(cmd, shell=True, cwd=str(ROOT),
                                      capture_output=True, text=True, timeout=60)
            except subprocess.TimeoutExpired:
                fail("R12", d["id"], "校验超时（60s）：%s" % cmd)
                continue
            except Exception as exc:
                fail("R12", d["id"], "校验无法执行：%s（%s）" % (cmd, exc))
                continue
            if proc.returncode != 0:
                tail = (proc.stderr or proc.stdout or "").strip().splitlines()
                fail("R12", d["id"], "校验失败(exit %d)：%s%s" % (
                    proc.returncode, cmd, ("；" + tail[-1][:120]) if tail else ""))
            else:
                passed.append(d["id"])

    if not read_only:                    # 只读模式不写 telemetry
        run_at = datetime.now().isoformat(timespec="seconds")
        conn.executemany("INSERT INTO check_result VALUES(?,?,?,?,?)",
                         [(run_at, "R12", ident, 1, "") for ident in passed])
        for f in failures:
            conn.execute("INSERT INTO check_result VALUES(?,?,?,?,?)",
                         (run_at, f["rule"], f["target"], 0, f["detail"]))
        conn.execute("INSERT INTO check_result VALUES(?,?,?,?,?)",
                     (run_at, "SUMMARY", only_doc or "%d docs" % len(docs),
                      1 if not failures else 0, "%d 项不通过" % len(failures)))
        conn.commit()

    for f in failures:
        print("FAIL  %-4s %-10s %s" % (f["rule"], f["target"], f["detail"]))
    for w in warnings:
        print("WARN  %-4s %-10s %s" % (w["rule"], w["target"], w["detail"]))
    for label, count, command in stale_derived:
        state = ("%d 个派生文件过期或缺失" % count) if count else "无法核对"
        print("派生过期提示：%s %s；重建命令：py -3 .agov/docs/%s" % (label, state, command))
    if read_only and pending:
        for d in pending:
            cmd = (d.get("verify") or "").strip()
            paths = list(dict.fromkeys(path_tokens(cmd, include_dirs=True)))
            missing = [p for p in paths if not (ROOT / p).exists()]
            if missing:
                print("VERIFY %s: %s（路径缺失：%s）" % (d["id"], cmd, ", ".join(missing)))
            elif paths:
                print("VERIFY %s: %s（路径存在：%s）" % (d["id"], cmd, ", ".join(paths)))
            else:
                print("VERIFY %s: %s（无路径目标）" % (d["id"], cmd))
    if pending and not verify_wanted:
        if read_only:
            print("未执行 %d 条 verify（--read-only 不执行外部命令；需由人工终端/CI 加 --verify 执行）"
                  % len(pending))
        else:
            print("未执行 %d 条 verify（由人工终端/CI 加 --verify 执行）" % len(pending))
    if warnings:
        print("提示：%d 条告警（不阻断，R18 正文路径/R19 待办过载）" % len(warnings))
    if only_doc:
        print("\n%s 单条收尾校验：%d 项不通过" % (only_doc, len(failures)))
    else:
        print("\n%d 篇文档，%d 项不通过" % (len(docs), len(failures)))
    conn.close()
    return 0 if not failures else 2


def cmd_dump(args) -> int:
    try:
        with closing(open_publish_conn()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            path = Path(args.out) if args.out else DUMP
            dump_db(conn, path)
    except sqlite3.OperationalError:
        if DB.is_file():
            raise
        return _no_db()
    print(str(path))
    return 0


def cmd_load(args) -> int:
    src = Path(args.inp)
    if not src.exists():
        print("找不到 dump: %s" % src, file=sys.stderr)
        return 2
    try:
        with closing(sqlite3.connect(":memory:")) as restored:
            restored.row_factory = sqlite3.Row
            restored.set_authorizer(lambda action, *args: sqlite3.SQLITE_DENY
                                    if action in (sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH)
                                    else sqlite3.SQLITE_OK)
            restored.executescript(src.read_text(encoding="utf-8"))
            tables = {row[0] for row in restored.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            if not set(TABLES).issubset(tables):
                raise ValueError("dump 缺少文档真源表")
            restored.executescript(DDL)
            migrate(restored)
            for table in TABLES:
                restored.execute("SELECT %s FROM %s LIMIT 0" % (",".join(COLUMNS[table]), table))
            with closing(sqlite3.connect(DB)) as conn:
                restored.backup(conn)
    except (OSError, ValueError, sqlite3.Error) as exc:
        print("无法恢复 dump：%s" % exc, file=sys.stderr)
        return 2
    print("已从 %s 重建 %s" % (src, DB))
    return 0


def cmd_backup(args) -> int:
    if not DB.exists():
        print("尚无数据库", file=sys.stderr)
        return 2
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    name = "docs-%s.db" % datetime.now().strftime("%Y%m%d-%H%M%S")
    dst = BACKUP_DIR / name
    with closing(sqlite3.connect(DB)) as src, closing(sqlite3.connect(dst)) as out:
        src.backup(out)                 # 走 SQLite backup API，包含 WAL 中已提交数据
    print(str(dst))
    return 0


def cmd_export(args) -> int:
    """生成阅读层：md 镜像、00-索引.md、docs.json（开放契约）与 index.html（查看页）。"""
    if not DB.exists():
        return _no_db()
    view = getattr(args, "view", False)
    if view and not args.out:
        print("export --view 需要 --out <目录>，例如 --out .agov/view", file=sys.stderr)
        return 2
    try:
        with closing(open_publish_conn()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            bundle = view_bundle(conn)
            if view:
                print("已生成预览 → %s" % write_preview(conn, args.out, bundle))
            else:
                out_dir, count = export_all(conn, args.out, bundle)
                print("%d 篇 → %s（md / %s / %s）" % (count, out_dir, VIEW_JSON, VIEW_HTML))
            for directory, label, renderer, command in (
                    (DOCS / "export", "正式镜像", reading_files, "ai_doc.py export"),
                    (ROOT / ".agov" / "view", "本地预览", preview_files,
                     "ai_doc.py export --view --out .agov/view")):
                if not directory.is_dir():
                    print("%s：%s" % (label, "未启用" if label == "本地预览" else "缺失"))
                    print("  重建命令：%s" % command)
                    continue
                try:
                    differences, record = publication_issues(
                        directory, bundle, dict(renderer(conn, bundle)))
                    if record.get("state") == "writing":
                        state, snapshot = "发布未完成", record.get("previous") or "无完成记录"
                    else:
                        state = "过期或缺失" if differences else "最新"
                        snapshot = record.get("snapshot", "旧版未登记")
                except (OSError, ValueError) as exc:
                    state, snapshot = "无法核对（%s）" % exc, "未知"
                print("%s：%s（记录 %s，当前 %s）" % (label, state, snapshot, bundle["snapshot"]))
                if state != "最新":
                    print("  重建命令：%s" % command)
    except (OSError, ValueError, ImportError, sqlite3.Error) as exc:
        print("无法发布：%s" % exc, file=sys.stderr)
        return 2
    return 0


def cmd_sync(args=None) -> int:
    """一次刷新 dump + 正式 export + 已启用的本地预览，并提示知识库校验；--quiet 减少输出。"""
    quiet = bool(getattr(args, "quiet", False))
    if not DB.exists():
        return _no_db()
    try:
        with closing(open_publish_conn()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                dump_db(conn)
                bundle = view_bundle(conn)
                export_all(conn, None, bundle)
                preview = ROOT / ".agov" / "view"
                preview_state = "已刷新"
                if preview.is_dir():
                    write_preview(conn, preview, bundle)
                else:
                    preview_state = "未启用（跳过）"
                if not quiet:
                    print("已刷新：docs.dump.sql、.agov/docs/export、.agov/view（%s）" % preview_state)
            finally:
                conn.rollback()
    except (OSError, ValueError, ImportError, sqlite3.Error) as exc:
        print("同步失败：%s" % exc, file=sys.stderr)
        return 2
    if not quiet:
        print("提示：知识库改动仍需运行 check_knowledge --strict 并同步 00-索引.md；结构校验用 ai_doc.py check")
    return 0


def parse_anchor_maps(items) -> list:
    """解析 --map 旧路径=新路径（可重复）；非法输入抛 ValueError。"""
    out, seen = [], set()
    for raw in items or []:
        text = str(raw or "")
        if "=" not in text:
            raise ValueError("--map 需为 旧路径=新路径：%s" % text[:80])
        old, new = text.split("=", 1)
        old = old.strip().replace("\\", "/").rstrip("/")
        new = new.strip().replace("\\", "/").rstrip("/")
        if not old or not new:
            raise ValueError("--map 新旧路径不能为空：%s" % text[:80])
        if old in seen:
            raise ValueError("--map 旧路径重复：%s" % old)
        seen.add(old)
        out.append((old, new))
    return out


def _remap_path(token: str, ordered: list) -> str:
    norm = token.replace("\\", "/")
    trailing = norm.endswith("/")
    core = norm.rstrip("/")
    changed = core
    for old, new in ordered:
        if core == old:
            changed = new
            break
        if core.startswith(old + "/"):
            changed = new + core[len(old):]
            break
    if trailing:
        changed += "/"
    return changed


def remap_anchor_value(value: str, maps: list) -> str:
    """按锚点分隔口径替换整段或路径前缀（最长前缀优先），保序去重；返回新锚点串。"""
    ordered = sorted(maps, key=lambda item: len(item[0]), reverse=True)
    parts = anchors({"anchor": value})
    out = []
    for part in parts:
        changed = _remap_path(part, ordered)
        if changed not in out:
            out.append(changed)
    return ";".join(out)


def remap_body_text(text: str, maps: list) -> str:
    """替换正文中的路径 token（最长前缀优先）；保留原文其余字符与标点。"""
    ordered = sorted(maps, key=lambda item: len(item[0]), reverse=True)

    def repl(match):
        raw = match.group(1)
        core = raw.rstrip(".")
        suffix = raw[len(core):]
        if not core or core.startswith(("http", "www.")) or "://" in core:
            return raw
        return _remap_path(core, ordered) + suffix

    return PATH_TOKEN_RE.sub(repl, text or "")


def shadowed_map_warnings(maps: list) -> list:
    """列出被更长前缀遮蔽的映射：短映射前缀命中长映射前缀时以长映射为准。"""
    out = []
    for short, s_new in maps:
        longer = [(old, new) for old, new in maps
                  if old != short and old.startswith(short + "/")]
        if longer:
            out.append("警告：映射 %s=%s 被更长前缀 %s 遮蔽（命中后者前缀时以后者为准）"
                       % (short, s_new, "、".join("%s=%s" % item for item in longer)))
    return out


def repo_path_candidates(limit: int = 2000) -> list:
    """列出仓库内相对路径，供失效锚点给修正建议（跳过常见噪音目录）。"""
    skip = {".git", "__pycache__", ".venv", "node_modules", "backup", "dist"}
    out = []
    for base, dirs, files in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in skip]
        rel_base = Path(base).relative_to(ROOT).as_posix()
        for name in dirs + files:
            rel = name if rel_base == "." else rel_base + "/" + name
            out.append(rel.replace("\\", "/"))
            if len(out) >= limit:
                return out
    return out


def anchor_fix_suggestion(path: str, candidates: list) -> str:
    """为失效锚点找最相近的仓库内路径，返回修正建议（可为空串）。"""
    norm = path.replace("\\", "/").strip("/")
    miss = norm.split("/")
    best = None
    for cand in candidates:
        parts = cand.strip("/").split("/")
        if not parts or parts == miss:
            continue
        n = 0
        while n < min(len(miss), len(parts)) and miss[-1 - n] == parts[-1 - n]:
            n += 1
        if n == 0:
            continue
        score = (n, parts[-1] == miss[-1])
        if best is None or score > best[0]:
            best = (score, cand, n)
    if best is None:
        return ""
    _score, cand, n = best
    miss_prefix = "/".join(miss[:-n])
    cand_prefix = "/".join(cand.strip("/").split("/")[:-n])
    if miss_prefix and cand_prefix and miss_prefix != cand_prefix:
        return "（建议：--map %s=%s，候选 %s）" % (miss_prefix, cand_prefix, cand)
    return "（建议：候选路径 %s）" % cand


def cmd_remap_anchor(args) -> int:
    """批量迁移文档锚点路径（--body 同时替换正文路径）：--map 可重复；--dry-run 只预览不写库。"""
    dry = bool(getattr(args, "dry_run", False))
    body_mode = bool(getattr(args, "body", False))
    if getattr(args, "read_only", False) and not dry:
        print("--read-only remap-anchor 需同时带 --dry-run（只预览不写库）", file=sys.stderr)
        return 2
    try:
        maps = parse_anchor_maps(args.map)
        if args.map_file:
            path = Path(args.map_file)
            if not path.is_file():
                raise ValueError("映射文件不存在：%s" % args.map_file)
            lines = [ln.strip() for ln in path.read_text(encoding="utf-8").splitlines()]
            lines = [ln for ln in lines if ln and not ln.startswith("#")]
            maps = parse_anchor_maps([str(x) for x in (args.map or [])] + lines)
    except (OSError, ValueError) as exc:
        print("映射参数非法：%s" % exc, file=sys.stderr)
        return 2
    if not maps:
        print("至少提供一个 --map 旧路径=新路径 或 --map-file", file=sys.stderr)
        return 2
    if not DB.exists():
        return _no_db()

    def scan(conn):
        changes, body_changes, missing, mentions = [], [], [], set()
        olds = [old for old, _new in maps]
        for doc in rows(conn, "SELECT id,anchor FROM doc WHERE anchor IS NOT NULL AND anchor<>'' ORDER BY id"):
            new_value = remap_anchor_value(doc["anchor"], maps)
            if new_value != doc["anchor"]:
                changes.append((doc["id"], doc["anchor"], new_value))
            for p in anchors({"anchor": new_value}):
                if not (ROOT / p).exists():
                    missing.append((doc["id"], p))
        for sec in rows(conn, "SELECT doc_id,seq,heading,kind,body FROM section ORDER BY doc_id,seq"):
            body = sec["body"] or ""
            if body_mode:
                new_body = remap_body_text(body, maps)
                if new_body != body:
                    body_changes.append((sec["doc_id"], sec["seq"],
                                         sec["heading"] or sec["kind"], new_body))
            else:
                norm = body.replace("\\", "/")
                if any(old in norm for old in olds):
                    mentions.add(sec["doc_id"])
        return changes, body_changes, missing, sorted(mentions)

    if dry:
        for line in shadowed_map_warnings(maps):
            print(line, file=sys.stderr)
        with closing(connect(read_only=True)) as conn:
            changes, body_changes, missing, mentions = scan(conn)
        for doc_id, before, after in changes:
            print("将改 %s：%s -> %s" % (doc_id, before, after))
        for doc_id, _seq, heading, _new_body in body_changes:
            print("将改 %s / %s 正文路径" % (doc_id, heading))
        candidates = repo_path_candidates() if missing else []
        for doc_id, path in missing:
            tip = anchor_fix_suggestion(path, candidates)
            print("警告：替换后锚点仍不存在：%s %s%s" % (doc_id, path, tip), file=sys.stderr)
        if mentions:
            print("正文仍提及旧路径的条目（需人工 edit 或加 --body，不自动改正文）：%s" % "、".join(mentions))
        extra = ("、%d 个章节正文" % len(body_changes)) if body_changes else ""
        print("预览：%d 篇文档锚点将变更%s（--dry-run 未写库）" % (len(changes), extra))
        return 0

    for line in shadowed_map_warnings(maps):
        print(line, file=sys.stderr)
    with closing(connect()) as conn:
        conn.execute("BEGIN IMMEDIATE")
        changes, body_changes, missing, mentions = scan(conn)
        for doc_id, before, after in changes:
            conn.execute("UPDATE doc SET anchor=?, updated=? WHERE id=?",
                         (after, today(), doc_id))
            add_rev(conn, doc_id, "anchor", {"from": before, "to": after})
            print("已改 %s：%s -> %s" % (doc_id, before, after))
        for doc_id, seq, heading, new_body in body_changes:
            conn.execute("UPDATE section SET body=? WHERE doc_id=? AND seq=?",
                         (new_body, doc_id, seq))
            conn.execute("UPDATE doc SET updated=? WHERE id=?", (today(), doc_id))
            add_rev(conn, doc_id, "update", {"section": heading, "body": new_body})
            print("已改 %s / %s 正文路径" % (doc_id, heading))
        if changes or body_changes:
            sync_mentions(conn)
        conn.commit()
        if (changes or body_changes) and not getattr(args, "no_dump", False):
            sync_derivatives(conn, include_dump=True)
        elif changes or body_changes:
            skipped_sync_hint()
    candidates = repo_path_candidates() if missing else []
    for doc_id, path in missing:
        tip = anchor_fix_suggestion(path, candidates)
        print("警告：替换后锚点仍不存在：%s %s%s" % (doc_id, path, tip), file=sys.stderr)
    if mentions:
        print("正文仍提及旧路径的条目（需人工 edit 或加 --body，不自动改正文）：%s" % "、".join(mentions))
    if body_changes:
        print("已迁移 %d 篇文档的锚点、%d 个章节正文（映射 %d 条）"
              % (len(changes), len(body_changes), len(maps)))
    elif changes:
        print("已迁移 %d 篇文档的锚点（映射 %d 条）" % (len(changes), len(maps)))
    else:
        print("没有锚点命中映射（未修改）")
    return 0


def cmd_import_md(args) -> int:
    src = Path(args.dir)
    if not src.exists():
        print("目录不存在: %s" % src, file=sys.stderr)
        return 2
    imported, skipped, conflicts = 0, 0, []
    with closing(connect()) as conn:
        for f in sorted(src.rglob("*.md")):
            text = f.read_text(encoding="utf-8", errors="replace")
            first = text.splitlines()[0].strip() if text.strip() else ""
            m = re.match(r"^#\s*([A-Z])-(\d+)\s*(.*)$", first)
            if not m:
                skipped += 1
                continue
            prefix, num, title = m.group(1), int(m.group(2)), m.group(3).strip()
            doc_id = "%s-%03d" % (prefix, num)
            if one(conn, "SELECT id FROM doc WHERE id=?", (doc_id,)):
                conflicts.append("%s <- %s" % (doc_id, f.name))
                continue
            kind = KIND_BY_PREFIX.get(prefix, "draft")
            meta = {}
            for line in text.splitlines()[1:15]:
                mm = re.match(r"^-\s*(更新时间|状态|来源)\s*[：:]\s*(.+)$", line.strip())
                if mm:
                    meta[mm.group(1)] = mm.group(2).strip()
            updated = meta.get("更新时间", today())
            if not is_date(updated):
                updated = today()
            raw_status = meta.get("状态")
            if kind == "todo" and raw_status == "生效":
                status = "已完成"
            elif raw_status and SM.is_allowed(kind, raw_status):
                status = raw_status
            else:
                status = SM.default_status(kind)
            parts = re.split(r"^##\s+", text, flags=re.M)
            sections = []
            for p in parts[1:]:
                head, _, body = p.partition("\n")
                sections.append((head.strip(), body.strip()))
            conn.execute("INSERT INTO doc(id,kind,title,status,seq,created,updated) "
                         "VALUES(?,?,?,?,?,?,?)",
                         (doc_id, kind, title, status, num, updated, updated))
            for i, (head, body) in enumerate(sections, start=1):
                conn.execute("INSERT INTO section(doc_id,seq,kind,heading,body) "
                             "VALUES(?,?,?,?,?)", (doc_id, i, head or "正文", head, body))
            add_rev(conn, doc_id, "create", {"source": f.name})
            imported += 1
        sync_mentions(conn)
        conn.commit()
        if not args.no_dump:
            sync_derivatives(conn, include_dump=True)
        else:
            skipped_sync_hint()
    print("导入 %d 篇，跳过 %d 个无编号文件" % (imported, skipped))
    for c in conflicts:
        print("  编号重复，未导入：%s" % c)
    return 0


# ------------------------------------------------------------------ 入口

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="agent docs store", allow_abbrev=False)
    p.add_argument("--read-only", action="store_true",
                   help="只读：不建库、不写库、不执行 verify（写在子命令之前）")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(name, **kw):
        return sub.add_parser(name, allow_abbrev=False, **kw)

    n = add("new", help="新建条目并分配编号")
    n.add_argument("--kind", required=True, choices=list(PREFIX.keys()))
    n.add_argument("--title", required=True)
    n.add_argument("--status", default=None, help="初始状态（默认按类型；须与类型匹配）")
    n.add_argument("--section", action="append", default=None,
                   help="章节正文 名称=正文（可重复；未给的必填段写占位）")
    n.add_argument("--section-file", action="append", default=None,
                   help="章节正文 名称=路径（可重复；从 UTF-8 文件读正文）")
    n.add_argument("--anchor", default=None, help="关联的代码路径，多个用分号分隔")
    n.add_argument("--verify", default=None, help="校验这条结论是否仍成立的命令")
    n.add_argument("--readiness", default=None,
                   help="待办就绪度（仅 todo）：%s" % "/".join(READINESS))
    n.add_argument("--no-dump", action="store_true")
    n.set_defaults(func=cmd_new)

    pp = add("promote-pending", help="把挂起账本 proposed 项转正为 T-xxx 并 resolve --ref")
    pp.add_argument("id", nargs="*", help="指定 P-xxx；缺省为全部 open proposed")
    pp.add_argument("--no-dump", action="store_true")
    pp.set_defaults(func=cmd_promote_pending)

    g = add("get", help="读取条目（可多个编号，按输入顺序去重输出）")
    g.add_argument("id", nargs="+")
    g.add_argument("--format", default="md", choices=["md", "json", "text"])
    g.add_argument("--section", default=None)
    g.add_argument("--summary", action="store_true", help="只输出条目摘要（可与 --format json 组合；多编号时逐条输出）")
    g.set_defaults(func=cmd_get)

    e = add("edit", help="编辑某个 section（或重命名/删除章节）")
    e.add_argument("id")
    e.add_argument("--section", default=None)
    e.add_argument("--text", default=None, help="直接给出正文，不打开编辑器")
    e.add_argument("--from-file", default=None, help="从文件读正文（- 读 stdin），不打开编辑器")
    e.add_argument("--create", action="store_true",
                   help="新建章节（章节不存在时必填；--after/--before 隐含新建）")
    e.add_argument("--append", action="store_true",
                   help="追加到已有章节末尾（换行分隔；只用于已有章节）")
    e.add_argument("--after", default=None, help="新建 section 时插到指定章节之后")
    e.add_argument("--before", default=None, help="新建 section 时插到指定章节之前")
    e.add_argument("--rename-section", action="append", default=None, metavar="旧名=新名",
                   help="重命名章节标题（可重复；不能与 --section 同用）")
    e.add_argument("--delete-section", action="append", default=None, metavar="名称",
                   help="删除章节（可重复；必填章节不可删）")
    e.add_argument("--replace", action="append", default=None, metavar="旧文本=新文本",
                   help="在指定章节正文内做唯一匹配替换（可重复；需配合 --section）")
    e.add_argument("--no-dump", action="store_true")
    e.set_defaults(func=cmd_edit)

    s = add("set", help="改状态/替代关系/标题/锚点/就绪度/审批记录")
    s.add_argument("id", nargs="?")
    s.add_argument("--sync-mentions", action="store_true",
                   help="兼容旧参数：默认已同步正文提及，保留不报错")
    s.add_argument("--no-sync-mentions", action="store_true",
                   help="本次修改不自动同步正文提及（默认同步）")
    s.add_argument("--status", default=None)
    s.add_argument("--supersedes", default=None)
    s.add_argument("--title", default=None)
    s.add_argument("--anchor", default=None)
    s.add_argument("--verify", default=None)
    s.add_argument("--readiness", default=None,
                   help="待办就绪度（仅 todo）：%s；传空串清除" % "/".join(READINESS))
    s.add_argument("--note", default=None,
                   help="追加带日期的审批记录到「审批记录」章节")
    s.add_argument("--no-dump", action="store_true")
    s.set_defaults(func=cmd_set)

    l = add("link", help="建立引用关系")
    l.add_argument("src")
    l.add_argument("dst")
    l.add_argument("--rel", default="cites",
                   choices=["cites", "supersedes", "blocks", "part_of", "implements"])
    l.add_argument("--no-dump", action="store_true")
    l.set_defaults(func=cmd_link)

    de = add("deliver", help="追加交付证据或用户验收记录")
    de.add_argument("task", help="任务文档编号")
    action = de.add_mutually_exclusive_group(required=True)
    action.add_argument("--stage", choices=DELIVERY_STAGES)
    action.add_argument("--accept", type=int, metavar="REV", help="用户已确认的交付修订")
    de.add_argument("--path", help="仓库相对产物路径")
    de.add_argument("--artifact-version", help="产物摘要或其他可复核版本")
    de.add_argument("--reviewer", choices=("user",), help="素材效果验收方")
    de.add_argument("--check", action="append", default=[], help="实际执行的检查和结果，可重复")
    de.add_argument("--evidence", required=True, help="交付依据或用户明确确认的记录")
    de.set_defaults(func=cmd_deliver)

    q = add("search", help="检索标题与正文")
    q.add_argument("query")
    q.add_argument("--kind", default=None, choices=list(PREFIX.keys()))
    q.add_argument("--status", default=None, choices=STATUS)
    q.add_argument("--limit", type=int, default=20)
    q.add_argument("--include-archive", action="store_true", help="包含已废弃与已删除条目")
    q.add_argument("--scope", choices=("docs", "knowledge", "all"), default="docs")
    q.add_argument("--json", action="store_true", help="结构化输出")
    q.set_defaults(func=cmd_search)

    ls = add("list", help="列表")
    ls.add_argument("--kind", default=None, choices=list(PREFIX.keys()))
    ls.add_argument("--status", default=None, choices=STATUS,
                    help="默认：--kind todo 时只列「待办」")
    ls.add_argument("--stale", type=int, default=None, help="超过 N 天未更新")
    ls.add_argument("--readiness", default=None, choices=READINESS,
                    help="按待办就绪度过滤")
    ls.set_defaults(func=cmd_list)

    gr = add("graph", help="查看引用与替代链")
    gr.add_argument("id")
    gr.set_defaults(func=cmd_graph)

    br = add("brief", help="会话启动视图：待办、近 N 天更新与入口（只读）")
    focus = br.add_mutually_exclusive_group()
    focus.add_argument("--task", help="空格分隔关键词，匹配标题、锚点或正文")
    focus.add_argument("--path", help="按仓库相对路径查询锚点与一跳关联")
    br.add_argument("--days", type=int, default=7, help="近期更新窗口天数（默认 7）")
    br.add_argument("--limit", type=int, default=8,
                    help="列表最多显示条数（默认 8；0 表示全部）")
    br.add_argument("--all", action="store_true", help="列出全部待办（等价 --limit 0）")
    br.add_argument("--json", action="store_true", help="结构化输出")
    br.set_defaults(func=cmd_brief)

    c = add("check", help="跑规则校验")
    c.add_argument("--doc", default=None, metavar="编号",
                   help="只校验指定编号的单条收尾项（编号/引用/状态/导出同步）")
    c.add_argument("--review", action="store_true", help="额外提示正文中提及的失效编号")
    c.add_argument("--verify", action="store_true",
                   help="执行每个条目的 verify 命令（人工终端/CI 用；agent 非只读会被拒）")
    c.set_defaults(func=cmd_check)

    d = add("dump", help="导出文本 dump")
    d.add_argument("--out", default=None)
    d.set_defaults(func=cmd_dump)

    ld = add("load", help="从 dump 重建数据库")
    ld.add_argument("--in", dest="inp", required=True)
    ld.set_defaults(func=cmd_load)

    b = add("backup", help="快照当前数据库")
    b.set_defaults(func=cmd_backup)

    ex = add("export", help="导出阅读层：markdown 镜像、00-索引.md、docs.json、index.html（同一预览页）")
    ex.add_argument("--out", default=None)
    ex.add_argument("--view", action="store_true", help="生成文档、知识库和 AI 查询预览（需 --out）")
    ex.set_defaults(func=cmd_export)

    sy = add("sync", help="一次刷新 dump、export 与已启用的 .agov/view 预览")
    sy.add_argument("--quiet", action="store_true", help="减少输出：成功时不打印刷新/提示信息")
    sy.set_defaults(func=cmd_sync)

    ra = add("remap-anchor", help="批量迁移文档锚点路径（--map 旧=新 可重复；--body 同时改正文）")
    ra.add_argument("--map", action="append", default=[], metavar="旧=新",
                    help="整段或路径前缀替换，可重复")
    ra.add_argument("--map-file", default=None, help="映射文件：每行一个 旧=新（# 开头为注释）")
    ra.add_argument("--body", action="store_true",
                    help="同时替换章节正文中的路径 token（默认只改锚点）")
    ra.add_argument("--dry-run", action="store_true", help="只预览命中，不写库")
    ra.add_argument("--no-dump", action="store_true")
    ra.set_defaults(func=cmd_remap_anchor)

    im = add("import-md", help="把旧 markdown 批量导入")
    im.add_argument("--dir", required=True)
    im.add_argument("--no-dump", action="store_true")
    im.set_defaults(func=cmd_import_md)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    if getattr(args, "read_only", False):
        if args.cmd not in RO_CMDS:
            print("--read-only 只支持：%s" % "/".join(sorted(RO_CMDS)), file=sys.stderr)
            return 2
        if not DB.exists() and not (args.cmd == "search" and args.scope != "docs"):
            print("数据库不存在：%s（只读模式不建库）" % DB, file=sys.stderr)
            return 2
    try:
        return args.func(args)
    except sqlite3.OperationalError as exc:
        message = locked_error(exc)
        if not message:
            raise
        print(message, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
