#!/usr/bin/env python3
"""文档层回归：每条规则一个最小用例。

运行：python .agov/docs/selftest_docs.py
退出码：0 全过 / 1 有失败
"""
from __future__ import annotations

import argparse
import contextlib
import importlib.util
import io
import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from unittest.mock import patch
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import ai_doc as A

TMP = Path(tempfile.mkdtemp(prefix="agentdocs-"))
A.ROOT = TMP
A.DOCS = TMP
A.DB = TMP / "docs.db"
A.DUMP = TMP / "docs.dump.sql"
A.BACKUP_DIR = TMP / "backup"

CASES = []


def case(name):
    def deco(fn):
        CASES.append((name, fn))
        return fn
    return deco


def eq(actual, expected, label=""):
    if actual != expected:
        raise AssertionError("%s 期望 %r，实际 %r" % (label, expected, actual))


def run(func, **kw):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = func(argparse.Namespace(**kw))
    return code, out.getvalue()


def reset_export():
    """删除阅读层目录，模拟未启用 export 的项目。"""
    export_dir = TMP / "export"
    if export_dir.exists():
        shutil.rmtree(export_dir)


def clear_export_md():
    """清空导出目录中的旧 md 镜像（保留目录本身）。"""
    export_dir = TMP / "export"
    if export_dir.exists():
        for old in export_dir.glob("*.md"):
            old.unlink()


def section_headings(doc_id="D-001"):
    conn = A.connect()
    try:
        return [r["heading"] for r in A.rows(
            conn, "SELECT heading FROM section WHERE doc_id=? ORDER BY seq", (doc_id,))]
    finally:
        conn.close()


def seed(**over):
    """重建一个最小合法库，再按需覆盖字段。"""
    A.DB.unlink(missing_ok=True)
    A.DUMP.unlink(missing_ok=True)
    conn = A.connect()
    row = {"id": "D-001", "kind": "decision", "title": "示例", "status": "生效",
           "seq": 1, "created": "2026-01-01", "updated": "2026-01-01", "verify": None}
    row.update(over)
    conn.execute("INSERT INTO doc(id,kind,title,status,seq,created,updated,verify) "
                 "VALUES(:id,:kind,:title,:status,:seq,:created,:updated,:verify)", row)
    conn.execute("INSERT INTO section(doc_id,seq,kind,heading,body) VALUES(?,?,?,?,?)",
                 ("D-001", 1, "背景", "背景", "正文"))
    conn.execute("INSERT INTO section(doc_id,seq,kind,heading,body) VALUES(?,?,?,?,?)",
                 ("D-001", 2, "决策", "决策", "正文"))
    A.add_rev(conn, "D-001", "create", {})
    conn.commit()
    A.dump_db(conn)
    conn.close()


def check_result_count() -> int:
    conn = A.connect()
    try:
        return A.one(conn, "SELECT COUNT(*) c FROM check_result")["c"]
    finally:
        conn.close()


@case("1 check 默认不执行 verify，--verify 才执行")
def _():
    marker = TMP / "verify-ran.txt"
    marker.unlink(missing_ok=True)
    seed(verify='echo ran > "%s"' % marker)

    code, out = run(A.cmd_check, verify=False, read_only=False)
    eq(code, 0, out)
    eq(marker.exists(), False, "默认不应执行 verify")
    if "未执行 1 条" not in out:
        raise AssertionError("缺少未执行提示：%s" % out)

    code, out = run(A.cmd_check, verify=True, read_only=False)
    eq(code, 0, out)
    eq(marker.exists(), True, "--verify 应执行")
    with contextlib.closing(A.connect(True)) as conn:
        result = A.focus_data(conn, "示例", None, 1)
        eq(result["groups"]["生效"]["items"][0]["verify"]["ok"], True)
    if "未执行" in out:
        raise AssertionError("执行后不应再提示未执行：%s" % out)


@case("2 --read-only 不执行 verify、不写 telemetry")
def _():
    marker = TMP / "readonly-ran.txt"
    marker.unlink(missing_ok=True)
    seed(verify='echo ran > "%s"' % marker)
    before = check_result_count()

    code, out = run(A.cmd_check, verify=True, read_only=True)
    eq(code, 0, out)
    eq(marker.exists(), False, "只读模式不应执行 verify")
    eq(check_result_count(), before, "只读模式不应写 check_result")
    if "未执行 1 条" not in out:
        raise AssertionError("缺少未执行提示：%s" % out)


@case("3 R7 只认「新条目 supersedes 旧条目」")
def _():
    seed()
    conn = A.connect()
    conn.execute("INSERT INTO doc(id,kind,title,status,seq,created,updated) "
                 "VALUES('D-002','decision','后继','生效',2,'2026-01-01','2026-01-01')")
    for i, name in enumerate(("背景", "决策"), start=1):
        conn.execute("INSERT INTO section(doc_id,seq,kind,heading,body) VALUES(?,?,?,?,?)",
                     ("D-002", i, name, name, "正文"))
    A.add_rev(conn, "D-002", "create", {})
    conn.execute("UPDATE doc SET status='已废弃' WHERE id='D-001'")
    conn.commit()
    A.dump_db(conn)
    conn.close()

    code, out = run(A.cmd_check, verify=False, read_only=False)
    eq(code, 2, out)
    if "R7" not in out:
        raise AssertionError("旧条目标废弃但无后继时应报 R7：%s" % out)

    conn = A.connect()
    conn.execute("UPDATE doc SET supersedes='D-001' WHERE id='D-002'")
    A.add_rev(conn, "D-002", "status", {"supersedes": "D-001"})
    conn.commit()
    A.dump_db(conn)
    conn.close()

    code, out = run(A.cmd_check, verify=False, read_only=False)
    eq(code, 0, out)


@case("4 R10 能发现内容漂移（行数不变）")
def _():
    seed()
    conn = A.connect()
    conn.execute("UPDATE section SET body='改动后的正文' WHERE doc_id='D-001' AND kind='背景'")
    A.add_rev(conn, "D-001", "update", {"section": "背景"})
    conn.commit()
    conn.close()                      # 故意不 dump

    code, out = run(A.cmd_check, verify=False, read_only=False)
    eq(code, 2, out)
    if "R10" not in out:
        raise AssertionError("内容漂移应报 R10：%s" % out)


@case("5 R13 能发现 export 镜像过期")
def _():
    seed()
    code, out = run(A.cmd_export, out=None)
    eq(code, 0, out)
    code, out = run(A.cmd_check, verify=False, read_only=False)
    eq(code, 0, out)

    conn = A.connect()
    conn.execute("UPDATE section SET body='再次改动' WHERE doc_id='D-001' AND kind='背景'")
    A.add_rev(conn, "D-001", "update", {"section": "背景"})
    conn.commit()
    A.dump_db(conn)                   # dump 同步了，但 export 没更新
    conn.close()

    code, out = run(A.cmd_check, verify=False, read_only=False)
    eq(code, 2, out)
    if "R13" not in out:
        raise AssertionError("镜像过期应报 R13：%s" % out)


@case("6 R13 能发现 export 孤立镜像")
def _():
    seed()
    export_dir = TMP / "export"
    export_dir.mkdir(exist_ok=True)
    for old in export_dir.glob("*.md"):
        old.unlink()
    code, out = run(A.cmd_export, out=None)
    eq(code, 0, out)
    (export_dir / "D-999.md").write_text("# D-999 孤儿\n", encoding="utf-8")

    code, out = run(A.cmd_check, verify=False, read_only=False)
    eq(code, 2, out)
    if "孤立" not in out:
        raise AssertionError("孤立镜像应报 R13：%s" % out)


@case("7 R10 多行正文 dump 后不误报")
def _():
    reset_export()

    seed()
    conn = A.connect()
    conn.execute("UPDATE section SET body=? WHERE doc_id='D-001' AND kind='背景'",
                 ("第一行\n第二行",))
    A.add_rev(conn, "D-001", "update", {"section": "背景"})
    conn.commit()
    A.dump_db(conn)
    conn.close()

    code, out = run(A.cmd_check, verify=False, read_only=False)
    eq(code, 0, out)


@case("8 list --kind todo 默认只列待办并统计搁置")
def _():
    seed()
    conn = A.connect()
    for doc_id, status in (("T-001", "待办"), ("T-002", "已废弃"),
                           ("T-003", "搁置"), ("T-004", "已删除"), ("T-005", "已完成")):
        conn.execute(
            "INSERT INTO doc(id,kind,title,status,seq,created,updated) "
            "VALUES(?,?,?,?,?,?,?)",
            (doc_id, "todo", "待办" + doc_id, status, int(doc_id[-1]),
             "2026-01-01", "2026-01-01"))
        A.add_rev(conn, doc_id, "create", {})
    conn.commit()
    A.dump_db(conn)
    conn.close()

    code, out = run(A.cmd_list, kind="todo", status=None, stale=None)
    eq(code, 0, out)
    for gone in ("T-002", "T-003", "T-004", "T-005"):
        if gone in out:
            raise AssertionError("默认不应列出 %s：%s" % (gone, out))
    if "T-001" not in out or "待办 1 条；已完成 1 条、搁置 1 条（仅计数，不列明细）" not in out:
        raise AssertionError("默认应列待办并统计已完成/搁置：%s" % out)

    code, out = run(A.cmd_list, kind="todo", status="已废弃", stale=None)
    eq(code, 0, out)
    if "T-002" not in out or "T-001" in out or "搁置" in out:
        raise AssertionError("显式 --status 应生效且无汇总：%s" % out)


@case("9 dump 与 export 统一 LF 写出（Windows 也不产生 CRLF）")
def _():
    seed()
    export_dir = TMP / "export"
    clear_export_md()
    code, out = run(A.cmd_export, out=None)
    eq(code, 0, out)
    for path in (A.DUMP, export_dir / "D-001.md"):
        if not path.is_file():
            raise AssertionError("未生成文件：%s" % path)
        data = path.read_bytes()
        if b"\r\n" in data:
            raise AssertionError("应统一 LF，发现 CRLF：%s" % path)
        if b"\n" not in data:
            raise AssertionError("应包含换行：%s" % path)


@case("10 edit 新 section 支持 --after/--before 指定位置")
def _():
    seed()

    code, out = run(A.cmd_edit, id="D-001", section="附录", text="a",
                    from_file=None, after=None, before=None, create=True,
                    no_dump=False)
    eq(code, 0, out)
    eq(section_headings(), ["背景", "决策", "附录"], "默认追加（--create）")

    code, out = run(A.cmd_edit, id="D-001", section="证据", text="b",
                    from_file=None, after="背景", before=None, create=False,
                    no_dump=False)
    eq(code, 0, out)
    eq(section_headings(), ["背景", "证据", "决策", "附录"], "--after 隐含新建")

    code, out = run(A.cmd_edit, id="D-001", section="前置", text="c",
                    from_file=None, after=None, before="背景", create=False,
                    no_dump=False)
    eq(code, 0, out)
    eq(section_headings(), ["前置", "背景", "证据", "决策", "附录"], "--before 隐含新建")

    code, out = run(A.cmd_edit, id="D-001", section="X", text="x",
                    from_file=None, after="不存在", before=None, create=False,
                    no_dump=False)
    eq(code, 2, "锚点不存在应失败")

    code, out = run(A.cmd_edit, id="D-001", section="Y", text="y",
                    from_file=None, after="背景", before="决策", create=False,
                    no_dump=False)
    eq(code, 2, "after/before 互斥")


@case("11 edit 默认只更新已有章节，--create 新建；空白/冲突/互斥拒绝")
def _():
    seed()

    code, out = run(A.cmd_edit, id="D-001", section="新节", text="x",
                    from_file=None, after=None, before=None, create=False,
                    no_dump=False)
    eq(code, 2, "未知章节无 --create 应失败")
    eq(section_headings(), ["背景", "决策"], "不应留下未提交插入")

    code, out = run(A.cmd_edit, id="D-001", section="新节", text="   \n ",
                    from_file=None, after=None, before=None, create=True,
                    no_dump=False)
    eq(code, 2, "空白正文新建应失败")
    eq(section_headings(), ["背景", "决策"], "空白新建不应插入")

    empty = TMP / "empty-body.txt"
    empty.write_text(" \n\n", encoding="utf-8")
    code, out = run(A.cmd_edit, id="D-001", section="新节", text=None,
                    from_file=str(empty), after=None, before=None, create=True,
                    no_dump=False)
    eq(code, 2, "空白文件新建应失败")

    code, out = run(A.cmd_edit, id="D-001", section="背景", text="改",
                    from_file=None, after=None, before=None, create=True,
                    no_dump=False)
    eq(code, 2, "已存在章节 + --create 应失败")

    code, out = run(A.cmd_edit, id="D-001", section="新节", text="内容",
                    from_file=None, after=None, before=None, create=True,
                    no_dump=False)
    eq(code, 0, out)
    eq(section_headings(), ["背景", "决策", "新节"], "--create 新建")

    code, out = run(A.cmd_edit, id="D-001", section="背景", text="正文",
                    from_file=None, after="决策", before=None, create=False,
                    no_dump=False)
    eq(code, 0, out)
    eq(section_headings(), ["背景", "决策", "新节"], "已存在章节忽略位置")
    if "忽略" not in out:
        raise AssertionError("已存在章节带 --after 应有提示：%s" % out)

    code, out = run(A.cmd_edit, id="D-001", section="背景", text="x",
                    from_file=str(empty), after=None, before=None, create=False,
                    no_dump=False)
    eq(code, 2, "--text 与 --from-file 互斥")

    try:
        with contextlib.redirect_stderr(io.StringIO()):
            A.build_parser().parse_args(["dump", "--ou", "x"])
    except SystemExit:
        pass
    else:
        raise AssertionError("ai_doc parser 必须关闭缩写")


@case("12 brief 会话视图与 export/00-索引.md 一致性")
def _():
    import json
    seed(updated=A.today())
    conn = A.connect()
    rows_ = [
        ("T-001", "todo", "旧待办", "待办", 1, (A.date.today() - A.timedelta(days=1)).isoformat()),
        ("T-002", "todo", "新待办", "待办", 2, A.today()),
        ("T-003", "todo", "搁置项", "搁置", 3, A.today()),
        ("S-001", "spec", "规范项", "生效", 1, A.today()),
    ]
    for doc_id, kind, title, status, seq, updated in rows_:
        conn.execute(
            "INSERT INTO doc(id,kind,title,status,seq,created,updated) "
            "VALUES(?,?,?,?,?,?,?)",
            (doc_id, kind, title, status, seq, updated, updated))
        required = A.REQUIRED.get(kind, [])
        for i, name in enumerate(required, start=1):
            conn.execute(
                "INSERT INTO section(doc_id,seq,kind,heading,body) VALUES(?,?,?,?,?)",
                (doc_id, i, name, name, "正文"))
        A.add_rev(conn, doc_id, "create", {})
    conn.commit()
    A.dump_db(conn)
    conn.close()

    code, out = run(A.cmd_brief, days=7, limit=8, json=False, read_only=True)
    eq(code, 0, out)
    for want in ("待办 2", "搁置 1", "决策 1", "规范 1"):
        if want not in out:
            raise AssertionError("brief 缺少 %s：%s" % (want, out))
    if out.find("T-001") > out.find("T-002"):
        raise AssertionError("待办应按 updated 升序（旧在前）：%s" % out)

    code, out = run(A.cmd_brief, days=7, limit=8, json=True, read_only=True)
    eq(code, 0, out)
    data = json.loads(out)
    for key in ("date", "project", "todos", "held", "held_all", "recent", "next_steps"):
        if key not in data:
            raise AssertionError("brief json 缺少 %s" % key)
    eq(data["held"], 1, "held")
    eq(data["held_all"], 1, "held_all")
    eq([t["id"] for t in data["todos"]], ["T-001", "T-002"], "待办顺序")
    if data["todos"][0]["age_days"] < 1:
        raise AssertionError("age_days 应为正整数：%r" % data["todos"][0])

    export_dir = TMP / "export"
    clear_export_md()
    code, out = run(A.cmd_export, out=None)
    eq(code, 0, out)
    idx = export_dir / A.EXPORT_INDEX
    if not idx.is_file():
        raise AssertionError("export 未生成 %s" % A.EXPORT_INDEX)
    idx_text = idx.read_text(encoding="utf-8")
    for want in ("D-001", "T-001", "T-002"):
        if want not in idx_text:
            raise AssertionError("导出索引缺少 %s：%s" % (want, idx_text))
    if b"\r\n" in idx.read_bytes():
        raise AssertionError("导出索引应统一 LF")
    with contextlib.closing(A.connect()) as conn:
        queries = []
        conn.set_trace_callback(queries.append)
        with patch.object(A, "_age_days", side_effect=AssertionError("静态索引依赖当前日期")), \
                patch.object(A.os, "replace", side_effect=AssertionError("重复写入未变文件")):
            A.export_all(conn)
            eq(len([q for q in queries if q.startswith("SELECT")]), 4, "批量读取")
            A.dump_db(conn)
    code, out = run(A.cmd_check, verify=False, read_only=False)
    eq(code, 0, out)

    conn = A.connect()
    conn.execute("UPDATE doc SET title='改名' WHERE id='D-001'")
    conn.commit()
    conn.close()
    code, out = run(A.cmd_check, verify=False, read_only=False)
    eq(code, 2, out)
    if "索引" not in out:
        raise AssertionError("索引漂移应报 R13：%s" % out)


