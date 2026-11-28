"""Registro de pesquisa: chamadas, ligação com as linhas do banco, histórico, versões, cache do mapeamento e pacote."""
import csv
import hashlib
import json
import sqlite3
import zipfile

import pytest

from lit_review import llm, obs, record
from lit_review.db import connect
from lit_review.study import answers, commands, mapping, package, screen

from test_backends import _fake
from test_methods import SENT, make, prepared


def test_chamada_registra_prompt_resposta_modelo_e_falha(tmp_path, monkeypatch):
    obs.init(tmp_path, "teste")
    monkeypatch.setenv("ELSEVIER_API_KEY", "segredo-muito-secreto")
    _fake(tmp_path, monkeypatch, """
if "--version" in sys.argv:
    print("9.9.9"); sys.exit(0)
text = sys.stdin.read()
if "quebra" in text:
    sys.stderr.write("caiu"); sys.exit(1)
print(json.dumps({"type": "system", "subtype": "init", "model": "claude-x-20270101"}))
print(json.dumps({"type": "result", "is_error": False, "result": "resposta"}))""")
    system = {"role": "system", "content": "regras segredo-muito-secreto"}
    with record.collect() as ids:
        llm.chat("claude:x", [system, {"role": "user", "content": "oi"}])
        with pytest.raises(Exception, match="caiu"):
            llm.chat_stream("claude:x", [{"role": "user", "content": "quebra"}])
    ok, bad = record.read_calls(tmp_path)
    assert ids == [ok["id"], bad["id"]]
    assert ok["response"] == "resposta" and ok["messages"][1]["content"] == "oi" and ok["model"] == "claude:x"
    assert ok["model_reported"] == ["claude-x-20270101"] and ok["cli"].endswith("9.9.9") and ok["tool"]
    assert "caiu" in bad["error"] and "response" not in bad
    assert "segredo-muito-secreto" not in record.calls_path(tmp_path).read_text()


def test_linhas_do_banco_apontam_para_as_chamadas_e_refazer_nao_apaga(tmp_path):
    obs.init(tmp_path, "teste")
    con = connect(tmp_path / "x.db")

    def work(job):
        with record.call("m", [{"role": "user", "content": job}], {}) as rec:
            rec["response"] = job
        return job

    def store(job, result):
        row = [{"item": "Q1", "value": result, "verified": True}]
        answers.save(con, "main", "quality", "v", 1, "final", "m", row)
        screen._save(con, "main", "title", "c", 1, "A", "m", screen.Ruling(decision="include", reason=result))

    screen._parallel(["primeira"], work, store, lambda s: None, "x", 1)
    screen._parallel(["segunda"], work, store, lambda s: None, "x", 1)
    first, second = [c["id"] for c in record.read_calls(tmp_path)]
    assert json.loads(con.execute("SELECT calls FROM answers").fetchone()[0]) == [second]
    assert json.loads(con.execute("SELECT calls FROM decisions").fetchone()[0]) == [second]
    for table in ("answers", "decisions"):
        old = [json.loads(r[0]) for r in con.execute("SELECT data FROM history WHERE tbl=? AND op='insert' ORDER BY id", (table,))]
        assert [json.loads(x["calls"]) for x in old] == [[first], [second]]
    screen._save(con, "main", "title", "c", 2, "final", "acordo", screen.Ruling(decision="include"))
    assert con.execute("SELECT calls FROM decisions WHERE candidate_id=2").fetchone()[0] is None
    for sql in ("DELETE FROM history", "UPDATE history SET data=''"):
        with pytest.raises(sqlite3.DatabaseError, match="só cresce"):
            con.execute(sql)


def test_banco_antigo_ganha_colunas_e_historico_do_que_ja_tinha(tmp_path):
    old = sqlite3.connect(tmp_path / "x.db")
    old.execute("CREATE TABLE survey(key TEXT PRIMARY KEY, kind TEXT, output TEXT, ts TEXT)")
    old.execute("INSERT INTO survey VALUES('k', 'note', '\"antiga\"', 't')")
    old.commit()
    old.close()
    for _ in range(2):  # reabrir não repete a cópia
        con = connect(tmp_path / "x.db")
    rows = con.execute("SELECT op, data FROM history WHERE tbl='survey'").fetchall()
    assert [r["op"] for r in rows] == ["snapshot"] and json.loads(rows[0]["data"])["key"] == "k"
    con.execute("INSERT INTO survey(key, kind, output) VALUES('n', 'note', '1')")
    assert con.execute("SELECT count(*) FROM history WHERE tbl='survey'").fetchone()[0] == 2


