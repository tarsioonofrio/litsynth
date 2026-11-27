"""SQLite do projeto: um arquivo, retomável, tudo registrado."""
import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS tasks(id INTEGER PRIMARY KEY, created TEXT DEFAULT CURRENT_TIMESTAMP,
  json TEXT NOT NULL, approved INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS search_log(id INTEGER PRIMARY KEY, ts TEXT DEFAULT CURRENT_TIMESTAMP,
  source TEXT, query TEXT, params TEXT, n_results INTEGER, cache_path TEXT);
CREATE TABLE IF NOT EXISTS candidates(id INTEGER PRIMARY KEY, doi TEXT, arxiv_id TEXT, eid TEXT, title TEXT,
  authors TEXT, year INTEGER, venue TEXT, abstract TEXT, source TEXT, status TEXT DEFAULT 'new', reason TEXT);
CREATE TABLE IF NOT EXISTS pdfs(candidate_id INTEGER PRIMARY KEY, path TEXT, source TEXT, sha256 TEXT,
  status TEXT, error TEXT, ts TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS chunks(id INTEGER PRIMARY KEY, candidate_id INTEGER, page INTEGER, text TEXT, embedding BLOB, model TEXT);
CREATE INDEX IF NOT EXISTS chunks_cand ON chunks(candidate_id);
CREATE TABLE IF NOT EXISTS evidence(id INTEGER PRIMARY KEY, candidate_id INTEGER, field TEXT, value TEXT,
  quote TEXT, page INTEGER, verified INTEGER DEFAULT 0, reviewed INTEGER DEFAULT 0, note TEXT);
CREATE TABLE IF NOT EXISTS reviews(id INTEGER PRIMARY KEY, ts TEXT DEFAULT CURRENT_TIMESTAMP, stage TEXT,
  status TEXT, defects TEXT);
CREATE TABLE IF NOT EXISTS refcheck(candidate_id INTEGER, source TEXT, found INTEGER, title_match REAL, year_ok INTEGER,
  doi_ok INTEGER, title_found TEXT, year_found INTEGER, venue_found TEXT, doi_found TEXT, citations INTEGER, note TEXT,
  ts TEXT DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(candidate_id, source));
CREATE TABLE IF NOT EXISTS chat(id INTEGER PRIMARY KEY, ts TEXT DEFAULT CURRENT_TIMESTAMP, role TEXT, content TEXT);
CREATE TABLE IF NOT EXISTS runs(id INTEGER PRIMARY KEY, ts TEXT DEFAULT CURRENT_TIMESTAMP, stage TEXT,
  role TEXT, model TEXT, prompt TEXT, response TEXT, seconds REAL);
CREATE TABLE IF NOT EXISTS survey(key TEXT PRIMARY KEY, kind TEXT, output TEXT, ts TEXT DEFAULT CURRENT_TIMESTAMP);
"""


MIGRATIONS = [("evidence", "reviewed", "INTEGER DEFAULT 0"), ("evidence", "note", "TEXT"), ("chunks", "model", "TEXT")]


def connect(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    for table, col, decl in MIGRATIONS:  # bancos criados por versões anteriores
        if col not in {r["name"] for r in con.execute(f"PRAGMA table_info({table})")}:
            con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
    con.commit()
    return con