@case("13 edit --append 追加正文、边界拒绝与 verify 提示文案")
def _():
    reset_export()
    seed(verify="echo x")

    def body_of(name):
        conn = A.connect()
        try:
            return A.one(conn, "SELECT body FROM section WHERE doc_id='D-001' AND heading=?",
                         (name,))["body"]
        finally:
            conn.close()

    code, out = run(A.cmd_edit, id="D-001", section="背景", text="追加行",
                    from_file=None, after=None, before=None, create=False,
                    append=True, no_dump=False)
    eq(code, 0, out)
    body = body_of("背景")
    if "正文" not in body or "追加行" not in body or "\n" not in body:
        raise AssertionError("append 应保留原文并换行追加：%r" % body)

    code, out = run(A.cmd_edit, id="D-001", section="背景", text="   ",
                    from_file=None, after=None, before=None, create=False,
                    append=True, no_dump=False)
    eq(code, 2, "追加空白正文应拒绝")

    code, out = run(A.cmd_edit, id="D-001", section="新节", text="x",
                    from_file=None, after=None, before=None, create=True,
                    append=True, no_dump=False)
    eq(code, 2, "--append 与新建互斥")

    code, out = run(A.cmd_edit, id="D-001", section="不存在", text="x",
                    from_file=None, after=None, before=None, create=False,
                    append=True, no_dump=False)
    eq(code, 2, "--append 只用于已有章节")

    code, out = run(A.cmd_check, verify=False, read_only=False)
    eq(code, 0, out)
    if "人工终端/CI" not in out:
        raise AssertionError("check 应提示 verify 由人工终端/CI 执行：%s" % out)


@case("14 export 生成 docs.json 与 index.html，转义正文并受 R13 校验")
def _():
    reset_export()
    seed()
    conn = A.connect()
    conn.execute("UPDATE doc SET title=? WHERE id='D-001'",
                 ("<script>alert(1)</script>标题",))
    conn.execute("UPDATE section SET body=? WHERE doc_id='D-001' AND kind='背景'",
                 ("正文 <img src=x onerror=alert(1)> & </script> 结束",))
    A.add_rev(conn, "D-001", "update", {"section": "背景"})
    conn.commit()
    A.dump_db(conn)
    conn.close()

    code, out = run(A.cmd_export, out=None)
    eq(code, 0, out)
    export_dir = TMP / "export"
    json_path, html_path = export_dir / A.VIEW_JSON, export_dir / A.VIEW_HTML
    for path in (json_path, html_path):
        if not path.is_file():
            raise AssertionError("未生成 %s" % path.name)
        if b"\r\n" in path.read_bytes():
            raise AssertionError("应统一 LF：%s" % path.name)

    data = json.loads(json_path.read_text(encoding="utf-8"))
    eq(data["schema_version"], 1, "schema_version")
    eq(data["stats"]["total"], 1, "stats.total")
    doc = data["docs"][0]
    eq(doc["id"], "D-001", "doc.id")
    if "<img src=x onerror=alert(1)>" not in doc["sections"][0]["body"]:
        raise AssertionError("docs.json 应保留原始正文：%r" % doc["sections"][0]["body"])

    html = html_path.read_text(encoding="utf-8")
    if A.DATA_PLACEHOLDER in html:
        raise AssertionError("模板数据占位符未被替换")
    if "<script>alert(1)</script>" in html or "<img src=x onerror=alert(1)>" in html:
        raise AssertionError("正文中的原始标签不应直接出现在 HTML 中")
    if "\\u003cscript\\u003ealert(1)\\u003c/script\\u003e" not in html:
        raise AssertionError("内嵌 JSON 应转义 < 与 >")

    code, out = run(A.cmd_check, verify=False, read_only=False)
    eq(code, 0, out)

    json_path.write_text(json_path.read_text(encoding="utf-8") + " ", encoding="utf-8")
    code, out = run(A.cmd_check, verify=False, read_only=False)
    eq(code, 2, out)
    if "R13" not in out or "docs.json" not in out:
        raise AssertionError("docs.json 漂移应报 R13：%s" % out)

    code, out = run(A.cmd_export, out=None)
    eq(code, 0, out)
    html_path.write_text(html_path.read_text(encoding="utf-8") + " ", encoding="utf-8")
    code, out = run(A.cmd_check, verify=False, read_only=False)
    eq(code, 2, out)
    if "R13" not in out or "index.html" not in out:
        raise AssertionError("index.html 漂移应报 R13：%s" % out)


@case("15 写入命令在 export 已启用时自动同步阅读层，未启用时不创建")
def _():
    reset_export()
    seed()
    code, out = run(A.cmd_export, out=None)
    eq(code, 0, out)
    export_dir = TMP / "export"

    code, out = run(A.cmd_edit, id="D-001", section="背景", text="自动同步正文",
                    from_file=None, after=None, before=None, create=False,
                    append=True, no_dump=False)
    eq(code, 0, out)
    data = json.loads((export_dir / A.VIEW_JSON).read_text(encoding="utf-8"))
    body = data["docs"][0]["sections"][0]["body"]
    if "自动同步正文" not in body:
        raise AssertionError("edit 后 docs.json 应自动同步：%r" % body)
    html = (export_dir / A.VIEW_HTML).read_text(encoding="utf-8")
    if "自动同步正文" not in html:
        raise AssertionError("edit 后 index.html 应自动同步")
    code, out = run(A.cmd_check, verify=False, read_only=False)
    eq(code, 0, out)

    reset_export()
    seed()
    code, out = run(A.cmd_edit, id="D-001", section="背景", text="未启用也能写",
                    from_file=None, after=None, before=None, create=False,
                    append=True, no_dump=False)
    eq(code, 0, out)
    if export_dir.exists():
        raise AssertionError("未启用 export 的项目不应被自动创建阅读层")
    code, out = run(A.cmd_check, verify=False, read_only=False)
    eq(code, 0, out)


@case("16 按路径查找精确锚点、目录和一跳，兼容反斜杠且不误匹配同前缀目录")
def _():
    seed()
    with contextlib.closing(A.connect()) as conn:
        conn.execute("UPDATE doc SET anchor='src/main/file.py;other'")
        for n, anchor in enumerate(("src/main2", "src/main", None, None, None), 2):
            conn.execute("INSERT INTO doc(id,kind,title,status,anchor,created,updated) "
                         "VALUES(?, 'decision','其他','生效',?,?,?)",
                         ("D-%03d" % n, anchor, A.today(), A.today()))
        conn.execute("UPDATE doc SET supersedes='D-004' WHERE id='D-001'")
        conn.execute("INSERT INTO link(from_id,to_id,rel) VALUES('D-005','D-004','cites')")
        conn.execute("INSERT INTO link(from_id,to_id,rel) VALUES('D-006','D-001','blocks')")
        conn.commit()
    before = check_result_count()
    for path in (r"src\main\file.py", "./src/main/"):
        code, out = run(A.cmd_brief, path=path, json=True, read_only=True)
        eq(code, 0, out)
        items = json.loads(out)["groups"]["生效"]["items"]
        eq(sorted(i["id"] for i in items), ["D-001", "D-003", "D-004", "D-006"])
        eq(items[0]["match"], "精确锚点")
    eq(check_result_count(), before)
    for path in (" ", "../x", r"C:\foo"):
        eq(run(A.cmd_brief, path=path)[0], 2)


@case("17 任务查询只读、关键词排序、分组限量与空结果")
def _():
    seed(verify="不得运行")
    with contextlib.closing(A.connect()) as conn:
        conn.execute("UPDATE doc SET anchor='foo/Bar'")
        conn.execute("INSERT INTO doc(id,kind,title,status,created,updated) "
                     "SELECT 'D-002',kind,'正文','生效',created,updated FROM doc")
        conn.commit()
    with patch.object(A.subprocess, "run", side_effect=AssertionError("意外执行")):
        for term in ("示例", "bar", "正文", "示例 BAR"):
            code, out = run(A.cmd_brief, task=term, json=True, limit=1)
            eq(code, 0, out)
            group = json.loads(out)["groups"]["生效"]
            eq(group["total"], 2 if term == "正文" else 1)
            eq(len(group["items"]), 1)
            eq(group["items"][0]["id"], "D-002" if term == "正文" else "D-001")
        eq(run(A.cmd_brief, task="  ")[0], 2)
        eq("无匹配" in run(A.cmd_brief, task="%" * 4096)[1], True)


@case("18 失效引用、替代关系与正文历史说明分流")
def _():
    reset_export()
    seed()
    with contextlib.closing(A.connect()) as conn:
        conn.execute("INSERT INTO doc(id,kind,title,status,seq,created,updated) "
                     "SELECT 'D-002',kind,title,'已删除',2,created,updated FROM doc")
        conn.execute("INSERT INTO section SELECT 'D-002',seq,kind,heading,body FROM section")
        A.add_rev(conn, "D-002", "create", {})
        conn.execute("UPDATE section SET body='旧 D-002，另有 D-0020' WHERE doc_id='D-001'")
        A.sync_mentions(conn)
        for rel in (None, "supersedes", "cites"):
            if rel:
                conn.execute(
                    "INSERT INTO link(from_id,to_id,rel) VALUES('D-001','D-002',?) "
                    "ON CONFLICT(from_id,to_id,rel) DO UPDATE SET origin='manual'", (rel,))
            conn.commit()
            A.dump_db(conn)
            code, out = run(A.cmd_check, read_only=True, review=True)
            eq(code, 2 if rel == "cites" else 0, out)
            eq(out.count("R14"), 0 if rel == "supersedes" else 1, out)
        eq("请勿沿用" in run(A.cmd_brief, task="示例")[1], True)


@case("19 正文提及迁移、证据定位与显式关系保留")
def _():
    reset_export()
    seed()
    with contextlib.closing(A.connect()) as conn:
        for ident, title in (("D-002", "旧行走"), ("D-003", "围栏示例")):
            conn.execute("INSERT INTO doc(id,kind,title,status,created,updated) "
                         "SELECT ?,kind,?,status,created,updated FROM doc WHERE id='D-001'", (ident, title))
        conn.execute("UPDATE section SET body=? WHERE doc_id='D-001' AND seq=1",
                     ("沿用 D-002，另述 D-002。\n~~~text\nD-003\n~~~\nD-001 D-999",))
        conn.execute("ALTER TABLE link RENAME TO current_link")
        conn.execute("CREATE TABLE link AS SELECT from_id,to_id,rel FROM current_link")
        conn.execute("DROP TABLE current_link")
        conn.commit()
        A.dump_db(conn)
    graph = json.loads(run(A.cmd_graph, id="D-001")[1])
    eq(graph["mentions"], [], "未持久化时关系不应凭空出现")
    code, out = run(A.cmd_check, read_only=True)
    eq(code, 2, out)
    eq("R15" in out, True, "持久化缺失应报 R15")
    with contextlib.closing(A.connect()) as conn:
        conn.execute("CREATE UNIQUE INDEX old_key ON link(from_id,to_id,rel)")
        conn.commit()
    for _ in range(2):
        eq(run(A.cmd_set, id=None, sync_mentions=True, no_dump=False)[0], 0)
    graph = json.loads(run(A.cmd_graph, id="D-001")[1])
    eq([(edge["id"], edge["evidence"][0]["line"]) for edge in graph["mentions"]], [("D-002", 1)])
    with contextlib.closing(A.connect()) as conn:
        conn.execute("DELETE FROM link WHERE origin='mention'")
        conn.commit()
    code, out = run(A.cmd_check, read_only=True)
    eq(code, 2, out)
    eq("R15" in out, True, "删除持久化行后应报 R15")
    eq(run(A.cmd_set, id=None, sync_mentions=True, no_dump=False)[0], 0)
    eq(run(A.cmd_link, src="D-001", dst="D-002", rel="cites", no_dump=True)[0], 0)
    with contextlib.closing(A.connect()) as conn:
        conn.execute("UPDATE section SET body='正文已改'")
        A.sync_mentions(conn)
        conn.commit()
        eq(A.rows(conn, "SELECT to_id,origin FROM link"), [{"to_id": "D-002", "origin": "manual"}])
    graph = json.loads(run(A.cmd_graph, id="D-001")[1])
    eq(graph["mentions"], [])
    eq(graph["outgoing"][0]["origin"], "manual")


@case("20 按编号、多词、归档与多个替代末端检索")
def _():
    reset_export()
    seed(title="骷髅帧表")
    with contextlib.closing(A.connect()) as conn:
        conn.execute("UPDATE section SET body='沿用骷髅待机，更新行走' WHERE seq=2")
        for ident, status in (("D-002", "生效"), ("D-003", "生效"), ("D-004", "已废弃")):
            conn.execute("INSERT INTO doc(id,kind,title,status,created,updated,supersedes) "
                         "SELECT ?,kind,title,?,created,updated,'D-001' FROM doc WHERE id='D-001'",
                         (ident, status))
        conn.commit()
    def search(query, **over):
        args = dict(query=query, scope="docs", kind=None, status=None, limit=20, json=True)
        args.update(over)
        code, output = run(A.cmd_search, **args)
        eq(code, 0, output)
        return json.loads(output) if "（无匹配）" not in output else []
    hit = search("d-001")[0]
    eq(hit["id"], "D-001")
    eq(hit["replacement_heads"], ["D-002", "D-003"])
    eq(hit["superseded_by"], ["D-002", "D-003", "D-004"])
    eq(search("骷髅 行走")[0]["section"], "决策")
    eq(search("D-004"), [])
    eq(search("D-004", status="已废弃")[0]["status"], "已废弃")


@case("21 无 DB 时检索知识库，返回条目、章节和原文行号")
def _():
    with tempfile.TemporaryDirectory() as directory:
        repo = Path(directory)
        base = repo / ".agov" / "knowledge"
        numbered = base / "numbered" / "topics.md"
        numbered.parent.mkdir(parents=True)
        numbered.write_text("# 方向\n\n## 7. 行走\n留意支撑脚\n", encoding="utf-8")
        freestanding = base / "chapters" / "SKILL.md"
        freestanding.parent.mkdir()
        freestanding.write_text("# 入口\n\n## 2. 智能导入\n路径与预览\n", encoding="utf-8")
        with patch.object(A, "ROOT", repo), patch.object(A, "DB", repo / "missing.db"):
            for query, scope, heading, line in (("numbered 支撑脚", "knowledge", "7. 行走", 4),
                                                ("chapters 智能导入", "knowledge", "2. 智能导入", 3),
                                                ("chapters 智能导入", "all", "2. 智能导入", 3)):
                code, output = run(A.cmd_search, query=query, scope=scope, limit=4, json=True)
                eq(code, 0, output)
                values = json.loads(output[output.index("["):])
                eq((values[0]["section"], values[0]["line"]), (heading, line))
            eq(A.DB.exists(), False)


