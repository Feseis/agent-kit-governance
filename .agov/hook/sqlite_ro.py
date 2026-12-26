#!/usr/bin/env python3
"""只读 sqlite 查询：plan/build 均可用的受控取数入口（标准库 sqlite3）。

用法：
  python .agov/hook/sqlite_ro.py --db <库文件> --sql "SELECT ..." [--limit 100] [--json]

安全约束（脚本自身强制，不依赖调用方自律）：
- 只用 SQLite URI `?mode=ro` 打开，不创建/写库文件；`PRAGMA query_only=ON`、`temp_store=MEMORY`；
- `set_authorizer` 仅放行 SELECT/READ/FUNCTION/RECURSIVE，拒绝写、DDL、ATTACH、PRAGMA、事务等；
  显式拒绝 load_extension/writefile/readfile/edit 等函数；
- 只执行单条 SQL（execute，不走 executescript），拒绝以 `.` 开头的点命令；
- 行数默认 100、上限 1000；不返回结果集的语句拒绝；任何拒绝/失败打印原因并以退出码 2 结束。
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

import _common as C

DEFAULT_LIMIT = C.limit("sql_default_limit")
MAX_LIMIT = C.limit("sql_limit_max")
MAX_SQL = C.limit("sql_max")
DENY_FUNCS = {"load_extension", "writefile", "readfile", "edit", "fts3_tokenizer"}
ALLOW_ACTIONS = {
    sqlite3.SQLITE_SELECT,
    sqlite3.SQLITE_READ,
    sqlite3.SQLITE_FUNCTION,
    getattr(sqlite3, "SQLITE_RECURSIVE", 33),
}


class ReadOnlyError(Exception):
    pass


def _authorizer(action, arg1, arg2, dbname, source):
    if action == sqlite3.SQLITE_FUNCTION and str(arg2 or "").lower() in DENY_FUNCS:
        return sqlite3.SQLITE_DENY
    if action in ALLOW_ACTIONS:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def _cell(value):
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    if value is None or isinstance(value, (int, float, str)):
        return value
    return str(value)


def run_query(db_path, sql: str, limit: int = None) -> dict:
    """执行只读查询并返回 {columns, rows, row_count, truncated, limit}；拒绝时抛 ReadOnlyError。"""
    default_limit = C.limit("sql_default_limit")
    max_limit = C.limit("sql_limit_max")
    max_sql = C.limit("sql_max")
    if limit is None:
        limit = default_limit
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1 or limit > max_limit:
        raise ReadOnlyError("--limit 必须在 1..%d 之间（实际 %s）" % (max_limit, limit))
    text = str(sql or "").strip()
    if not text:
        raise ReadOnlyError("SQL 不能为空")
    if len(text) > max_sql:
        raise ReadOnlyError("SQL 过长（实际 %d 字符，上限 %d 字符）" % (len(text), max_sql))
    for line in text.splitlines():
        if line.strip().startswith("."):
            raise ReadOnlyError("不支持 sqlite 点命令（如 .shell/.output/.read）")
    path = Path(str(db_path or "")).expanduser()
    if not path.is_file():
        raise ReadOnlyError("数据库文件不存在：%s" % path)
    uri = path.resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=2.0)
    try:
        conn.execute("PRAGMA query_only = ON")
        conn.execute("PRAGMA temp_store = MEMORY")
        conn.set_authorizer(_authorizer)
        cur = conn.execute(text)
        if cur.description is None:
            raise ReadOnlyError("只允许返回结果集的只读查询")
        columns = [str(d[0]) for d in cur.description]
        rows = cur.fetchmany(limit + 1)
        truncated = len(rows) > limit
        rows = rows[:limit]
        return {
            "columns": columns,
            "rows": [[_cell(v) for v in row] for row in rows],
            "row_count": len(rows),
            "truncated": truncated,
            "limit": limit,
        }
    except sqlite3.Error as exc:
        raise ReadOnlyError("只读查询被拒绝或执行失败：%s" % exc)
    finally:
        conn.close()


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="read-only sqlite query", allow_abbrev=False)
    p.add_argument("--db", required=True, help="数据库文件路径")
    p.add_argument("--sql", required=True, help="单条只读 SQL（SELECT/WITH/VALUES 等）")
    default_limit = C.limit("sql_default_limit")
    max_limit = C.limit("sql_limit_max")
    p.add_argument("--limit", type=int, default=default_limit,
                   help="最多返回行数（默认 %d，上限 %d）" % (default_limit, max_limit))
    p.add_argument("--json", action="store_true", help="输出 JSON")
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = run_query(args.db, args.sql, args.limit)
    except ReadOnlyError as exc:
        print("[sqlite_ro] %s" % exc, file=sys.stderr)
        return 2
    except Exception as exc:                     # fail-closed：任何异常都不输出半截结果
        print("[sqlite_ro] 内部错误：%s" % exc, file=sys.stderr)
        return 2
    if args.json:
        payload = dict(result)
        payload["db"] = str(Path(args.db).expanduser())
        print(json.dumps(payload, ensure_ascii=False))
        return 0
    print(" | ".join(result["columns"]))
    for row in result["rows"]:
        print(" | ".join("NULL" if v is None else str(v) for v in row))
    if result["truncated"]:
        print("…已截断（limit=%d）" % result["limit"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
