"""Built-in embeddings (FastEmbed): choice, default of a new project and errors, without downloading a model."""
import tomllib

import pytest

from litsynth import embed, embed_builtin, project


def test_new_project_uses_the_builtin(tmp_path):
    cfg = tomllib.loads(project.CONFIG.format(name="x"))
    assert project.embedding_settings(cfg["embedding"]) == ("", "builtin:bge-m3-int8", "")
    assert project.embedding_settings({"model": "builtin"}) == ("", embed_builtin.DEFAULT, "")
    assert project.embedding_settings({"model": "bge-m3", "base_url": "http://h/v1"}) == ("http://h/v1", "bge-m3", "")
    with pytest.raises(SystemExit, match="base_url"):
        project.embedding_settings({"model": "bge-m3", "base_url": ""})
    with pytest.raises(RuntimeError, match="unknown builtin"):
        project.embedding_settings({"model": "builtin:outro"})


def test_detects_downloaded_model(tmp_path, monkeypatch):
    monkeypatch.setenv("LITSYNTH_MODELS", str(tmp_path))
    assert not embed_builtin.downloaded("builtin:bge-m3")
    d = tmp_path / "models--BAAI--bge-m3" / "onnx_snapshots" / "abc" / "onnx"
    d.mkdir(parents=True)
    (d / "model.onnx").write_bytes(b"x")
    assert embed_builtin.downloaded("builtin:bge-m3") and not embed_builtin.downloaded("builtin")


def test_builtin_uses_no_http(monkeypatch):
    class Engine:
        def embed(self, texts, batch_size):
            import numpy as np
            return [np.ones(1024) for _ in texts]

    monkeypatch.setenv("EMBED_MODEL", "builtin:bge-m3-int8")
    monkeypatch.setattr(embed_builtin, "_load", lambda name: Engine())
    monkeypatch.setattr(embed.httpx, "post", lambda *a, **k: pytest.fail("não deveria chamar o servidor"))
    assert [len(v) for v in embed.embed(["a", "b"])] == [1024, 1024]

    def broken(name):
        raise OSError("sem rede")

    monkeypatch.setattr(embed_builtin, "_load", broken)
    with pytest.raises(RuntimeError, match="sem rede"):
        embed.embed(["a"])