@case("22 离线预览与 CLI 关系一致、旧入口可继续读、过期可检出")
def _():
    reset_export()
    seed()
    with contextlib.closing(A.connect()) as conn:
        conn.execute("INSERT INTO doc(id,kind,title,status,seq,created,updated) "
                     "SELECT 'D-002',kind,'后续',status,2,created,updated FROM doc WHERE id='D-001'")
        conn.execute("INSERT INTO section SELECT 'D-002',seq,kind,heading,body FROM section")
        conn.execute("UPDATE section SET body='关联 D-002 </script>' WHERE seq=1")
        A.add_rev(conn, "D-002", "create", {})
        A.sync_mentions(conn)
        conn.commit()
        A.dump_db(conn)
    with tempfile.TemporaryDirectory() as directory:
        repo = Path(directory)
        root_view = repo / ".agov" / "view"
        with patch.object(A, "ROOT", repo):
            eq(run(A.cmd_export, out=str(root_view), view=True)[0], 0)
            eq(run(A.cmd_export, out=None)[0], 0)
            shell = (root_view / "index.html").read_text(encoding="utf-8")
            payload = json.loads(shell.split('id="payload" type="application/json">')[1].split("</script>")[0])
            eq(payload["examples"][1]["result"], json.loads(run(A.cmd_graph, id="D-001")[1]))
            eq(json.loads((TMP / "export" / "docs.json").read_text(encoding="utf-8"))["schema_version"], 1)
            preview = root_view / "index.html"
            eq(b"\r\n" in preview.read_bytes(), False, "生成文件使用 LF")
            preview.write_bytes(shell.replace("\n", "\r\n").encode("utf-8"))
            code, output = run(A.cmd_check, read_only=True)
            eq(code, 0, output)
            (root_view / "knowledge" / "knowledge.json").write_text("{}", encoding="utf-8")
            code, output = run(A.cmd_check, read_only=True)
            eq(code, 2)
            eq(".agov/view/knowledge/knowledge.json" in output, True)
    reset_export()


@case("23 .agov 隐藏目录脚本入口可运行帮助（不使用 python -m）")
def _():
    repo_root = HERE.parents[1]
    proc = subprocess.run(
        [sys.executable, str(repo_root / ".agov" / "docs" / "ai_doc.py"), "--help"],
        cwd=str(repo_root), capture_output=True, text=True,
        encoding="utf-8", errors="replace")
    eq(proc.returncode, 0, proc.stderr or proc.stdout)
    if "search" not in proc.stdout:
        raise AssertionError("脚本入口帮助缺少 search：%r" % proc.stdout[:200])


@case("24 统一统计口径：held/held_all、非历史/历史在 brief、索引与 JSON 一致")
def _():
    reset_export()
    seed()
    with contextlib.closing(A.connect()) as conn:
        extra = (
            ("T-001", "todo", "待办项", "待办", 1),
            ("T-002", "todo", "搁置待办", "搁置", 2),
            ("R-001", "draft", "搁置草稿", "搁置", 1),
            ("D-002", "decision", "废弃决策", "已废弃", 2),
            ("D-003", "decision", "删除决策", "已删除", 3),
        )
        for ident, kind, title, status, seq in extra:
            conn.execute(
                "INSERT INTO doc(id,kind,title,status,seq,created,updated) "
                "VALUES(?,?,?,?,?,?,?)",
                (ident, kind, title, status, seq, A.today(), A.today()))
            for i, name in enumerate(A.REQUIRED.get(kind, []), start=1):
                conn.execute(
                    "INSERT INTO section(doc_id,seq,kind,heading,body) VALUES(?,?,?,?,?)",
                    (ident, i, name, name, "正文"))
            A.add_rev(conn, ident, "create", {})
        conn.commit()
        data = A.build_view_data(conn)
    stats = data["stats"]
    eq((stats["total"], stats["active"], stats["historical"]), (6, 4, 2), "total/active/historical")
    eq((stats["held"], stats["held_all"], stats["todos"]), (1, 2, 1), "held/held_all/todos")
    eq(stats["by_kind_status"]["draft"], {"搁置": 1}, "by_kind_status")

    code, out = run(A.cmd_brief, days=7, limit=8, json=True, read_only=True)
    eq(code, 0, out)
    brief = json.loads(out)
    eq((brief["held"], brief["held_all"]), (1, 2), "brief held/held_all")
    code, out = run(A.cmd_brief, days=7, limit=8, json=False, read_only=True)
    eq(code, 0, out)
    if "搁置 2（其中待办 1" not in out:
        raise AssertionError("brief 应区分全库搁置与待办搁置：%s" % out)

    idx = A.render_index(data["docs"])
    for want in ("- 文档总数：6（非历史 4 / 历史 2）", "状态分布：生效 1 / 待办 1 / 搁置 2 / 已废弃 1 / 已删除 1"):
        if want not in idx:
            raise AssertionError("索引统计缺少 %s：%s" % (want, idx))
    code, out = run(A.cmd_export, out=None)
    eq(code, 0, out)
    exported = json.loads((TMP / "export" / A.VIEW_JSON).read_text(encoding="utf-8"))
    eq((exported["stats"]["held"], exported["stats"]["held_all"]), (1, 2), "docs.json held/held_all")
    reset_export()


@case("25 启用预览后写命令自动刷新、旧新入口共用生成器并含交互增强")
def _():
    reset_export()
    view_dir = TMP / ".agov" / "view"
    if view_dir.exists():
        shutil.rmtree(view_dir)
    seed()
    code, out = run(A.cmd_export, out=None)
    eq(code, 0, out)
    code, out = run(A.cmd_export, out=str(view_dir), view=True)
    eq(code, 0, out)
    export_dir = TMP / "export"
    if (export_dir / A.VIEW_HTML).read_bytes() != (view_dir / A.VIEW_HTML).read_bytes():
        raise AssertionError("旧入口与新主入口应共用同一页面生成结果")
    if (export_dir / A.VIEW_JSON).read_bytes() != (view_dir / "docs" / "docs.json").read_bytes():
        raise AssertionError("旧入口与新主入口的 docs.json 应一致")
    html = (view_dir / A.VIEW_HTML).read_text(encoding="utf-8")
    for marker in ("knowledgeSectionHit", "searchDocs", "highlightArticle", "highlightInto",
                   "catalogState", "已被替代"):
        if marker not in html:
            raise AssertionError("预览页缺少交互能力：%s" % marker)

    code, out = run(A.cmd_edit, id="D-001", section="背景", text="自动刷新标记",
                    from_file=None, after=None, before=None, create=False,
                    append=True, no_dump=False)
    eq(code, 0, out)
    for path in (export_dir / A.VIEW_HTML, view_dir / A.VIEW_HTML):
        if "自动刷新标记" not in path.read_text(encoding="utf-8"):
            raise AssertionError("edit 后页面未刷新：%s" % path)
    code, out = run(A.cmd_check, verify=False, read_only=False)
    eq(code, 0, out)

    code, out = run(A.cmd_edit, id="D-001", section="背景", text="不应刷新预览",
                    from_file=None, after=None, before=None, create=False,
                    append=True, no_dump=True)
    eq(code, 0, out)
    if "不应刷新预览" in (view_dir / A.VIEW_HTML).read_text(encoding="utf-8"):
        raise AssertionError("--no-dump 应跳过预览刷新")
    if view_dir.exists():
        shutil.rmtree(view_dir)
    reset_export()


@case("26 状态模型：类型×状态矩阵、命令校验与 R2/R7 分流")
def _():
    reset_export()
    seed()
    eq(list(A.STATUS), ["生效", "待办", "已完成", "搁置", "已废弃", "已删除"], "STATUS 顺序")
    meta = A.SM.model_metadata()
    eq(meta["statuses"], list(A.STATUS), "status_model.statuses")
    eq(meta["kinds"][3], {"id": "todo", "label": "任务"}, "任务显示名")

    code, out = run(A.cmd_new, kind="todo", title="新任务", anchor=None, verify=None, no_dump=True)
    eq(code, 0, out)
    eq(out.strip(), "T-001", "new todo 编号")
    code, out = run(A.cmd_new, kind="draft", title="草稿", anchor=None, verify=None, no_dump=True)
    eq(code, 0, out)
    eq(out.strip(), "R-001", "new draft 编号")
    with contextlib.closing(A.connect()) as conn:
        eq(A.one(conn, "SELECT status FROM doc WHERE id='T-001'")["status"], "待办", "todo 默认")
        eq(A.one(conn, "SELECT status FROM doc WHERE id='R-001'")["status"], "生效", "draft 默认")

    def set_status(doc_id, status):
        return run(A.cmd_set, id=doc_id, status=status, supersedes=None, title=None,
                   anchor=None, verify=None, sync_mentions=False, no_dump=False)

    for bad in (("T-001", "生效"), ("D-001", "待办"), ("D-001", "已完成")):
        code, out = set_status(*bad)
        eq(code, 2, "非法组合 %s" % (bad,))
        if "状态与类型不匹配" not in out:
            raise AssertionError("应提示状态与类型不匹配：%s" % out)

    for sec in ("目标", "验收"):
        code, out = run(A.cmd_edit, id="T-001", section=sec, text="正文", from_file=None,
                        after=None, before=None, create=False, append=False, no_dump=False)
        eq(code, 0, out)
    code, out = set_status("T-001", "已完成")
    eq(code, 0, out)
    code, out = set_status("T-001", "搁置")
    eq(code, 0, out)
    code, out = set_status("T-001", "已删除")
    eq(code, 0, out)
    with contextlib.closing(A.connect()) as conn:
        row = A.one(conn, "SELECT status,deleted_at FROM doc WHERE id='T-001'")
        eq(row["status"], "已删除", "删除状态")
        if not row["deleted_at"]:
            raise AssertionError("进入已删除应写入 deleted_at")
    code, out = set_status("T-001", "待办")
    eq(code, 0, out)
    with contextlib.closing(A.connect()) as conn:
        row = A.one(conn, "SELECT status,deleted_at FROM doc WHERE id='T-001'")
        eq((row["status"], row["deleted_at"]), ("待办", None), "恢复后清空 deleted_at")

    code, out = set_status("T-001", "已废弃")
    eq(code, 0, out)
    code, out = run(A.cmd_check, verify=False, read_only=False)
    eq(code, 0, out)
    code, out = set_status("D-001", "已废弃")
    eq(code, 0, out)
    code, out = run(A.cmd_check, verify=False, read_only=False)
    eq(code, 2, out)
    if "R7" not in out:
        raise AssertionError("决策已废弃无后继应报 R7：%s" % out)
    code, out = run(A.cmd_new, kind="decision", title="后继", anchor=None, verify=None, no_dump=False)
    eq(code, 0, out)
    d2 = out.strip()
    code, out = run(A.cmd_set, id=d2, status=None, supersedes="D-001", title=None,
                    anchor=None, verify=None, sync_mentions=False, no_dump=False)
    eq(code, 0, out)
    for sec in ("背景", "决策"):
        code, out = run(A.cmd_edit, id=d2, section=sec, text="正文", from_file=None,
                        after=None, before=None, create=False, append=False, no_dump=False)
        eq(code, 0, out)
    code, out = run(A.cmd_check, verify=False, read_only=False)
    eq(code, 0, out)

    with contextlib.closing(A.connect()) as conn:
        conn.execute("UPDATE doc SET status='待办' WHERE id='R-001'")
        conn.commit()
        A.dump_db(conn)
    code, out = run(A.cmd_check, verify=False, read_only=False)
    eq(code, 2, out)
    if "R2" not in out or "状态与类型不匹配" not in out:
        raise AssertionError("非法类型×状态应报 R2：%s" % out)
    reset_export()


@case("27 旧状态模型迁移：重建 CHECK、待办生效→已完成、旧 dump 加载")
def _():
    reset_export()
    old_ddl = """
CREATE TABLE doc (
  id TEXT PRIMARY KEY,
  kind TEXT NOT NULL CHECK(kind IN ('decision','todo','spec','manual','draft','archive')),
  title TEXT NOT NULL,
  status TEXT NOT NULL CHECK(status IN ('生效','待办','搁置','已废弃','已删除')),
  seq INTEGER, created TEXT NOT NULL, updated TEXT NOT NULL,
  supersedes TEXT, deleted_at TEXT, anchor TEXT, verify TEXT
);
CREATE TABLE section (doc_id TEXT NOT NULL, seq INTEGER NOT NULL, kind TEXT NOT NULL,
  heading TEXT, body TEXT NOT NULL, PRIMARY KEY(doc_id, seq));
CREATE TABLE link (from_id TEXT NOT NULL, to_id TEXT NOT NULL,
  rel TEXT NOT NULL CHECK(rel IN ('cites','supersedes','blocks','part_of','implements')),
  PRIMARY KEY(from_id, to_id, rel));
CREATE TABLE rev (doc_id TEXT NOT NULL, rev INTEGER NOT NULL, ts TEXT NOT NULL,
  op TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(doc_id, rev));
"""
    A.DB.unlink(missing_ok=True)
    A.DUMP.unlink(missing_ok=True)
    raw = sqlite3.connect(A.DB)
    raw.executescript(old_ddl)
    docs = [
        ("D-001", "decision", "旧决策", "生效", 1, "2026-01-01", "2026-01-01", None),
        ("T-001", "todo", "旧完成待办", "生效", 1, "2026-01-01", "2026-01-01", None),
        ("T-002", "todo", "旧待办", "待办", 2, A.today(), A.today(), None),
        ("T-003", "todo", "旧删除待办", "已删除", 3, "2026-01-01", "2026-01-02", None),
    ]
    for ident, kind, title, status, seq, created, updated, deleted in docs:
        raw.execute("INSERT INTO doc(id,kind,title,status,seq,created,updated,deleted_at) "
                    "VALUES(?,?,?,?,?,?,?,?)",
                    (ident, kind, title, status, seq, created, updated, deleted))
        for i, name in enumerate(A.REQUIRED.get(kind, []), start=1):
            raw.execute("INSERT INTO section(doc_id,seq,kind,heading,body) VALUES(?,?,?,?,?)",
                        (ident, i, name, name, "正文"))
        raw.execute("INSERT INTO rev(doc_id,rev,ts,op,payload) VALUES(?,?,?,?,?)",
                    (ident, 1, "2026-01-01T00:00:00", "create", "{}"))
    raw.commit()
    raw.close()

    code, out = run(A.cmd_check, verify=False, read_only=True)
    eq(code, 2, out)
    if "R2" not in out or "状态与类型不匹配" not in out or "set --sync-mentions" not in out:
        raise AssertionError("旧库只读 check 应提示迁移：%s" % out)

    with contextlib.closing(A.connect()) as conn:
        sql = A.one(conn, "SELECT sql FROM sqlite_master WHERE type='table' AND name='doc'")["sql"]
        if "已完成" not in sql:
            raise AssertionError("迁移后 doc 表 CHECK 应允许已完成：%s" % sql)
        rows_ = {r["id"]: r for r in A.rows(conn, "SELECT id,status,deleted_at FROM doc")}
        eq(rows_["T-001"]["status"], "已完成", "todo 生效→已完成")
        eq(rows_["T-002"]["status"], "待办", "待办保持")
        eq(rows_["T-003"]["status"], "已删除", "已删除保持")
        eq(rows_["T-003"]["deleted_at"], "2026-01-02", "回填 deleted_at")
        eq(A.one(conn, "SELECT COUNT(*) c FROM rev WHERE doc_id='T-001'")["c"], 2, "迁移写 rev")
        A.dump_db(conn)
    with contextlib.closing(A.connect()) as conn:
        A.migrate(conn)
        eq(A.one(conn, "SELECT COUNT(*) c FROM rev WHERE doc_id='T-001'")["c"], 2, "迁移幂等")
    code, out = run(A.cmd_check, verify=False, read_only=False)
    eq(code, 0, out)

    old_dump = TMP / "old.dump.sql"
    old_dump.write_text(
        "-- agent docs dump\nPRAGMA foreign_keys=OFF;\nBEGIN TRANSACTION;\n"
        "DROP TABLE IF EXISTS doc;\nDROP TABLE IF EXISTS section;\n"
        "DROP TABLE IF EXISTS link;\nDROP TABLE IF EXISTS rev;\n"
        + old_ddl.strip() + "\n"
        "INSERT INTO doc(id,kind,title,status,seq,created,updated) "
        "VALUES('T-009','todo','旧转储待办','生效',1,'2026-01-01','2026-01-01');\n"
        "INSERT INTO section(doc_id,seq,kind,heading,body) VALUES('T-009',1,'目标','目标','正文');\n"
        "INSERT INTO section(doc_id,seq,kind,heading,body) VALUES('T-009',2,'验收','验收','正文');\n"
        "INSERT INTO rev(doc_id,rev,ts,op,payload) VALUES('T-009',1,'2026-01-01T00:00:00','create','{}');\n"
        "COMMIT;\n", encoding="utf-8")
    code, out = run(A.cmd_load, inp=str(old_dump))
    eq(code, 0, out)
    with contextlib.closing(sqlite3.connect(A.DB)) as conn:
        eq(conn.execute("SELECT status FROM doc WHERE id='T-009'").fetchone()[0], "已完成", "旧 dump 迁移")
        sql = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='doc'").fetchone()[0]
        if "已完成" not in sql:
            raise AssertionError("旧 dump 加载后 CHECK 应允许已完成")
    reset_export()


