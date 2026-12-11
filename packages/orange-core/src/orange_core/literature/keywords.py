"""Keyword extraction for privacy-preserving search (plan §5.8 保密模式, §5.18).

With ``[literature] external_search = "keywords_only"`` (the default) a free-text query — often the
user's unpublished idea — never leaves the machine verbatim: :func:`keywords_only` reduces it to a
short, de-duplicated list of content words first.

* Latin-script text: tokens are lower-cased; English stop words, generic academic filler ("novel",
  "propose" …) and one-character tokens are dropped. Hyphenated terms (``retrieval-augmented``,
  ``gpt-4``) are kept as one term.
* CJK text (no segmenter is bundled): runs of Han / kana / Hangul characters are split at common
  function words (的, 和, 基于, 我们 …); pieces of 2–8 characters are kept as terms, longer pieces are
  cut into 4-character chunks, single characters are dropped.
* At most ``max_terms`` terms (default 12), in order of first appearance. Every output term is a
  substring of the (NFKC-normalised, lower-cased) input — nothing new is ever added. (The explore
  query builder, :mod:`~orange_core.literature.queries`, then sends British spellings in American form
  — ``normalisation`` → ``normalization`` —, the one change made to a term before it leaves.)

This module extracts terms of every script; the **retrieval language** (plan §5.13,
:mod:`~orange_core.literature.language`) is applied one level up: ``build_queries(language="en")``
leaves CJK terms out of the queries it sends to the international databases.
"""

from __future__ import annotations

import re
import unicodedata

from orange_core.literature._text import CJK_CLASS, LATIN_EXT_CLASS

__all__ = ["CJK_STOP_WORDS", "ENGLISH_STOP_WORDS", "extract_keywords", "keywords_only", "normalize_query"]

ENGLISH_STOP_WORDS: frozenset[str] = frozenset(
    """
    a about above across after again against all almost alone along already also although always am among
    an and another any anybody anyone anything anyway anywhere are aren't around as at away be became
    because become becomes been before being below beside besides between beyond both but by can cannot
    can't could couldn't did didn't do does doesn't doing don't done down during each either else enough
    etc even ever every everyone everything except few for from further get gets given gives go goes had
    hadn't has hasn't have haven't having he her here hers herself him himself his how however i if in
    into is isn't it its it's itself just least less let like likely made make makes many may me might
    more most mostly much must my myself neither never nevertheless no nobody none nor not nothing now of
    off often on once one only onto or other others otherwise our ours ourselves out over own per perhaps
    please quite rather really same several shall she should shouldn't since so some somebody someone
    something sometimes somewhat such than that that's the their theirs them themselves then there
    therefore these they thing things this those though through throughout thus to together too toward
    towards under until up upon us use used uses using very via was wasn't we well were weren't what plus
    whatever when whenever where whereas wherever whether which while who whom whose why will with within
    without won't would wouldn't yet you your yours yourself yourselves e.g i.e vs versus can't
    """.split()
)
"""English function words."""

ACADEMIC_FILLER: frozenset[str] = frozenset(
    """
    novel new propose proposes proposed proposing present presents presented paper papers study studies
    work works approach approaches framework idea ideas research researcher researchers investigate
    investigates investigating explore explores exploring improve improves improved improving improvement
    better effective efficient efficiently significantly significant state-of-the-art sota towards toward
    based leverage leverages leveraging show shows shown demonstrate demonstrates results result first
    able ability aim aims goal goals way ways want try various different
    """.split()
)
"""Generic academic filler words that carry no topic information."""

