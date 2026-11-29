"""Embeddings no próprio processo (FastEmbed/ONNX na CPU): sem servidor, o modelo é baixado na primeira vez.

Pasta dos modelos: LIT_REVIEW_MODELS ou ~/.local/share/lit-review/models.
"""
import os
import time
from functools import lru_cache
from pathlib import Path

from . import obs

PREFIX = "builtin:"
DEFAULT = "builtin:bge-m3-int8"  # recupera praticamente igual ao completo, 4x menor e 2x mais rápido na CPU
BATCH = 8  # lotes maiores quase não aceleram na CPU e gastam muito mais memória
# nome -> (repositório no Hugging Face, arquivo ONNX, arquivos extras, tamanho aproximado)
MODELS = {
    "bge-m3": ("BAAI/bge-m3", "onnx/model.onnx", ("onnx/model.onnx_data", "onnx/Constant_7_attr__value"), "2,3 GB"),
    "bge-m3-int8": ("Xenova/bge-m3", "onnx/model_int8.onnx", (), "570 MB"),  # conversão de terceiros, comprimida
}


def canonical(model: str) -> str:
    """"builtin" -> o padrão; recusa nomes desconhecidos."""
    name = DEFAULT if model == "builtin" else model
    if name.removeprefix(PREFIX) not in MODELS:
        raise RuntimeError(f"embeddings: modelo embutido desconhecido '{model}' (use {', '.join(PREFIX + m for m in MODELS)})")
    return name


def folder() -> Path:
    return Path(os.environ.get("LIT_REVIEW_MODELS") or "~/.local/share/lit-review/models").expanduser()


def downloaded(model: str) -> bool:
    repo, onnx, *_ = MODELS[canonical(model).removeprefix(PREFIX)]
    return any(folder().glob(f"models--{repo.replace('/', '--')}/*snapshots/*/{onnx}"))


def revision(model: str) -> str:
    """Commit do repositório do modelo baixado (identifica os pesos usados)."""
    repo, onnx, *_ = MODELS[canonical(model).removeprefix(PREFIX)]
    found = sorted(folder().glob(f"models--{repo.replace('/', '--')}/*snapshots/*/{onnx}"))
    return ",".join(f"{repo}@{p.parents[len(Path(onnx).parts) - 1].name}" for p in found)


@lru_cache(maxsize=2)
def _load(name: str):
    from fastembed import TextEmbedding
    from fastembed.common.model_description import ModelSource, PoolingType

    repo, onnx, extra, size = MODELS[name]
    ident = f"lit-review/{name}"
    TextEmbedding.add_custom_model(model=ident, pooling=PoolingType.CLS, normalization=True, sources=ModelSource(hf=repo),
                                   dim=1024, model_file=onnx, additional_files=list(extra))
    if not downloaded(PREFIX + name):
        print(f"embeddings: baixando {name} ({size}) para {folder()}; só na primeira vez...", flush=True)
    t = time.time()
    model = TextEmbedding(ident, cache_dir=str(folder()))
    obs.event("embed_builtin_loaded", model=name, secs=round(time.time() - t, 1), folder=str(folder()))
    return model


def embed(texts: list[str], model: str) -> list[list[float]]:
    name = canonical(model).removeprefix(PREFIX)
    try:
        engine = _load(name)
        t = time.time()
        out = [v.tolist() for v in engine.embed(texts, batch_size=BATCH)]
    except Exception as e:  # noqa: BLE001  (download, ONNX ou memória: vira um erro com o que fazer)
        obs.error("embed.builtin", e, model=name, n=len(texts), folder=str(folder()))
        raise RuntimeError(f"embeddings embutidos ({name}) falharam: {type(e).__name__}: {str(e)[:300]} "
                           f"(confira a rede e o espaço em {folder()}, ou configure outro modelo em [embedding])") from e
    obs.event("embed_builtin", model=name, n=len(texts), secs=round(time.time() - t, 1))
    return out
