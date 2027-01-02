"""Deterministic part of the review stage (plan §5.12, D11b; ``docs/dev/WRITING.md`` part 3).

* :func:`settle_items` — a reviewer's items after Orange's checks. Every reference of ``evidence`` must
  resolve (:func:`resolve_ref`: a value key of the paper, a run behind one, a cited key, a claim of the
  outline, a rigor item, lines of the visible text) and the ``quote`` must occur in the visible text
  (:class:`QuoteIndex`). An item with resolvable evidence but a quote that is not in the text loses
  one severity level (``quote_not_found``); an item whose only support is a quote found in the text
  becomes ``minor`` (``quote_only``; its line is added as evidence); an item with neither is dropped.
  Reviewers never edit the paper: their items are data.
* :func:`check_items` — Orange's own findings (``origin: check``): a reviewer whose call failed (the round
  is no complete self-check; with the review panel also an area chair whose call failed), hidden text in the PDF, citations that are unverified / retracted / of
  unknown retraction status / still a ``\\todo``, ``[?]`` and ``??`` left by the last build, numbers that
  are not ledger values, hand-typed ``\\orangeraw`` numbers, runs with partial provenance, an AI-use
  statement that is not visible in the PDF.
* :func:`personal_lines` — the lines of the visible text that carry an author's name, e-mail, ORCID or
  affiliation: they are replaced by :data:`AUTHOR_BLOCK` before any text goes to a model.
* the review files of one round (``papers/<ID>/reviews/round-<N>/``): ``review.json``
  (:class:`~orange_core.papers.review_schemas.ReviewRound`), ``review.md``, ``visible-text.txt`` (what
  the reviewers read, with the line numbers of the evidence), ``hidden-text.json`` (what was stripped),
  and after a revision ``response.json`` / ``response.md`` (each item mapped to its change). They are
  read and written through :mod:`~orange_core.papers.files` only: a ``reviews/`` or ``round-<N>/``
  that is a link, or a file of a round that is one, is never followed (:func:`round_folder`).

Every file and heading calls the review a pre-submission self-check (投稿前自查).
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from orange_core.i18n import t
from orange_core.papers import files as paper_files
from orange_core.papers.errors import PaperFileLink
from orange_core.papers.review_schemas import (
    SEVERITIES,
    ItemResponse,
    ReviewItem,
    ReviewItemDraft,
    ReviewRound,
    RigorVerdict,
    RigorVerdictDraft,
)
from orange_core.papers.visible import FIGURE_REASONS, blocking_pieces

__all__ = [
    "AUTHOR_BLOCK",
    "HIDDEN_FILE",
    "PARTIAL_FILE",
    "RESPONSE_FILE",
    "RESPONSE_MD",
    "REVIEWS_DIR",
    "ROUND_FILE",
    "ROUND_MD",
    "TEXT_FILE",
    "EvidenceContext",
    "QuoteIndex",
    "check_items",
    "downgrade",
    "list_rounds",
    "md_text",
    "open_blockers",
    "personal_lines",
    "read_round",
    "read_round_text",
    "redact_personal",
    "render_response_md",
    "render_review_md",
    "resolve_ref",
    "reviewer_label",
    "round_dir",
    "round_folder",
    "round_has",
    "settle_checklist",
    "settle_items",
    "settle_responses",
    "severity_counts",
    "squash_quote",
]

REVIEWS_DIR = "reviews"
ROUND_FILE = "review.json"
ROUND_MD = "review.md"
TEXT_FILE = "visible-text.txt"
HIDDEN_FILE = "hidden-text.json"
RESPONSE_FILE = "response.json"
RESPONSE_MD = "response.md"
#: The revisions of a round an interrupted job already made (removed once ``response.json`` is written).
PARTIAL_FILE = "response.partial.json"
#: What the reviewers read instead of a line with an author's personal data.
AUTHOR_BLOCK = "[author block removed]"
#: A quote shorter than this (characters without white space) proves nothing.
MIN_QUOTE_CHARS = 6
_REF_RE = re.compile(r"^(ledger|run|cite|claim|rigor|line|src):\s*(\S.*)$")
_LINE_RE = re.compile(r"^(\d+)(?:\s*[-–]\s*(\d+))?$")
#: The key of a panel reviewer in ``ReviewRound.reviewers``.
_PANEL_MEMBER_RE = re.compile(r"^methods_(\d+)$")
_PREFIX = {"methods": "M", "citations": "C", "check": "K"}
_TYPOGRAPHIC = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"', "–": "-", "—": "-", "−": "-", "‐": "-"})


def round_dir(paper_dir: Path, round_no: int) -> Path:
    return paper_dir / REVIEWS_DIR / f"round-{round_no}"


def round_folder(paper_dir: Path, round_no: int, *, paper: str | None = None) -> Path:
    """:func:`round_dir`, checked: ``reviews/`` and ``round-<N>/`` are folders Orange makes, so one that
    is a link (wherever it points) or lies outside the paper folder is refused
    (:class:`~orange_core.papers.errors.PaperFileLink`, ``papers.file_link``) — nothing is read from it
    or written into it. A missing folder is no refusal."""
    folder = round_dir(paper_dir, round_no)
    paper_files.check_folder(paper_dir, folder, paper=paper)
    return folder


def downgrade(severity: str) -> str:
    """One level lower (``blocker`` → ``major`` → ``minor``; ``minor`` stays)."""
    index = SEVERITIES.index(severity) if severity in SEVERITIES else len(SEVERITIES) - 1
    return SEVERITIES[min(index + 1, len(SEVERITIES) - 1)]


# ============================================================================================
# quotes
# ============================================================================================


def _norm(text: str) -> str:
    return unicodedata.normalize("NFKC", text).translate(_TYPOGRAPHIC).casefold()


def squash_quote(quote: str) -> str:
    """A quote as it is compared: no white space, case, ligature or typographic difference."""
    return "".join(_norm(quote).split()).strip("\"'.…")


class QuoteIndex:
    """Finds a quote in the visible text regardless of white space, line breaks, end-of-line
    hyphenation, ligatures, typographic quotes and case; answers the (1-based) line it starts on.

    A hyphen at a line end before a letter is either a hyphenation (``improve-`` / ``ment``) or the real
    hyphen of a compound broken there (``state-of-the-`` / ``art``): the text is indexed both ways, and
    as a last resort with every hyphen removed from both the text and the quote."""

    def __init__(self, lines: Sequence[str]) -> None:
        norms = ["".join(_norm(line).split()) for line in lines]
        self._variants: list[tuple[str, list[int]]] = []
        for hyphenation in (True, False):
            chars: list[str] = []
            owner: list[int] = []
            for number, norm in enumerate(norms, start=1):
                if hyphenation and norm.endswith("-") and number < len(norms) and norms[number][:1].isalpha():
                    norm = norm[:-1]  # a word hyphenated at the line end
                chars.append(norm)
                owner.extend([number] * len(norm))
            self._variants.append(("".join(chars), owner))
        kept, kept_owner = self._variants[1]
        bare = [i for i, ch in enumerate(kept) if ch != "-"]
        self._bare = ("".join(kept[i] for i in bare), [kept_owner[i] for i in bare])
        self.text, self.owner = self._variants[0]
        self.lines = len(lines)

    def find(self, quote: str, *, allow_bare: bool = True) -> int | None:
        needle = squash_quote(quote)
        if len(needle) < MIN_QUOTE_CHARS:
            return None
        for text, owner in self._variants:
            at = text.find(needle)
            if at >= 0:
                return owner[at]
        if not allow_bare:
            return None
        bare = needle.replace("-", "")
        text, owner = self._bare
        at = text.find(bare) if len(bare) >= MIN_QUOTE_CHARS else -1
        return owner[at] if at >= 0 else None


# An accent that TeX sets as a character of its own (``J¨org`` in the text of a PDF with OT1 fonts), and letters that
# Unicode does not take apart (Øystein, Łukasz).
_LOOSE = {ord(c): None for c in "`´¨ˆ˜¯˘˙¸˚ˇ"} | dict(zip(map(ord, "ıøØłŁđĐ"), "ioolldd", strict=True)) | {ord(c): "ae" for c in "æÆ"}


def fold(text: str) -> str:
    """Without case, accents, ligatures and typographic forms."""
    bare = unicodedata.normalize("NFD", _norm(text.translate(_LOOSE)))
    return unicodedata.normalize("NFC", "".join(c for c in bare if unicodedata.category(c) != "Mn"))


#: A line break, also in a paper whose lines are numbered (the number stands at the end of the line, without a space, or
#: before the next one): "Jörg12 / 13 Müller", but not the rows "Li 76 / Na 102" of a table.
_BREAK = r"(?:(?<! )\d{1,4})?\n+(?:\d{1,4}\n* ?)?"


def _token_pattern(token: str) -> re.Pattern[str] | None:
    """Its letters and digits, with what may stand between them in a PDF. In a name: a space, a line break, the punctuation
    that the token has there and the mark of a footnote; no other punctuation, because "Yutong Lin, Yue Cao" does not name
    Lin Yue. In what no ordinary text resembles (an address, an ORCID, anything with a digit): any punctuation and digits.
    Letters beside it make it another word, except beside an e-mail address in a tightly set line."""
    folded = fold(token)
    words = re.findall(r"[^\W_]+", folded)
    size = sum(map(len, words))
    if size < 2:
        return None
    gaps = re.split(r"[^\W_]+", folded)[1:]
    address = "@" in folded
    unlike_text = address or any(c.isdigit() for c in folded)
    pattern, last = "", ""
    for word, gap in zip(words, ["", *gaps], strict=False):
        for n, char in enumerate(word):
            if last and unlike_text:
                digits = "" if char.isdigit() or last.isdigit() else r"\d"
                pattern += rf"[\s{digits}-]*" if n else rf"[\W_{digits}]*"
            elif last:
                pattern += rf" ?(?:-?{_BREAK})?" if n else rf"[ *∗†‡§¶{re.escape(''.join(gap.split()))}]*(?:{_BREAK})?"
            pattern += re.escape(char)
            last = char
    head = "" if address or not words[0][0].isascii() else r"(?<!\d)" if words[0][0].isdigit() else r"(?<![a-z])"
    free = unlike_text and size >= 8
    tail = "" if free or not last.isascii() else r"(?!\d)" if last.isdigit() else r"(?![a-z])"
    return re.compile(head + pattern + tail)


def personal_lines(lines: Sequence[str], tokens: Iterable[str]) -> set[int]:
    """The (0-based) indexes of ``lines`` that carry one of ``tokens`` (an author's name, e-mail, ORCID or
    affiliation from paper.toml), also when a token is broken across lines or hyphenated at a line end.
    Case, accents, ligatures and typographic characters do not matter, nor what stands between its letters (:func:`_token_pattern`)."""
    patterns = [pattern for token in tokens if (pattern := _token_pattern(str(token or ""))) is not None]
    if not patterns:
        return set()
    norms = [" ".join(fold(line).split()) + "\n" for line in lines]
    owner = [i for i, norm in enumerate(norms) for _ in norm]
    text = "".join(norms)
    return {i for pattern in patterns for m in pattern.finditer(text) for i in owner[m.start() : m.end()]}


def redact_personal(text: str, tokens: Iterable[str]) -> str:
    """``text`` with every line that carries one of ``tokens`` (:func:`personal_lines`) replaced by
    :data:`AUTHOR_BLOCK`: for every prompt block built from the paper's sources (citing sentences,
    claims, ledger names, the items, the title)."""
    tokens = [x for x in tokens if x and str(x).strip()]
    if not tokens or not text:
        return text
    lines = text.split("\n")
    hits = personal_lines(lines, tokens)
    if not hits:
        return text
    return "\n".join(AUTHOR_BLOCK if i in hits else line for i, line in enumerate(lines))


# ============================================================================================
# evidence
# ============================================================================================


@dataclass
class EvidenceContext:
    """What an item's evidence may refer to (from the round's inputs)."""

    sections: Sequence[str] = ()
    value_keys: set[str] = field(default_factory=set)
    runs: set[str] = field(default_factory=set)
    citekeys: set[str] = field(default_factory=set)
    claims: set[str] = field(default_factory=set)
    rigor: set[str] = field(default_factory=set)
    quotes: QuoteIndex = field(default_factory=lambda: QuoteIndex([]))


def resolve_ref(raw: str, ctx: EvidenceContext) -> str | None:
    """The normalized reference (``ledger:<key>``, ``run:R0003``, ``cite:<key>``, ``claim:C1``,
    ``rigor:<item>``, ``line:<n>`` / ``line:<n>-<m>``) when it resolves, else ``None``. Accepts the
    spellings reviewers use: ``\\ov{key}``, ``[@key]``, ``L12``, ``lines 3-5``."""
    text = " ".join(str(raw).split())[:200]
    m = re.fullmatch(r"\\ovn?\{([A-Za-z0-9.-]+)\}", text)
    if m:
        text = f"ledger:{m.group(1)}"
    m = re.fullmatch(r"\[@([^\]\s;,]+)\]", text)
    if m:
        text = f"cite:{m.group(1)}"
    m = re.fullmatch(r"(?i)(?:L|lines?\s*)(\d+(?:\s*[-–]\s*\d+)?)", text)
    if m:
        text = f"line:{m.group(1)}"
    m = _REF_RE.match(text)
    if m is None:
        return None
    kind, value = m.group(1), m.group(2).strip().removeprefix("@")
    if kind == "ledger" and value in ctx.value_keys:
        return f"ledger:{value}"
    if kind == "run" and value.upper() in ctx.runs:
        return f"run:{value.upper()}"
    if kind == "cite" and value in ctx.citekeys:
        return f"cite:{value}"
    if kind == "claim" and value.upper() in ctx.claims:
        return f"claim:{value.upper()}"
    if kind == "rigor" and value in ctx.rigor:
        return f"rigor:{value}"
    if kind == "line":
        lm = _LINE_RE.match(value.removeprefix("L"))
        if lm is None:
            return None
        lo = int(lm.group(1))
        hi = int(lm.group(2) or lo)
        if 1 <= lo <= hi <= ctx.quotes.lines and hi - lo <= 200:
            return f"line:{lo}" if lo == hi else f"line:{lo}-{hi}"
    return None


def settle_items(
    origin: str, drafts: Iterable[ReviewItemDraft | Mapping[str, Any]], ctx: EvidenceContext
) -> tuple[list[ReviewItem], list[dict[str, Any]]]:
    """A reviewer's items after Orange's checks (module docstring): ``(kept items, dropped items)``.
    Ids are reassigned (``M1`` …, ``C1`` …); the reviewer's own id is kept as ``reviewer_id``."""
    prefix = _PREFIX[origin]
    kept: list[ReviewItem] = []
    dropped: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    sections = set(ctx.sections)
    for raw in drafts:
        draft = raw if isinstance(raw, ReviewItemDraft) else ReviewItemDraft.model_validate(raw)
        issue = " ".join(draft.issue.split())
        quote = " ".join(draft.quote.split())
        dedupe = (quote.casefold(), issue.casefold())
        if dedupe in seen:
            continue
        seen.add(dedupe)
        evidence: list[str] = []
        rejected: list[str] = []
        for ref in draft.evidence:
            norm = resolve_ref(ref, ctx)
            if norm is None:
                rejected.append(" ".join(str(ref).split())[:120])
            elif norm not in evidence:
                evidence.append(norm)
        line = ctx.quotes.find(quote) if quote else None
        severity: str = draft.severity
        reason: str | None = None
        if not evidence and line is None:
            dropped.append(
                {"reviewer_id": draft.id, "severity": draft.severity, "issue": issue[:300], "quote": quote[:200],
                 "rejected_evidence": rejected, "reason": "no_evidence"}
            )  # fmt: skip
            continue
        if not evidence:
            if severity != "minor":
                severity, reason = "minor", "quote_only"
        elif line is None:
            lowered = downgrade(severity)
            if lowered != severity:
                severity, reason = lowered, "quote_not_found"
        if line is not None and not any(e == f"line:{line}" or e.startswith(f"line:{line}-") for e in evidence):
            evidence.append(f"line:{line}")
        kept.append(
            ReviewItem(
                id=f"{prefix}{len(kept) + 1}",
                origin=origin,  # type: ignore[arg-type]
                severity=severity,  # type: ignore[arg-type]
                proposed_severity=draft.severity if reason else None,
                downgraded=reason,
                section=draft.section if draft.section in sections else None,
                quote=quote,
                quote_found=line is not None,
                issue=issue,
                evidence=evidence,
                rejected_evidence=rejected,
                required_change=" ".join(draft.required_change.split()),
                reviewer_id=draft.id,
            )
        )
    return kept, dropped