CJK_STOP_WORDS: tuple[str, ...] = tuple(
    sorted(
        """
        我们 你们 他们 她们 它们 本文 本研究 一种 一个 一些 这种 这个 那个 这些 那些 基于 通过 利用 使用 采用 提出
        进行 实现 如何 什么 以及 并且 或者 及其 关于 对于 针对 用于 能够 可以 需要 已经 因为 所以 但是 然而 如果
        虽然 而且 方法 研究 问题 技术 框架 新型 新颖 新的 有效 高效 提升 提高 改进 显著 探索 探讨 设计 构建 在于
        之中 其中 中的 为了 作为 此外 同时 因此 从而 进而
        的 了 和 与 或 是 被 把 将 及 也 这 那 我 你 他 她 它
        """.split(),
        key=len,
        reverse=True,
    )
)
"""Chinese function words and generic research words used to split CJK runs (longest first).

Single characters are limited to ones that rarely occur inside technical terms (``对``, ``向``, ``无``,
``在`` would split 对比学习, 向量, 无监督, 潜在空间)."""

_LATIN_TOKEN_RE = re.compile(f"[0-9A-Za-z{LATIN_EXT_CLASS}][0-9A-Za-z{LATIN_EXT_CLASS}+\\-_.']*")
_CJK_RUN_RE = re.compile(f"[{CJK_CLASS}]+")
_TOKEN_RE = re.compile(_LATIN_TOKEN_RE.pattern + "|" + _CJK_RUN_RE.pattern)
_CJK_SPLIT_RE = re.compile("|".join(re.escape(w) for w in CJK_STOP_WORDS))
_MAX_CJK_TERM = 8
_CJK_CHUNK = 4


def _latin_term(token: str) -> str | None:
    term = token.strip(".-_'+").lower()
    if term.endswith("'s"):
        term = term[:-2]
    if len(term) < 2 or term in ENGLISH_STOP_WORDS or term in ACADEMIC_FILLER:
        return None
    if term.isdigit() and len(term) < 4:
        return None
    return term


def _cjk_terms(run: str) -> list[str]:
    out: list[str] = []
    for piece in _CJK_SPLIT_RE.split(run):
        if len(piece) < 2:
            continue
        if len(piece) <= _MAX_CJK_TERM:
            out.append(piece)
            continue
        chunks = [piece[i : i + _CJK_CHUNK] for i in range(0, len(piece), _CJK_CHUNK)]
        if len(chunks) > 1 and len(chunks[-1]) == 1:
            tail = chunks.pop()  # a lone last character joins the previous chunk
            chunks[-1] += tail
        out.extend(chunks)
    return out


def extract_keywords(text: str, *, max_terms: int = 12) -> list[str]:
    """Content words of ``text`` in order of first appearance, de-duplicated, at most ``max_terms``."""
    if not text or max_terms <= 0:
        return []
    normalized = unicodedata.normalize("NFKC", text)
    terms: list[str] = []
    seen: set[str] = set()
    for m in _TOKEN_RE.finditer(normalized):
        token = m.group(0)
        candidates = _cjk_terms(token) if _CJK_RUN_RE.fullmatch(token) else [_latin_term(token)]
        for term in candidates:
            if term and term not in seen:
                seen.add(term)
                terms.append(term)
                if len(terms) >= max_terms:
                    return terms
    return terms


def keywords_only(text: str, *, max_terms: int = 12) -> str:
    """Space-joined :func:`extract_keywords` — the only form of a free-text query that may leave the
    machine in ``keywords_only`` mode."""
    return " ".join(extract_keywords(text, max_terms=max_terms))


_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_EDGE_PUNCT = "\"'`“”‘’«»「」『』()[]{}<>.,;:!?。，；：！？、 "


def normalize_query(text: str, *, max_chars: int = 500) -> str:
    """Tidy query text without removing words: NFKC, control characters → spaces, whitespace collapsed,
    surrounding quotes / brackets / punctuation stripped, cut at a word boundary after ``max_chars``."""
    if not text:
        return ""
    cleaned = _CONTROL_RE.sub(" ", unicodedata.normalize("NFKC", text))
    cleaned = " ".join(cleaned.split()).strip(_EDGE_PUNCT)
    if len(cleaned) > max_chars:
        cut = cleaned[:max_chars]
        space = cut.rfind(" ")
        cleaned = (cut[:space] if space > max_chars // 2 else cut).rstrip(_EDGE_PUNCT)
    return cleaned
