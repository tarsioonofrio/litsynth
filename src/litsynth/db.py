"""The project's SQLite: one file, resumable, everything recorded."""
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
-- studies with a method (review, mapping, snowballing): protocol, records found, decisions and samples
CREATE TABLE IF NOT EXISTS protocols(id INTEGER PRIMARY KEY, study TEXT, version INTEGER, json TEXT, reason TEXT,
  ts TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS query_runs(id INTEGER PRIMARY KEY, study TEXT, source TEXT, query TEXT, total INTEGER, retrieved INTEGER,
  complete INTEGER, ts TEXT DEFAULT CURRENT_TIMESTAMP, pilot INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS hits(run_id INTEGER, candidate_id INTEGER, PRIMARY KEY(run_id, candidate_id));
CREATE TABLE IF NOT EXISTS decisions(study TEXT, phase TEXT, crit TEXT, candidate_id INTEGER, role TEXT, model TEXT, decision TEXT,
  criterion TEXT, reason TEXT, quote TEXT, quote_ok INTEGER, ts TEXT DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY(study, phase, crit, candidate_id, role));
CREATE TABLE IF NOT EXISTS samples(study TEXT, phase TEXT, crit TEXT, candidate_id INTEGER, stratum TEXT, human TEXT, seed INTEGER,
  ts TEXT DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(study, phase, crit, candidate_id));
CREATE TABLE IF NOT EXISTS snow_runs(id INTEGER PRIMARY KEY, study TEXT, iteration INTEGER, parent_id INTEGER, direction TEXT,
  source TEXT, found INTEGER, complete INTEGER, note TEXT, ts TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS snow_links(run_id INTEGER, candidate_id INTEGER, PRIMARY KEY(run_id, candidate_id));
-- references of the included ones fetched only for the citation graph (they do not enter the selection)
CREATE TABLE IF NOT EXISTS cite_runs(id INTEGER PRIMARY KEY, study TEXT, paper_id INTEGER, source TEXT, found INTEGER,
  complete INTEGER, note TEXT, ts TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS cite_refs(run_id INTEGER, doi TEXT, arxiv_id TEXT, eid TEXT, title TEXT, year INTEGER);
CREATE TABLE IF NOT EXISTS schemes(id INTEGER PRIMARY KEY, study TEXT, version INTEGER, json TEXT, reason TEXT,
  ts TEXT DEFAULT CURRENT_TIMESTAMP);
-- classification (mapping), quality and extraction (review): one row per article, item and assessor; version = hash of the scheme
CREATE TABLE IF NOT EXISTS answers(study TEXT, kind TEXT, version TEXT, candidate_id INTEGER, item TEXT, role TEXT, value TEXT,
  quote TEXT, page INTEGER, verified INTEGER, note TEXT, model TEXT, ts TEXT DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY(study, kind, version, candidate_id, item, role));
CREATE TABLE IF NOT EXISTS checks(study TEXT, kind TEXT, version TEXT, candidate_id INTEGER, item TEXT, human INTEGER,
  ts TEXT DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(study, kind, version, candidate_id, item));
-- metadata used in the priority selection (null citations: not found)
CREATE TABLE IF NOT EXISTS metrics(candidate_id INTEGER PRIMARY KEY, citations INTEGER, source TEXT, ts TEXT DEFAULT CURRENT_TIMESTAMP);
-- model of each role over time (null old: the first one recorded)
CREATE TABLE IF NOT EXISTS model_changes(id INTEGER PRIMARY KEY, ts TEXT DEFAULT CURRENT_TIMESTAMP, role TEXT, old TEXT, new TEXT,
  reason TEXT);
CREATE TABLE IF NOT EXISTS survey(key TEXT PRIMARY KEY, kind TEXT, output TEXT, ts TEXT DEFAULT CURRENT_TIMESTAMP);
-- references of the whole survey, fetched in batches for the overview (they do not change the study)
CREATE TABLE IF NOT EXISTS batch_refs(candidate_id INTEGER, source TEXT, data TEXT, ts TEXT DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY(candidate_id, source));
CREATE TABLE IF NOT EXISTS preprints(candidate_id INTEGER PRIMARY KEY, state TEXT, arxiv_year INTEGER, arxiv_venue TEXT, venue TEXT,
  year INTEGER, doi TEXT, type TEXT, duplicate_of INTEGER, checked REAL);
-- /ask: vectors of abstracts and paragraphs (by the hash of the text) and questions asked, outside the chat history
CREATE TABLE IF NOT EXISTS text_vecs(sha TEXT, model TEXT, embedding BLOB, PRIMARY KEY(sha, model));
CREATE TABLE IF NOT EXISTS asks(id INTEGER PRIMARY KEY, ts TEXT DEFAULT CURRENT_TIMESTAMP, study TEXT, question TEXT, guidance TEXT,
  reply TEXT, sources TEXT);
-- how long each step took (clock.py): the estimate of the next runs comes from here
CREATE TABLE IF NOT EXISTS step_times(id INTEGER PRIMARY KEY, ts TEXT DEFAULT CURRENT_TIMESTAMP, study TEXT, step TEXT, arg TEXT,
  seconds REAL, items INTEGER);
-- repetitions made to measure how much the answers change (study stability); they do not alter the study
CREATE TABLE IF NOT EXISTS stability(id INTEGER PRIMARY KEY, study TEXT, experiment TEXT, phase TEXT, version TEXT, rep INTEGER,
  candidate_id INTEGER, item TEXT, role TEXT, value TEXT, verified INTEGER, model TEXT, calls TEXT, ts TEXT DEFAULT CURRENT_TIMESTAMP);
-- copy of everything written to the tables below (triggers): what is redone does not erase the previous; only grows
CREATE TABLE IF NOT EXISTS history(id INTEGER PRIMARY KEY, ts TEXT DEFAULT CURRENT_TIMESTAMP, tbl TEXT, op TEXT, data TEXT);
CREATE TRIGGER IF NOT EXISTS history_no_update BEFORE UPDATE ON history BEGIN SELECT RAISE(ABORT, 'history only grows'); END;
CREATE TRIGGER IF NOT EXISTS history_no_delete BEFORE DELETE ON history BEGIN SELECT RAISE(ABORT, 'history only grows'); END;
"""

HISTORY = ("candidates", "decisions", "answers", "samples", "checks", "pdfs", "survey", "metrics")


MIGRATIONS = [("evidence", "reviewed", "INTEGER DEFAULT 0"), ("evidence", "note", "TEXT"), ("chunks", "model", "TEXT"), ("samples", "batch", "INTEGER DEFAULT 0"), ("query_runs", "pilot", "INTEGER DEFAULT 0"),
              ("decisions", "calls", "TEXT"), ("answers", "calls", "TEXT"), ("survey", "calls", "TEXT"),
              ("query_runs", "responses", "TEXT"), ("snow_runs", "responses", "TEXT"), ("cite_runs", "responses", "TEXT"),
              ("snow_runs", "input", "TEXT"), ("cite_runs", "input", "TEXT"),
              ("query_runs", "top", "INTEGER DEFAULT 0"), ("query_runs", "note", "TEXT")]  # input: article fields used in the query


def _keep_history(con: sqlite3.Connection) -> None:
    have = dict(con.execute("SELECT name, sql FROM sqlite_master WHERE type='trigger'").fetchall())
    for table in HISTORY:
        cols = [r["name"] for r in con.execute(f"PRAGMA table_info({table})")]
        row = lambda prefix: "json_object(" + ", ".join(f"'{c}', {prefix}\"{c}\"" for c in cols) + ")"  # noqa: E731
        for op in ("INSERT", "UPDATE", "DELETE"):
            name = f"history_{table}_{op.lower()}"
            sql = (f"CREATE TRIGGER {name} AFTER {op} ON {table} BEGIN INSERT INTO history(tbl, op, data) "
                   f"VALUES('{table}', '{op.lower()}', {row('OLD.' if op == 'DELETE' else 'NEW.')}); END")
            if have.get(name) == sql:
                continue
            if name in have:  # the table gained columns
                con.execute(f"DROP TRIGGER {name}")
            elif op == "INSERT":  # database older than the history: keeps the current state
                con.execute(f"INSERT INTO history(tbl, op, data) SELECT '{table}', 'snapshot', {row('')} FROM {table}")
            con.execute(sql)


def connect(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    for table, col, decl in MIGRATIONS:  # databases created by previous versions
        if col not in {r["name"] for r in con.execute(f"PRAGMA table_info({table})")}:
            con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
    _keep_history(con)
    con.commit()
    return con
