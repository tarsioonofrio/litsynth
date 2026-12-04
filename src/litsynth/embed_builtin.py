"""Embeddings in the process itself (FastEmbed/ONNX on the CPU): no server, the model is downloaded the first time.

Model folder: LITSYNTH_MODELS or ~/.local/share/litsynth/models.
"""
import os
import time
from functools import lru_cache
from pathlib import Path

from . import names, obs

PREFIX = "builtin:"
DEFAULT = "builtin:bge-m3-int8"  # retrieves practically the same as the full one, 4x smaller and 2x faster on the CPU
BATCH = 8  # larger batches barely speed up on the CPU and use much more memory
# name -> (Hugging Face repository, ONNX file, extra files, approximate size)
MODELS = {
    "bge-m3": ("BAAI/bge-m3", "onnx/model.onnx", ("onnx/model.onnx_data", "onnx/Constant_7_attr__value"), "2,3 GB"),
    "bge-m3-int8": ("Xenova/bge-m3", "onnx/model_int8.onnx", (), "570 MB"),  # third-party, compressed conversion
}


def canonical(model: str) -> str:
    """"builtin" -> the default; refuses unknown names."""
    name = DEFAULT if model == "builtin" else model
    if name.removeprefix(PREFIX) not in MODELS:
        raise RuntimeError(f"embeddings: unknown builtin model '{model}' (use {', '.join(PREFIX + m for m in MODELS)})")
    return name


def folder() -> Path:
    return Path(names.getenv("MODELS") or names.data_dir() / "models").expanduser()


def downloaded(model: str) -> bool:
    repo, onnx, *_ = MODELS[canonical(model).removeprefix(PREFIX)]
    return any(folder().glob(f"models--{repo.replace('/', '--')}/*snapshots/*/{onnx}"))


def revision(model: str) -> str:
    """Commit of the downloaded model's repository (identifies the weights used)."""
    repo, onnx, *_ = MODELS[canonical(model).removeprefix(PREFIX)]
    found = sorted(folder().glob(f"models--{repo.replace('/', '--')}/*snapshots/*/{onnx}"))
    return ",".join(f"{repo}@{p.parents[len(Path(onnx).parts) - 1].name}" for p in found)


@lru_cache(maxsize=2)
def _load(name: str):
    from fastembed import TextEmbedding
    from fastembed.common.model_description import ModelSource, PoolingType

    repo, onnx, extra, size = MODELS[name]
    ident = f"litsynth/{name}"
    TextEmbedding.add_custom_model(model=ident, pooling=PoolingType.CLS, normalization=True, sources=ModelSource(hf=repo),
                                   dim=1024, model_file=onnx, additional_files=list(extra))
    if not downloaded(PREFIX + name):
        print(f"embeddings: downloading {name} ({size}) to {folder()}; only the first time...", flush=True)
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
    except Exception as e:  # noqa: BLE001  (download, ONNX or memory: becomes an error saying what to do)
        obs.error("embed.builtin", e, model=name, n=len(texts), folder=str(folder()))
        raise RuntimeError(f"embeddings embutidos ({name}) falharam: {type(e).__name__}: {str(e)[:300]} "
                           f"(check the network and the space in {folder()}, or configure another model in [embedding])") from e
    obs.event("embed_builtin", model=name, n=len(texts), secs=round(time.time() - t, 1))
    return out
