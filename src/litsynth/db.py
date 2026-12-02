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
-- estudos com método (revisão, mapeamento, snowballing): protocolo, registros encontrados, decisões e amostras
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
-- referências dos incluídos buscadas só para o grafo de citações (não entram na seleção)
CREATE TABLE IF NOT EXISTS cite_runs(id INTEGER PRIMARY KEY, study TEXT, paper_id INTEGER, source TEXT, found INTEGER,
  complete INTEGER, note TEXT, ts TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS cite_refs(run_id INTEGER, doi TEXT, arxiv_id TEXT, eid TEXT, title TEXT, year INTEGER);
CREATE TABLE IF NOT EXISTS schemes(id INTEGER PRIMARY KEY, study TEXT, version INTEGER, json TEXT, reason TEXT,
  ts TEXT DEFAULT CURRENT_TIMESTAMP);
-- classificação (mapeamento), qualidade e extração (revisão): uma linha por artigo, item e avaliador; version = hash do esquema
CREATE TABLE IF NOT EXISTS answers(study TEXT, kind TEXT, version TEXT, candidate_id INTEGER, item TEXT, role TEXT, value TEXT,
  quote TEXT, page INTEGER, verified INTEGER, note TEXT, model TEXT, ts TEXT DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY(study, kind, version, candidate_id, item, role));
CREATE TABLE IF NOT EXISTS checks(study TEXT, kind TEXT, version TEXT, candidate_id INTEGER, item TEXT, human INTEGER,
  ts TEXT DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(study, kind, version, candidate_id, item));
-- metadados usados na seleção por prioridade (citações nulas: não encontradas)
CREATE TABLE IF NOT EXISTS metrics(candidate_id INTEGER PRIMARY KEY, citations INTEGER, source TEXT, ts TEXT DEFAULT CURRENT_TIMESTAMP);
-- modelo de cada papel ao longo do tempo (old nulo: o primeiro registrado)
CREATE TABLE IF NOT EXISTS model_changes(id INTEGER PRIMARY KEY, ts TEXT DEFAULT CURRENT_TIMESTAMP, role TEXT, old TEXT, new TEXT,
  reason TEXT);
CREATE TABLE IF NOT EXISTS survey(key TEXT PRIMARY KEY, kind TEXT, output TEXT, ts TEXT DEFAULT CURRENT_TIMESTAMP);
-- /ask: vetores de resumos e parágrafos (pelo hash do texto) e perguntas feitas, fora do histórico do chat
-- referências de todo o levantamento, buscadas em lote para o panorama (não mudam o estudo)
CREATE TABLE IF NOT EXISTS batch_refs(candidate_id INTEGER, source TEXT, data TEXT, ts TEXT DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY(candidate_id, source));
CREATE TABLE IF NOT EXISTS preprints(candidate_id INTEGER PRIMARY KEY, state TEXT, arxiv_year INTEGER, arxiv_venue TEXT, venue TEXT,
  year INTEGER, doi TEXT, type TEXT, duplicate_of INTEGER, checked REAL);
CREATE TABLE IF NOT EXISTS text_vecs(sha TEXT, model TEXT, embedding BLOB, PRIMARY KEY(sha, model));
CREATE TABLE IF NOT EXISTS asks(id INTEGER PRIMARY KEY, ts TEXT DEFAULT CURRENT_TIMESTAMP, study TEXT, question TEXT, guidance TEXT,
  reply TEXT, sources TEXT);
-- repetições feitas para medir quanto as respostas mudam (study stability); não alteram o estudo
CREATE TABLE IF NOT EXISTS stability(id INTEGER PRIMARY KEY, study TEXT, experiment TEXT, phase TEXT, version TEXT, rep INTEGER,
  candidate_id INTEGER, item TEXT, role TEXT, value TEXT, verified INTEGER, model TEXT, calls TEXT, ts TEXT DEFAULT CURRENT_TIMESTAMP);
-- cópia de tudo o que foi gravado nas tabelas abaixo (gatilhos): o que é refeito não apaga o anterior; só cresce
CREATE TABLE IF NOT EXISTS history(id INTEGER PRIMARY KEY, ts TEXT DEFAULT CURRENT_TIMESTAMP, tbl TEXT, op TEXT, data TEXT);
CREATE TRIGGER IF NOT EXISTS history_no_update BEFORE UPDATE ON history BEGIN SELECT RAISE(ABORT, 'history só cresce'); END;
CREATE TRIGGER IF NOT EXISTS history_no_delete BEFORE DELETE ON history BEGIN SELECT RAISE(ABORT, 'history só cresce'); END;
"""

HISTORY = ("candidates", "decisions", "answers", "samples", "checks", "pdfs", "survey", "metrics")


MIGRATIONS = [("evidence", "reviewed", "INTEGER DEFAULT 0"), ("evidence", "note", "TEXT"), ("chunks", "model", "TEXT"), ("samples", "batch", "INTEGER DEFAULT 0"), ("query_runs", "pilot", "INTEGER DEFAULT 0"),
              ("decisions", "calls", "TEXT"), ("answers", "calls", "TEXT"), ("survey", "calls", "TEXT"),
              ("query_runs", "responses", "TEXT"), ("snow_runs", "responses", "TEXT"), ("cite_runs", "responses", "TEXT"),
              ("snow_runs", "input", "TEXT"), ("cite_runs", "input", "TEXT")]  # input: campos do artigo usados na consulta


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
            if name in have:  # a tabela ganhou colunas
                con.execute(f"DROP TRIGGER {name}")
            elif op == "INSERT":  # banco anterior ao histórico: guarda o estado atual
                con.execute(f"INSERT INTO history(tbl, op, data) SELECT '{table}', 'snapshot', {row('')} FROM {table}")
            con.execute(sql)


def connect(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    for table, col, decl in MIGRATIONS:  # bancos criados por versões anteriores
        if col not in {r["name"] for r in con.execute(f"PRAGMA table_info({table})")}:
            con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
    _keep_history(con)
    con.commit()
    return con