def settle_checklist(
    drafts: Iterable[RigorVerdictDraft | Mapping[str, Any]], ctx: EvidenceContext
) -> list[RigorVerdict]:
    """The rigor checklist of the methods reviewer: unknown items are left out; a ``fail`` without
    resolvable evidence is recorded as ``unclear``."""
    out: dict[str, RigorVerdict] = {}
    for raw in drafts:
        draft = raw if isinstance(raw, RigorVerdictDraft) else RigorVerdictDraft.model_validate(raw)
        if draft.item not in ctx.rigor or draft.item in out:
            continue
        evidence = [r for r in (resolve_ref(e, ctx) for e in draft.evidence) if r is not None]
        verdict, lowered = draft.verdict, False
        if verdict == "fail" and not evidence:
            verdict, lowered = "unclear", True
        out[draft.item] = RigorVerdict(
            item=draft.item, verdict=verdict, evidence=evidence, note=" ".join(draft.note.split()), downgraded=lowered
        )
    return [out[i] for i in sorted(out)]


def open_blockers(items: Iterable[ReviewItem | Mapping[str, Any]]) -> list[str]:
    out = []
    for item in items:
        data = item.model_dump() if isinstance(item, ReviewItem) else dict(item)
        if data.get("severity") == "blocker":
            out.append(str(data.get("id")))
    return out