@case("28 新状态统计与展示：已完成、状态元数据、预览与检索")
def _():
    reset_export()
    seed()
    with contextlib.closing(A.connect()) as conn:
        extra = (
            ("T-001", "todo", "待办任务", "待办", 1),
            ("T-002", "todo", "已完成任务", "已完成", 2),
            ("T-003", "todo", "搁置任务", "搁置", 3),
            ("T-004", "todo", "废弃任务", "已废弃", 4),
        )
        for ident, kind, title, status, seq in extra:
            conn.execute(
                "INSERT INTO doc(id,kind,title,status,seq,created,updated) VALUES(?,?,?,?,?,?,?)",
                (ident, kind, title, status, seq, A.today(), A.today()))
            for i, name in enumerate(A.REQUIRED.get(kind, []), start=1):
                conn.execute(
                    "INSERT INTO section(doc_id,seq,kind,heading,body) VALUES(?,?,?,?,?)",
                    (ident, i, name, name, "正文"))
            A.add_rev(conn, ident, "create", {})
        conn.commit()
        data = A.build_view_data(conn)
        A.dump_db(conn)
    stats = data["stats"]
    eq((stats["total"], stats["active"], stats["historical"]), (5, 4, 1), "total/active/historical")
    eq((stats["effective"], stats["todos"], stats["completed"], stats["held"], stats["held_all"]),
       (1, 1, 1, 1, 1), "effective/todos/completed/held")
    eq(stats["by_status"], {"生效": 1, "待办": 1, "已完成": 1, "搁置": 1, "已废弃": 1}, "by_status")
    model = data["status_model"]
    eq(model["statuses"], ["生效", "待办", "已完成", "搁置", "已废弃", "已删除"], "model.statuses")
    eq(model["kinds"][3], {"id": "todo", "label": "任务"}, "model.kinds")
    eq(model["recent_statuses"], ["生效", "待办", "已完成"], "model.recent_statuses")

    code, out = run(A.cmd_brief, days=7, limit=8, json=False, read_only=True)
    eq(code, 0, out)
    if "已完成 1（仅计数）" not in out:
        raise AssertionError("brief 应显示已完成计数：%s" % out)
    code, out = run(A.cmd_brief, days=7, limit=8, json=True, read_only=True)
    eq(code, 0, out)
    eq(json.loads(out)["completed"], 1, "brief.completed")
    code, out = run(A.cmd_list, kind="todo", status=None, stale=None)
    eq(code, 0, out)
    if "已完成 1 条、搁置 1 条" not in out:
        raise AssertionError("list 应统计已完成/搁置：%s" % out)

    idx = A.render_index(data["docs"])
    for want in ("- 文档总数：5（非历史 4 / 历史 1）",
                 "状态分布：生效 1 / 待办 1 / 已完成 1 / 搁置 1 / 已废弃 1"):
        if want not in idx:
            raise AssertionError("索引缺少 %s：%s" % (want, idx))
    code, out = run(A.cmd_export, out=None)
    eq(code, 0, out)
    html = (TMP / "export" / A.VIEW_HTML).read_text(encoding="utf-8")
    for want in ("非历史 ", "status_model", "任务"):
        if want not in html:
            raise AssertionError("预览页缺少新口径 %s" % want)
    if "全库搁置" in html or "活跃 " in html:
        raise AssertionError("预览页仍出现过期口径")
    exported = json.loads((TMP / "export" / A.VIEW_JSON).read_text(encoding="utf-8"))
    eq(exported["stats"]["completed"], 1, "docs.json completed")

    with contextlib.closing(A.connect()) as conn:
        hits = A.search_documents(conn, "任务", A.R.query_words("任务"), status="已完成")
        eq([hit[1]["id"] for hit in hits], ["T-002"], "搜索已完成")
        hits = A.search_documents(conn, "任务", A.R.query_words("任务"))
        if any(hit[1]["id"] == "T-004" for hit in hits):
            raise AssertionError("默认检索不应返回已废弃条目")
    reset_export()


@case("29 检索精确/别名/部分匹配/建议词与 --json 纯净，get --summary 与搜索提示")
def _():
    reset_export()
    seed(title="素材编辑器")
    with contextlib.closing(A.connect()) as conn:
        conn.execute("UPDATE section SET body='攻击模组使用素材编辑器' "
                     "WHERE doc_id='D-001' AND seq=2")
        conn.execute("INSERT INTO doc(id,kind,title,status,seq,created,updated) "
                     "VALUES('D-002','decision','骷髅行走','生效',2,?,?)",
                     (A.today(), A.today()))
        conn.execute("INSERT INTO section(doc_id,seq,kind,heading,body) "
                     "VALUES('D-002',1,'背景','背景','骷髅行走动画')")
        conn.execute("INSERT INTO section(doc_id,seq,kind,heading,body) "
                     "VALUES('D-002',2,'决策','决策','骷髅行走帧表')")
        A.add_rev(conn, "D-002", "create", {})
        conn.commit()
        A.dump_db(conn)
    repo = TMP / "repo-search"
    (repo / ".agov" / "knowledge").mkdir(parents=True, exist_ok=True)
    (repo / ".agov" / "knowledge" / "triggers.json").write_text(json.dumps({
        "version": 1,
        "aliases": {"绘制素材": ["素材编辑器"]},
        "libraries": [{"id": "art", "scope": ["**/*.art"],
                       "entry": [".agov/knowledge/art/00-使用说明.md"],
                       "actions": ["绘制素材"], "hint": "素材编辑器改动必读"}],
    }, ensure_ascii=False), encoding="utf-8")

    def search_json(query, root):
        with patch.object(A, "ROOT", root):
            code, out = run(A.cmd_search, query=query, scope="docs", kind=None, status=None,
                            limit=20, json=True)
        eq(code, 0, out)
        return json.loads(out)

    exact = search_json("素材编辑器", TMP)
    eq(exact[0]["id"], "D-001", "精确命中")
    if "match" in exact[0]:
        raise AssertionError("精确命中不应带别名/部分匹配标记：%r" % exact[0])

    alias = search_json("绘制素材", repo)
    eq(alias[0]["id"], "D-001", "别名扩展命中")
    eq(alias[0].get("match"), "别名扩展")

    partial = search_json("编辑素材", TMP)
    eq(partial[0]["id"], "D-001", "CJK 部分匹配")
    eq(partial[0].get("match"), "部分匹配")

    out, err = io.StringIO(), io.StringIO()
    with patch.object(A, "ROOT", TMP), contextlib.redirect_stdout(out), \
            contextlib.redirect_stderr(err):
        code = A.cmd_search(argparse.Namespace(query="素编", scope="docs", kind=None,
                                               status=None, limit=20, json=True,
                                               include_archive=False))
    eq(code, 0, out.getvalue())
    eq(json.loads(out.getvalue()), [], "--json stdout 只输出 JSON")
    if "建议词" not in err.getvalue() or "素材编辑器" not in err.getvalue():
        raise AssertionError("零命中建议词应输出到 stderr：%s" % err.getvalue())

    with patch.object(A, "ROOT", TMP):
        code, out = run(A.cmd_search, query="素材编辑器", scope="docs", kind=None, status=None,
                        limit=20, json=False)
    eq(code, 0, out)
    if "--kind" not in out or "--status" not in out:
        raise AssertionError("search 应提示 --kind/--status 过滤：%s" % out)

    code, out = run(A.cmd_get, id="D-001", format="md", section=None, summary=True)
    eq(code, 0, out)
    if "摘要：" not in out or "素材编辑器" not in out:
        raise AssertionError("get --summary 应输出摘要：%s" % out)
    code, out = run(A.cmd_get, id="D-001", format="json", section=None, summary=True)
    eq(code, 0, out)
    summary = json.loads(out)
    eq(summary["id"], "D-001")
    if "素材编辑器" not in summary["summary"]:
        raise AssertionError("get --summary JSON 摘要异常：%r" % summary)
    reset_export()


@case("30 brief 带挂起项与任务启动包（命中库/相关 D-T/pending/命令）")
def _():
    reset_export()
    seed(title="攻击模组")
    repo = TMP / "repo-brief"
    (repo / ".agov" / "knowledge" / "art").mkdir(parents=True, exist_ok=True)
    (repo / ".agov" / "knowledge" / "art" / "00-使用说明.md").write_text(
        "# art · 使用说明\n", encoding="utf-8")
    (repo / ".agov" / "knowledge" / "art" / "00-索引.md").write_text(
        "# art · 索引\n", encoding="utf-8")
    (repo / ".agov" / "knowledge" / "triggers.json").write_text(json.dumps({
        "version": 1,
        "libraries": [{"id": "art", "scope": ["**/*.art"],
                       "entry": [".agov/knowledge/art/00-使用说明.md",
                                 ".agov/knowledge/art/00-索引.md"],
                       "actions": ["攻击模组", "新增攻击模组"],
                       "hint": "攻击模组改动必读"}],
    }, ensure_ascii=False), encoding="utf-8")
    (repo / "AGENTS.md").write_text(
        "| 用途 | 命令 | 说明 |\n|---|---|---|\n"
        "| 文档回归/校验 | `py -3 .agov/docs/ai_doc.py --read-only check`；"
        "`py -3 .agov/hook/selftest.py` | 改文档后必跑 |\n", encoding="utf-8")
    (repo / ".git" / "agent-governance").mkdir(parents=True, exist_ok=True)
    (repo / ".git" / "agent-governance" / "pending.jsonl").write_text("\n".join([
        json.dumps({"ev": "add", "id": "P-001", "kind": "todo",
                    "text": "补齐攻击模组入口", "target": "D-001"}, ensure_ascii=False),
        json.dumps({"ev": "add", "id": "P-002", "kind": "deferred",
                    "text": "其他事项", "target": "T-999"}, ensure_ascii=False),
    ]) + "\n", encoding="utf-8")
    with patch.object(A, "ROOT", repo):
        code, out = run(A.cmd_brief, task="攻击模组", path=None, days=7, limit=8,
                        json=True, read_only=True)
        eq(code, 0, out)
        data = json.loads(out)
        boot = data["bootstrap"]
        eq(boot["libraries"][0]["id"], "art", "命中库")
        if ".agov/knowledge/art/00-使用说明.md" not in boot["libraries"][0]["entry"]:
            raise AssertionError("命中库缺少入口：%r" % boot["libraries"][0])
        eq([p["id"] for p in boot["pending"]], ["P-001"], "相关挂起")
        eq(boot["pending"][0]["target"], "D-001", "相关挂起 target")
        if "py -3 .agov/docs/ai_doc.py --read-only check" not in boot["commands"]:
            raise AssertionError("启动包缺少校验命令：%r" % boot["commands"])
        eq([p["id"] for p in data["pending"]], ["P-001", "P-002"], "brief 全部挂起")

        code, out = run(A.cmd_brief, task="攻击模组", path=None, days=7, limit=8,
                        json=False, read_only=True)
        eq(code, 0, out)
        for need in ("命中库", "art", "相关挂起", "校验命令", "挂起 2", "D-001"):
            if need not in out:
                raise AssertionError("brief 文本缺少 %s：%s" % (need, out))

        code, out = run(A.cmd_brief, days=7, limit=8, json=True, read_only=True)
        eq(code, 0, out)
        plain = json.loads(out)
        eq([p["id"] for p in plain["pending"]], ["P-001", "P-002"], "普通 brief pending")
        eq(plain["pending"][0]["target"], "D-001", "普通 brief target")
        code, out = run(A.cmd_brief, days=7, limit=8, json=False, read_only=True)
        eq(code, 0, out)
        if "挂起 2" not in out or "P-001" not in out or "D-001" not in out:
            raise AssertionError("普通 brief 文本缺少挂起与 target：%s" % out)
    reset_export()

    # 新会话摘要上限：默认 400，可由状态目录 config.json 的 limits.brief_max 覆盖
    long_todo = "很长的待办标题" * 12
    long_recent = "最近更新的文档标题" * 10
    index_text = "## 待办\n" + "\n".join(
        "- [T-%03d](T-%03d.md) %s-%d" % (i, i, long_todo, i) for i in range(1, 9)
    ) + "\n## 最近更新\n" + "\n".join(
        "- [D-%03d](D-%03d.md) %s-%d" % (i, i, long_recent, i) for i in range(1, 4))
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        git_state = root / ".git" / "agent-governance"
        git_state.mkdir(parents=True)
        state_dir = root / ".agov" / "state"
        state_dir.mkdir(parents=True)
        cfg = git_state / "config.json"
        with patch.object(A, "ROOT", root):
            summary = A.brief_summary_from_index(index_text)
            eq(len(summary), 400, "默认 brief 上限 400")
            eq(A.brief_summary_limit(), 400, "默认生效上限")
            full = None
            cfg.write_text(json.dumps({"limits": {"brief_max": 50}}), encoding="utf-8")
            eq(A.brief_summary_limit(), 50, "git 状态目录 limits.brief_max 覆盖")
            eq(A.brief_summary_from_index(index_text), summary[:50], "覆盖后按 50 截断")
            cfg.write_text(json.dumps({"limits": {"brief_max": 10000}}), encoding="utf-8")
            full = A.brief_summary_from_index(index_text)
            eq(len(full) > 400, True, "上限调大可返回完整摘要")
            eq(full.startswith(summary), True, "截断前缀一致")
            for invalid in (0, -1, "500", True, 1.5):
                cfg.write_text(json.dumps({"limits": {"brief_max": invalid}}), encoding="utf-8")
                eq(A.brief_summary_limit(), 400, "非法覆盖值回退默认：%r" % (invalid,))
            cfg.write_text("{broken", encoding="utf-8")
            eq(A.brief_summary_limit(), 400, "损坏 config 回退默认")
            cfg.unlink()
            shutil.rmtree(root / ".git")
            (state_dir / "config.json").write_text(
                json.dumps({"limits": {"brief_max": 250.0}}), encoding="utf-8")
            eq(A.brief_summary_limit(), 250, "无 .git 时回退 .agov/state 的合法覆盖")
            eq(len(A.brief_summary_from_index(index_text)), 250, "回退路径按 250 截断")
            eq(A.brief_summary_from_index(index_text), full[:250], "回退截断前缀一致")

    # 与 hook LIMITS.brief_max 单一真源一致性（mode.py 使用同一读取器）
    hook_common = HERE.parent / "hook" / "_common.py"
    if hook_common.is_file():
        spec = importlib.util.spec_from_file_location("_selftest_common", str(hook_common))
        common = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(common)
        eq(A.BRIEF_SUMMARY_MAX_DEFAULT, common.LIMITS.get("brief_max"),
           "ai_doc 默认上限与 hook LIMITS.brief_max 一致")
        eq(A.brief_summary_limit(HERE.parents[1]), common.limit("brief_max"),
           "ai_doc 与 mode.py 使用同一限制读取器")


