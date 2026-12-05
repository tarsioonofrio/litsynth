"""With a single model program, /auto proposes a limit of articles; the person decides."""
from litsynth.study import estimate

from test_methods import make

ONE = {"A": "claude:haiku", "B": "none", "C": "claude:sonnet"}


def test_single_program():
    assert estimate.single_program(ONE) and estimate.single_program(ONE | {"B": "claude:haiku"})
    assert not estimate.single_program(ONE | {"B": "codex:gpt-6-luna@high"})
    assert not estimate.single_program({"A": "local-model", "B": "none", "C": "local-model"})


def test_proposes_only_when_it_helps(monkeypatch, tmp_path):
    available = [500]
    monkeypatch.setattr(estimate, "_stage_need", lambda *a: ("", {}, available[0]))
    p = make(human_check=False)
    hint = lambda p, models, name="base": estimate.economy_hint(None, tmp_path, "main", p, models, name)  # noqa: E731
    assert f"type {estimate.ECONOMY_LIMIT}" in hint(p, ONE)[0] and "Enter keeps them all" in hint(p, ONE)[0]
    assert not hint(p, ONE | {"B": "codex:gpt-6-luna@high"}) and not hint(p, ONE, "snowball")
    assert not hint(p.model_copy(update={"selection_limit": 50}), ONE)
    available[0] = estimate.ECONOMY_LIMIT
    assert not hint(p, ONE)