def settle_responses(
    items: Sequence[ReviewItem], responses: Iterable[ItemResponse | Mapping[str, Any]], *, changed: bool
) -> list[dict[str, Any]]:
    """One response per item of a section: what the reviser said, corrected by what happened — an
    unknown item id is ignored, an item without a response is ``not_addressed``, and ``changed`` is
    ``not_addressed`` when the section text did not change at all (or was not saved)."""
    given: dict[str, ItemResponse] = {}
    for raw in responses:
        resp = raw if isinstance(raw, ItemResponse) else ItemResponse.model_validate(raw)
        key = resp.item_id.strip().upper()
        if key not in given:
            given[key] = resp
    out = []
    for item in items:
        resp = given.get(item.id.upper())
        if resp is None:
            out.append({"item_id": item.id, "action": "not_addressed", "change": "", "reason": ""})
            continue
        action = resp.action
        if action == "changed" and not changed:
            action = "not_addressed"
        out.append(
            {"item_id": item.id, "action": action, "change": " ".join(resp.change.split())[:800],
             "reason": " ".join(resp.reason.split())[:800]}
        )  # fmt: skip
    return out


# ============================================================================================
# Orange's own checks
# ============================================================================================


def _check(code: str, severity: str, *, evidence: Sequence[str] = (), section: str | None = None,
           quote: str = "", **args: Any) -> dict[str, Any]:  # fmt: skip
    return {"code": code, "severity": severity, "evidence": list(evidence), "section": section, "quote": quote,
            "args": {k: v for k, v in args.items() if isinstance(v, str | int | float)}}  # fmt: skip


