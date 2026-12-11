"""Isolates the tests from the machine: no global credentials and no downloading or loading of embedding models."""
import re

import pytest

from litsynth import accounts, embed_builtin


def unlinked(text: str) -> str:
    """The report text without the links to the evidence."""
    return re.sub(r"\[([^\]]*)\]\(evidence\.md#[\w-]+\)", r"\1", text)


@pytest.fixture(autouse=True)
def _isolado(monkeypatch, tmp_path):
    monkeypatch.setenv("LITSYNTH_ENV", str(tmp_path / "sem-env-global"))
    monkeypatch.setenv("LITSYNTH_NO_UPDATE_CHECK", "1")  # the chat must not fetch from the real repository
    monkeypatch.setenv("LITSYNTH_MODELS", str(tmp_path / "modelos"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache"))  # request pacing and pauses stay inside each test
    for name in ("EMBED_MODEL", "EMBED_BASE_URL", "EMBED_API_KEY_ENV", "ADVISOR_MODEL", "CANDIDATE_MODEL", "REVIEWER_MODEL",
                 "BROWSER_MODEL", "BROWSER_VISION", "LLM_BASE_URL"):
        # the program uses setdefault on these variables: a test must not inherit what another one set
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)

    for name in ("IEEE_API_KEY", "PROXY_HOST", "PROXY_USER", "PROXY_PASS"):  # each test says what is configured
        monkeypatch.delenv(name, raising=False)
    from litsynth.tools.fetch import openaccess
    monkeypatch.setattr(openaccess, "locations", lambda doi: [])  # no open copies unless the test provides them

    def blocked(name):
        raise AssertionError(f"teste tentou carregar o modelo embutido {name}")

    monkeypatch.setattr(embed_builtin, "_load", blocked)
    monkeypatch.setenv("ELSEVIER_API_KEY", "chave-de-teste")  # the network is simulated; tests without Scopus remove the variable

    from litsynth.study import snowball
    monkeypatch.setattr(snowball, "PRIMARY", {})  # the Scopus snowballing tests turn it back on with fake data
    monkeypatch.setattr(snowball, "RETRY_WAITS", ())
    monkeypatch.setattr(snowball, "SOURCES", {"semanticscholar": lambda *a: [], "openalex": lambda *a: []})
    from litsynth.study import refs
    monkeypatch.setattr(refs, "FETCH", {})  # the overview tests turn it back on with fake data

    def no_cli(args):
        raise OSError("testes não consultam os programas da máquina")

    monkeypatch.setattr(accounts, "_run", no_cli)

    def no_network(*a, **k):
        raise AssertionError("teste tentou acessar a rede")

    from litsynth.study import intent  # free text in /auto is taken as the answer; the interpretation tests replace this
    monkeypatch.setattr(intent, "chat_model", lambda *a, **k: intent.Intent(kind="input"))

    from litsynth import backends
    monkeypatch.setattr(backends, "codex_usage", lambda *a: None)  # the tests do not ask the machine's CLI for usage

    from litsynth.tools.search import common
    monkeypatch.setattr(common.httpx, "request", no_network)
