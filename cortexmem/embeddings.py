"""Embeddings (FastEmbed, CPU, multilingual) plus the lexical tools used for hybrid scoring and fallback.

If the embedding model can't load (or CORTEXMEM_EMBEDDINGS=lexical), `Embedder.embed` returns None
and every caller falls back to lexical similarity. That is the documented degraded mode.
"""
import logging
import re
import unicodedata

import numpy as np

log = logging.getLogger("cortexmem")

_STOP = set("""a an the and or but if of to in on at for with by from is are was were be been am i me my
mine you your we our they their he she it its this that these those do does did have has had not no so
as about what which who whom how when where why can could would should will just also too very really
please hey hi ok okay thanks thank yes yeah user user's i'm im it's dont don't de la el en que y los las
un una por para con es lo""".split())


def normalize(s: str) -> str:
    s = unicodedata.normalize("NFKD", s.lower())
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", s)).strip()


def tokens(s: str) -> set[str]:
    out = set()
    for t in normalize(s).split():
        if t in _STOP or len(t) < 2:
            continue
        out.add(t[:-1] if len(t) > 4 and t.endswith("s") else t)  # ponytail: crude plural strip, no stemmer dep
    return out


def lexical_sim(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / (len(a) * len(b)) ** 0.5


class Embedder:
    def __init__(self, mode: str, model_name: str):
        self.model = None
        self.mode = "lexical"
        if mode == "fastembed":
            try:
                from fastembed import TextEmbedding
                self.model = TextEmbedding(model_name)
                self.mode = "fastembed"
            except Exception as e:  # network/model cache failure -> degraded but working
                log.warning("embedding model unavailable, using lexical fallback: %s", type(e).__name__)

    def embed(self, texts: list[str]) -> np.ndarray | None:
        if self.model is None or not texts:
            return None
        v = np.asarray(list(self.model.embed(texts)), dtype=np.float32)
        return v / np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-9)

    def embed_one(self, text: str) -> np.ndarray | None:
        v = self.embed([text])
        return None if v is None else v[0]


def similarity(a_text: str, b_text: str, a_emb=None, b_emb=None) -> float:
    """Cosine if both embeddings exist, else lexical overlap."""
    if a_emb is not None and b_emb is not None:
        return float(np.dot(a_emb, b_emb))
    return lexical_sim(tokens(a_text), tokens(b_text))