def check_items(
    inputs: Mapping[str, Any],
    *,
    language: str,
    external: bool = False,
    failed: Sequence[Mapping[str, Any]] = (),
) -> list[ReviewItem]:
    """Orange's deterministic findings for one round (``inputs``: the round's input step, see
    :mod:`orange_core.papers.reviewing`); ``issue`` / ``required_change`` are written in ``language``
    (catalog ``papers.review.check.<code>`` / ``.fix``). ``failed``: the reviewers whose call failed
    (``{role, error}``): each is a blocker, a round without it is no complete self-check (a panel
    reviewer's role is ``methods_<n>``, the area chair's ``area_chair``). ``external``:
    someone else's manuscript (the wording of ``hidden_text``, ``undecodable_text`` and ``reviewer_failed``
    differs)."""
    found: list[dict[str, Any]] = []
    suffix = "_external" if external else ""
    for f in failed:
        role, error = str(f.get("role") or "-"), str(f.get("error") or "unknown")
        if role == "area_chair":
            found.append(_check("area_chair_failed", "blocker", error=error))
            continue
        member = _PANEL_MEMBER_RE.match(role)
        found.append(_check("reviewer_failed" + suffix, "blocker", reviewer="panel" if member else role,
                            number=int(member.group(1)) if member else 0, error=error))  # fmt: skip
    hidden = inputs.get("hidden") or {}
    by_reason = {str(k): int(v) for k, v in (hidden.get("pieces") or {}).items()}
    pieces = blocking_pieces(by_reason)
    figure = sum(n for reason, n in by_reason.items() if reason in FIGURE_REASONS)
    characters = int(sum((hidden.get("characters") or {}).values()))
    pages = ", ".join(str(p) for p in hidden.get("pages_affected") or [])
    if pieces:
        reasons = ", ".join(sorted(r for r in by_reason if r not in FIGURE_REASONS))
        found.append(_check("hidden_text" + suffix, "blocker", count=pieces, pages=pages or "-", reasons=reasons))
    if figure:  # text a trimmed figure cuts off: in the PDF, but no sign of hiding on purpose
        found.append(_check("clipped_figure", "minor", count=figure, pages=pages or "-"))
    if characters:
        found.append(_check("invisible_characters", "minor", count=characters))
    undecodable = [f for f in hidden.get("undecodable") or [] if isinstance(f, Mapping)]
    glyphs = sum(int(f.get("glyphs") or 0) for f in undecodable)
    if glyphs:  # text Orange could not decode: the reviewers saw U+FFFD there (no blocker)
        fonts = ", ".join(sorted({str(f.get("font") or "?") for f in undecodable}))
        where = sorted({int(p) for f in undecodable for p in f.get("pages") or [] if str(p).isdigit()})
        found.append(_check("undecodable_text" + suffix, "minor", count=glyphs, fonts=fonts,
                            pages=", ".join(str(p) for p in where) or "-"))  # fmt: skip
    for c in inputs.get("citation_findings") or []:
        code = str(c.get("code"))
        src = f"src:{c.get('file')}:{c.get('line')}"
        key = str(c.get("citekey") or "")
        evidence = [src] + ([f"cite:{key}"] if key and key in set(inputs.get("citekeys") or []) else [])
        if code in ("unknown_citekey", "unverified_citekey", "retracted_citekey"):
            found.append(_check(code, "blocker", evidence=evidence, section=c.get("section"), citekey=key))
        elif code == "expression_of_concern":
            found.append(_check(code, "major", evidence=evidence, section=c.get("section"), citekey=key))
        elif code == "retraction_unknown":
            found.append(_check(code, "minor", evidence=evidence, section=c.get("section"), citekey=key))
        elif code == "todo":
            found.append(_check("todo_left", "major", evidence=[src], section=c.get("section")))
    build = inputs.get("build") or {}
    if build.get("undefined_citations"):
        found.append(_check("undefined_citations", "major", count=int(build["undefined_citations"])))
    if build.get("undefined_references"):
        found.append(_check("undefined_references", "major", count=int(build["undefined_references"])))
    lint = inputs.get("lint") or {}
    unsourced = list(lint.get("findings") or [])
    if unsourced:
        refs = [f"src:{f.get('file')}:{f.get('line')}" for f in unsourced[:10]]
        found.append(_check("unsourced_numbers", "major", evidence=refs, count=len(unsourced)))
    for raw in (lint.get("raw") or [])[:20]:
        found.append(
            _check("raw_number", "minor", evidence=[f"src:{raw.get('file')}:{raw.get('line')}"],
                   section=raw.get("section"), number=str(raw.get("text") or ""))
        )  # fmt: skip
    for run in inputs.get("runs") or []:
        if run.get("provenance") == "partial":
            found.append(
                _check("run_provenance_partial", "minor", evidence=[f"run:{run.get('id')}"], run=str(run.get("id")),
                       missing=", ".join(run.get("missing_provenance") or []) or "-")
            )  # fmt: skip
    disclosure = inputs.get("disclosure") or {}
    if disclosure.get("expected_in_pdf") and not disclosure.get("visible"):
        found.append(_check("disclosure_not_visible", "blocker"))
    cite_support = [x for x in inputs.get("cite_support") or [] if isinstance(x, Mapping)]
    not_found_by_key: dict[str, list[Mapping[str, Any]]] = {}
    for sv in cite_support:
        verdict = sv.get("verdict")
        key = str(sv.get("citekey") or "")
        if verdict == "contradicted":
            code = (
                "cite_support_contradicted_abstract"
                if sv.get("basis") == "abstract"
                else "cite_support_contradicted"
            )
            src = f"src:{sv.get('file')}:{sv.get('line')}"
            evidence = [src] + ([f"cite:{key}"] if key else [])
            passage = str(sv.get("quote") or "")
            found.append(
                _check(
                    code,
                    "major",
                    evidence=evidence,
                    section=sv.get("section"),
                    citekey=key,
                    passage=passage,
                )
            )
        elif verdict == "not_found" and sv.get("basis") == "fulltext" and not sv.get("weak_reason"):
            if key:
                not_found_by_key.setdefault(key, []).append(sv)
    for key, group in not_found_by_key.items():
        refs = [f"src:{it.get('file')}:{it.get('line')}" for it in group[:10]]
        sections = {it.get("section") for it in group}
        sec = next(iter(sections)) if len(sections) == 1 else None
        found.append(
            _check("cite_support_not_found", "minor", evidence=refs, section=sec, citekey=key, count=len(group))
        )
    out: list[ReviewItem] = []
    for k, item in enumerate(found, start=1):
        args = dict(item["args"])
        out.append(
            ReviewItem(
                id=f"K{k}",
                origin="check",
                severity=item["severity"],
                section=item.get("section"),
                quote=item.get("quote") or "",
                issue=t(f"papers.review.check.{item['code']}", language, **args),
                evidence=list(item["evidence"]),
                required_change=t(f"papers.review.check.{item['code']}.fix", language, **args),
                code=item["code"],
                args=args,
            )
        )
    return out


