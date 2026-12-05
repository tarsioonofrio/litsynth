"""The container wrapper mounts only the project folder; the image receives only the code."""
import os
import subprocess
from pathlib import Path

from litsynth import update

REPO = Path(__file__).resolve().parents[1]


def run(tmp_path, cwd, *args, engine="docker"):
    fake = tmp_path / engine
    fake.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
    fake.chmod(0o755)
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    return subprocess.run([str(REPO / "container" / "litsynth.sh"), *args], cwd=cwd, capture_output=True, text=True,
                          env=os.environ | {"LITSYNTH_ENGINE": str(fake), "HOME": str(home)})


def test_mounts_the_project_at_the_same_path_from_a_subfolder(tmp_path):
    project = tmp_path / "review"
    (project / "inbox").mkdir(parents=True)
    (project / "litsynth.toml").write_text("")
    got = run(tmp_path, project / "inbox", "status")
    lines = got.stdout.split("\n")
    real = os.path.realpath(project)
    assert got.returncode == 0 and f"{real}:{real}" in lines and f"{real}/inbox" in lines
    assert "litsynth-home:/home/litsynth" in lines and lines[-3:-1] == ["litsynth", "status"]
    assert "--userns=keep-id:uid=1000,gid=1000" in run(tmp_path, project, engine="podman").stdout


def test_refuses_the_home_and_the_code_folder(tmp_path):
    (tmp_path / "home").mkdir()
    assert "home folder" in run(tmp_path, tmp_path / "home").stderr
    assert "folder of the code" in run(tmp_path, REPO).stderr


def test_build_passes_the_user_and_the_commit(tmp_path):
    out = run(tmp_path, tmp_path, "build").stdout
    assert f"UID={os.getuid()}" in out and "BUILD=" in out and str(REPO / "Dockerfile") in out
    assert "UID=" not in run(tmp_path, tmp_path, "build", engine="podman").stdout  # mapped when it runs


def test_the_image_gets_only_the_code_and_updates_by_rebuilding(monkeypatch):
    allowed = [x for x in (REPO / ".dockerignore").read_text().split() if x.startswith("!")]
    assert sorted(allowed) == ["!LICENSE", "!pyproject.toml", "!src", "!uv.lock"]
    monkeypatch.setenv("LITSYNTH_CONTAINER", "1")
    said = []
    assert update.update(say=said.append) == 1 and "litsynth.sh build" in said[0]
