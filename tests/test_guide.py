"""/auto: um comando conduz o estudo inteiro, pausa, retoma e pede só as decisões."""
import json

from lit_review.study import answers, guide, mapping, protocol, recovery, screen, search, slr, snowball

from test_methods import SENT, add_pdfs, make, screening, setup


class User:
    """Responde pelo tipo de pergunta; `stop_at` simula a pausa na n-ésima conferência."""

    def __init__(self, stop_at=None, wrong=False):
        self.asked, self.stop_at, self.wrong, self.samples = [], stop_at, wrong, 0

    def __call__(self, prompt):
        assert len(self.asked) < 200, "o guia está repetindo a mesma pergunta"
        self.asked.append(prompt)
        if "deve ser incluído" in prompt or "resposta está correta" in prompt:
            self.samples += 1
            if self.samples == self.stop_at:
                return "p"
            return "n" if self.wrong else "s"
        if "REPROVADA" in prompt or "O que fazer" in prompt:
            return "c"
        if prompt.startswith(("O que faço com este plano", "O que faço com esta classificação")):
            return "a"
        if "PDFs não vieram" in prompt:
            return "c"
        return ""


CFG = {"models": {"candidate": "A", "reviewer": "B", "advisor": "C"}}


def world(tmp_path, monkeypatch, p):
    screening(monkeypatch)
    monkeypatch.setattr(search, "count", lambda q: 3)
    monkeypatch.setattr(search, "PAGES", {s: (lambda query, pos: ([], 0, None)) for s in ("scopus", "openalex", "arxiv")})
    monkeypatch.setattr(search, "ABSTRACT_SOURCES", ())
    monkeypatch.setattr(snowball, "SOURCES", {"a": lambda *a: [], "b": lambda *a: []})

    def fake_fetch(con, root, cfg, study, p, say=print):
        add_pdfs(con, root, [1])
        return {"faltam": 0}

    from lit_review.study import commands
    monkeypatch.setattr(commands, "fetch_included", fake_fetch)
    scheme = mapping.Scheme(facets=[mapping.Facet(name="Technique", categories=["lookup", "linear"])])

    def mapper(name, system, user, schema, **kw):
        if schema is mapping.KeywordBatch:
            return schema(papers=[mapping.Keywords(id=1, keywords=["softmax"])])
        if schema is mapping.Scheme:
            return scheme
        if schema is mapping.Classification:
            return schema(choices=[mapping.Choice(facet="Technique", category="linear", quote=SENT)])
        return schema(answers=[])

    monkeypatch.setattr(mapping, "chat_model", mapper)


def test_um_comando_do_protocolo_ao_relatorio(tmp_path, monkeypatch):
    p = make(methods=["mapping", "snowballing"])
    world(tmp_path, monkeypatch, p)
    con = setup(tmp_path, p)
    con.execute("DELETE FROM protocols")  # ainda por aprovar
    cfg = CFG
    said: list[str] = []
    first = User(stop_at=1)
    guide.run(con, tmp_path, cfg, ask=first, say=said.append)
    assert said[-1] == guide.RESUME and guide.state(con, tmp_path, "main") == ("sample", "title")
    assert protocol.latest(con, "main")[0] == 1
    user = User()
    guide.run(con, tmp_path, cfg, ask=user, say=said.append)
    assert "concluído" in said[-1], said[-8:]
    assert guide.state(con, tmp_path, "main") == ("done", None)
    assert (tmp_path / "outputs" / "main" / "mapping.md").exists() and (tmp_path / "outputs" / "main" / "flow.md").exists()
    assert user.samples >= 3 and not list((tmp_path / "outputs" / "main").glob("sample_*.csv"))
    n = len(user.asked)
    guide.run(con, tmp_path, cfg, ask=user, say=said.append)
    assert len(user.asked) == n  # concluído: não pergunta mais nada


def test_amostra_reprovada_pode_seguir_e_fica_registrada(tmp_path, monkeypatch):
    p = make(methods=["mapping", "snowballing"])
    world(tmp_path, monkeypatch, p)
    con = setup(tmp_path, p)
    said: list[str] = []
    guide.run(con, tmp_path, CFG, ask=User(wrong=True), say=said.append)
    assert guide.state(con, tmp_path, "main") == ("done", None), said[-8:]
    assert guide.forced(con, "main") and "FAILED" in (tmp_path / "outputs" / "main" / "flow.md").read_text()


def test_novo_estudo_e_etapa_que_nao_avanca(tmp_path, monkeypatch):
    p = make(methods=["mapping", "snowballing"])
    world(tmp_path, monkeypatch, p)
    con = setup(tmp_path, p)
    con.execute("DELETE FROM protocols")
    (tmp_path / "outputs" / "main" / "protocol.json").unlink()
    seen = {}

    def propose(root, study, methods, request, model, log=None):
        seen.update(methods=methods, request=request)
        path = protocol.folder(root, study) / "protocol.json"
        path.write_text(p.model_dump_json())
        return path

    monkeypatch.setattr(protocol, "propose", propose)

    def broken(*a, **k):
        raise RuntimeError("modelo fora do ar")

    monkeypatch.setattr(screen, "chat_model", broken)
    monkeypatch.setattr(recovery, "chat_model", broken)
    replies = iter(["minha pergunta", "", "1 3", "Seed paper about softmax units", "", "a", "", "p"])
    said: list[str] = []
    guide.run(con, tmp_path, CFG, ask=lambda prompt: next(replies), say=said.append)
    assert seen["methods"] == ["mapping", "snowballing"] and "Known paper given by the user: Seed paper" in seen["request"]
    text = "\n".join(said)
    assert "tentando de novo uma vez" in text and "não terminou" in text and said[-1] == guide.RESUME


def test_mudanca_no_protocolo_pede_motivo(tmp_path, monkeypatch):
    p = make(methods=["mapping", "snowballing"])
    world(tmp_path, monkeypatch, p)
    con = setup(tmp_path, p)
    changed = p.model_copy(update={"exclusion": ["Other."]})
    (tmp_path / "outputs" / "main" / "protocol.json").write_text(changed.model_dump_json())
    assert guide.state(con, tmp_path, "main") == ("approve", "changed")
    replies = iter(["a", "piloto", "p"])
    guide.run(con, tmp_path, CFG, ask=lambda prompt: next(replies), say=lambda s: None)
    assert protocol.latest(con, "main")[0] == 2
