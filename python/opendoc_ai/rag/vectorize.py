"""Pure-Python TF-IDF vectorizer for RAG retrieval.

No third-party ML dependencies: sparse ``{term: weight}`` vectors, sublinear
TF, smoothed IDF, L2 normalization, and cosine similarity.

Text normalization contract (matching keys only — never mutate stored
display text):

1. NFC normalize,
2. casefold,
3. strip diacritics (Vietnamese đ/Đ folded to d/D),

so ``"hoàn toàn"`` and ``"hoan toan"`` produce identical tokens while
``Chunk.text`` / ``RagChunk.text`` keep the original diacritics.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from collections.abc import Iterable, Mapping

from opendoc_ai.text.normalize import fold_diacritics, to_nfc

__all__ = [
    "TfidfVectorizer",
    "cosine_similarity",
    "normalize_text",
    "tokenize",
]

# Letter-only tokens (Unicode-aware); digits/underscores are separators.
_TOKEN_RE = re.compile(r"[^\W\d_]+", re.UNICODE)


def normalize_text(text: str) -> str:
    """Return the *matching key* form: NFC -> casefold -> strip diacritics.

    Derived value for lookup only; callers must keep the original text for
    display/storage.
    """
    if not isinstance(text, str):
        raise TypeError(f"text must be a str, got {type(text).__name__}")
    # fold_diacritics(..., preserve_case=True) removes combining marks and
    # maps đ/Đ without lowercasing; casefold handles the case step.
    folded = fold_diacritics(to_nfc(text), preserve_case=True)
    return folded.casefold()


def tokenize(text: str) -> list[str]:
    """Tokenize into normalized word keys ready for TF-IDF."""
    return _TOKEN_RE.findall(normalize_text(text))


def cosine_similarity(a: Mapping[str, float], b: Mapping[str, float]) -> float:
    """Cosine similarity between two sparse weight vectors.

    Returns ``0.0`` when either vector is empty or either norm is zero.
    """
    if not a or not b:
        return 0.0
    # Iterate the smaller mapping for the dot product.
    small, large = (a, b) if len(a) <= len(b) else (b, a)
    dot = sum(weight * large.get(term, 0.0) for term, weight in small.items())
    norm_a = math.sqrt(sum(w * w for w in a.values()))
    norm_b = math.sqrt(sum(w * w for w in b.values()))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


class TfidfVectorizer:
    """Fit/transform TF-IDF over texts; emits sparse ``{term: weight}`` dicts.

    Vectors are L2-normalized so cosine similarity reduces to a dot product
    (``cosine_similarity`` still divides by norms for safety).
    """

    def __init__(self) -> None:
        self.idf_: dict[str, float] = {}
        self.n_docs_: int = 0
        self._fitted = False

    @property
    def fitted(self) -> bool:
        return self._fitted

    def fit(self, texts: Iterable[str]) -> "TfidfVectorizer":
        """Compute smoothed IDF over ``texts``."""
        n_docs = 0
        df: Counter[str] = Counter()
        for text in texts:
            n_docs += 1
            df.update(set(tokenize(text)))
        self.n_docs_ = n_docs
        # Smoothed IDF: log((1 + n) / (1 + df)) + 1 (never zero/negative).
        self.idf_ = {
            term: math.log((1.0 + n_docs) / (1.0 + count)) + 1.0
            for term, count in df.items()
        }
        self._fitted = True
        return self

    def transform_one(self, text: str) -> dict[str, float]:
        """Vectorize a single string against the fitted vocabulary.

        Terms unseen in the fitted corpus are dropped (weight would be
        meaningless against stored vectors).
        """
        if not self._fitted:
            raise RuntimeError("TfidfVectorizer.fit() must be called before transform()")
        tf = Counter(tokenize(text))
        if not tf:
            return {}
        vec: dict[str, float] = {}
        for term, count in tf.items():
            idf = self.idf_.get(term)
            if idf is None:
                continue
            # Sublinear TF: (1 + ln(count)) * idf
            vec[term] = (1.0 + math.log(count)) * idf
        norm = math.sqrt(sum(w * w for w in vec.values()))
        if norm == 0.0:
            return {}
        return {term: weight / norm for term, weight in vec.items()}

    def transform(self, texts: Iterable[str]) -> list[dict[str, float]]:
        """Vectorize each string in ``texts``."""
        return [self.transform_one(text) for text in texts]

    def fit_transform(self, texts: Iterable[str]) -> list[dict[str, float]]:
        materialised = list(texts)
        self.fit(materialised)
        return self.transform(materialised)