# ============================================================================================
# files
# ============================================================================================


def list_rounds(paper_dir: Path) -> list[int]:
    """Round numbers with a ``review.json`` (ascending). A ``reviews/`` that is a link (or lies outside
    the paper folder) has no rounds; a ``round-<N>/`` or ``review.json`` that is a link is no round."""
    root = paper_dir / REVIEWS_DIR
    try:
        paper_files.check_folder(paper_dir, root)
    except PaperFileLink:
        return []
    if not root.is_dir():
        return []
    out = []
    for child in root.iterdir():
        m = re.fullmatch(r"round-(\d+)", child.name)
        if m and not child.is_symlink() and round_has(paper_dir, int(m.group(1)), ROUND_FILE):
            out.append(int(m.group(1)))
    return sorted(out)


def read_round_text(paper_dir: Path, round_no: int, name: str) -> str | None:
    """The text of the file ``name`` of a round; ``None`` when it is missing, not UTF-8, or a link —
    or in a ``reviews/`` / ``round-<N>/`` that is one (:func:`round_folder`): a link is never followed."""
    try:
        return paper_files.read_text(paper_dir, round_folder(paper_dir, round_no) / name)
    except (OSError, UnicodeDecodeError, PaperFileLink):
        return None


def round_has(paper_dir: Path, round_no: int, name: str) -> bool:
    """Whether the round has the regular file ``name`` (a link, or a file in a linked folder, is none)."""
    try:
        path = round_folder(paper_dir, round_no) / name
        paper_files.check_file(paper_dir, path)
    except PaperFileLink:
        return False
    return path.is_file()


