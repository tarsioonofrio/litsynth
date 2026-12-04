"""study set: generic editing of protocol.json and facets.json, with validation, version and confirmation in the chat."""
from types import SimpleNamespace

import pytest

from litsynth import chat
from litsynth.study import commands, edit, mapping, protocol

from test_guide import _many


def test_changes_any_field_and_saves_a_version_with_reason(tmp_path, monkeypatch):
    p, con = _many(tmp_path, monkeypatch)

    def do(field, value, reason=""):
        edit.apply(con, tmp_path, "main", field, value, reason)
        return protocol.require(con, "main")

    assert do("volume", "7").checkpoint == 7
    assert do("detalhe", "3", "menos texto").deep_limit == 3
    assert protocol.latest(con, "main")[0] == 3 and "(menos texto)" in con.execute(
        "SELECT reason FROM protocols ORDER BY version DESC").fetchone()[0]
    first = do("inclusao.1", "A new criterion")
    assert first.inclusion[0] == "A new criterion" and first.criteria_hash() != p.criteria_hash()
    n = len(first.exclusion)
    assert len(do("exclusion.+", "Another one").exclusion) == n + 1
    assert len(do(f"exclusao.{n + 1}", "-").exclusion) == n
    assert do("picoc.context", "edge").picoc.context == "edge"
    assert edit.apply(con, tmp_path, "main", "volume", "7").startswith("It is already like this")
    saved = protocol.Protocol.model_validate_json((tmp_path / "outputs" / "main" / "protocol.json").read_text())
    assert saved == protocol.require(con, "main")


def test_refuses_without_saving_anything(tmp_path, monkeypatch):
    p, con = _many(tmp_path, monkeypatch)
    path = tmp_path / "outputs" / "main" / "protocol.json"
    before = path.read_text() if path.exists() else None
    for field, value in (("nada", "1"), ("summary", "x"), ("volume", "muito"), ("inclusao.99", "x"), ("inclusao", "texto solto"),
                         ("inclusao", "-"), ("metodos", "outro"), ("queries.+", "sem json"), ("anos", "2026-2020")):
        with pytest.raises(SystemExit):
            edit.apply(con, tmp_path, "main", field, value)
    with pytest.raises(SystemExit):
        edit.apply(con, tmp_path, "../fora", "volume", "1")
    assert protocol.latest(con, "main")[0] == 1 and (path.read_text() if path.exists() else None) == before
    assert not (tmp_path / "fora").exists()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(p.model_copy(update={"question": "edited by hand"}).model_dump_json())
    with pytest.raises(SystemExit, match="unapproved edits"):
        edit.apply(con, tmp_path, "main", "volume", "9")


def test_chat_quotes_are_literal_and_proposal_shows_before_and_after(tmp_path, monkeypatch, capsys):
    p, con = _many(tmp_path, monkeypatch)
    query = '("a b" OR "c") AND "d"'
    got = commands.parser().parse_args(edit.words(f"/study set perguntas.1 {query} --study main --reason 'por quê'"))
    assert got.args == ["perguntas.1", query] and got.study == "main" and got.reason == "por quê"
    c = SimpleNamespace(con=con, root=tmp_path, cfg={"models": {}}, ask=lambda q: "s", history=lambda: [])
    chat._handle(c, f"/study set pergunta {query}")
    assert protocol.require(con, "main").question == query
    capsys.readouterr()
    chat.offer(c, "Feito assim.\n\n**PROPOSTA: /study set volume 11**")
    out = capsys.readouterr().out
    assert "before:" in out and "after:  11" in out and protocol.require(con, "main").checkpoint == 11
    assert "checkpoint: 11" in chat._system(con, {"name": "x"}, tmp_path)


def test_approved_facets_become_a_new_version(tmp_path, monkeypatch):
    p, con = _many(tmp_path, monkeypatch)
    path = mapping.draft_path(tmp_path, "main")
    path.write_text(mapping.Scheme(facets=[mapping.Facet(name="Platform", categories=["FPGA", "ASIC"])]).model_dump_json())
    assert "Draft changed" in edit.apply(con, tmp_path, "main", "facetas.1.categories.+", "PIM")
    assert not con.execute("SELECT 1 FROM schemes").fetchone()
    mapping.approve(con, tmp_path, "main")
    assert edit.apply(con, tmp_path, "main", "facetas.platform.categories.1", "FPGA board").startswith("Facets v2")
    assert mapping.scheme(con, "main").facets[0].categories == ["FPGA board", "ASIC", "PIM"]
    with pytest.raises(SystemExit):
        edit.apply(con, tmp_path, "main", "facetas.1.categories", '["only"]')
    assert protocol.latest(con, "main")[0] == 1


def test_pasted_commands_run_line_by_line_and_stop_on_error(tmp_path, monkeypatch, capsys):
    p, con = _many(tmp_path, monkeypatch)
    c = SimpleNamespace(con=con, root=tmp_path, cfg={"models": {}}, ask=lambda q: "s", history=lambda: [])
    chat._handle(c, "/study set volume 5\n/study set detalhe 3\n")
    got = protocol.require(con, "main")
    assert got.checkpoint == 5 and got.deep_limit == 3
    capsys.readouterr()
    chat._handle(c, "/study set volume errado\n/study set detalhe 9")
    assert protocol.require(con, "main").deep_limit == 3 and "The following were not executed" in capsys.readouterr().out
    ran: list[list[str]] = []
    monkeypatch.setattr(commands, "run", lambda con, root, cfg, args, *a: ran.append(args))
    chat._handle(c, "/study facets\n/study facets approve\n/study classify")
    assert ran == [["facets"]] and "I stopped before approving" in capsys.readouterr().out
