"""Projects, variables and reports of the old name (lit-review) keep working in litsynth."""
import tomllib
import zipfile

from litsynth import names, project
from litsynth.db import connect
from litsynth.study import commands, package, protocol, slr

from test_guide import _many


def test_new_project_uses_the_new_name_and_old_one_keeps_working(tmp_path):
    new = project.init(tmp_path / "novo")
    assert (new / "litsynth.toml").exists() and (new / "litsynth.db").exists()
    old = project.init(tmp_path / "antigo")
    (old / "litsynth.toml").rename(old / "lit-review.toml")
    (old / "litsynth.db").rename(old / "lit-review.db")
    assert project.find_root(old / "outputs") == old and project.load(old)["name"] == "antigo"
    assert names.database(old).name == "lit-review.db" and names.config(old).name == "lit-review.toml"
    (old / "lit-review.db").unlink()  # old project without a database: does not create one with the other name
    connect(names.database(old)).close()
    assert (old / "lit-review.db").exists() and not (old / "litsynth.db").exists()
    assert tomllib.loads(names.config(old).read_text())["name"] == "antigo"


def test_old_variables_and_folders(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("LITSYNTH_ENV", raising=False)
    monkeypatch.delenv("LIT_REVIEW_ENV", raising=False)
    assert names.global_env() == tmp_path / ".config/litsynth/env" and names.data_dir() == tmp_path / ".local/share/litsynth"
    (tmp_path / ".config/lit-review").mkdir(parents=True)
    (tmp_path / ".config/lit-review/env").write_text("")
    (tmp_path / ".local/share/lit-review").mkdir(parents=True)
    assert names.global_env() == tmp_path / ".config/lit-review/env" and names.data_dir() == tmp_path / ".local/share/lit-review"
    monkeypatch.setenv("LIT_REVIEW_CHROME", "/x")
    assert names.getenv("CHROME") == "/x"
    monkeypatch.setenv("LITSYNTH_CHROME", "/y")
    assert names.getenv("CHROME") == "/y"


def test_old_command_calls_the_same_program():
    import lit_review.cli

    import litsynth.cli
    assert lit_review.cli.main is litsynth.cli.main


def test_old_project_package_keeps_the_project_names(tmp_path, monkeypatch):
    p, con = _many(tmp_path, monkeypatch)
    (tmp_path / "lit-review.toml").write_text('[models]\nadvisor = "A"\n')
    target = connect(tmp_path / "lit-review.db")
    con.backup(target)
    target.close()
    con.close()
    con = connect(names.database(tmp_path))
    with zipfile.ZipFile(package.build(con, tmp_path, "main", say=lambda *a: None)) as z:
        assert {"lit-review.db", "lit-review.toml"} <= set(z.namelist())


def test_slr_is_still_accepted_and_becomes_review(tmp_path):
    p = protocol.Protocol(methods=["slr", "mapping"], question="q")
    assert p.methods == ["review", "mapping"] and protocol.parse_methods("SLR, revisão") == ["review"]
    assert p.summary_key() == protocol.Protocol(methods=["review", "mapping"], question="q").summary_key()
    assert commands.parser().parse_args(["slr"]).action == commands.parser().parse_args(["review"]).action == "review"
    assert slr.document(tmp_path) == "review.md"
    (tmp_path / "slr.md").write_text("antigo")
    assert slr.document(tmp_path) == "slr.md"
    (tmp_path / "review.md").write_text("novo")
    assert slr.document(tmp_path) == "review.md"
