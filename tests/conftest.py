"""Isola os testes da máquina: sem credenciais globais e sem baixar ou carregar modelos de embeddings."""
import re

import pytest

from litsynth import accounts, embed_builtin


def unlinked(text: str) -> str:
    """O texto do relatório sem as ligações para a evidência."""
    return re.sub(r"\[([^\]]*)\]\(evidence\.md#[\w-]+\)", r"\1", text)


@pytest.fixture(autouse=True)
def _isolado(monkeypatch, tmp_path):
    monkeypatch.setenv("LITSYNTH_ENV", str(tmp_path / "sem-env-global"))
    monkeypatch.setenv("LITSYNTH_MODELS", str(tmp_path / "modelos"))
    for name in ("EMBED_MODEL", "EMBED_BASE_URL", "EMBED_API_KEY_ENV", "ADVISOR_MODEL", "CANDIDATE_MODEL", "REVIEWER_MODEL",
                 "BROWSER_MODEL", "BROWSER_VISION", "LLM_BASE_URL"):
        # o programa usa setdefault nessas variáveis: um teste não deve herdar o que outro definiu
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)

    def blocked(name):
        raise AssertionError(f"teste tentou carregar o modelo embutido {name}")

    monkeypatch.setattr(embed_builtin, "_load", blocked)
    monkeypatch.setenv("ELSEVIER_API_KEY", "chave-de-teste")  # a rede é simulada; testes sem Scopus removem a variável

    from litsynth.study import snowball
    monkeypatch.setattr(snowball, "PRIMARY", {})  # os testes do Scopus no snowballing o religam com dados falsos
    monkeypatch.setattr(snowball, "RETRY_WAITS", ())
    monkeypatch.setattr(snowball, "SOURCES", {"semanticscholar": lambda *a: [], "openalex": lambda *a: []})
    from litsynth.study import refs
    monkeypatch.setattr(refs, "FETCH", {})  # os testes do panorama o religam com dados falsos

    def no_cli(args):
        raise OSError("testes não consultam os programas da máquina")

    monkeypatch.setattr(accounts, "_run", no_cli)

    def no_network(*a, **k):
        raise AssertionError("teste tentou acessar a rede")

    from litsynth import backends
    monkeypatch.setattr(backends, "codex_usage", lambda *a: None)  # os testes não perguntam o uso ao CLI da máquina

    from litsynth.tools.search import common
    monkeypatch.setattr(common.httpx, "request", no_network)