def _mapped(tmp_path, monkeypatch):
    p = make(methods=["mapping", "snowballing"])
    con, models = prepared(tmp_path, monkeypatch, p)
    scheme = mapping.Scheme(facets=[mapping.Facet(name="Technique", categories=["lookup", "linear"])])
    asked = []

    def model(name, system, user, schema, **kw):
        with record.call(name, [{"role": "user", "content": user}], {}) as rec:
            if schema is mapping.Classification:
                out = schema(choices=[mapping.Choice(facet="Technique", category="linear", quote=SENT)])
            else:
                asked.append(user)
                out = schema(answers=[mapping.Answer(rq=1, text=f"Answer number {'x' * len(asked)}.")])
            rec["response"] = out.model_dump_json()
        return out

    monkeypatch.setattr(mapping, "chat_model", model)
    mapping.draft_path(tmp_path, "main").write_text(scheme.model_dump_json())
    mapping.approve(con, tmp_path, "main")
    mapping.classify(con, "main", p, models, lambda s: None)
    return p, con, models, asked


def test_mapeamento_repete_o_relatorio_e_guarda_as_versoes(tmp_path, monkeypatch):
    obs.init(tmp_path, "teste")
    p, con, models, asked = _mapped(tmp_path, monkeypatch)
    quiet = lambda s: None  # noqa: E731
    path = mapping.report(con, tmp_path, "main", p, models, quiet)
    first = path.read_text()
    assert mapping.report(con, tmp_path, "main", p, models, quiet).read_text() == first and len(asked) == 1
    versions = path.parent / "versions"
    assert len(list(versions.iterdir())) == 1  # nada mudou: nenhuma cópia a mais
    second = mapping.report(con, tmp_path, "main", p, models, quiet, fresh=True).read_text()
    assert len(asked) == 2 and second != first
    kept = sorted(versions.iterdir())
    assert [(d / "mapping.md").read_text() for d in kept] == [first, second]
    assert mapping.report(con, tmp_path, "main", p, models, quiet).read_text() == second
    assert con.execute("SELECT count(*) FROM history WHERE tbl='survey'").fetchone()[0] == 2
    with (path.parent / "mapping.csv").open() as fh:
        row = next(csv.DictReader(fh))
    assert json.loads(row["calls"])[0] in {c["id"] for c in record.read_calls(tmp_path)} and row["model"]


def test_pacote_com_manifesto_e_hashes(tmp_path, monkeypatch):
    obs.init(tmp_path, "teste")
    p, con, models, _ = _mapped(tmp_path, monkeypatch)
    mapping.report(con, tmp_path, "main", p, models, lambda s: None)
    (tmp_path / "lit-review.toml").write_text('[models]\nadvisor = "claude:sonnet"\n')
    said = []
    path = package.build(con, tmp_path, "main", say=said.append)
    again = package.build(con, tmp_path, "main", say=said.append)
    assert path != again and path.exists()
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        manifest = json.loads(z.read("manifest.json"))
        sums = dict(line.split("  ", 1)[::-1] for line in z.read("SHA256SUMS").decode().splitlines())
        assert names == set(sums) | {"SHA256SUMS"}
        assert all(hashlib.sha256(z.read(n)).hexdigest() == h for n, h in sums.items())
        z.extractall(tmp_path / "aberto")
    assert {"lit-review.db", "record/calls.jsonl", "lit-review.toml", "outputs/main/mapping.md"} <= names
    assert not any(n.startswith(("pdfs/", ".env")) for n in names)
    assert manifest["calls"]["total"] == len(record.read_calls(tmp_path)) and manifest["protocols"][0]["version"] == 1
    assert manifest["traceability"]["calls_referenced_but_not_recorded"] == []
    assert manifest["traceability"]["tables"]["answers"]["linked_to_calls"] >= 1 and manifest["classification_schemes"]
    assert sqlite3.connect(tmp_path / "aberto" / "lit-review.db").execute("SELECT count(*) FROM answers").fetchone()[0]
    with zipfile.ZipFile(package.build(con, tmp_path, "main", with_pdfs=True, say=said.append)) as z:
        assert any(n.startswith("pdfs/") for n in z.namelist())
    with pytest.raises(SystemExit, match="não tem protocolo"):
        package.build(con, tmp_path, "outro")


def test_comandos():
    a = commands.parser().parse_args(["package", "--pdfs"])
    assert a.action == "package" and a.pdfs
