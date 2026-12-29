"""Deterministic citation support checking (``docs/dev/WRITING.md`` part 5).

No import from ``orange_core.explore``. Owns:

* :func:`citing_pairs` — extract ``(citing sentence, cited key)`` pairs from LaTeX body files with
  sentence cutting, hard borders, trailing-citation attachment, ``\\ov{}`` expansion, file/line/section
  tracking and same-paragraph context;
* :func:`load_source` — read one cited work's stored parsed full text (via
  :meth:`~orange_core.references.service.ReferenceService.read_fulltext`, front matter removed) and
  CSL abstract, with a combined SHA-256 fingerprint;
* :func:`pair_key`, :func:`cache_get`, :func:`cache_put`, :func:`usable` — content-addressed local
  cache under ``<ws.paths.cache_dir>/cite-support/<key>.json`` (never storing passages);
* :func:`plan_support` — the single planner deciding which pairs are settled, cached, uncheckable or
  need a model call (no writes; used by the job, the API estimate and :func:`fresh_items`);
* :func:`settle` — verify model quotes verbatim against each sent passage and the current source text,
  and flag weak ``not_found`` outcomes (``abstract_only`` / ``cross_language``);
* :func:`build_report`, :func:`render_markdown`, :func:`read_report`, :func:`write_report_files` —
  report assembly, link-safe file I/O and localized Markdown rendering;
* :func:`fresh_items` — report items whose content key still matches a current pair of the paper.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import stat
import tempfile
import unicodedata
from collections import deque
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from orange_core.errors import OrangeError
from orange_core.i18n import t
from orange_core.kb.bm25 import BM25Index
from orange_core.kb.ingest import LoadedSource, chunk_source, is_cjk
from orange_core.kb.model import MediaType
from orange_core.literature.library import Library, LibraryEntry
from orange_core.papers import files as paper_files
from orange_core.papers import review as rv
from orange_core.papers.cite import CitationSpan, find_citations
from orange_core.papers.cite_support_schemas import (
    CITE_SUPPORT_VERSION,
    QUOTED_VERDICTS,
    VERDICTS,
    CiteSupportReport,
    SupportBasis,
    SupportDraft,
    SupportItem,
    WeakReason,
)
from orange_core.papers.errors import PaperFileLink
from orange_core.papers.texscan import LineIndex, code_view, control_words, read_group, skip_space
from orange_core.pdftext.chars import sanitize_text
from orange_core.prompts import fence
from orange_core.references.fulltext import parsed_body
from orange_core.references.service import ReferenceService

if TYPE_CHECKING:
    from orange_core.papers.model import Paper
    from orange_core.papers.service import PaperService
    from orange_core.workspace import Workspace

__all__ = [
    "CITE_SUPPORT_DIR",
    "MAX_PAIRS",
    "MAX_PASSAGE_CHARS",
    "MAX_SENTENCE_CHARS",
    "MAX_SOURCE_BYTES",
    "PROMPT_ID",
    "QUERY_CHARS",
    "REPORT_JSON",
    "REPORT_MD",
    "STORED_QUOTE_CHARS",
    "TOP_K",
    "CitingPair",
    "SupportPlan",
    "SupportSource",
    "build_report",
    "cache_get",
    "cache_put",
    "citing_pairs",
    "cjk_share",
    "format_passages",
    "format_work_line",
    "fresh_items",
    "is_cross_language",
    "item_sort_key",
    "load_source",
    "pair_key",
    "plan_support",
    "query_text",
    "read_report",
    "read_report_markdown",
    "redact_context",
    "redact_sentence",
    "render_markdown",
    "sent_sha",
    "settle",
    "usable",
    "write_report_files",
]

log = logging.getLogger(__name__)

CITE_SUPPORT_DIR = "cite-support"
REPORT_JSON = "report.json"
REPORT_MD = "report.md"
PROMPT_ID = "citation_reviewer.support"
MAX_PAIRS = 500
TOP_K = 6
MAX_PASSAGE_CHARS = 14_000
MAX_SENTENCE_CHARS = 2000
QUERY_CHARS = 500
STORED_QUOTE_CHARS = 300
MAX_SOURCE_BYTES = 8 * 1024 * 1024

_KEY_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_BLANK_LINE_RE = re.compile(r"\r?\n[ \t]*\r?\n(?:[ \t]*\r?\n)*")
_SECTION_CMDS = frozenset(
    {"part", "chapter", "section", "subsection", "subsubsection", "paragraph", "subparagraph"}
)
_OV_RE = re.compile(r"\\(ovn?)\s*\{([^{}]+)\}")
_ABBREV_RE = re.compile(
    r"(?:^|[^A-Za-z])(?:"
    r"e\.g|i\.e|et\s+al|cf|vs|figs?|eqs?|sec|tab|refs?|(?-i:No)|approx|resp"
    r")\.$",
    re.IGNORECASE,
)
_INITIAL_RE = re.compile(r"(?:^|[^A-Za-z])[A-Z]\.$")
_CJK_END = frozenset("。！？")
_ASCII_END = frozenset(".!?")
_CLOSERS = frozenset("'\"”’」』）)]")
_CACHE_FIELDS = (
    "verdict",
    "basis",
    "quote",
    "explanation",
    "reason",
    "weak_reason",
    "proposed_verdict",
    "model",
)
_READ_FLAGS = (
    os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
)


# ============================================================================================
# data structures
# ============================================================================================


@dataclass(frozen=True)
class CitingPair:
    """One ``(citing sentence, cited key)`` occurrence extracted from a paper's sections."""

    citekey: str
    file: str
    line: int
    section: str | None
    sentence: str
    context: str = ""


@dataclass(frozen=True)
class SupportSource:
    """The stored local text of one cited library entry."""

    body: str | None
    abstract: str | None
    relpath: str | None
    sha256: str

    @property
    def has_text(self) -> bool:
        return bool(self.body or self.abstract)

    @property
    def basis(self) -> SupportBasis | None:
        if self.body:
            return "fulltext"
        if self.abstract:
            return "abstract"
        return None


@dataclass
class SupportPlan:
    """What a citation support check would do (no writes, no model calls)."""

    paper_id: str
    prompt_ref: str
    items: list[SupportItem] = field(default_factory=list)
    open_keys: list[str] = field(default_factory=list)
    open_specs: dict[str, dict[str, Any]] = field(default_factory=dict)
    prior_call_keys: list[str] = field(default_factory=list)
    skipped: int = 0
    estimate: dict[str, Any] = field(default_factory=dict)


# ============================================================================================
# sentence cutting and pairs
# ============================================================================================


def _expand_values(text: str, values: Mapping[str, Any]) -> str:
    """Replace ``\\ov{key}`` / ``\\ovn{key}`` with the printed ledger value; unknown keys stay."""
    if not values or "\\ov" not in text:
        return text

    def repl(match: re.Match[str]) -> str:
        cmd = match.group(1)
        key = match.group(2).strip()
        val = values.get(key)
        if val is None:
            return match.group(0)
        if isinstance(val, str):
            return val
        printed = str(getattr(val, "text", val))
        if cmd == "ovn":
            return printed.removesuffix("%").split(" ", 1)[0]
        return printed

    return _OV_RE.sub(repl, text)


def _clean_sentence(raw: str, values: Mapping[str, Any]) -> str:
    expanded = _expand_values(raw, values)
    return " ".join(expanded.split())


