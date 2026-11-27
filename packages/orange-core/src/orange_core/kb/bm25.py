"""Pure-Python BM25 — the fallback full-text ranker when LanceDB's native FTS with the ICU tokenizer
is unavailable (see :mod:`orange_core.kb.retriever`).

Tokenisation (:func:`tokenize`): NFKC + case folding; runs of CJK characters become every single
character (**unigram**) plus overlapping character **bigrams** — bigrams match Chinese words without a
segmentation dictionary and rank multi-character matches higher, unigrams let one-character terms
such as 图, 熵 or 树 match inside longer runs (IDF keeps frequent characters cheap); other text is
split into letter/digit words, a small English stop-word list is dropped and a light suffix stemmer
(plural / ``-ing`` / ``-ed``) is applied. Everything is offline and deterministic.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from collections.abc import Iterable, Sequence

from orange_core.kb.ingest import is_cjk

__all__ = ["BM25Index", "tokenize"]

_STOP_WORDS = frozenset(
    "a an and are as at be but by for from has have in into is it its of on or that the their this "
    "to was were will with".split()
)
_WORD_OR_CJK_RE = re.compile(r"[^\W_]+", re.UNICODE)


def _stem(word: str) -> str:
    if len(word) > 5 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 4 and word.endswith(("sses", "xes", "ches", "shes")):
        return word[:-2]
    if len(word) > 5 and word.endswith("ing"):
        return word[:-3]
    if len(word) > 4 and word.endswith("ed") and not word.endswith("eed"):
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


def tokenize(text: str) -> list[str]:
    """Index/query terms for ``text`` (CJK unigrams + bigrams, stemmed lower-case words)."""
    text = unicodedata.normalize("NFKC", text).casefold()
    terms: list[str] = []
    for m in _WORD_OR_CJK_RE.finditer(text):
        run = m.group(0)
        # split a mixed run ("gnn模型") into CJK / non-CJK sub-runs
        buf = ""
        buf_cjk: bool | None = None
        for ch in run + "\0":
            cjk = ch != "\0" and is_cjk(ch)
            if buf and (ch == "\0" or cjk != buf_cjk):
                terms.extend(_terms_for(buf, bool(buf_cjk)))
                buf = ""
            if ch != "\0":
                buf += ch
                buf_cjk = cjk
    return terms


def _terms_for(run: str, cjk: bool) -> Iterable[str]:
    if cjk:
        return [*run, *(run[i : i + 2] for i in range(len(run) - 1))]
    if run in _STOP_WORDS:
        return []
    return [_stem(run)]


class BM25Index:
    """Okapi BM25 over an in-memory corpus (``k1=1.2``, ``b=0.75``)."""

    def __init__(self, docs: Sequence[tuple[str, str]], *, k1: float = 1.2, b: float = 0.75) -> None:
        """``docs`` is a sequence of ``(key, text)``."""
        self.k1 = k1
        self.b = b
        self.keys: list[str] = []
        self._tfs: list[Counter[str]] = []
        self._lens: list[int] = []
        df: Counter[str] = Counter()
        for key, text in docs:
            terms = tokenize(text)
            tf = Counter(terms)
            self.keys.append(key)
            self._tfs.append(tf)
            self._lens.append(len(terms))
            df.update(tf.keys())
        n = len(self.keys)
        self._avg = (sum(self._lens) / n) if n else 0.0
        self._idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def __len__(self) -> int:
        return len(self.keys)

    def search(self, query: str, k: int, allowed: set[str] | None = None) -> list[tuple[str, float]]:
        """Top ``k`` ``(key, score)`` with score > 0, optionally restricted to ``allowed`` keys."""
        q_terms = [t for t in dict.fromkeys(tokenize(query)) if t in self._idf]
        if not q_terms or not self.keys:
            return []
        scored: list[tuple[str, float]] = []
        for i, tf in enumerate(self._tfs):
            key = self.keys[i]
            if allowed is not None and key not in allowed:
                continue
            length_norm = 1 - self.b + self.b * (self._lens[i] / self._avg if self._avg else 0)
            score = 0.0
            for term in q_terms:
                f = tf.get(term)
                if f:
                    score += self._idf[term] * f * (self.k1 + 1) / (f + self.k1 * length_norm)
            if score > 0:
                scored.append((key, score))
        scored.sort(key=lambda kv: (-kv[1], kv[0]))
        return scored[:k]