def read_round(paper_dir: Path, round_no: int) -> ReviewRound | None:
    """``review.json`` of a round; ``None`` when it is missing, invalid or a link
    (:func:`read_round_text`)."""
    text = read_round_text(paper_dir, round_no, ROUND_FILE)
    if text is None:
        return None
    try:
        return ReviewRound.model_validate(json.loads(text))
    except ValueError:
        return None


_MD_SPECIAL = str.maketrans({c: "\\" + c for c in "\\`*_[]()!|#~"})


def md_text(text: Any) -> str:
    """Untrusted text (reviewer or model output) for Markdown: one line, no HTML, no link, image,
    code span, emphasis or table syntax, no block structure at the line start. A previewer that opens
    the file fetches nothing and shows the text as written."""
    value = " ".join(str(text or "").split())
    value = value.translate(_MD_SPECIAL).replace("<", "&lt;").replace(">", "&gt;")
    if re.match(r"[-+=>]|\d+[.)]", value):
        value = "\\" + value
    return value


_md = md_text


def _code(text: Any) -> str:
    """A reference Orange resolved (``ledger:…``, ``line:12``) as a code span (no backtick inside)."""
    value = " ".join(str(text or "").split()).replace("`", "'")
    return f"`{value}`"


def reviewer_label(key: str, locale: str) -> str:
    """The name of a reviewer key of ``ReviewRound.reviewers`` (``methods``, ``citations``,
    ``methods_<n>``, ``area_chair``)."""
    member = _PANEL_MEMBER_RE.match(key)
    if member:
        return t("papers.review.md.reviewer.panel", locale, number=int(member.group(1)))
    return t(f"papers.review.md.reviewer.{key}", locale)


