"""CLIP's byte-pair tokenizer (from OpenAI CLIP, MIT licence, Copyright (c) 2021 OpenAI)."""
from functools import lru_cache

import numpy as np


@lru_cache(maxsize=1)
def _tok():
    from .simple_tokenizer import SimpleTokenizer
    return SimpleTokenizer()


def tokenize(texts: list[str], context_length: int = 77) -> np.ndarray:
    tok = _tok()
    sot, eot = tok.encoder["<|startoftext|>"], tok.encoder["<|endoftext|>"]
    out = np.zeros((len(texts), context_length), dtype=np.int64)
    for i, t in enumerate(texts):
        ids = [sot] + tok.encode(t)[: context_length - 2] + [eot]
        out[i, : len(ids)] = ids
    return out
