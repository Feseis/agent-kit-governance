-- .agov/docs/schema.sql
-- 文档资产的存储结构。DB 是工作真源，dump 是 git 可见层。
-- ai_doc.py 内置了同样的 DDL，此文件用于人工查阅与手工建库。

PRAGMA journal_mode=WAL;

CREATE TABLE IF NOT EXISTS doc (
  id         TEXT PRIMARY KEY,              -- D-001 / T-002 / S-003
  kind       TEXT NOT NULL CHECK(kind IN ('decision','todo','spec','manual','draft','archive')),
  title      TEXT NOT NULL,
  status     TEXT NOT NULL CHECK(status IN ('生效','待办','已完成','搁置','已废弃','已删除')),
  seq        INTEGER,
  created    TEXT NOT NULL,                 -- ISO 日期 YYYY-MM-DD
  updated    TEXT NOT NULL,
  supersedes TEXT,                          -- 本条目替代了谁
  deleted_at TEXT,                          -- 进入「已删除」时写入，离开时清空
  anchor     TEXT,                          -- 关联的代码路径，多个用分号分隔（check 会验存在性）
  verify     TEXT,                          -- 校验"结论是否仍成立"的命令（check 会执行）
  readiness  TEXT                           -- 待办就绪度（仅 todo）：进行中/可做/待排期/保留/待定/阻塞；空=未标注
);

CREATE TABLE IF NOT EXISTS section (
  doc_id  TEXT NOT NULL,
  seq     INTEGER NOT NULL,
  kind    TEXT NOT NULL,                    -- 背景|决策|取舍|影响|相关|目标|验收|步骤|条目
  heading TEXT,
  body    TEXT NOT NULL,
  PRIMARY KEY (doc_id, seq)
);

CREATE TABLE IF NOT EXISTS link (
  from_id TEXT NOT NULL,
  to_id   TEXT NOT NULL,
  rel     TEXT NOT NULL CHECK(rel IN ('cites','supersedes','blocks','part_of','implements')),
  origin  TEXT NOT NULL DEFAULT 'manual' CHECK(origin IN ('manual','mention')),
  PRIMARY KEY (from_id, to_id, rel)
);

CREATE TABLE IF NOT EXISTS rev (
  doc_id  TEXT NOT NULL,
  rev     INTEGER NOT NULL,
  ts      TEXT NOT NULL,
  op      TEXT NOT NULL,                    -- create|update|status|link|delete|restore
  payload TEXT NOT NULL,
  PRIMARY KEY (doc_id, rev)
);

CREATE TABLE IF NOT EXISTS check_result (
  run_at TEXT NOT NULL,
  rule   TEXT NOT NULL,
  target TEXT,
  ok     INTEGER NOT NULL,
  detail TEXT
);

-- 可选升级：需要全文检索时启用下面这段，并把 ai_doc.py 的 search 换成 MATCH 查询。
-- CREATE VIRTUAL TABLE doc_fts USING fts5(id, title, body, tokenize='trigram');