def _panel_item_lines(item: ReviewItem, locale: str) -> list[str]:
    """What the panel adds to an item in ``review.md``: who raised it, how its severity came about, the
    other reviewers' wording and what the area chair said."""

    def r(key: str, **args: Any) -> str:
        return t(f"papers.review.md.{key}", locale, **args)

    def who(number: int) -> str:
        return reviewer_label(f"methods_{number}", locale)

    if not item.raised:
        return []
    given = [r("panel.raised_one", reviewer=who(x.reviewer), severity=r("severity." + x.severity)) for x in item.raised]
    sep = r("panel.list_sep")
    lines = [f"- {r('panel.raised_by')}: {sep.join(given)}"]
    if len({x.severity for x in item.raised}) > 1:
        lines.append(f"- {r('panel.severity_explained', severity=r('severity.' + item.severity))}")
    for other in item.raised[1:]:
        lines.append(
            f"- {r('panel.wrote', reviewer=who(other.reviewer))}: {_md(other.issue)} "
            f"({r('required_change')}: {_md(other.required_change)})"
        )
    if item.agreement:
        lines.append(f"- {r('panel.agreement')}: {_md(item.agreement)}")
    if item.carried_from:
        lines.append(f"- {r('panel.carried', round=item.carried_from)}")
    reason = _md(item.ac_reason) or "-"
    if item.ac == "disputed":
        lines.append(f"- **{r('panel.disputed')}**: {reason}")
    elif item.ac == "overruled":
        lines.append(f"- {r('panel.overruled.' + str(item.ac_rule), reason=reason)}")
    elif item.ac == "not_covered":
        lines.append(f"- {r('panel.not_covered')}")
    return lines