@case("31 check_knowledge 单一真源/triggers/范围上限与 check_all --strict 升级")
def _():
    candidates = (HERE.parent / "scripts" / "check_knowledge.py",          # 已安装目标：.agov/scripts/
                  HERE.parents[1] / "skill" / "scripts" / "check_knowledge.py")  # 源仓库
    script = next((p for p in candidates if p.is_file()), None)
    if script is None:
        return                      # 两处都没有脚本时跳过（不在校验范围内）
    with tempfile.TemporaryDirectory() as directory:
        repo = Path(directory)
        (repo / ".agov" / "knowledge").mkdir(parents=True)
        proc = subprocess.run([sys.executable, str(script), "--target", str(repo)],
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace")
        eq(proc.returncode, 0, proc.stdout + proc.stderr)
        if "硬契约单一真源" not in proc.stdout:
            raise AssertionError("check_knowledge 应提示硬契约单一真源：%s" % proc.stdout)
        (repo / ".agov" / "knowledge" / "triggers.json").write_text(json.dumps({
            "version": 1, "libraries": [], "aliases": {"素材": []}
        }, ensure_ascii=False), encoding="utf-8")
        proc = subprocess.run([sys.executable, str(script), "--target", str(repo)],
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace")
        if proc.returncode == 0 or "aliases" not in (proc.stdout + proc.stderr):
            raise AssertionError("非法 aliases 应校验失败：%s" % (proc.stdout + proc.stderr))

        # scope 旧路径零匹配应告警（--strict 下失败），命中真实文件不告警
        lib = repo / ".agov" / "knowledge" / "art"
        lib.mkdir(parents=True)
        (lib / "00-索引.md").write_text("# 索引\n\n- 条目映射：章节\n", encoding="utf-8")
        (lib / "01-规则.md").write_text("# 规则\n\n正文\n", encoding="utf-8")
        (repo / "src" / "new").mkdir(parents=True)
        (repo / "src" / "new" / "a.png").write_text("x", encoding="utf-8")
        manifest = repo / ".agov" / "knowledge" / "triggers.json"
        manifest.write_text(json.dumps({
            "version": 1,
            "libraries": [{"id": "art", "entry": [".agov/knowledge/art/00-索引.md"],
                           "scope": ["src/new/**"], "exclude": ["src/old/**"],
                           "actions": ["pixel-art"]}]
        }, ensure_ascii=False), encoding="utf-8")
        proc = subprocess.run([sys.executable, str(script), "--target", str(repo)],
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace")
        eq(proc.returncode, 0, proc.stdout + proc.stderr)
        if "src/old/**" not in proc.stdout or "未匹配仓库内任何文件" not in proc.stdout:
            raise AssertionError("旧路径零匹配应告警：%s" % proc.stdout)
        if "src/new/**" in proc.stdout and "未匹配仓库内任何文件" in proc.stdout.split("src/new/**")[1][:20]:
            raise AssertionError("命中真实文件的 scope 不应告警：%s" % proc.stdout)
        proc = subprocess.run([sys.executable, str(script), "--target", str(repo), "--strict"],
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace")
        eq(proc.returncode, 1, "--strict 下零匹配告警应失败：%s" % proc.stdout)

    def run_knowledge(target, *extra):
        return subprocess.run([sys.executable, str(script), "--target", str(target)] + list(extra),
                              capture_output=True, text=True, encoding="utf-8", errors="replace")

    # 索引条目范围跨度上限可配：默认 1000，状态目录 config.json limits.knowledge_max_range_span 覆盖
    with tempfile.TemporaryDirectory() as directory:
        repo = Path(directory)
        lib = repo / ".agov" / "knowledge" / "range"
        lib.mkdir(parents=True)
        (lib / "01-rules.md").write_text(
            "# 规则\n\n" + "\n".join("## Item %d\n\n正文" % n for n in range(1, 5)),
            encoding="utf-8")
        index = lib / "00-索引.md"
        state = repo / ".git" / "agent-governance"
        state.mkdir(parents=True)
        cfg = state / "config.json"
        cfg.write_text(json.dumps({"limits": {"knowledge_max_range_span": 2}}), encoding="utf-8")
        index.write_text("# 索引\n\n- 条目映射：编号\n- 条目编号：1–3\n", encoding="utf-8")
        proc = run_knowledge(repo)
        eq(proc.returncode, 0, "跨度等于上限应允许：%s" % (proc.stdout + proc.stderr))
        index.write_text("# 索引\n\n- 条目映射：编号\n- 条目编号：1–4\n", encoding="utf-8")
        proc = run_knowledge(repo)
        eq(proc.returncode, 1, "跨度超上限应失败：%s" % proc.stdout)
        if "跨度 3" not in proc.stdout or "上限 2" not in proc.stdout:
            raise AssertionError("超限报错应带实际跨度与上限：%s" % proc.stdout)
        # 非法覆盖值回退默认 1000；跨度 1001 拒绝并报实际上限
        cfg.write_text(json.dumps({"limits": {"knowledge_max_range_span": 0}}), encoding="utf-8")
        index.write_text("# 索引\n\n- 条目映射：编号\n- 条目编号：1–1002\n", encoding="utf-8")
        proc = run_knowledge(repo)
        eq(proc.returncode, 1, "非法覆盖回退默认上限后超限应失败：%s" % proc.stdout)
        if "跨度 1001" not in proc.stdout or "上限 1000" not in proc.stdout:
            raise AssertionError("回退默认上限应报 1000：%s" % proc.stdout)

    # check_all --strict：缺失/跳过升级失败，check_knowledge 透传 --strict，tier=manual 仍跳过
    check_all = next((p for p in (HERE.parent / "scripts" / "check_all.py",
                                  HERE.parents[1] / "skill" / "scripts" / "check_all.py")
                      if p.is_file()), None)
    if check_all is not None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            target, fake = base / "target", base / "skill"
            (fake / "scripts").mkdir(parents=True)
            (fake / "SKILL.md").write_text("# fake skill\n", encoding="utf-8")
            record = base / "argv.json"
            (fake / "scripts" / "check_knowledge.py").write_text(
                "import json, sys\nfrom pathlib import Path\n"
                "Path(%s).write_text(json.dumps(sys.argv[1:], ensure_ascii=False), encoding='utf-8')\n"
                % json.dumps(str(record)), encoding="utf-8")
            (target / ".agov" / "hook").mkdir(parents=True)
            (target / ".agov" / "docs").mkdir(parents=True)
            (target / ".agov" / "knowledge").mkdir(parents=True)
            (target / ".agov" / "hook" / "selftest.py").write_text("print('hook ok')\n", encoding="utf-8")
            (target / ".agov" / "docs" / "selftest_docs.py").write_text("print('docs ok')\n", encoding="utf-8")
            (target / ".agov" / "checks.json").write_text(json.dumps({
                "version": 1,
                "checks": [{"name": "manual-e2e", "command": "exit 1", "tier": "manual"}],
            }), encoding="utf-8")

            def run_all(*extra):
                return subprocess.run(
                    [sys.executable, str(check_all), "--target", str(target),
                     "--skill-dir", str(fake)] + list(extra),
                    capture_output=True, text=True, encoding="utf-8", errors="replace")

            proc = run_all()
            eq(proc.returncode, 0, "check_all 默认缺失仅跳过：%s" % (proc.stdout + proc.stderr))
            if "通过 4 / 失败 0 / 跳过 3" not in proc.stdout:
                raise AssertionError("check_all 默认汇总异常：%s" % proc.stdout)
            eq(json.loads(record.read_text(encoding="utf-8")), ["--target", str(target)],
               "默认不向 check_knowledge 透传 --strict")
            proc = run_all("--strict")
            eq(proc.returncode, 1, "check_all --strict 缺失项应失败：%s" % proc.stdout)
            if "通过 4 / 失败 2 / 跳过 1" not in proc.stdout:
                raise AssertionError("check_all --strict 汇总异常：%s" % proc.stdout)
            manual_line = next((ln for ln in proc.stdout.splitlines() if "manual-e2e" in ln), "")
            if not manual_line.startswith("SKIP"):
                raise AssertionError("check_all --strict 不应把 tier=manual 当失败：%s" % proc.stdout)
            eq(json.loads(record.read_text(encoding="utf-8")),
               ["--target", str(target), "--strict"], "check_all 向 check_knowledge 透传 --strict")


@case("32 统一路径路由覆盖迁移正例、排除负例和旧动作")
def _():
    data = {"libraries": [{"id": "art", "scope": ["src/objects/**"],
                           "exclude": ["**/build/**"], "actions": ["pixel-art"]}]}
    real = "src/world_object/chest.png"
    eq(A.R.route_matches(data, path=real)["libraries"], [], "旧 glob 漏掉新目录")
    data["libraries"][0]["scope"] = ["src/world_object/**"]
    eq(A.R.route_matches(data, path=real.replace("/", "\\"))["libraries"][0]["id"], "art")
    exclusion = A.R.route_matches(data, path="src/world_object/build/generated.png")
    eq(exclusion["libraries"], [])
    eq(exclusion["excluded"][0]["match"], "路径排除 **/build/**")
    eq(A.R.route_matches(data, task="pixel-art")["libraries"][0]["id"], "art")


@case("33 交付保存与用户验收按产物修订关联，从 dump 可恢复")
def _():
    reset_export()
    seed()
    with contextlib.closing(A.connect(read_only=True)) as conn:
        before = A.delivery_views(A.rows(conn, "SELECT * FROM rev ORDER BY doc_id,rev"))
        eq(before, {}, "旧库没有交付记录")
    base = {"task": "D-001", "path": "out/chest.png", "artifact_version": "sha-a",
            "evidence": "隔离夹具", "reviewer": "user", "check": ["宽高通过"]}
    for stage in ("preview", "isolated", "saved"):
        code, output = run(A.cmd_deliver, **base, stage=stage, accept=None)
        eq(code, 0, output)
    revision = int(output.strip().split()[-1])
    acceptance = {"task": "D-001", "path": None, "artifact_version": None, "reviewer": None,
                  "check": [], "stage": None, "accept": revision, "evidence": "用户确认样例"}
    eq(run(A.cmd_deliver, **acceptance)[0], 0)
    code, output = run(A.cmd_brief, task="D-001", path=None, json=True, read_only=True)
    eq(code, 0, output)
    eq(json.loads(output)["deliveries"][0]["acceptance"]["evidence"], "用户确认样例")
    eq(run(A.cmd_deliver, **{**base, "artifact_version": "sha-b"}, stage="saved", accept=None)[0], 0)
    eq(run(A.cmd_load, inp=str(A.DUMP))[0], 0)
    code, output = run(A.cmd_brief, task=None, path=base["path"], json=True, read_only=True)
    eq(code, 0, output)
    item = json.loads(output)["deliveries"][0]
    eq((item["artifact_version"], item["acceptance"]), ("sha-b", None), "新版本等待其自己的验收")


@case("34 派生中断可识别，恢复失败保留原数据库")
def _():
    reset_export()
    seed()
    code, output = run(A.cmd_export, view=False, out=None)
    eq(code, 0, output)
    marker = TMP / "export" / A.PUBLISH_RECORD
    record = json.loads(marker.read_text(encoding="utf-8"))
    A.write_text_lf(marker, json.dumps({**record, "state": "writing"}))
    code, output = run(A.cmd_check, read_only=True)
    eq(code, 2, output)
    if "发布未完成" not in output:
        raise AssertionError(output)
    eq(run(A.cmd_export, view=False, out=None)[0], 0)
    eq(run(A.cmd_check, read_only=True)[0], 0)
    broken = TMP / "broken.sql"
    A.write_text_lf(broken, "CREATE TABLE doc (id TEXT);")
    eq(run(A.cmd_load, inp=str(broken))[0], 2)
    with contextlib.closing(A.connect(read_only=True)) as conn:
        eq(conn.execute("SELECT id FROM doc").fetchone()[0], "D-001")
    reset_export()


@case("35 单条收尾校验 --doc 只读聚焦该条并核对引用/状态/导出同步")
def _():
    reset_export()
    seed()
    with contextlib.closing(A.connect()) as conn:
        conn.execute(
            "INSERT INTO doc(id,kind,title,status,seq,created,updated) "
            "VALUES('D-002','decision','另一条','生效',2,?,?)", (A.today(), A.today()))
        for i, name in enumerate(("背景", "决策"), start=1):
            conn.execute("INSERT INTO section(doc_id,seq,kind,heading,body) VALUES(?,?,?,?,?)",
                         ("D-002", i, name, name, "正文"))
        A.add_rev(conn, "D-002", "create", {})
        conn.commit()
        conn.execute("UPDATE section SET body='' WHERE doc_id='D-002' AND kind='决策'")
        conn.commit()
        A.dump_db(conn)

    before = check_result_count()
    code, out = run(A.cmd_check, doc=None, read_only=True)
    eq(code, 2, out)
    if "R4" not in out or "D-002" not in out:
        raise AssertionError("全库 check 应报 D-002 的 R4：%s" % out)
    eq([line for line in out.splitlines() if "FAIL" in line and "D-001" in line], [],
       "D-001 不应失败")

    code, out = run(A.cmd_check, doc="d-001", read_only=True)
    eq(code, 0, out)
    if "D-001 单条收尾校验：0 项不通过" not in out:
        raise AssertionError("单条校验应通过：%s" % out)
    eq(check_result_count(), before, "只读单条校验不应写库")
    eq(run(A.cmd_check, doc="D-999", read_only=True)[0], 2, "不存在的编号应失败")

    with contextlib.closing(A.connect()) as conn:
        conn.execute("UPDATE section SET body=? WHERE doc_id='D-001' AND kind='决策'",
                     (A.PLACEHOLDER,))
        conn.commit()
        A.dump_db(conn)
    code, out = run(A.cmd_check, doc="D-001", read_only=True)
    eq(code, 2, out)
    if "FAIL  R4" not in out or "D-002" in out:
        raise AssertionError("单条 R4 应只报 D-001：%s" % out)

    with contextlib.closing(A.connect()) as conn:
        conn.execute("UPDATE section SET body='正文' WHERE doc_id='D-001' AND kind='决策'")
        conn.execute("UPDATE section SET body='正文' WHERE doc_id='D-002' AND kind='决策'")
        conn.execute("UPDATE doc SET status='已废弃' WHERE id='D-002'")
        conn.execute("INSERT OR REPLACE INTO link(from_id,to_id,rel,origin) "
                     "VALUES('D-001','D-002','cites','manual')")
        conn.commit()
        A.dump_db(conn)
    code, out = run(A.cmd_check, doc="D-001", read_only=True)
    eq(code, 2, out)
    if "FAIL  R14  D-001" not in out or "R7" in out:
        raise AssertionError("单条应报 D-001 的 R14 而非 D-002 的 R7：%s" % out)

    with contextlib.closing(A.connect()) as conn:
        conn.execute("UPDATE doc SET status='生效' WHERE id='D-002'")
        conn.execute("DELETE FROM link WHERE from_id='D-001' AND to_id='D-002'")
        conn.commit()
        A.dump_db(conn)
    eq(run(A.cmd_check, doc="D-001", read_only=True)[0], 0)

    eq(run(A.cmd_export, out=None)[0], 0)
    eq(run(A.cmd_check, doc="D-001", read_only=True)[0], 0)
    with contextlib.closing(A.connect()) as conn:
        conn.execute("UPDATE doc SET title='导出前改名' WHERE id='D-001'")
        conn.commit()
        A.dump_db(conn)
    code, out = run(A.cmd_check, doc="D-001", read_only=True)
    eq(code, 2, out)
    for want in ("R13", "D-001.md", "派生过期提示：正式导出（export）",
                 "py -3 .agov/docs/ai_doc.py export"):
        if want not in out:
            raise AssertionError("单条导出校验缺少 %s：%s" % (want, out))
    eq(run(A.cmd_export, out=None)[0], 0)
    eq(run(A.cmd_check, doc="D-001", read_only=True)[0], 0)

    reset_export()
    marker = TMP / "doc-verify-ran.txt"
    marker.unlink(missing_ok=True)
    seed(verify='echo ran > "%s"' % marker)
    code, out = run(A.cmd_check, doc="D-001", read_only=True)
    eq(code, 0, out)
    if "未执行 1 条 verify" not in out or marker.exists():
        raise AssertionError("单条只读校验不应执行 verify：%s" % out)
    reset_export()


@case("36 派生过期提示只对已启用目录报告、可重建，--no-dump 提示")
def _():
    reset_export()
    view_dir = TMP / ".agov" / "view"
    if view_dir.exists():
        shutil.rmtree(view_dir)
    seed()
    code, out = run(A.cmd_check, read_only=True)
    eq(code, 0, out)
    for absent in ("派生过期提示", "本地预览", ".agov/view"):
        if absent in out:
            raise AssertionError("未启用预览不应报过期（%s）：%s" % (absent, out))

    code, out = run(A.cmd_edit, id="D-001", section="背景", text="未启用跳过",
                    from_file=None, after=None, before=None, create=False,
                    append=True, no_dump=True)
    eq(code, 0, out)
    if "--no-dump" in out or "派生" in out:
        raise AssertionError("未启用派生目录不应提示过期：%s" % out)
    with contextlib.closing(A.connect()) as conn:
        A.dump_db(conn)

    eq(run(A.cmd_export, out=None)[0], 0)
    eq(run(A.cmd_export, out=str(view_dir), view=True)[0], 0)
    code, out = run(A.cmd_check, read_only=True)
    eq(code, 0, out)
    if "派生过期提示" in out:
        raise AssertionError("最新派生不应提示过期：%s" % out)

    with contextlib.closing(A.connect()) as conn:
        conn.execute("UPDATE doc SET title='改名' WHERE id='D-001'")
        conn.commit()
        A.dump_db(conn)
    code, out = run(A.cmd_check, read_only=True)
    eq(code, 2, out)
    for want in ("R13", "派生过期提示：正式导出（export）",
                 "派生过期提示：本地预览（.agov/view）",
                 "py -3 .agov/docs/ai_doc.py export",
                 "py -3 .agov/docs/ai_doc.py export --view --out .agov/view"):
        if want not in out:
            raise AssertionError("派生过期提示缺少 %s：%s" % (want, out))

    code, out = run(A.cmd_edit, id="D-001", section="背景", text="跳过刷新",
                    from_file=None, after=None, before=None, create=False,
                    append=True, no_dump=True)
    eq(code, 0, out)
    for want in ("--no-dump", "已跳过派生同步", "ai_doc.py sync"):
        if want not in out:
            raise AssertionError("--no-dump 应提示可能过期：%s" % out)
    with contextlib.closing(A.connect()) as conn:
        A.dump_db(conn)
    eq(run(A.cmd_export, out=None)[0], 0)
    eq(run(A.cmd_export, out=str(view_dir), view=True)[0], 0)
    code, out = run(A.cmd_check, read_only=True)
    eq(code, 0, out)

    reset_export()
    eq(run(A.cmd_export, out=str(view_dir), view=True)[0], 0)
    with contextlib.closing(A.connect()) as conn:
        conn.execute("UPDATE doc SET title='只启预览' WHERE id='D-001'")
        conn.commit()
        A.dump_db(conn)
    code, out = run(A.cmd_check, read_only=True)
    eq(code, 2, out)
    if "派生过期提示：本地预览（.agov/view）" not in out or "正式导出" in out:
        raise AssertionError("未启用 export 不应报正式导出过期：%s" % out)
    if view_dir.exists():
        shutil.rmtree(view_dir)
    reset_export()


@case("37 get 多编号：去重保序、摘要/JSON/文本与缺失退出 2")
def _():
    reset_export()
    seed(title="条目一")
    with contextlib.closing(A.connect()) as conn:
        conn.execute("INSERT INTO doc(id,kind,title,status,seq,created,updated,verify) "
                     "VALUES(?,?,?,?,?,?,?,?)",
                     ("D-002", "decision", "条目二", "生效", 2,
                      "2026-01-01", "2026-01-01", None))
        conn.execute("INSERT INTO section(doc_id,seq,kind,heading,body) VALUES(?,?,?,?,?)",
                     ("D-002", 1, "背景", "背景", "第二篇正文"))
        A.add_rev(conn, "D-002", "create", {})
        conn.commit()
        A.dump_db(conn)

    code, out = run(A.cmd_get, id=["D-001", "D-002"], format="md", section=None, summary=True)
    eq(code, 0, out)
    if out.count("摘要：") != 2 or out.index("D-001") > out.index("D-002"):
        raise AssertionError("多编号摘要顺序或数量异常：%s" % out)

    code, out = run(A.cmd_get, id=["D-002", "D-001", "D-002"], format="json",
                    section=None, summary=True)
    eq(code, 0, out)
    eq([d["id"] for d in json.loads(out)], ["D-002", "D-001"], "去重保序")

    code, out = run(A.cmd_get, id=["D-001", "D-999"], format="json", section=None, summary=True)
    eq(code, 2, out)
    data, _end = json.JSONDecoder().raw_decode(out)
    eq([d.get("id") or d.get("target") for d in data], ["D-001", "D-999"], "缺失项保留")
    eq(data[1]["rule"], "R-GET")
    if "编号不存在: D-999" not in out:
        raise AssertionError("多编号缺失应提示到 stderr：%s" % out)

    code, out = run(A.cmd_get, id="D-999", format="md", section=None, summary=False)
    eq(code, 2, out)
    eq(json.loads(out)["rule"], "R-GET", "单编号缺失保持原 JSON")

    code, out = run(A.cmd_get, id="D-001", format="text", section=None, summary=False)
    eq(code, 0, out)
    if "正文" not in out:
        raise AssertionError("单编号字符串 id 兼容异常：%s" % out)
    reset_export()


@case("38 预览数据含 meta/pending，v1 兼容且快照随挂起项变化、损坏降级")
def _():
    reset_export()
    seed(title="改键界面与按键映射持久化", kind="todo", status="待办",
         updated="2026-12-20")
    with contextlib.closing(A.connect()) as conn:
        conn.execute("UPDATE section SET heading='待处理（按优先级）', body=? WHERE doc_id='D-001' AND seq=2",
                     ("1. **自定义映射构造入口**：接入 GameScreen\n2. **持久化**：保存到本地\n",))
        conn.commit()
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            state = repo / ".git" / "agent-governance"
            state.mkdir(parents=True)
            ledger = state / "pending.jsonl"
            ledger.write_text("\n".join([
                json.dumps({"ev": "add", "id": "P-001", "kind": "todo",
                            "text": "改键界面未做", "target": "D-001"}, ensure_ascii=False),
                json.dumps({"ev": "add", "id": "P-002", "kind": "deferred",
                            "text": "已解决项", "target": ""}, ensure_ascii=False),
                json.dumps({"ev": "resolve", "id": "P-002", "ref": "D-001"}, ensure_ascii=False),
            ]) + "\n", encoding="utf-8")
            with patch.object(A, "ROOT", repo):
                bundle = A.view_bundle(conn)
                eq(bundle["documentation"]["schema_version"], 1, "docs.json schema_version")
                eq(bundle["meta"]["project"], repo.name, "项目名")
                eq(bundle["meta"]["data_as_of"], "2026-12-20", "数据截至")
                eq(bundle["meta"]["docs"], 1, "文档数")
                eq(bundle["meta"]["search"]["id_exact"], A.SEARCH_ID_EXACT, "检索规格")
                eq([item["id"] for item in bundle["pending"]["items"]], ["P-001"], "仅 open 挂起项")
                eq(bundle["pending"]["error"], "", "挂起账本无错误")
                again = A.view_bundle(conn)
                eq(again["snapshot"], bundle["snapshot"], "同一输入快照确定")
                ledger.write_text(ledger.read_text(encoding="utf-8") + json.dumps(
                    {"ev": "add", "id": "P-003", "kind": "todo", "text": "新增", "target": ""},
                    ensure_ascii=False) + "\n", encoding="utf-8")
                changed = A.view_bundle(conn)
                if changed["snapshot"] == bundle["snapshot"]:
                    raise AssertionError("挂起项变化应改变快照")
                eq(len(changed["pending"]["items"]), 2, "新增挂起项")
                ledger.write_text("{broken\n", encoding="utf-8")
                broken = A.view_bundle(conn)
                eq(broken["pending"]["items"], [], "损坏账本不抛异常")
                if "损坏" not in broken["pending"]["error"]:
                    raise AssertionError("损坏账本应带错误：%r" % broken["pending"])
    reset_export()


@case("39 预览模板覆盖待办全量、加权检索、锚点导航与离线约束")
def _():
    template = A.PREVIEW_TEMPLATE.read_text(encoding="utf-8")
    for marker in ("data.pending", "meta.data_as_of", "SEARCH_ID_EXACT", "cjkBigrams",
                   "searchDocs", "searchKnowledge", "searchPage", "todo-grid", "next-step",
                   "stagnant", "anchor-btn", "setTimeout(update, 160)", "scrollTo",
                   "sessionStorage", "history.replaceState", "knowledgeSectionHit",
                   "pending-list", "00-索引.md", "highlightArticle", "ArrowDown", "Escape"):
        if marker not in template:
            raise AssertionError("预览模板缺少能力标记：%s" % marker)
    if "http://" in template or "https://" in template or "<link" in template:
        raise AssertionError("预览模板不应引用外部资源")
    if A.DATA_PLACEHOLDER not in template:
        raise AssertionError("预览模板缺少数据占位符")
    if template.count("<script") != 2 or template.count("</script>") != 2:
        raise AssertionError("预览模板脚本块数量异常")


@case("40 new 一次写入章节与状态：--section/--status 校验、缺段占位、单次 create rev")
def _():
    reset_export()
    seed()
    code, out = run(A.cmd_new, kind="todo", title="一次写入完整待办",
                    status="待办", section=["目标=补齐邻材编辑 UI", "验收=可增删变体并保存"],
                    anchor=".agov/docs/ai_doc.py", verify=None, no_dump=False)
    eq(code, 0, out)
    eq(out.strip(), "T-001", "分配编号")
    with contextlib.closing(A.connect()) as conn:
        doc = conn.execute("SELECT * FROM doc WHERE id='T-001'").fetchone()
        eq(doc["status"], "待办", "初始状态")
        eq(doc["anchor"], ".agov/docs/ai_doc.py", "锚点")
        rows = conn.execute("SELECT heading,body FROM section WHERE doc_id='T-001' ORDER BY seq").fetchall()
        eq([(r["heading"], r["body"]) for r in rows],
           [("目标", "补齐邻材编辑 UI"), ("验收", "可增删变体并保存")], "章节正文")
        revs = conn.execute("SELECT op,payload FROM rev WHERE doc_id='T-001'").fetchall()
        eq(len(revs), 1, "单次 create rev")
        eq(json.loads(revs[0]["payload"]).get("sections"), ["目标", "验收"], "rev 记录章节")

    code, out = run(A.cmd_new, kind="todo", title="缺段仍占位", status=None,
                    section=["目标=只给目标"], anchor=None, verify=None, no_dump=True)
    eq(code, 0, out)
    with contextlib.closing(A.connect()) as conn:
        rows = conn.execute("SELECT heading,body FROM section WHERE doc_id='T-002' ORDER BY seq").fetchall()
        eq([(r["heading"], r["body"]) for r in rows],
           [("目标", "只给目标"), ("验收", A.PLACEHOLDER)], "缺段占位")

    for kwargs, label in (
            (dict(status="非法状态"), "非法状态"),
            (dict(status="生效"), "类型不允许状态"),
            (dict(section=["没有等号"]), "section 缺等号"),
            (dict(section=["目标="]), "section 空正文"),
            (dict(section=["目标=a", "目标=b"]), "section 重复")):
        base = dict(kind="todo", title="x", status=None, section=None, anchor=None,
                    verify=None, no_dump=True)
        base.update(kwargs)
        code, out = run(A.cmd_new, **base)
        eq(code, 2, label + " 应拒绝")

    # --section-file 从 UTF-8 文件读长正文；缺失文件/与 --section 重名拒绝
    body_file = TMP / "section-body.md"
    body_file.write_text("从文件读入的验收正文\n第二行", encoding="utf-8")
    code, out = run(A.cmd_new, kind="todo", title="文件正文", status=None,
                    section=["目标=文件正文目标"], section_file=["验收=%s" % body_file],
                    anchor=None, verify=None, no_dump=True)
    eq(code, 0, out)
    with contextlib.closing(A.connect()) as conn:
        rows = conn.execute("SELECT heading,body FROM section WHERE doc_id='T-003' ORDER BY seq").fetchall()
        eq([(r["heading"], r["body"]) for r in rows],
           [("目标", "文件正文目标"), ("验收", "从文件读入的验收正文\n第二行")], "文件章节正文")
    for kwargs, label in (
            (dict(section_file=["验收=%s" % (TMP / "missing.md")]), "文件不存在"),
            (dict(section=["目标=a"], section_file=["目标=%s" % body_file]), "跨来源重名")):
        base = dict(kind="todo", title="x", status=None, section=None, section_file=None,
                    anchor=None, verify=None, no_dump=True)
        base.update(kwargs)
        code, out = run(A.cmd_new, **base)
        eq(code, 2, label + " 应拒绝")

    # edit --from-file - 从 stdin 读正文
    old_stdin = sys.stdin
    try:
        sys.stdin = io.StringIO("stdin 更新后的决策正文")
        code, out = run(A.cmd_edit, id="T-001", section="目标", text=None, from_file="-",
                        create=False, append=False, after=None, before=None, no_dump=True)
    finally:
        sys.stdin = old_stdin
    eq(code, 0, out)
    with contextlib.closing(A.connect()) as conn:
        body = conn.execute("SELECT body FROM section WHERE doc_id='T-001' AND heading='目标'").fetchone()["body"]
        eq(body, "stdin 更新后的决策正文", "stdin 正文")

    # sync：一次刷新 dump + export + 已启用预览，并提示知识库校验
    export_dir = TMP / "export"
    preview_dir = TMP / ".agov" / "view"
    export_dir.mkdir(parents=True, exist_ok=True)
    preview_dir.mkdir(parents=True, exist_ok=True)
    (export_dir / "D-001.md").write_text("stale", encoding="utf-8")
    (preview_dir / "index.html").write_text("stale", encoding="utf-8")
    code, out = run(A.cmd_sync)
    eq(code, 0, out)
    if "check_knowledge" not in out or "已刷新" not in out:
        raise AssertionError("sync 输出缺少刷新/知识库提示：%s" % out)
    if "stale" in (export_dir / "D-001.md").read_text(encoding="utf-8"):
        raise AssertionError("sync 未刷新 export")
    if "stale" in (preview_dir / "index.html").read_text(encoding="utf-8"):
        raise AssertionError("sync 未刷新预览")
    shutil.rmtree(preview_dir)
    code, out = run(A.cmd_sync)
    eq(code, 0, out)
    if "未启用" not in out:
        raise AssertionError("无预览目录时 sync 应提示未启用：%s" % out)
    reset_export()


@case("41 promote-pending 把 open proposed 转正为 T-xxx 并自动 resolve，幂等且不误转其他类型")
def _():
    reset_export()
    seed()
    state = A._pending_state_path()
    state.mkdir(parents=True, exist_ok=True)
    ledger = state / "pending.jsonl"
    ledger.write_text("\n".join([
        json.dumps({"ev": "add", "id": "P-001", "kind": "proposed",
                    "text": "补邻材变体编辑 UI", "target": ".agov/docs/ai_doc.py",
                    "ts": "2026-12-25T10:00:00"}, ensure_ascii=False),
        json.dumps({"ev": "add", "id": "P-002", "kind": "proposed",
                    "text": "补一次写入参数", "target": "", "ts": "2026-12-25T10:00:01"},
                   ensure_ascii=False),
        json.dumps({"ev": "add", "id": "P-003", "kind": "deferred",
                    "text": "以后再说", "target": "", "ts": "2026-12-25T10:00:02"},
                   ensure_ascii=False),
    ]) + "\n", encoding="utf-8")
    code, out = run(A.cmd_promote_pending, id=[], no_dump=False)
    eq(code, 0, out)
    if "P-001 -> T-001" not in out or "P-002 -> T-002" not in out:
        raise AssertionError("转正映射异常：%s" % out)
    with contextlib.closing(A.connect()) as conn:
        rows = conn.execute("SELECT id,title,status,anchor FROM doc WHERE kind='todo' ORDER BY id").fetchall()
        eq([(r["id"], r["title"], r["status"], r["anchor"]) for r in rows],
           [("T-001", "补邻材变体编辑 UI", "待办", ".agov/docs/ai_doc.py"),
            ("T-002", "补一次写入参数", "待办", None)], "转正条目")
        body = conn.execute("SELECT body FROM section WHERE doc_id='T-001' AND heading='目标'").fetchone()["body"]
        if "来源：挂起项 P-001" not in body or "目标路径：.agov/docs/ai_doc.py" not in body:
            raise AssertionError("转正正文缺来源/目标：%s" % body)
    lines = [json.loads(x) for x in ledger.read_text(encoding="utf-8").splitlines() if x.strip()]
    resolved = {x["id"]: x.get("ref") for x in lines if x["ev"] == "resolve"}
    eq(resolved, {"P-001": "T-001", "P-002": "T-002"}, "自动 resolve 引用")
    code, out = run(A.cmd_promote_pending, id=[], no_dump=True)
    eq(code, 0, out)
    if "没有待转正" not in out:
        raise AssertionError("二次执行应幂等：%s" % out)
    code, out = run(A.cmd_promote_pending, id=["P-003"], no_dump=True)
    eq(code, 2, "非 proposed 指定应拒绝")
    with contextlib.closing(A.connect()) as conn:
        eq(conn.execute("SELECT COUNT(*) c FROM doc WHERE kind='todo'").fetchone()["c"], 2, "未新增重复条目")
    reset_export()


@case("42 remap-anchor 批量迁移锚点：预览/前缀替换/幂等/导出同步/非法参数")
def _():
    reset_export()
    seed()
    with contextlib.closing(A.connect()) as conn:
        conn.execute("UPDATE doc SET anchor=? WHERE id='D-001'",
                     ("src/old/a.py;src/old/dir",))
        conn.execute("INSERT INTO doc(id,kind,title,status,seq,created,updated,anchor) "
                     "VALUES(?,?,?,?,?,?,?,?)",
                     ("D-002", "decision", "二", "生效", 2, "2026-01-01", "2026-01-01",
                      "src/other.py;src/old2/x.py"))
        conn.execute("INSERT INTO section(doc_id,seq,kind,heading,body) VALUES(?,?,?,?,?)",
                     ("D-002", 1, "背景", "背景", "旧入口 src/old/a.py 待更新"))
        conn.execute("INSERT INTO section(doc_id,seq,kind,heading,body) VALUES(?,?,?,?,?)",
                     ("D-002", 2, "决策", "决策", "正文"))
        A.add_rev(conn, "D-002", "create", {})
        conn.commit()
        A.dump_db(conn)
    for rel in ("src/new/a.py", "src/new/dir", "src/other.py", "src/old2/x.py"):
        path = TMP / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x", encoding="utf-8")
    eq(run(A.cmd_export, view=False, out=None)[0], 0)

    for bad in (["bad"], ["=x"], ["src/old="], ["a=b", "a=c"]):
        eq(run(A.cmd_remap_anchor, map=bad, map_file=None, dry_run=True,
               no_dump=True, read_only=False)[0], 2, "非法映射 %r" % bad)
    eq(run(A.cmd_remap_anchor, map=[], map_file=None, dry_run=True,
           no_dump=True, read_only=False)[0], 2, "缺少映射")
    eq(run(A.cmd_remap_anchor, map=["src/old=src/new"], map_file=None, dry_run=False,
           no_dump=True, read_only=True)[0], 2, "只读不带 dry-run 应拒")
    eq(run(A.cmd_remap_anchor, map=["src/old=src/new"], map_file=None, dry_run=True,
           no_dump=True, read_only=True)[0], 0, "只读预览")

    code, out = run(A.cmd_remap_anchor, map=["src/old=src/new"], map_file=None,
                    dry_run=True, no_dump=True, read_only=False)
    eq(code, 0, out)
    if "将改 D-001" not in out or "src/new/a.py" not in out:
        raise AssertionError("预览输出异常：%s" % out)
    if "正文仍提及旧路径" not in out or "D-002" not in out:
        raise AssertionError("正文提及旧路径应列出 D-002：%s" % out)
    with contextlib.closing(A.connect(read_only=True)) as conn:
        eq(conn.execute("SELECT anchor FROM doc WHERE id='D-001'").fetchone()["anchor"],
           "src/old/a.py;src/old/dir", "dry-run 不应写库")

    code, out = run(A.cmd_remap_anchor, map=["src/old=src/new"], map_file=None,
                    dry_run=False, no_dump=False, read_only=False)
    eq(code, 0, out)
    if "已迁移 1 篇" not in out:
        raise AssertionError("迁移摘要异常：%s" % out)
    with contextlib.closing(A.connect(read_only=True)) as conn:
        eq(conn.execute("SELECT anchor FROM doc WHERE id='D-001'").fetchone()["anchor"],
           "src/new/a.py;src/new/dir", "前缀替换")
        eq(conn.execute("SELECT anchor FROM doc WHERE id='D-002'").fetchone()["anchor"],
           "src/other.py;src/old2/x.py", "旧前缀同名目录不应误改")
        payload = conn.execute(
            "SELECT payload FROM rev WHERE doc_id='D-001' ORDER BY rev DESC").fetchone()["payload"]
        if "src/new/a.py" not in payload:
            raise AssertionError("锚点修订记录异常：%s" % payload)
    code, out = run(A.cmd_check, read_only=True)
    eq(code, 0, out)

    map_file = TMP / "anchor-map.txt"
    map_file.write_text("# 注释\nsrc/old=src/new\n", encoding="utf-8")
    code, out = run(A.cmd_remap_anchor, map=[], map_file=str(map_file),
                    dry_run=False, no_dump=True, read_only=False)
    eq(code, 0, out)
    if "没有锚点命中" not in out:
        raise AssertionError("二次执行应幂等：%s" % out)
    reset_export()


@case("43 set --sync-mentions 可与字段参数组合：argparse 不互斥、先改字段后同步提及")
def _():
    reset_export()
    seed()
    with contextlib.closing(A.connect()) as conn:
        conn.execute("INSERT INTO doc(id,kind,title,status,seq,created,updated) "
                     "VALUES('D-002','decision','旧决策','已废弃',2,'2026-01-01','2026-01-01')")
        conn.execute("INSERT INTO section(doc_id,seq,kind,heading,body) VALUES(?,?,?,?,?)",
                     ("D-002", 1, "背景", "背景", "正文"))
        conn.execute("INSERT INTO section(doc_id,seq,kind,heading,body) VALUES(?,?,?,?,?)",
                     ("D-002", 2, "决策", "决策", "正文"))
        A.add_rev(conn, "D-002", "create", {})
        conn.execute("UPDATE section SET body='替换说明' WHERE doc_id='D-001' AND seq=2")
        conn.commit()
        A.dump_db(conn)
    # argparse 不互斥，允许组合
    parsed = A.build_parser().parse_args(
        ["set", "D-001", "--supersedes", "D-002", "--sync-mentions", "--title", "新标题"])
    eq((parsed.id, parsed.supersedes, parsed.sync_mentions, parsed.title),
       ("D-001", "D-002", True, "新标题"), "argparse 组合解析")
    code, out = run(A.cmd_set, id="D-001", status=None, supersedes="D-002",
                    title="新标题", anchor=None, verify=None,
                    sync_mentions=True, no_dump=True)
    eq(code, 0, out)
    with contextlib.closing(A.connect()) as conn:
        row = A.one(conn, "SELECT supersedes,title FROM doc WHERE id='D-001'")
        eq((row["supersedes"], row["title"]), ("D-002", "新标题"), "字段已改")
        eq(conn.execute("SELECT COUNT(*) c FROM rev WHERE doc_id='D-001' AND op='status'")
           .fetchone()["c"] >= 1, True, "写字段修订")
    if '"mentions_synced": true' not in out:
        raise AssertionError("组合执行应标记 mentions_synced：%s" % out)
    # 校验无 id 带字段仍拒绝；单独 --sync-mentions 仍可用
    code, out = run(A.cmd_set, id=None, status="生效", supersedes=None, title=None,
                    anchor=None, verify=None, sync_mentions=True, no_dump=True)
    eq(code, 2, out)
    code, out = run(A.cmd_set, id=None, status=None, supersedes=None, title=None,
                    anchor=None, verify=None, sync_mentions=True, no_dump=True)
    eq(code, 0, out)
    if "正文提及已同步" not in out:
        raise AssertionError("单独同步应报已同步：%s" % out)
    reset_export()


@case("44 remap-anchor 最长前缀优先、遮蔽映射警告与失效锚点修正建议")
def _():
    reset_export()
    seed()
    with contextlib.closing(A.connect()) as conn:
        conn.execute("UPDATE doc SET anchor=? WHERE id='D-001'",
                     ("src/old/sub/unique.py;src/old/other.py;gone/deep/unique.py",))
        conn.commit()
        A.dump_db(conn)
    for rel in ("src/x/unique.py", "src/new/other.py"):
        path = TMP / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x", encoding="utf-8")
    maps = [("src/old", "src/new"), ("src/old/sub", "src/x")]
    # 最长前缀优先：/sub 路径用更长映射，而非先出现的短映射
    eq(A.remap_anchor_value("src/old/sub/unique.py;src/old/other.py", maps),
       "src/x/unique.py;src/new/other.py", "最长前缀优先")
    warnings = A.shadowed_map_warnings(maps)
    if not warnings or "src/old=src/new" not in warnings[0] or "src/old/sub=src/x" not in warnings[0]:
        raise AssertionError("遮蔽映射应警告：%r" % warnings)
    code, out = run(A.cmd_remap_anchor,
                    map=["src/old=src/new", "src/old/sub=src/x"], map_file=None,
                    dry_run=False, no_dump=True, read_only=False)
    eq(code, 0, out)
    for want in ("被更长前缀", "src/old/sub=src/x", "src/x/unique.py", "src/new/other.py"):
        if want not in out:
            raise AssertionError("迁移输出缺 %s：%s" % (want, out))
    with contextlib.closing(A.connect(read_only=True)) as conn:
        anchor = A.one(conn, "SELECT anchor FROM doc WHERE id='D-001'")["anchor"]
    eq(anchor, "src/x/unique.py;src/new/other.py;gone/deep/unique.py", "迁移结果")
    # 失效锚点给修正建议（候选已有 unique.py）
    if "建议" not in out or "unique.py" not in out:
        raise AssertionError("失效锚点应给修正建议：%s" % out)
    tip = A.anchor_fix_suggestion("gone/deep/unique.py",
                                 ["impl/unique.py", "src/x/unique.py"])
    if "impl/unique.py" not in tip and "src/x/unique.py" not in tip:
        raise AssertionError("候选建议异常：%s" % tip)
    if A.anchor_fix_suggestion("a/b.py", ["c/d.py"]) != "":
        raise AssertionError("无相近候选应静默")
    reset_export()


@case("45 skipped_sync_hint 指向 ai_doc.py sync，sync --quiet 减少输出")
def _():
    reset_export()
    seed()
    export_dir = TMP / "export"
    export_dir.mkdir(parents=True, exist_ok=True)
    preview_dir = TMP / ".agov" / "view"
    if preview_dir.exists():
        shutil.rmtree(preview_dir)
    code, out = run(A.cmd_edit, id="D-001", section="背景", text="跳过",
                    from_file=None, after=None, before=None, create=False,
                    append=True, no_dump=True)
    eq(code, 0, out)
    for want in ("--no-dump", "已跳过派生同步", "ai_doc.py sync"):
        if want not in out:
            raise AssertionError("提示语应指向 sync 且带原因：%s" % out)
    if "ai_doc.py export" in out:
        raise AssertionError("提示语不应再指向旧导出命令：%s" % out)
    preview_dir.mkdir(parents=True, exist_ok=True)
    code, out = run(A.cmd_sync, quiet=True)
    eq(code, 0, out)
    eq(out, "", "--quiet 成功时静默")
    code, out = run(A.cmd_sync, quiet=False)
    eq(code, 0, out)
    if "已刷新" not in out or "check_knowledge" not in out:
        raise AssertionError("默认 sync 仍要输出提示：%s" % out)
    shutil.rmtree(preview_dir)
    reset_export()


@case("46 edit --rename-section/--delete-section：校验、重排 seq、必填段不可删")
def _():
    reset_export()
    seed()
    code, out = run(A.cmd_edit, id="D-001", section="附录", text="附正文",
                    from_file=None, after=None, before=None, create=True,
                    append=False, no_dump=True)
    eq(code, 0, out)
    code, out = run(A.cmd_edit, id="D-001", section=None, text=None, from_file=None,
                    after=None, before=None, create=False, append=False,
                    rename_section=["附录=附录一"], delete_section=None, no_dump=True)
    eq(code, 0, out)
    if "已重命名" not in out:
        raise AssertionError("重命名输出异常：%s" % out)
    with contextlib.closing(A.connect()) as conn:
        headings = [r["heading"] for r in A.rows(
            conn, "SELECT heading FROM section WHERE doc_id='D-001' ORDER BY seq")]
        eq(headings, ["背景", "决策", "附录一"], "重命名")
        body = A.one(conn, "SELECT body FROM section WHERE doc_id='D-001' AND heading='附录一'")["body"]
        eq(body, "附正文", "重命名保留正文")
        rev = A.one(conn, "SELECT payload FROM rev WHERE doc_id='D-001' ORDER BY rev DESC LIMIT 1")
        if "附录一" not in rev["payload"]:
            raise AssertionError("重命名应写 rev：%s" % rev["payload"])
    code, out = run(A.cmd_edit, id="D-001", section=None, text=None, from_file=None,
                    after=None, before=None, create=False, append=False,
                    rename_section=["不存在=新"], delete_section=None, no_dump=True)
    eq(code, 2, out)
    code, out = run(A.cmd_edit, id="D-001", section=None, text=None, from_file=None,
                    after=None, before=None, create=False, append=False,
                    rename_section=["附录一=背景"], delete_section=None, no_dump=True)
    eq(code, 2, out)
    code, out = run(A.cmd_edit, id="D-001", section=None, text=None, from_file=None,
                    after=None, before=None, create=False, append=False,
                    rename_section=["附录一=附录一"], delete_section=None, no_dump=True)
    eq(code, 2, out)
    code, out = run(A.cmd_edit, id="D-001", section=None, text="正文", from_file=None,
                    after=None, before=None, create=False, append=False,
                    rename_section=["附录一=附录二"], delete_section=None, no_dump=True)
    eq(code, 2, out)
    code, out = run(A.cmd_edit, id="D-001", section=None, text=None, from_file=None,
                    after=None, before=None, create=False, append=False,
                    rename_section=None, delete_section=["背景"], no_dump=True)
    eq(code, 2, out)
    code, out = run(A.cmd_edit, id="D-001", section=None, text=None, from_file=None,
                    after=None, before=None, create=False, append=False,
                    rename_section=None, delete_section=["没有"], no_dump=True)
    eq(code, 2, out)
    code, out = run(A.cmd_edit, id="D-001", section=None, text=None, from_file=None,
                    after=None, before=None, create=False, append=False,
                    rename_section=None, delete_section=["附录一"], no_dump=False)
    eq(code, 0, out)
    if "已删除" not in out:
        raise AssertionError("删除输出异常：%s" % out)
    with contextlib.closing(A.connect()) as conn:
        rows_ = A.rows(conn, "SELECT seq,heading FROM section WHERE doc_id='D-001' ORDER BY seq")
        eq([(r["seq"], r["heading"]) for r in rows_], [(1, "背景"), (2, "决策")], "删除后 seq 连续")
    code, out = run(A.cmd_check, read_only=True)
    eq(code, 0, out)
    # 无 --section 且无重命名/删除参数应提示
    code, out = run(A.cmd_edit, id="D-001", section=None, text=None, from_file=None,
                    after=None, before=None, create=False, append=False, no_dump=True)
    eq(code, 2, out)
    reset_export()


@case("47 待办就绪度 readiness：new/set/list/brief/docs.json 与 R17")
def _():
    reset_export()
    seed()
    def set_doc(ident, **kw):
        base = dict(id=ident, status=None, supersedes=None, title=None, anchor=None,
                    verify=None, readiness=None, note=None, sync_mentions=False,
                    no_sync_mentions=False, no_dump=True)
        base.update(kw)
        return run(A.cmd_set, **base)
    # 非 todo 不允许就绪度
    code, out = set_doc("D-001", readiness="可做")
    eq(code, 2, out)
    code, out = run(A.cmd_new, kind="todo", title="任务一", status=None, section=None,
                    anchor=None, verify=None, readiness="可做", no_dump=True)
    eq(code, 0, out)
    t1 = out.strip()
    code, out = run(A.cmd_new, kind="todo", title="任务二", status=None, section=None,
                    anchor=None, verify=None, readiness="随便", no_dump=True)
    eq(code, 2, out)
    code, out = run(A.cmd_new, kind="todo", title="任务三", status=None, section=None,
                    anchor=None, verify=None, readiness=None, no_dump=True)
    eq(code, 0, out)
    t2 = out.strip()
    code, out = set_doc(t1, readiness="进行中")
    eq(code, 0, out)
    if '"mentions_synced": true' not in out:
        raise AssertionError("set 默认应同步 mentions：%s" % out)
    with contextlib.closing(A.connect()) as conn:
        eq(A.one(conn, "SELECT readiness FROM doc WHERE id=?", (t1,))["readiness"],
           "进行中", "readiness 写入")
        A.dump_db(conn)
    code, out = run(A.cmd_list, kind="todo", status=None, stale=None, readiness="进行中")
    eq(code, 0, out)
    if t1 not in out or "[进行中]" not in out:
        raise AssertionError("list --readiness 应命中并展示：%s" % out)
    code, out = run(A.cmd_list, kind="todo", status=None, stale=None, readiness="可做")
    eq(code, 0, out)
    if t1 in out or t2 in out:
        raise AssertionError("list --readiness 不应命中其他就绪度：%s" % out)
    code, out = run(A.cmd_brief, days=7, limit=8, json=True, read_only=True, all=False)
    eq(code, 0, out)
    data = json.loads(out)
    eq(data["readiness_counts"].get("进行中"), 1, "brief 就绪度计数")
    eq(data["readiness_counts"].get("未标注"), 1, "brief 未标注计数")
    eq([t["id"] for t in data["todos"]], [t1, t2], "brief 按就绪度排序（有值在前）")
    code, out = run(A.cmd_brief, days=7, limit=8, json=False, read_only=True, all=False)
    if "就绪度：进行中 1、未标注 1" not in out:
        raise AssertionError("brief 应展示就绪度计数：%s" % out)
    # docs.json 同步 readiness
    eq(run(A.cmd_export, view=False, out=None)[0], 0)
    exported = json.loads((TMP / "export" / A.VIEW_JSON).read_text(encoding="utf-8"))
    item = next(d for d in exported["docs"] if d["id"] == t1)
    eq(item["readiness"], "进行中", "docs.json readiness")
    if "进行中" not in exported["status_model"].get("readiness", []):
        raise AssertionError("status_model 缺 readiness 元数据")
    # R17 非法值
    with contextlib.closing(A.connect()) as conn:
        conn.execute("UPDATE doc SET readiness='乱写' WHERE id=?", (t1,))
        conn.commit()
        A.dump_db(conn)
    code, out = run(A.cmd_check, read_only=True)
    eq(code, 2, out)
    if "R17" not in out or "非法就绪度" not in out:
        raise AssertionError("R17 应拦截非法就绪度：%s" % out)
    reset_export()


@case("48 edit --replace 唯一匹配替换、冲突与边界拒绝")
def _():
    reset_export()
    seed()
    code, out = run(A.cmd_edit, id="D-001", section="决策", text="第一行 旧值\n第二行 重复\n第三行 重复",
                    from_file=None, after=None, before=None, create=False, append=False,
                    replace=None, no_dump=True)
    eq(code, 0, out)
    def edit_replace(*reps, **kw):
        base = dict(id="D-001", section="决策", text=None, from_file=None, after=None,
                    before=None, create=False, append=False, replace=list(reps), no_dump=True)
        base.update(kw)
        return run(A.cmd_edit, **base)
    code, out = edit_replace("旧值=新值")
    eq(code, 0, out)
    with contextlib.closing(A.connect()) as conn:
        body = A.one(conn, "SELECT body FROM section WHERE doc_id='D-001' AND heading='决策'")["body"]
        eq(body, "第一行 新值\n第二行 重复\n第三行 重复", "唯一匹配替换")
        rev = A.one(conn, "SELECT payload FROM rev WHERE doc_id='D-001' ORDER BY rev DESC LIMIT 1")["payload"]
        if "旧值" not in rev or "新值" not in rev:
            raise AssertionError("替换应写 rev：%s" % rev)
    code, out = edit_replace("重复=替换1", "替换1=替换2")
    eq(code, 2, out)
    if "出现 2 次" not in out:
        raise AssertionError("多处匹配应拒绝：%s" % out)
    code, out = edit_replace("不存在=新")
    eq(code, 2, out)
    if "未找到" not in out:
        raise AssertionError("零匹配应拒绝：%s" % out)
    code, out = edit_replace("bad")
    eq(code, 2, out)
    code, out = edit_replace("新值=新值")
    eq(code, 0, out)
    if "未变更" not in out:
        raise AssertionError("同值替换应提示未变更：%s" % out)
    code, out = edit_replace("新值=再改", text="整段")
    eq(code, 2, out)
    code, out = edit_replace("新值=再改", section="不存在")
    eq(code, 2, out)
    code, out = edit_replace("新值=再改", section=None)
    eq(code, 2, out)
    reset_export()


@case("49 正文路径告警 R18/过载告警 R19 与 remap-anchor --body")
def _():
    reset_export()
    seed()
    old_body = ("旧入口 old/dir/file.py 待迁移\n"
                + "\n".join("- 子项 %d" % i for i in range(1, 10))
                + "\n```\ncode/only/example.py\n```\n")
    with contextlib.closing(A.connect()) as conn:
        conn.execute("INSERT INTO doc(id,kind,title,status,seq,created,updated) "
                     "VALUES('T-001','todo','过载待办','待办',1,?,?)",
                     (A.today(), A.today()))
        conn.execute("INSERT INTO section(doc_id,seq,kind,heading,body) VALUES(?,?,?,?,?)",
                     ("T-001", 1, "目标", "目标", old_body))
        conn.execute("INSERT INTO section(doc_id,seq,kind,heading,body) VALUES(?,?,?,?,?)",
                     ("T-001", 2, "验收", "验收", "正文"))
        conn.execute("INSERT INTO doc(id,kind,title,status,seq,created,updated) "
                     "VALUES('D-002','decision','历史','已废弃',2,'2026-01-01','2026-01-01')")
        conn.execute("INSERT INTO section(doc_id,seq,kind,heading,body) VALUES(?,?,?,?,?)",
                     ("D-002", 1, "背景", "背景", "旧路径 old/dir/gone.py"))
        conn.execute("INSERT INTO section(doc_id,seq,kind,heading,body) VALUES(?,?,?,?,?)",
                     ("D-002", 2, "决策", "决策", "正文"))
        conn.execute("UPDATE doc SET supersedes='D-002' WHERE id='D-001'")
        A.add_rev(conn, "T-001", "create", {})
        A.add_rev(conn, "D-002", "create", {})
        conn.commit()
        A.dump_db(conn)
    target = TMP / "new" / "dir" / "file.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("x", encoding="utf-8")

    code, out = run(A.cmd_check, read_only=True)
    eq(code, 0, out)
    if "R18" not in out or "old/dir/file.py" not in out:
        raise AssertionError("应告警正文旧路径：%s" % out)
    if "code/only/example.py" in out:
        raise AssertionError("代码块路径应豁免：%s" % out)
    if "old/dir/gone.py" in out:
        raise AssertionError("历史条目路径应豁免：%s" % out)
    if "R19" not in out or "T-001" not in out:
        raise AssertionError("应告警待办过载：%s" % out)
    eq(A.remap_body_text("见 old/dir/file.py 与 https://x/old/dir/a.py",
                         [("old/dir", "new/dir")]),
       "见 new/dir/file.py 与 https://x/old/dir/a.py", "正文替换保留 URL")

    code, out = run(A.cmd_remap_anchor, map=["old/dir=new/dir"], map_file=None,
                    dry_run=True, body=True, no_dump=True, read_only=True)
    eq(code, 0, out)
    if "将改 T-001 / 目标 正文路径" not in out or "正文" not in out:
        raise AssertionError("dry-run 应预览正文替换：%s" % out)
    with contextlib.closing(A.connect(read_only=True)) as conn:
        eq("old/dir/file.py" in A.one(
            conn, "SELECT body FROM section WHERE doc_id='T-001' AND heading='目标'")["body"],
           True, "dry-run 不写正文")

    code, out = run(A.cmd_remap_anchor, map=["old/dir=new/dir"], map_file=None,
                    dry_run=False, body=True, no_dump=False, read_only=False)
    eq(code, 0, out)
    if "已改 T-001 / 目标 正文路径" not in out:
        raise AssertionError("应替换正文：%s" % out)
    with contextlib.closing(A.connect(read_only=True)) as conn:
        body = A.one(conn, "SELECT body FROM section WHERE doc_id='T-001' AND heading='目标'")["body"]
        if "new/dir/file.py" not in body or "old/dir/file.py" in body:
            raise AssertionError("正文未替换：%s" % body)
        eq(A.one(conn, "SELECT anchor FROM doc WHERE id='D-001'")["anchor"], None, "无锚点变更")
        rev = A.one(conn, "SELECT payload FROM rev WHERE doc_id='T-001' ORDER BY rev DESC LIMIT 1")["payload"]
        if "new/dir/file.py" not in rev:
            raise AssertionError("正文替换应写 rev：%s" % rev)
    code, out = run(A.cmd_check, read_only=True)
    eq(code, 0, out)
    if "old/dir/file.py" in out:
        raise AssertionError("替换后不应再告警旧路径：%s" % out)
    reset_export()


@case("50 只读 check 输出 verify 清单、brief 派生过期提示与 --all/--limit")
def _():
    reset_export()
    seed(verify="py -3 tools/missing.py check")
    (TMP / "tools").mkdir(parents=True, exist_ok=True)
    (TMP / "tools" / "missing.py").write_text("x", encoding="utf-8")
    code, out = run(A.cmd_check, verify=False, read_only=True)
    eq(code, 0, out)
    if "VERIFY D-001: py -3 tools/missing.py check（路径存在：tools/missing.py）" not in out:
        raise AssertionError("只读 check 应列出 verify 与路径存在性：%s" % out)
    (TMP / "tools" / "missing.py").unlink()
    code, out = run(A.cmd_check, verify=False, read_only=True)
    eq(code, 0, out)
    if "路径缺失：tools/missing.py" not in out:
        raise AssertionError("verify 路径缺失应标出：%s" % out)

    # brief 派生过期提示（export 已启用且过期）
    eq(run(A.cmd_export, view=False, out=None)[0], 0)
    with contextlib.closing(A.connect()) as conn:
        conn.execute("UPDATE doc SET title='改名' WHERE id='D-001'")
        conn.commit()
        A.dump_db(conn)
    code, out = run(A.cmd_brief, days=7, limit=8, json=False, read_only=True, all=False)
    eq(code, 0, out)
    if "派生过期：" not in out or "正式导出（export）" not in out:
        raise AssertionError("brief 应提示派生过期：%s" % out)
    code, out = run(A.cmd_brief, days=7, limit=8, json=True, read_only=True, all=False)
    eq(code, 0, out)
    derived = json.loads(out).get("derived") or []
    if not derived or derived[0]["count"] < 1:
        raise AssertionError("brief json derived 异常：%r" % derived)

    # --limit 截断提示与 --all
    with contextlib.closing(A.connect()) as conn:
        for n in (2, 3, 4):
            conn.execute("INSERT INTO doc(id,kind,title,status,seq,created,updated) "
                         "VALUES(?,?,?,?,?,?,?)",
                         ("T-%03d" % n, "todo", "任务%d" % n, "待办", n,
                          "2026-01-01", "2026-01-01"))
            conn.execute("INSERT INTO section(doc_id,seq,kind,heading,body) VALUES(?,?,?,?,?)",
                         ("T-%03d" % n, 1, "目标", "目标", "正文"))
            conn.execute("INSERT INTO section(doc_id,seq,kind,heading,body) VALUES(?,?,?,?,?)",
                         ("T-%03d" % n, 2, "验收", "验收", "正文"))
            A.add_rev(conn, "T-%03d" % n, "create", {})
        conn.commit()
        A.dump_db(conn)
    code, out = run(A.cmd_brief, days=7, limit=1, json=False, read_only=True, all=False)
    eq(code, 0, out)
    if "…等 3 条" not in out or "--all" not in out or "--limit" not in out:
        raise AssertionError("brief 截断应提示可调：%s" % out)
    code, out = run(A.cmd_brief, days=7, limit=1, json=True, read_only=True, all=True)
    eq(code, 0, out)
    eq(len(json.loads(out)["todos"]), 3, "--all 列出全部待办")
    code, out = run(A.cmd_brief, days=7, limit=0, json=True, read_only=True, all=False)
    eq(len(json.loads(out)["todos"]), 3, "--limit 0 等价全部")
    reset_export()


@case("51 set 默认同步 mentions、--no-sync-mentions 与 --note 审批记录")
def _():
    reset_export()
    seed()
    with contextlib.closing(A.connect()) as conn:
        conn.execute("INSERT INTO doc(id,kind,title,status,seq,created,updated) "
                     "VALUES('D-002','decision','被提及','生效',2,'2026-01-01','2026-01-01')")
        conn.execute("INSERT INTO section(doc_id,seq,kind,heading,body) VALUES(?,?,?,?,?)",
                     ("D-002", 1, "背景", "背景", "正文"))
        conn.execute("INSERT INTO section(doc_id,seq,kind,heading,body) VALUES(?,?,?,?,?)",
                     ("D-002", 2, "决策", "决策", "正文"))
        conn.execute("UPDATE section SET body='参考 D-002 的结论' WHERE doc_id='D-001' AND heading='背景'")
        A.add_rev(conn, "D-002", "create", {})
        conn.commit()
        A.dump_db(conn)
    base = dict(id="D-001", status=None, supersedes=None, title="新标题", anchor=None,
                verify=None, readiness=None, note=None, sync_mentions=False,
                no_sync_mentions=False, no_dump=True)
    code, out = run(A.cmd_set, **base)
    eq(code, 0, out)
    if '"mentions_synced": true' not in out:
        raise AssertionError("set 默认应同步 mentions：%s" % out)
    with contextlib.closing(A.connect()) as conn:
        eq(conn.execute("SELECT COUNT(*) c FROM link WHERE from_id='D-001' AND to_id='D-002' "
                        "AND origin='mention'").fetchone()["c"], 1, "mention link 已生成")
        conn.execute("DELETE FROM link WHERE origin='mention'")
        conn.commit()
    code, out = run(A.cmd_set, **{**base, "title": "再改", "no_sync_mentions": True})
    eq(code, 0, out)
    if '"mentions_synced": false' not in out:
        raise AssertionError("--no-sync-mentions 应跳过：%s" % out)
    with contextlib.closing(A.connect()) as conn:
        eq(conn.execute("SELECT COUNT(*) c FROM link WHERE origin='mention'").fetchone()["c"],
           0, "跳过同步不生成 mention")
    code, out = run(A.cmd_set, **{**base, "title": None, "sync_mentions": True,
                                  "no_sync_mentions": True})
    eq(code, 2, out)
    # --note 追加带日期的审批记录
    code, out = run(A.cmd_set, **{**base, "title": None, "note": "同意方案", "no_dump": False})
    eq(code, 0, out)
    code, out = run(A.cmd_set, **{**base, "title": None, "note": "补充验收条件", "no_dump": False})
    eq(code, 0, out)
    with contextlib.closing(A.connect()) as conn:
        sec = A.one(conn, "SELECT body FROM section WHERE doc_id='D-001' AND heading='审批记录'")
        if not sec or "- %s：同意方案" % A.today() not in sec["body"] \
                or "补充验收条件" not in sec["body"] or sec["body"].count("\n") != 1:
            raise AssertionError("审批记录格式异常：%r" % (sec and sec["body"]))
        eq(A.one(conn, "SELECT COUNT(*) c FROM section WHERE doc_id='D-001' AND heading='审批记录'")["c"],
           1, "审批记录章节唯一")
        A.dump_db(conn)
    code, out = run(A.cmd_set, **{**base, "title": None, "note": "   "})
    eq(code, 2, out)
    code, out = run(A.cmd_check, read_only=True)
    eq(code, 0, out)
    reset_export()


@case("52 写锁冲突给出中文重试提示")
def _():
    reset_export()
    seed()
    old_timeout = A.LOCK_TIMEOUT
    A.LOCK_TIMEOUT = 0.2
    holder = sqlite3.connect(A.DB)
    out = io.StringIO()
    try:
        holder.execute("BEGIN EXCLUSIVE")
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = A.main(["set", "D-001", "--title", "锁冲突", "--no-dump"])
    finally:
        holder.rollback()
        holder.close()
        A.LOCK_TIMEOUT = old_timeout
    eq(code, 2, out.getvalue())
    text = out.getvalue()
    if "占用" not in text or "重试" not in text:
        raise AssertionError("锁冲突应给中文提示：%s" % text)
    reset_export()


def main() -> int:
    failed = 0
    for name, fn in CASES:
        try:
            fn()
            print("PASS  %s" % name)
        except Exception as exc:
            failed += 1
            print("FAIL  %s\n      %s" % (name, exc))
    total = len(CASES)
    print("\n%d/%d 通过" % (total - failed, total))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