def _merge_intervals(intervals: list[tuple[int, int]], length: int) -> list[tuple[int, int]]:
    valid = sorted((max(0, a), min(length, b)) for a, b in intervals if a < b)
    if not valid:
        return []
    merged = [valid[0]]
    for start, end in valid[1:]:
        prev_start, prev_end = merged[-1]
        if start <= prev_end:
            merged[-1] = (prev_start, max(prev_end, end))
        else:
            merged.append((start, end))
    return merged


def _hard_borders(raw_text: str, view: str) -> list[tuple[int, int]]:
    """Offsets of hard borders excluded between prose paragraphs (same coordinates as ``raw_text``).

    Blank lines are taken from ``raw_text`` (so a comment-only line blanked in ``view`` does not
    break a multi-line sentence); TeX border commands are scanned on ``view`` (comments and verbatim
    text ignored).
    """
    n = len(view)
    borders: list[tuple[int, int]] = [(m.start(), m.end()) for m in _BLANK_LINE_RE.finditer(raw_text)]
    for offset, name in control_words(view):
        end_cmd = offset + 1 + len(name)
        if name == "item":
            borders.append((offset, end_cmd))
            continue
        if name in ("begin", "end"):
            k = skip_space(view, end_cmd)
            grp = read_group(view, k)
            if grp is not None:
                stop = grp[1]
                borders.append((offset, stop))
            continue
        if name in _SECTION_CMDS or name == "caption":
            k = skip_space(view, end_cmd)
            if k < n and view[k] == "*":
                k = skip_space(view, k + 1)
            if k < n and view[k] == "[":
                opt = read_group(view, k, "[")
                if opt is not None:
                    k = skip_space(view, opt[1])
            grp = read_group(view, k)
            if grp is not None:
                # Split around the command prefix and closing brace so heading/caption text is its
                # own isolated block (never merged into adjacent prose or context).
                borders.append((offset, k + 1))
                close_start = grp[1] - 1
                close_end = grp[1]
                if name in _SECTION_CMDS:
                    # Drop an immediately following \label{...} on the heading so it never prefixes
                    # the first sentence of the section.
                    after = skip_space(view, close_end, newlines=False)
                    if view.startswith("\\label", after) and (
                        after + 6 >= n or not view[after + 6].isalpha()
                    ):
                        lk = skip_space(view, after + 6)
                        lgrp = read_group(view, lk)
                        if lgrp is not None:
                            close_end = lgrp[1]
                borders.append((close_start, close_end))
            else:
                borders.append((offset, end_cmd))
    return _merge_intervals(borders, n)


def _paragraph_spans(raw_text: str, view: str) -> list[tuple[int, int]]:
    """Contiguous ``(start, end)`` spans of ``view`` separated by hard borders."""
    borders = _hard_borders(raw_text, view)
    n = len(view)
    spans: list[tuple[int, int]] = []
    pos = 0
    for b_start, b_end in borders:
        if pos < b_start and view[pos:b_start].strip():
            spans.append((pos, b_start))
        pos = max(pos, b_end)
    if pos < n and view[pos:n].strip():
        spans.append((pos, n))
    return spans


def _inside_citation(offset: int, spans: Sequence[CitationSpan]) -> bool:
    for span in spans:
        if span.start <= offset < span.end:
            return True
        if span.start > offset:
            break
    return False


def _is_sent_space(ch: str) -> bool:
    return ch.isspace() or ch == "~"


def _is_lower_latin(ch: str) -> bool:
    return bool(ch) and ch.islower() and (ch.isascii() or "LATIN" in unicodedata.name(ch, ""))


def _starts_with_lower_latin_word(para: str, pos: int) -> bool:
    """Whether ``para[pos:]`` (after sentence whitespace) starts with a lower-case Latin word."""
    n = len(para)
    k = pos
    while k < n and _is_sent_space(para[k]):
        k += 1
    return k > pos and k < n and _is_lower_latin(para[k])


def _is_sentence_end(
    para: str,
    i: int,
    para_start: int,
    spans: Sequence[CitationSpan],
    span_by_start: Mapping[int, CitationSpan],
) -> int | None:
    """Return the exclusive local end offset when ``para[i]`` ends a sentence, else ``None``."""
    if _inside_citation(para_start + i, spans):
        return None
    ch = para[i]
    n = len(para)
    if ch in _CJK_END:
        end = i + 1
        while end < n and (para[end] in _CJK_END or para[end] in _CLOSERS):
            end += 1
        return end
    if ch not in _ASCII_END:
        return None
    if ch == ".":
        # Decimal point or ellipsis.
        if i > 0 and para[i - 1].isdigit() and i + 1 < n and para[i + 1].isdigit():
            return None
        if i + 1 < n and para[i + 1] == ".":
            return None
    # Allow closing quotes/brackets immediately after the terminator, then require whitespace, ~,
    # an immediately following citation marker, or end of paragraph.
    end = i + 1
    while end < n and para[end] in _CLOSERS:
        end += 1
    if end < n and not _is_sent_space(para[end]) and (para_start + end) not in span_by_start:
        return None
    if ch == ".":
        prefix = para[: i + 1]
        if _INITIAL_RE.search(prefix) or _ABBREV_RE.search(prefix):
            return None
    return end


def _split_paragraph(
    para: str,
    para_start: int,
    spans: Sequence[CitationSpan],
    span_by_start: Mapping[int, CitationSpan],
) -> list[tuple[int, int]]:
    """Split one paragraph into global ``(start, end)`` sentence spans, attaching trailing citations."""
    n = len(para)
    out: list[tuple[int, int]] = []
    cur = 0
    while cur < n and para[cur].isspace():
        cur += 1
    i = cur
    while i < n:
        end = _is_sentence_end(para, i, para_start, spans, span_by_start)
        if end is None:
            i += 1
            continue
        # Attach citations placed immediately after the terminator (e.g. "... works.[@a]", "... works.~[@a]"),
        # unless a citation opens the next sentence (followed by a lower-case Latin word, e.g. "[@a] showed...").
        while True:
            k = end
            while k < n and _is_sent_space(para[k]):
                k += 1
            trailing = span_by_start.get(para_start + k)
            if trailing is None or trailing.end > para_start + n:
                break
            if _starts_with_lower_latin_word(para, trailing.end - para_start):
                break
            end = trailing.end - para_start
        if para[cur:end].strip():
            out.append((para_start + cur, para_start + end))
        cur = end
        while cur < n and _is_sent_space(para[cur]):
            cur += 1
        i = cur
    if cur < n and para[cur:n].strip():
        tail_end = n
        while tail_end > cur and para[tail_end - 1].isspace():
            tail_end -= 1
        if tail_end > cur:
            out.append((para_start + cur, para_start + tail_end))
    return out


def _find_key_span(sentence: str, citekey: str) -> CitationSpan | None:
    for span in find_citations(sentence):
        if span.problem is None and citekey in span.keys:
            return span
    return None