def render_review_md(rnd: ReviewRound, locale: str, *, title: str = "") -> str:
    """``review.md`` of a round in ``locale`` (the workspace's agent language)."""

    def r(key: str, **args: Any) -> str:
        return t(f"papers.review.md.{key}", locale, **args)

    if rnd.external:
        lines = [f"# {r('title_external', file=_md(title) or '-')}", ""]
        lines += [f"> {r('external_notice')}", ""]
    else:
        lines = [f"# {r('title', round=rnd.round, paper=rnd.paper_id)}", ""]
        lines += [f"> {r('self_check_notice')}", ""]
        if title:
            lines += [f"**{_md(title)}**", ""]
    by = severity_counts(rnd.items)
    lines.append(r("counts", blockers=by["blocker"], majors=by["major"], minors=by["minor"]))
    lines.append("")
    stats = rnd.stats or {}
    if stats.get("dropped") or stats.get("downgraded"):
        lines.append(r("settled", dropped=int(stats.get("dropped") or 0), downgraded=int(stats.get("downgraded") or 0)))
        lines.append("")
    hidden = rnd.hidden_text or {}
    pieces = int(sum((hidden.get("pieces") or {}).values()))
    chars = int(sum((hidden.get("characters") or {}).values()))
    lines.append(r("hidden", pieces=pieces, characters=chars))
    lines.append("")
    undecodable = [f for f in hidden.get("undecodable") or [] if isinstance(f, dict)]
    glyphs = sum(int(f.get("glyphs") or 0) for f in undecodable)
    if glyphs:
        fonts = ", ".join(sorted({str(f.get("font") or "?") for f in undecodable}))
        lines += [r("undecodable", count=glyphs, fonts=_md(fonts)), ""]
    roles = ("methods", "citations")
    level = "##"
    if rnd.panel:
        lines += [r("panel.intro", count=rnd.panel), "", f"## {r('panel.reviewers')}", ""]
        roles, level = tuple(rnd.reviewers), "###"
    for role in roles:
        info = rnd.reviewers.get(role) or {}
        if not info:
            continue
        status = r(f"reviewer_{info.get('status', 'ok')}")
        lines.append(f"{level} {reviewer_label(role, locale)} — {status}")
        if info.get("model"):
            lines.append(f"*{_md(info.get('model'))}*")
        if info.get("summary") and role != "area_chair":
            lines += ["", _md(info.get("summary"))]
        lines.append("")
    assessment = (rnd.reviewers.get("area_chair") or {}).get("summary")
    if rnd.panel and assessment:
        lines += [f"## {r('panel.assessment')}", "", _md(assessment), ""]
    for severity in ("blocker", "major", "minor"):
        items = [i for i in rnd.items if i.severity == severity]
        if not items:
            continue
        lines += [f"## {r('severity.' + severity)} ({len(items)})", ""]
        for item in items:
            where = f" · {_md(item.section)}" if item.section else ""
            lines.append(f"### {item.id} ({r('origin.' + item.origin)}){where}")
            if item.quote:
                lines.append(f"> {_md(item.quote)}")
            lines.append(f"- {r('issue')}: {_md(item.issue)}")
            lines.append(f"- {r('required_change')}: {_md(item.required_change)}")
            if item.evidence:
                lines.append(f"- {r('evidence')}: " + ", ".join(_code(e) for e in item.evidence))
            if item.downgraded:
                lines.append(
                    f"- {r('downgraded.' + item.downgraded, proposed=r('severity.' + (item.proposed_severity or 'minor')))}"
                )
            lines += _panel_item_lines(item, locale)
            lines.append("")
    if rnd.set_aside:
        lines += [f"## {r('panel.set_aside')} ({len(rnd.set_aside)})", ""]
        for item in rnd.set_aside:
            where = f" · {_md(item.section)}" if item.section else ""
            lines.append(f"### {item.id} ({r('severity.' + item.severity)}){where}")
            if item.quote:
                lines.append(f"> {_md(item.quote)}")
            lines.append(f"- {r('issue')}: {_md(item.issue)}")
            lines.append(f"- {r('required_change')}: {_md(item.required_change)}")
            lines.append(f"- {r('panel.set_aside_reason')}: {_md(item.ac_reason)}")
            lines += _panel_item_lines(item, locale)
            lines.append("")
    if rnd.checklist:
        lines += [f"## {r('checklist')}", ""]
        for v in rnd.checklist:
            label = t(f"points.rigor.{v.item}", locale)
            each = ""
            if len(set(v.by.values())) > 1:  # the review panel: the reviewers disagree
                sep = r("panel.list_sep")
                each = " (" + sep.join(
                    f"{reviewer_label(f'methods_{n}', locale)}: {r('verdict.' + x)}" for n, x in v.by.items()
                ) + ")"
            lines.append(f"- {label}: {r('verdict.' + v.verdict)}{each}" + (f" — {_md(v.note)}" if v.note else ""))
        lines.append("")
    lines.append(f"*{r('files_note')}*")
    return "\n".join(lines).rstrip() + "\n"


def severity_counts(items: Iterable[ReviewItem]) -> dict[str, int]:
    """Items per severity (``blocker``, ``major``, ``minor``)."""
    out = {s: 0 for s in SEVERITIES}
    for item in items:
        out[item.severity] = out.get(item.severity, 0) + 1
    return out


def render_response_md(response: Mapping[str, Any], locale: str) -> str:
    """``response.md``: each item of the round mapped to the change made for it."""

    def r(key: str, **args: Any) -> str:
        return t(f"papers.review.md.{key}", locale, **args)

    lines = [f"# {r('response_title', round=response.get('round'), paper=response.get('paper_id'))}", ""]
    lines += [f"> {r('self_check_notice')}", ""]
    for sec in response.get("sections") or []:
        lines.append(f"## {_md(sec.get('heading') or sec.get('section'))} — {r('section_status.' + str(sec.get('status')))}")
        lines.append("")
        for resp in sec.get("responses") or []:
            action = r("action." + str(resp.get("action")))
            text = resp.get("change") or resp.get("reason") or ""
            lines.append(f"- **{_md(resp.get('item_id'))}** {action}" + (f": {_md(text)}" if text else ""))
        notes = [n for n in sec.get("notes") or [] if str(n).strip()]
        if notes:
            lines += ["", f"*{r('notes')}*"]
            lines += [f"- {_md(n)}" for n in notes]
        lines.append("")
    unassigned = response.get("unassigned") or []
    if unassigned:
        lines.append(r("unassigned", items=", ".join(str(i) for i in unassigned)))
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
