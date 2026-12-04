"""Free text typed at a question of /auto: a question about something else is answered, not used as the topic or as a change."""
import pytest

from litsynth.db import connect
from litsynth.study import guide, intent, protocol

CFG = {"models": {"candidate": "A", "reviewer": "B", "advisor": "C"}}


def setup(tmp_path, monkeypatch, answers, kinds):
    """`kinds`: what the (fake) Advisor says of each text it reads."""
    con = connect(tmp_path / "x.db")
    said, proposed, prompts = [], [], []
    replies = iter(answers)

    def ask(prompt):
        prompts.append(prompt)
        return next(replies)

    def model(name, system, user, schema, **kw):
        text = user.split("The person typed:\n")[1]
        got = kinds[text]
        if isinstance(got, Exception):
            raise got
        return got

    monkeypatch.setattr(intent, "chat_model", model)
    monkeypatch.setattr(protocol, "propose", lambda root, study, m, request, model, **kw: proposed.append(request))
    return guide.Guide(con, tmp_path, CFG, ask=ask, say=said.append), said, proposed, prompts


def test_question_at_the_topic_is_answered_and_not_used(tmp_path, monkeypatch):
    kinds = {"how do I add my IEEE key?": intent.Intent(kind="question", reply="Run litsynth setup."),
             "roda o diagnóstico": intent.Intent(kind="command", reply="It checks the setup.", command="/doctor"),
             "FPGA accelerators for transformers": intent.Intent(kind="input")}
    g, said, proposed, _ = setup(tmp_path, monkeypatch, list(kinds), kinds)
    g.new("main")
    assert proposed == ["USER: FPGA accelerators for transformers"]
    assert any("Run litsynth setup." in s for s in said) and any("type p to pause, then /doctor" in s for s in said)
    # the side questions never reach the request, which decides, for instance, the databases asked for
    assert "IEEE" not in (protocol.folder(tmp_path, "main") / "request.txt").read_text()


def test_slash_command_is_not_a_topic_and_no_model_is_needed(tmp_path, monkeypatch):
    g, said, proposed, _ = setup(tmp_path, monkeypatch, ["/doctor", "p"], {})
    with pytest.raises(guide.Pause):
        g.new("main")
    assert proposed == [] and any("is a command" in s for s in said)


def test_question_instead_of_a_change_keeps_the_plan(tmp_path, monkeypatch):
    kinds = {"what is snowballing?": intent.Intent(kind="question", reply="Following citations."),
             "only from 2022 on": intent.Intent(kind="input"), "stop here please": intent.Intent(kind="pause")}
    g, said, _, _ = setup(tmp_path, monkeypatch, list(kinds), kinds)
    assert g.request("What do I do with this plan?", {"a": "start", "p": "pause"}) == ("mudar", "only from 2022 on")
    assert any("Following citations." in s for s in said)
    with pytest.raises(guide.Pause):
        g.request("What do I do with this plan?", {"a": "start", "p": "pause"})


@pytest.mark.parametrize("sure,expected", [("y", ["USER: something odd"]), ("n", [])])
def test_when_it_cannot_interpret_it_asks(tmp_path, monkeypatch, sure, expected):
    kinds = {"something odd": RuntimeError("model down")}
    g, _, proposed, prompts = setup(tmp_path, monkeypatch, ["something odd", sure, "p"], kinds)
    if sure == "n":
        with pytest.raises(guide.Pause):
            g.new("main")
    else:
        g.new("main")
    assert proposed == expected and "Should I use what you wrote" in prompts[1]


def test_long_pasted_description_is_taken_without_asking_the_model(tmp_path, monkeypatch):
    text = "spiking neural networks on FPGA " * 40
    g, _, proposed, _ = setup(tmp_path, monkeypatch, [text.strip()], {})
    g.new("main")
    assert proposed == [f"USER: {text.strip()}"]