def _window_around_key(sentence: str, citekey: str, limit: int = MAX_SENTENCE_CHARS) -> str:
    """Cut a sentence longer than ``limit`` around ``citekey``'s marker at whitespace, never inside it."""
    if len(sentence) <= limit:
        return sentence
    span = _find_key_span(sentence, citekey)
    if span is None:
        cut = sentence[:limit]
        if limit < len(sentence) and not sentence[limit].isspace():
            sp = cut.rfind(" ")
            if sp > 0:
                cut = cut[:sp]
        return cut.strip()
    m_start, m_end = span.start, span.end
    if m_end - m_start >= limit:
        return sentence[m_start:m_end]
    mid = (m_start + m_end) // 2
    w_start = max(0, mid - limit // 2)
    w_end = w_start + limit
    if w_end > len(sentence):
        w_end = len(sentence)
        w_start = max(0, w_end - limit)
    if m_start < w_start:
        w_start = m_start
        w_end = min(len(sentence), w_start + limit)
    if m_end > w_end:
        w_end = m_end
        w_start = max(0, w_end - limit)
    if w_start > 0 and not sentence[w_start - 1].isspace() and not sentence[w_start].isspace():
        next_sp = sentence.find(" ", w_start)
        if 0 <= next_sp < m_start:
            w_start = next_sp + 1
    if w_end < len(sentence) and not sentence[w_end].isspace() and not sentence[w_end - 1].isspace():
        prev_sp = sentence.rfind(" ", m_end, w_end)
        if prev_sp >= m_end:
            w_end = prev_sp
    return sentence[w_start:w_end].strip()


def citing_pairs(
    body: Sequence[tuple[str, str]],
    paper_dir: str,
    values: Mapping[str, Any] | None = None,
) -> list[CitingPair]:
    """Extract all ``(citing sentence, cited key)`` pairs from ``body`` in file and position order.

    ``body`` is ``PaperService._body(paper, toml)`` (``[(workspace-relpath, latex_text), ...]``).
    ``values`` is ``PaperService.values(paper_id, write=False).by_key()`` (or any mapping of key to
    :class:`~orange_core.papers.values.PaperValue` / string).
    """
    from orange_core.papers.reviewing import _section_of

    val_map = values or {}
    pairs: list[CitingPair] = []
    for rel, text in body:
        spans = [s for s in find_citations(text) if s.problem is None and s.keys]
        if not spans:
            continue
        view = code_view(text)
        index = LineIndex.of(text)
        section = _section_of(rel, paper_dir)
        span_by_start = {s.start: s for s in spans}
        for p_start, p_end in _paragraph_spans(text, view):
            para_spans = [s for s in spans if p_start <= s.start < p_end]
            if not para_spans:
                continue
            raw_sents = _split_paragraph(view[p_start:p_end], p_start, para_spans, span_by_start)
            cleaned = [_clean_sentence(view[s:e], val_map) for s, e in raw_sents]
            for idx, ((s_start, s_end), sentence) in enumerate(zip(raw_sents, cleaned, strict=True)):
                sent_spans = [s for s in para_spans if s_start <= s.start < s_end]
                if not sent_spans or not sentence:
                    continue
                ctx_parts: list[str] = []
                if idx > 0 and cleaned[idx - 1]:
                    ctx_parts.append(cleaned[idx - 1])
                if idx + 1 < len(cleaned) and cleaned[idx + 1]:
                    ctx_parts.append(cleaned[idx + 1])
                context = "\n".join(ctx_parts)
                seen_keys: set[str] = set()
                for span in sent_spans:
                    line, _col = index.position(span.start)
                    for key in span.keys:
                        if key in seen_keys:
                            continue
                        seen_keys.add(key)
                        pairs.append(
                            CitingPair(
                                citekey=key,
                                file=rel,
                                line=line,
                                section=section,
                                sentence=_window_around_key(sentence, key),
                                context=context,
                            )
                        )
    return pairs


# ============================================================================================
# personal data redaction & query text
# ============================================================================================


def _plain_latex(text: str) -> str:
    cleaned = re.sub(r"\\[A-Za-z]+\*?(?:\[[^\]]*\])?", " ", text)
    return " ".join(cleaned.replace("{", " ").replace("}", " ").replace("~", " ").split())


def redact_sentence(sentence: str, tokens: Iterable[str]) -> str:
    """Redact personal data in one sentence; also catches TeX-marked author names (``Ada~Lovelace``)."""
    toks = [x for x in tokens if x and str(x).strip()]
    if not toks or not sentence:
        return sentence
    redacted = rv.redact_personal(sentence, toks)
    if redacted != sentence:
        return redacted
    if rv.personal_lines([_plain_latex(sentence)], toks):
        return rv.AUTHOR_BLOCK
    return sentence


def redact_context(context: str, tokens: Iterable[str]) -> str:
    """Redact each context sentence individually (line by line)."""
    toks = [x for x in tokens if x and str(x).strip()]
    if not toks or not context:
        return context
    return "\n".join(redact_sentence(line, toks) for line in context.split("\n"))


def _clean_query_part(text: str) -> str:
    text = re.sub(r"\[@[^\]\n]*\]", " ", text)
    text = re.sub(r"\\(?:ref|eqref|pageref|autoref|cref|Cref|label)\*?\s*\{[^{}]*\}", " ", text)
    text = re.sub(r"\\[A-Za-z]+\*?(?:\[[^\]]*\])?", " ", text)
    text = text.replace("{", " ").replace("}", " ").replace("~", " ").replace("$", " ")
    return " ".join(text.split())


def query_text(sentence: str, citekey: str | None = None) -> str:
    """``sentence`` without citation markers and LaTeX commands, truncated to :data:`QUERY_CHARS`.

    When ``citekey`` is given and the plain text is longer than :data:`QUERY_CHARS`, keeps the
    :data:`QUERY_CHARS` ending at (or, near the start, surrounding) ``citekey``'s marker.
    """
    plain = _clean_query_part(sentence)
    if len(plain) <= QUERY_CHARS or not citekey:
        return plain[:QUERY_CHARS]
    span = _find_key_span(sentence, citekey)
    if span is None:
        return plain[:QUERY_CHARS]
    before = _clean_query_part(sentence[: span.start])
    after = _clean_query_part(sentence[span.end :])
    if len(before) >= QUERY_CHARS:
        tail = before[-QUERY_CHARS:]
        if len(before) > QUERY_CHARS and not before[-QUERY_CHARS - 1].isspace() and " " in tail:
            tail = tail.split(" ", 1)[1]
        return tail
    combined = f"{before} {after}".strip()
    return combined[:QUERY_CHARS]


def format_work_line(entry: LibraryEntry, tokens: Iterable[str] = ()) -> str:
    """One-line bibliographic header of a cited work for the prompt, redacted and fenced.

    ``[@citekey]`` is always kept; title and bracketed metadata are redacted separately so a
    self-citation never loses its citekey.
    """
    csl = entry.csl or {}
    authors = [
        str(a.get("family") or a.get("literal") or "").strip()
        for a in csl.get("author") or []
        if isinstance(a, dict)
    ]
    authors = [a for a in authors if a][:6]
    meta = "; ".join(str(x) for x in (entry.year, ", ".join(authors), csl.get("container-title")) if x)
    title_text = rv.redact_personal(entry.title or entry.citekey, tokens)
    meta_text = rv.redact_personal(meta, tokens) if meta else ""
    line = f"[@{entry.citekey}] {title_text}" + (f" ({meta_text})" if meta_text else "")
    return fence(line, limit=600)


def _pack_passages(
    passages: Sequence[str],
    *,
    tokens: Iterable[str] = (),
    limit: int = MAX_PASSAGE_CHARS,
) -> tuple[list[tuple[str, str]], str, list[int]]:
    """Redact, drop placeholder-only passages, fence and pack within ``limit`` characters.

    Returns ``(sent_passages, prompt_block, kept_indices)`` where ``kept_indices`` are the 0-based
    indices in ``passages`` of every passage included in ``sent_passages``.
    """
    sent: list[tuple[str, str]] = []
    blocks: list[str] = []
    kept_indices: list[int] = []
    used = 0
    for idx, raw in enumerate(passages):
        redacted = rv.redact_personal(raw, tokens)
        if not redacted.replace(rv.AUTHOR_BLOCK, "").strip():
            continue
        fenced = fence(redacted, empty="")
        if not fenced:
            continue
        pid = f"P{len(sent) + 1}"
        header = f"[{pid}]\n"
        sep = 2 if blocks else 0
        remaining = limit - used - sep
        if remaining <= len(header) + 16:
            break
        body = fenced
        if len(header) + len(body) > remaining:
            body = body[: remaining - len(header)].rstrip()
        if not body:
            break
        block = header + body
        sent.append((pid, body))
        blocks.append(block)
        kept_indices.append(idx)
        used += sep + len(block)
    return sent, "\n\n".join(blocks), kept_indices


def format_passages(
    passages: Sequence[str],
    *,
    tokens: Iterable[str] = (),
    limit: int = MAX_PASSAGE_CHARS,
) -> tuple[list[tuple[str, str]], str]:
    """Redact, fence and pack passages as ``P1``, ``P2`` … within ``limit`` characters total.

    Returns ``(sent_passages, prompt_block)`` where ``sent_passages`` is ``[(id, fenced_text), ...]``
    holding the exact passage texts placed in ``prompt_block``.
    """
    sent, block, _indices = _pack_passages(passages, tokens=tokens, limit=limit)
    return sent, block


# ============================================================================================
# sources, keys and cache
# ============================================================================================


def _parsed_relpath(ws: Workspace, rel: str) -> str | None:
    try:
        return Path(rel).relative_to("references/parsed").as_posix()
    except ValueError:
        try:
            return (ws.root / rel).resolve().relative_to(ws.paths.references_parsed.resolve()).as_posix()
        except (ValueError, OSError):
            return None


def load_source(ws: Workspace, entry: LibraryEntry) -> SupportSource:
    """Load the stored parsed full text (front matter stripped) and abstract of ``entry``.

    Relies only on ``entry.fulltext["parsed"]`` (never filters on ``origin``). Missing files,
    links or any :class:`~orange_core.errors.OrangeError` mean no full-text body.
    """
    body: str | None = None
    relpath: str | None = None
    parsed = (entry.fulltext or {}).get("parsed")
    if isinstance(parsed, str) and parsed:
        try:
            loaded = ReferenceService(ws).read_fulltext(entry.citekey, limit=MAX_SOURCE_BYTES)
        except (OrangeError, OSError):
            loaded = None
        if loaded is not None:
            raw_body = sanitize_text(parsed_body(str(loaded.get("text") or ""))).strip()
            if raw_body:
                body = raw_body
                relpath = _parsed_relpath(ws, str(loaded.get("path") or parsed))
    raw_abs = (entry.csl or {}).get("abstract")
    cleaned_abs = sanitize_text(raw_abs).strip() if isinstance(raw_abs, str) else ""
    abstract = cleaned_abs or None
    sha_payload = json.dumps([body, abstract], ensure_ascii=False).encode("utf-8")
    digest = hashlib.sha256(sha_payload).hexdigest()
    return SupportSource(body=body, abstract=abstract, relpath=relpath, sha256=digest)


def sent_sha(source: SupportSource, tokens: Iterable[str]) -> str:
    """SHA-256 of ``source`` after redacting ``tokens`` (equals ``source.sha256`` when unchanged)."""
    toks = [x for x in tokens if x and str(x).strip()]
    if not toks:
        return source.sha256
    r_body = rv.redact_personal(source.body, toks) if source.body is not None else None
    r_abs = rv.redact_personal(source.abstract, toks) if source.abstract is not None else None
    if r_body == source.body and r_abs == source.abstract:
        return source.sha256
    payload = json.dumps([r_body, r_abs], ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def pair_key(pair: CitingPair, source_sha: str, prompt_ref: str) -> str:
    """Content key (SHA-256) of one pair, its source texts and the prompt version (after redaction)."""
    payload = [
        CITE_SUPPORT_VERSION,
        pair.citekey,
        pair.sentence,
        pair.context,
        source_sha,
        prompt_ref,
    ]
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _cache_dir(ws: Workspace) -> Path:
    return ws.paths.cache_dir / CITE_SUPPORT_DIR


_BASIS_VALUES = frozenset({"fulltext", "abstract"})
_WEAK_REASONS = frozenset({"abstract_only", "cross_language"})


def _valid_cache_entry(data: Any, key: str) -> bool:
    if not isinstance(data, dict):
        return False
    if type(data.get("version")) is not int or data.get("version") != CITE_SUPPORT_VERSION:
        return False
    if data.get("key") != key:
        return False
    job_id = data.get("job_id")
    if job_id is not None and not isinstance(job_id, str):
        return False
    verdict = data.get("verdict")
    if not isinstance(verdict, str) or verdict not in VERDICTS:
        return False
    basis = data.get("basis")
    if basis is not None and (not isinstance(basis, str) or basis not in _BASIS_VALUES):
        return False
    quote = data.get("quote")
    if quote is not None and not isinstance(quote, str):
        return False
    explanation = data.get("explanation")
    if explanation is not None and not isinstance(explanation, str):
        return False
    reason = data.get("reason")
    if reason is not None and not isinstance(reason, str):
        return False
    weak_reason = data.get("weak_reason")
    if weak_reason is not None and (not isinstance(weak_reason, str) or weak_reason not in _WEAK_REASONS):
        return False
    proposed = data.get("proposed_verdict")
    if proposed is not None and (not isinstance(proposed, str) or proposed not in QUOTED_VERDICTS):
        return False
    model = data.get("model")
    if model is not None and not isinstance(model, str):
        return False
    if verdict in QUOTED_VERDICTS:
        if basis is None or not (quote and quote.strip()) or reason is not None or weak_reason is not None:
            return False
    elif verdict == "not_found":
        if basis is None or reason is not None:
            return False
    elif verdict == "cannot_check":
        if not (reason and reason.strip()) or reason == "no_passage" or weak_reason is not None:
            return False
    return True


def cache_get(ws: Workspace, key: str) -> dict[str, Any] | None:
    """Read one cached verdict from ``<cache_dir>/cite-support/<key>.json`` (``None`` if missing,
    corrupt, structurally invalid, linked or another schema version)."""
    if not _KEY_HEX_RE.match(key):
        return None
    folder = _cache_dir(ws)
    if folder.is_symlink():
        return None
    path = folder / f"{key}.json"
    if path.is_symlink():
        return None
    try:
        fd = os.open(path, _READ_FLAGS)
        with os.fdopen(fd, "rb") as fh:
            if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
                return None
            data = json.loads(fh.read().decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    if not _valid_cache_entry(data, key):
        return None
    return data


def cache_put(ws: Workspace, key: str, entry: Mapping[str, Any], *, job_id: str | None = None) -> None:
    """Atomically store one verdict in ``<cache_dir>/cite-support/<key>.json`` (never passages)."""
    if not _KEY_HEX_RE.match(key):
        raise ValueError(f"invalid cache key: {key!r}")
    folder = _cache_dir(ws)
    if folder.is_symlink():
        raise PaperFileLink("cite-support cache folder is a link", details={"file": CITE_SUPPORT_DIR, "reason": "link"})
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{key}.json"
    if path.is_symlink():
        raise PaperFileLink("cite-support cache entry is a link", details={"file": path.name, "reason": "link"})
    stored: dict[str, Any] = {
        "version": CITE_SUPPORT_VERSION,
        "key": key,
        "job_id": job_id,
    }
    for name in _CACHE_FIELDS:
        stored[name] = entry.get(name)
    data = (json.dumps(stored, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    fd, tmp = tempfile.mkstemp(prefix=f".{key[:12]}.", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def usable(entry: Mapping[str, Any] | None, refresh: bool, job_id: str | None) -> bool:
    """Whether ``entry`` may be reused: true unless ``refresh`` is set and another job wrote it."""
    if entry is None:
        return False
    if not refresh:
        return True
    return bool(job_id) and entry.get("job_id") == job_id


# ============================================================================================
# planning and freshness
# ============================================================================================


def can_search_by_vector(kb: Any) -> bool:
    """Whether ``kb`` may find passages by vector: only a missing knowledge base, or one that says it
    has no embedding model, cannot."""
    return kb is not None and getattr(kb, "embedder", True) is not None


def bm25_passages(body: str, title: str, query: str) -> list[str]:
    """The passages of ``body`` that match ``query`` lexically (in memory; no model, no index)."""
    drafts = chunk_source(LoadedSource(media_type=MediaType.MARKDOWN, text=body, title=title))
    if not drafts:
        return []
    docs = [
        (str(i), (" > ".join(d.heading_path) + "\n" + d.text) if d.heading_path else d.text)
        for i, d in enumerate(drafts)
    ]
    scored = BM25Index(docs).search(query, TOP_K)
    return [drafts[int(cid)].text for cid, _score in scored if drafts[int(cid)].text.strip()]


def _has_local_passages(source: SupportSource, title: str, pair: CitingPair, tokens: Sequence[str]) -> bool:
    """Whether the job would find a passage to send without vector search (see ``check_one``)."""
    if source.abstract and _pack_passages([source.abstract], tokens=tokens, limit=MAX_PASSAGE_CHARS)[0]:
        return True
    query = query_text(pair.sentence, citekey=pair.citekey)
    if not (source.body and query):
        return False
    try:
        found = bm25_passages(source.body, title, query)
    except Exception as exc:
        log.warning("cite-support in-memory BM25 failed for %s: %s", pair.citekey, exc)
        return False
    return bool(_pack_passages(found, tokens=tokens, limit=MAX_PASSAGE_CHARS)[0])


def _report_cache_entries(papers: PaperService, paper: Paper) -> dict[tuple[str, str], dict[str, Any]]:
    """Checked verdicts from ``papers/<ID>/cite-support/report.json``, indexed by ``(citekey, key)``.

    Reused when the local cache under ``<cache_dir>/cite-support`` has no entry (e.g. after moving a
    project to another computer). Only items with a real checked verdict (never ``no_text``,
    ``no_passage``, ``model_error``, ``source_changed``, etc.) qualify."""
    report = read_report(papers, paper)
    if report is None or report.schema_version != CITE_SUPPORT_VERSION:
        return {}
    entries: dict[tuple[str, str], dict[str, Any]] = {}
    for item in report.items:
        key = item.key
        if not key or not _KEY_HEX_RE.match(key):
            continue
        if item.verdict == "cannot_check" and item.reason != "quote_not_found":
            continue
        candidate: dict[str, Any] = {
            "version": CITE_SUPPORT_VERSION,
            "key": key,
            "job_id": report.job_id,
            **{name: getattr(item, name) for name in _CACHE_FIELDS},
        }
        if _valid_cache_entry(candidate, key):
            entries.setdefault((item.citekey, key), candidate)
    return entries


def plan_support(
    papers: PaperService,
    paper_id: str,
    prompt_ref: str,
    *,
    refresh: bool = False,
    job_id: str | None = None,
    vector_search: bool = True,
) -> SupportPlan:
    """Plan a citation support check for ``paper_id`` without writing anything.

    The sole decision point for what costs a model call (used by the job, ``GET /cite-support`` and
    :func:`fresh_items`). ``vector_search``: whether the job's knowledge base has an embedding model;
    without one, a pair whose stored text yields no passage is settled here as ``no_passage`` (no
    model call, not cached), so that ``estimate["calls"]`` is the number of calls the job makes.
    """
    from orange_core.papers.reviewing import author_tokens

    paper = papers.get(paper_id)
    toml = papers.read_toml(paper.id, sync=False)
    body = papers._body_checked(paper, toml)
    values = papers._collect(toml).by_key()
    all_pairs = citing_pairs(body, paper.dir, values)
    kept_pairs = all_pairs[:MAX_PAIRS]
    skipped = max(0, len(all_pairs) - len(kept_pairs))
    tokens = author_tokens(toml)
    library = {e.citekey: e for e in Library.for_workspace(papers.ws).list()}
    report_entries = {} if refresh else _report_cache_entries(papers, paper)
    sources: dict[str, SupportSource] = {}
    source_shas: dict[str, str] = {}
    work_lines: dict[str, str] = {}

    items: list[SupportItem] = []
    open_keys: list[str] = []
    open_specs: dict[str, dict[str, Any]] = {}
    prior_call_keys: list[str] = []
    prior_call_set: set[str] = set()
    cannot_check: dict[str, int] = {}
    by_basis: dict[str, int] = {"fulltext": 0, "abstract": 0}
    cached_count = 0

    for idx, pair in enumerate(kept_pairs, start=1):
        item_id = f"S{idx}"
        entry = library.get(pair.citekey)
        title = entry.title if entry is not None else None
        redacted_sent = redact_sentence(pair.sentence, tokens)
        if redacted_sent != pair.sentence:
            cannot_check["personal_data"] = cannot_check.get("personal_data", 0) + 1
            items.append(
                SupportItem(
                    id=item_id,
                    citekey=pair.citekey,
                    title=title,
                    file=pair.file,
                    line=pair.line,
                    section=pair.section,
                    sentence=redacted_sent,
                    verdict="cannot_check",
                    reason="personal_data",
                )
            )
            continue
        if entry is None:
            cannot_check["unknown_citekey"] = cannot_check.get("unknown_citekey", 0) + 1
            items.append(
                SupportItem(
                    id=item_id,
                    citekey=pair.citekey,
                    title=None,
                    file=pair.file,
                    line=pair.line,
                    section=pair.section,
                    sentence=pair.sentence,
                    verdict="cannot_check",
                    reason="unknown_citekey",
                )
            )
            continue
        source = sources.get(pair.citekey)
        if source is None:
            source = load_source(papers.ws, entry)
            sources[pair.citekey] = source
            source_shas[pair.citekey] = sent_sha(source, tokens)
        if not source.has_text:
            cannot_check["no_text"] = cannot_check.get("no_text", 0) + 1
            items.append(
                SupportItem(
                    id=item_id,
                    citekey=pair.citekey,
                    title=title,
                    file=pair.file,
                    line=pair.line,
                    section=pair.section,
                    sentence=pair.sentence,
                    verdict="cannot_check",
                    reason="no_text",
                )
            )
            continue

        basis = source.basis
        assert basis is not None
        redacted_ctx = redact_context(pair.context, tokens)
        redacted_pair = CitingPair(
            citekey=pair.citekey,
            file=pair.file,
            line=pair.line,
            section=pair.section,
            sentence=pair.sentence,
            context=redacted_ctx,
        )
        src_sha = source_shas[pair.citekey]
        key = pair_key(redacted_pair, src_sha, prompt_ref)
        cached_entry = cache_get(papers.ws, key)
        from_report = False
        if not usable(cached_entry, refresh, job_id) and not refresh:
            cached_entry = report_entries.get((pair.citekey, key))
            from_report = cached_entry is not None
        if usable(cached_entry, refresh, job_id):
            assert cached_entry is not None
            by_basis[basis] += 1
            own_call = (
                not from_report
                and bool(job_id)
                and cached_entry.get("job_id") == job_id
                and bool(cached_entry.get("model"))
            )
            if own_call:
                if key not in prior_call_set:
                    prior_call_set.add(key)
                    prior_call_keys.append(key)
            else:
                cached_count += 1
            items.append(
                SupportItem(
                    id=item_id,
                    citekey=pair.citekey,
                    title=title,
                    file=pair.file,
                    line=pair.line,
                    section=pair.section,
                    sentence=pair.sentence,
                    verdict=cached_entry["verdict"],
                    basis=cached_entry.get("basis"),
                    quote=str(cached_entry.get("quote") or ""),
                    explanation=str(cached_entry.get("explanation") or ""),
                    reason=cached_entry.get("reason"),
                    weak_reason=cached_entry.get("weak_reason"),
                    proposed_verdict=cached_entry.get("proposed_verdict"),
                    model=cached_entry.get("model"),
                    cached=not own_call,
                    key=key,
                )
            )
            continue

        if (
            not vector_search
            and key not in open_specs
            and not _has_local_passages(source, entry.title or pair.citekey, pair, tokens)
        ):
            cannot_check["no_passage"] = cannot_check.get("no_passage", 0) + 1
            items.append(
                SupportItem(
                    id=item_id,
                    citekey=pair.citekey,
                    title=title,
                    file=pair.file,
                    line=pair.line,
                    section=pair.section,
                    sentence=pair.sentence,
                    verdict="cannot_check",
                    reason="no_passage",
                    key=key,
                )
            )
            continue

        by_basis[basis] += 1
        items.append(
            SupportItem(
                id=item_id,
                citekey=pair.citekey,
                title=title,
                file=pair.file,
                line=pair.line,
                section=pair.section,
                sentence=pair.sentence,
                verdict="cannot_check",
                basis=basis,
                cached=False,
                key=key,
            )
        )
        if key not in open_specs:
            if pair.citekey not in work_lines:
                work_lines[pair.citekey] = format_work_line(entry, tokens)
            open_keys.append(key)
            open_specs[key] = {
                "key": key,
                "citekey": pair.citekey,
                "sentence": pair.sentence,
                "context": redacted_ctx,
                "work": work_lines[pair.citekey],
                "source_sha": src_sha,
                "relpath": source.relpath,
                "basis": basis,
            }

    estimate = {
        "pairs": len(kept_pairs),
        "calls": len(open_keys),
        "cached": cached_count,
        "skipped": skipped,
        "cannot_check": dict(sorted(cannot_check.items())),
        "by_basis": by_basis,
    }
    return SupportPlan(
        paper_id=paper.id,
        prompt_ref=prompt_ref,
        items=items,
        open_keys=open_keys,
        open_specs=open_specs,
        prior_call_keys=prior_call_keys,
        skipped=skipped,
        estimate=estimate,
    )


def fresh_items(papers: PaperService, paper_id: str, prompt_ref: str) -> list[SupportItem]:
    """Items from the paper's last cite-support report whose key matches a current pair with the
    same citekey (each current pair matched at most once), with ``file``, ``line`` and ``section``
    updated to the current pair.

    Items without a key are never fresh. Returns ``[]`` at once when there is no report file.
    """
    paper = papers.get(paper_id)
    report = read_report(papers, paper)
    if report is None:
        return []
    plan = plan_support(papers, paper.id, prompt_ref)
    current_by_pair: dict[tuple[str, str], deque[SupportItem]] = {}
    for cur in plan.items:
        if not cur.key:
            continue
        pair_id = (cur.citekey, cur.key)
        current_by_pair.setdefault(pair_id, deque()).append(cur)
    out: list[SupportItem] = []
    for item in report.items:
        if not item.key:
            continue
        pair_id = (item.citekey, item.key)
        bucket = current_by_pair.get(pair_id)
        if not bucket:
            continue
        cur = bucket.popleft()
        out.append(item.model_copy(update={"file": cur.file, "line": cur.line, "section": cur.section}))
    return out


# ============================================================================================
# script detection and settlement
# ============================================================================================


def cjk_share(text: str) -> float:
    """Share of alphabetic characters in ``text`` that are CJK (0.0 when there are no letters)."""
    letters = 0
    cjk = 0
    for ch in text:
        if is_cjk(ch):
            letters += 1
            cjk += 1
        elif ch.isalpha():
            letters += 1
    return (cjk / letters) if letters else 0.0


def is_cross_language(sentence: str, source_text: str) -> bool:
    """Whether ``sentence`` and ``source_text`` differ in script (CJK letter share >= 0.3 vs < 0.3)."""
    plain = query_text(sentence)
    sample = source_text[:20_000]
    if not plain.strip() or not sample.strip():
        return False
    return (cjk_share(plain) >= 0.3) != (cjk_share(sample) >= 0.3)


def quote_long_enough(quote: str) -> bool:
    """Whether a quote is long enough to name a passage: 6 characters when mostly CJK, else 12."""
    stripped = "".join(quote.split()).strip("\"'“”‘’.…")
    if not stripped:
        return False
    cjk_count = sum(1 for ch in stripped if is_cjk(ch))
    min_chars = 6 if cjk_count * 2 > len(stripped) else 12
    return len(stripped) >= min_chars


def _normalize_passages(
    passages: Mapping[str, str] | Sequence[tuple[str, str]],
) -> list[tuple[str, str]]:
    if isinstance(passages, Mapping):
        return [(str(k), str(v)) for k, v in passages.items()]
    return [(str(k), str(v)) for k, v in passages]


def _source_text(source: SupportSource | str | None, basis: SupportBasis) -> str:
    if isinstance(source, SupportSource):
        return (source.body if basis == "fulltext" else source.abstract) or ""
    return str(source or "")


def _clean_number_start(text: str, at: int) -> bool:
    """Whether an occurrence at ``at`` in single-spaced normalised ``text`` does not cut off a
    preceding sign or digits (for quotes starting with a digit)."""
    if at == 0:
        return True
    prev = text[at - 1]
    if prev.isdigit():
        return False
    if prev in ".," and at >= 2 and text[at - 2].isdigit():
        return False
    if prev == "-" and (at < 2 or not text[at - 2].isalnum()):
        return False
    return True


def _clean_number_end(text: str, end: int) -> bool:
    """Whether an occurrence ending before ``end`` does not cut off further digits, also after a
    decimal point or thousands separator (for quotes ending with a digit)."""
    if end >= len(text):
        return True
    if text[end].isdigit():
        return False
    return not (text[end] in ".," and end + 1 < len(text) and text[end + 1].isdigit())


def _is_non_cjk_letter(ch: str) -> bool:
    return bool(ch) and ch.isalpha() and not is_cjk(ch)


def _is_non_cjk_word_char(ch: str) -> bool:
    return bool(ch) and ch.isalnum() and not is_cjk(ch)


def _clean_letter_start(text: str, at: int) -> bool:
    """Whether an occurrence at ``at`` starts at a word boundary (for non-CJK letters)."""
    if at == 0:
        return True
    if text[at - 1] == "-":  # "non-significant" is one word
        return at < 2 or not _is_non_cjk_word_char(text[at - 2])
    return not _is_non_cjk_word_char(text[at - 1])


def _clean_letter_end(text: str, end: int) -> bool:
    """Whether an occurrence ending before ``end`` ends at a word boundary (for non-CJK letters)."""
    if end >= len(text):
        return True
    if text[end] == "-":
        return not _is_non_cjk_word_char(text[end + 1 : end + 2])
    if text[end : end + 2] == "'t":  # "can't" does not say "can"
        return False
    return not _is_non_cjk_word_char(text[end])


def _clean_signed_start(text: str, at: int) -> bool:
    """Whether a leading ``-`` before digits at ``at`` is a unary sign rather than a range hyphen
    (e.g. ``10-25`` or ``10 - 25``)."""
    if at == 0:
        return True
    prev = text[at - 1]
    if prev.isalnum() or prev == "-":
        return False
    if prev.isspace():
        k = at - 1
        while k > 0 and text[k - 1].isspace():
            k -= 1
        if k > 0 and text[k - 1].isdigit():
            return False
    return True


def _quote_in_text(text: str, quote: str) -> bool:
    """Verbatim quote check for citation support: no hyphen-free fallback; a quote starting or ending
    with a digit must not cut a number (or its leading sign), one starting with ``-`` + digit must not
    come from a range like ``10-25``, and one starting or ending with a non-CJK letter must sit on a
    word boundary on single-spaced normalised text."""
    lines = text.splitlines()
    if rv.QuoteIndex(lines).find(quote, allow_bare=False) is None:
        return False
    needle = "".join(rv._norm(quote).split()).strip("\"'.…")
    if len(needle) < rv.MIN_QUOTE_CHARS:
        return False
    start_digit = needle[:1].isdigit()
    start_signed = needle[:1] == "-" and (
        needle[1:2].isdigit() or (needle[1:2] == "." and needle[2:3].isdigit())
    )
    start_letter = _is_non_cjk_letter(needle[:1])
    end_digit = needle[-1:].isdigit()
    end_letter = _is_non_cjk_letter(needle[-1:])
    if not (start_digit or start_signed or start_letter or end_digit or end_letter):
        return True
    # An em dash separates words (``_norm`` turns it into a hyphen, so set it apart first).
    norms = [" ".join(rv._norm(line.replace("\u2014", " \u2014 ")).split()) for line in lines]
    for hyphenation in (True, False):
        spaced_parts: list[str] = []
        for norm in norms:
            if not norm:
                continue
            if spaced_parts:
                if spaced_parts[-1].endswith("-") and norm[:1].isalpha():
                    if hyphenation:  # else the hyphen of a compound broken at the line end
                        spaced_parts[-1] = spaced_parts[-1][:-1]
                else:
                    spaced_parts.append(" ")
            spaced_parts.append(norm)
        spaced = "".join(spaced_parts)
        compact_chars: list[str] = []
        compact_pos: list[int] = []
        for idx, ch in enumerate(spaced):
            if not ch.isspace():
                compact_chars.append(ch)
                compact_pos.append(idx)
        compact = "".join(compact_chars)
        start = 0
        while True:
            at = compact.find(needle, start)
            if at < 0:
                break
            first, last = compact_pos[at], compact_pos[at + len(needle) - 1]
            start_ok = (
                (not start_digit or _clean_number_start(spaced, first))
                and (not start_signed or _clean_signed_start(spaced, first))
                and (not start_letter or _clean_letter_start(spaced, first))
            )
            end_ok = (not end_digit or _clean_number_end(spaced, last + 1)) and (
                not end_letter or _clean_letter_end(spaced, last + 1)
            )
            if start_ok and end_ok:
                return True
            start = at + 1
    return False


def settle(
    draft: SupportDraft | Mapping[str, Any],
    passages: Mapping[str, str] | Sequence[tuple[str, str]],
    source: SupportSource | str | None,
    *,
    basis: SupportBasis,
    cross_language: bool,
    by_vector: bool,
) -> dict[str, Any]:
    """Verify one model verdict deterministically against the sent passages and current source text."""
    parsed = draft if isinstance(draft, SupportDraft) else SupportDraft.model_validate(draft)
    explanation = " ".join(parsed.explanation.split())[:800]
    if parsed.verdict == "not_found":
        weak_reason: WeakReason | None = None
        if basis == "abstract":
            weak_reason = "abstract_only"
        elif basis == "fulltext" and cross_language and not by_vector:
            weak_reason = "cross_language"
        return {
            "verdict": "not_found",
            "basis": basis,
            "quote": "",
            "explanation": explanation,
            "reason": None,
            "weak_reason": weak_reason,
            "proposed_verdict": None,
        }

    # Quoted verdicts: supported, partly_supported, contradicted.
    quote = " ".join(parsed.quote.split())
    passage_list = _normalize_passages(passages)
    named = (parsed.passage or "").strip().strip("[]").upper()
    ordered: list[tuple[str, str]] = []
    if named:
        ordered.extend(p for p in passage_list if p[0].upper() == named)
        ordered.extend(p for p in passage_list if p[0].upper() != named)
    else:
        ordered.extend(passage_list)

    found_in_passage = False
    if quote and quote_long_enough(quote):
        for _pid, text in ordered:
            if _quote_in_text(text, quote):
                found_in_passage = True
                break

    found_in_source = False
    if found_in_passage:
        src_text = _source_text(source, basis)
        if src_text:
            found_in_source = _quote_in_text(src_text, quote) or _quote_in_text(fence(src_text, empty=""), quote)

    if not (found_in_passage and found_in_source):
        return {
            "verdict": "cannot_check",
            "basis": basis,
            "quote": "",
            "explanation": explanation,
            "reason": "quote_not_found",
            "weak_reason": None,
            "proposed_verdict": parsed.verdict,
        }

    # Truncate stored quote ONLY after full verification.
    return {
        "verdict": parsed.verdict,
        "basis": basis,
        "quote": quote[:STORED_QUOTE_CHARS],
        "explanation": explanation,
        "reason": None,
        "weak_reason": None,
        "proposed_verdict": None,
    }


# ============================================================================================
# report building, ordering, Markdown and link-safe I/O
# ============================================================================================


def _item_group(item: SupportItem) -> int:
    if item.verdict == "contradicted":
        return 0
    if item.verdict == "not_found" and item.weak_reason is None:
        return 1
    if item.verdict == "partly_supported":
        return 2
    if item.verdict == "not_found" and item.weak_reason is not None:
        return 3
    if item.verdict == "cannot_check":
        return 4
    return 5  # supported


def item_sort_key(item: SupportItem) -> tuple[int, int]:
    """Order: contradicted, full-text not_found, partly_supported, weak not_found, cannot_check, supported."""
    m = re.fullmatch(r"S(\d+)", item.id)
    num = int(m.group(1)) if m else 0
    return (_item_group(item), num)


def build_report(
    paper_id: str,
    items: Sequence[SupportItem],
    *,
    job_id: str | None = None,
    created_at: str | None = None,
    prompt_ref: str | None = None,
    skipped: int = 0,
    calls: int = 0,
) -> CiteSupportReport:
    """Assemble and order a :class:`CiteSupportReport` from settled :class:`SupportItem`s."""
    ordered = sorted(items, key=item_sort_key)
    numbered = [item.model_copy(update={"id": f"S{i}"}) for i, item in enumerate(ordered, start=1)]
    counts = {v: sum(1 for item in numbered if item.verdict == v) for v in VERDICTS}
    weak = sum(1 for item in numbered if item.weak_reason is not None)
    lowered = sum(1 for item in numbered if item.reason == "quote_not_found")
    cached = sum(1 for item in numbered if item.cached)
    return CiteSupportReport(
        schema_version=CITE_SUPPORT_VERSION,
        paper_id=paper_id,
        job_id=job_id,
        created_at=created_at,
        prompt_ref=prompt_ref,
        counts=counts,
        weak=weak,
        lowered=lowered,
        pairs=len(numbered),
        skipped=skipped,
        calls=calls,
        cached=cached,
        items=numbered,
    )


def render_markdown(report: CiteSupportReport, language: str) -> str:
    """Render ``papers/<ID>/cite-support/report.md`` in ``language`` (all labels from catalogs;
    untrusted text neutralised through :func:`~orange_core.papers.review.md_text`)."""

    def s(key: str, **args: Any) -> str:
        return t(f"papers.cite_support.{key}", language, **args)

    md = rv.md_text
    lines: list[str] = [f"# {s('md.title', paper=report.paper_id)}", ""]
    lines += [f"> {s('md.notice')}", ""]
    counts = {v: int(report.counts.get(v, 0)) for v in VERDICTS}
    lines.append(
        s(
            "md.summary",
            pairs=report.pairs,
            contradicted=counts["contradicted"],
            not_found=counts["not_found"],
            partly_supported=counts["partly_supported"],
            cannot_check=counts["cannot_check"],
            supported=counts["supported"],
        )
    )
    if report.weak or report.lowered or report.skipped:
        lines.append(s("md.details", weak=report.weak, lowered=report.lowered, skipped=report.skipped))
    lines.append("")

    if not report.items:
        lines.append(s("md.empty"))
        return "\n".join(lines).rstrip() + "\n"

    groups: tuple[tuple[int, str], ...] = (
        (0, "md.group.contradicted"),
        (1, "md.group.not_found"),
        (2, "md.group.partly_supported"),
        (3, "md.group.weak_not_found"),
        (4, "md.group.cannot_check"),
        (5, "md.group.supported"),
    )
    ordered = sorted(report.items, key=item_sort_key)
    for group_id, heading_key in groups:
        bucket = [i for i in ordered if _item_group(i) == group_id]
        if not bucket:
            continue
        lines += [f"## {s(heading_key)} ({len(bucket)})", ""]
        for item in bucket:
            where = f"{item.file}:{item.line}"
            sec = f" · {md(item.section)}" if item.section else ""
            verdict_label = s(f"verdict.{item.verdict}")
            lines.append(f"### {item.id} · `@{item.citekey}` — {verdict_label}{sec}")
            if item.title:
                lines.append(f"- {s('md.work')}: {md(item.title)}")
            basis_text = s(f"basis.{item.basis}") if item.basis else s("basis.none")
            lines.append(f"- {s('md.location')}: `{where}` · {s('md.basis')}: {basis_text}")
            lines.append(f"- {s('md.sentence')}: {md(item.sentence)}")
            if item.quote:
                lines.append(f"> {md(item.quote)}")
            if item.explanation:
                lines.append(f"- {s('md.explanation')}: {md(item.explanation)}")
            if item.weak_reason:
                lines.append(f"- {s('md.weak_note')}: {s(f'weak.{item.weak_reason}')}")
            if item.reason:
                reason_text = s(f"reason.{item.reason}")
                if item.proposed_verdict in QUOTED_VERDICTS:
                    proposed_label = s(f"verdict.{item.proposed_verdict}")
                    lines.append(f"- {s('md.lowered', reason=reason_text, proposed=proposed_label)}")
                else:
                    lines.append(f"- {s('md.reason')}: {reason_text}")
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def read_report(papers: PaperService, paper: Paper) -> CiteSupportReport | None:
    """Link-safe read of ``papers/<ID>/cite-support/report.json`` (``None`` if missing or invalid)."""
    folder = papers.paper_dir(paper)
    cs_dir = folder / CITE_SUPPORT_DIR
    try:
        paper_files.check_folder(folder, cs_dir, paper=paper.id)
        text = paper_files.read_text(folder, cs_dir / REPORT_JSON, paper=paper.id)
        return CiteSupportReport.model_validate(json.loads(text))
    except (OSError, UnicodeDecodeError, ValueError, PaperFileLink):
        return None


def read_report_markdown(papers: PaperService, paper: Paper) -> str | None:
    """Link-safe read of ``papers/<ID>/cite-support/report.md`` (``None`` if missing or linked)."""
    folder = papers.paper_dir(paper)
    cs_dir = folder / CITE_SUPPORT_DIR
    try:
        paper_files.check_folder(folder, cs_dir, paper=paper.id)
        return paper_files.read_text(folder, cs_dir / REPORT_MD, paper=paper.id)
    except (OSError, UnicodeDecodeError, PaperFileLink):
        return None


def write_report_files(
    papers: PaperService,
    paper: Paper,
    report: CiteSupportReport,
    language: str,
) -> dict[str, str]:
    """Write ``report.json`` and ``report.md`` under ``papers/<ID>/cite-support/`` (link-safe).

    Returns ``{"path", "md_path", "sha256", "markdown"}``.
    """
    folder = papers.paper_dir(paper)
    cs_dir = folder / CITE_SUPPORT_DIR
    paper_files.check_folder(folder, cs_dir, paper=paper.id)
    md_path = cs_dir / REPORT_MD
    json_path = cs_dir / REPORT_JSON
    paper_files.check_file(folder, md_path, paper=paper.id)
    paper_files.check_file(folder, json_path, paper=paper.id)
    json_text = json.dumps(report.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n"
    markdown = render_markdown(report, language)
    paper_files.write_text(folder, md_path, markdown, paper=paper.id)
    paper_files.write_text(folder, json_path, json_text, paper=paper.id)
    return {
        "path": f"{paper.dir}/{CITE_SUPPORT_DIR}/{REPORT_JSON}",
        "md_path": f"{paper.dir}/{CITE_SUPPORT_DIR}/{REPORT_MD}",
        "sha256": hashlib.sha256(json_text.encode("utf-8")).hexdigest(),
        "markdown": markdown,
    }
