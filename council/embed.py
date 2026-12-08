"""Sentence embeddings on the CPU: the one place that decides when two texts mean the same thing."""

from __future__ import annotations

import functools
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import numpy as np


MODEL = "BAAI/bge-small-en-v1.5"
# On the internal disk: a cache on an external drive vanishes when it's unplugged.
CACHE = Path.home() / ".cache" / "fastembed"
SIZE = "about 64 MB"


class EmbedError(RuntimeError):
    pass


@functools.cache
def _model():
    # The Hub's xet transfer writes logs under HF_HOME, which may be a read-only or unplugged drive.
    os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
    from fastembed import TextEmbedding
    if not cached():
        # The only download the council makes; said first so a pause on the first --recruit isn't a mystery.
        print(f"fetching the embedding model {MODEL} ({SIZE}, once) into {CACHE}", file=sys.stderr, flush=True)
    try:
        return TextEmbedding(MODEL, cache_dir=str(CACHE))
    except Exception as e:  # noqa: BLE001 - fastembed raises ValueError or OSError depending on the source
        raise EmbedError(f"the embedding model {MODEL} could not be loaded ({e}); it is fetched once into "
                         f"{CACHE} and needs the network that first time") from e


def cached() -> bool:
    return any(f.is_file() and f.suffix == ".onnx"
               for d in CACHE.glob(f"*{MODEL.split('/')[-1]}*") for f in d.rglob("*"))


def embed(texts: list[str]) -> np.ndarray:
    """Unit vectors, one row per text."""
    import numpy as np  # here, not at the top: every council command imports this module
    if not texts:
        return np.zeros((0, 384))
    model = _model()
    try:
        v = np.array(list(model.embed(texts)))
    except Exception as e:  # noqa: BLE001 - onnxruntime and the tokenizer raise their own types
        raise EmbedError(f"the embedding model failed on {len(texts)} texts: {e}") from e
    return v / np.linalg.norm(v, axis=1, keepdims=True)


def cosines(texts: list[str]) -> np.ndarray:
    v = embed(texts)
    return v @ v.T
