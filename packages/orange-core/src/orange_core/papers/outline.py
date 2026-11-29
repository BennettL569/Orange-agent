"""The outline of a paper and its claim list (plan §5.11 step 1; ``docs/dev/WRITING.md`` part 2 §2).

The outliner (an LLM) proposes an :class:`~orange_core.papers.writing_schemas.OutlineDraft`;
**deterministic code** turns it into an :class:`Outline` (:func:`ground_outline`): it keeps only the
paper's own sections, and it checks every claim against what exists — ledger value keys of the paper,
verified library citekeys, figures with valid provenance, sections of the paper. Following the
paper-drafting skill (rule 3, claims grounding), a quantitative or comparative claim without a valid
ledger value, figure or verified citation is **weakened** (to the weaker wording the outliner gave) or
**dropped**; it is never defended. Supports that do not resolve are removed and listed.

Whether a claim needs evidence is not left to the model's ``kind`` label (an outliner, or text injected
into its materials, could call "our method outperforms all baselines" *qualitative*):
:func:`claim_needs_evidence` classifies the text deterministically — percentages and empirical words
("outperform", "baseline", "state of the art", 优于, 基线 …) always need evidence; digits and comparative
words ("than", "better", "faster", "improves", 高于, 提升 …) need it unless the claim is *theoretical* and
argued in a section of the paper (a proof). A claim the classifier flags is treated as quantitative /
comparative whatever its label (``labelled_as`` keeps the label), and a weaker wording that is itself
flagged does not count (the claim is dropped). The classifier is a word list: a comparison phrased
without any listed word is not caught, and the section prose is not compared with the claim list
(only its numbers and citations are gated; citation-support checking is M2).

Files (paper folder):

* ``outline.md`` — the outline for people, in the paper's language (user-editable; the user confirms
  it). :func:`render_outline_md` writes it, :func:`parse_outline_md` reads an edited one back into a
  draft, which is grounded again with the same rules (an edited claim without a kind label is
  classified like any other; an unsupported claim the classifier flags is dropped).
* ``outline.json`` — the grounded outline the writing job works from (generated).
* ``claims.json`` — the grounded claims in the claims-grounding format of the paper-drafting skill
  (``content/skills/paper-drafting/references/claims_grounding.schema.json``; generated).

Everything here is pure (no I/O).
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from orange_core.i18n import t

__all__ = [
    "CLAIMS_FILE",
    "OUTLINE_JSON",
    "Claim",
    "ClaimKind",
    "ClaimStatus",
    "GroundingContext",
    "Outline",
    "SectionPlan",
    "Support",
    "SupportKind",
    "claim_needs_evidence",
    "claims_grounding_json",
    "ground_outline",
    "parse_outline_md",
    "render_outline_md",
]

OUTLINE_JSON = "outline.json"
CLAIMS_FILE = "claims.json"
OUTLINE_VERSION = 1
_MAX_TEXT = 600


class ClaimKind(StrEnum):
    QUANTITATIVE = "quantitative"
    """States a result number or a measured effect."""
    COMPARATIVE = "comparative"
    """Says something is better / worse / faster than something else."""
    QUALITATIVE = "qualitative"
    """A description or interpretation without a measured quantity."""
    THEORETICAL = "theoretical"
    """A statement shown by an argument or a proof in the paper itself."""


#: Claims that need a ledger value, a figure or a verified citation (paper-drafting rule 3).
EVIDENCE_KINDS: frozenset[ClaimKind] = frozenset({ClaimKind.QUANTITATIVE, ClaimKind.COMPARATIVE})


class SupportKind(StrEnum):
    LEDGER = "ledger"
    """A key of ``orange-values.tex`` (``\\ov{key}``)."""
    CITATION = "citation"
    """A citekey of a verified, not retracted library entry."""
    FIGURE = "figure"
    """A figure (``figures/<file>``) with valid provenance."""
    SECTION = "section"
    """An argument or proof in a section of this paper (theoretical claims)."""


ClaimStatus = Literal["grounded", "kept", "weakened", "dropped"]


class Support(BaseModel):
    model_config = ConfigDict(frozen=True)

    kind: SupportKind
    ref: str


class Claim(BaseModel):
    id: str
    text: str
    kind: ClaimKind
    support: list[Support] = Field(default_factory=list)
    section: str | None = None
    status: ClaimStatus = "grounded"
    """``grounded`` (an evidence claim with valid support), ``kept`` (qualitative / theoretical, no
    evidence needed), ``weakened`` (unsupported evidence claim rewritten to its weaker wording),
    ``dropped`` (unsupported evidence claim without a weaker wording: not written)."""
    original: str | None = None
    """The text before it was weakened (or of a dropped claim)."""
    labelled_as: ClaimKind | None = None
    """The outliner's label when Orange's classifier treated the claim as needing evidence
    (:func:`claim_needs_evidence`)."""
    rejected: list[Support] = Field(default_factory=list)
    """Supports that did not resolve (unknown key, unverified citation, missing figure …)."""

    @property
    def active(self) -> bool:
        return self.status != "dropped"


class SectionPlan(BaseModel):
    name: str
    heading: str
    goal: str = ""
    points: list[str] = Field(default_factory=list)
    claims: list[str] = Field(default_factory=list)
    """Ids of the active claims this section makes."""


class Outline(BaseModel):
    """The grounded outline (``outline.json``)."""

    schema_version: int = OUTLINE_VERSION
    paper: str
    title: str
    language: str
    summary: str = ""
    sections: list[SectionPlan] = Field(default_factory=list)
    claims: list[Claim] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)

    def section(self, name: str) -> SectionPlan | None:
        return next((s for s in self.sections if s.name == name), None)

    def active_claims(self) -> list[Claim]:
        return [c for c in self.claims if c.active]

    def claims_of(self, section: str) -> list[Claim]:
        plan = self.section(section)
        wanted = set(plan.claims) if plan else set()
        return [c for c in self.active_claims() if c.id in wanted or c.section == section]

    def counts(self) -> dict[str, int]:
        out = {"grounded": 0, "kept": 0, "weakened": 0, "dropped": 0}
        for c in self.claims:
            out[c.status] += 1
        return out


class GroundingContext(BaseModel):
    """What claims may point at (collected by the writing job in one step)."""

    sections: list[tuple[str, str]]
    """``(name, heading)`` of the paper's sections and appendix, in reading order."""
    value_keys: list[str] = Field(default_factory=list)
    citable: list[str] = Field(default_factory=list)
    figures: list[str] = Field(default_factory=list)


#: Words that make a claim empirical: it needs a ledger value, a figure or a citation, always.
_EMPIRICAL_RE = re.compile(
    r"%|\bpercent\b|\boutperform\w*|\bbaselines?\b|\bstate[- ]of[- ]the[- ]art\b|\bsota\b|\bbeat(?:s|ing)?\b|"
    r"\bsuperior\b|\bsurpass\w*|\boutpac\w*|\bbenchmarks?\b|\baccuracy\b|"
    r"优于|胜过|击败|超越|领先|基线|最优|最先进|百分|准确率",
    re.IGNORECASE,
)
#: Digits and comparative words: evidence needed unless the claim is theoretical and argued in a
#: section of the paper (a proof may well say "converges faster than" or "in O(n^2) time").
_COMPARATIVE_RE = re.compile(
    r"\d|\bthan\b|\bbetter\b|\bworse\b|\bfaster\b|\bslower\b|\bquicker\b|\bimprov\w*|\bexceed\w*|"
    r"\bmore (?:accurate|efficient|robust)\b|\bless (?:accurate|efficient)\b|\bfewer\b|"
    r"高于|低于|超过|提升|提高|更好|更快|更高|更低|更准|更少|好于|快于|显著",
    re.IGNORECASE,
)


def claim_needs_evidence(text: str, kind: ClaimKind, *, argued_in_paper: bool = False) -> ClaimKind | None:
    """The evidence kind a claim is treated as, from its text and the outliner's label: ``None`` when
    it needs no evidence. ``argued_in_paper``: the claim has a ``section`` support (a proof or an
    argument in the paper), which carries a *theoretical* claim's comparisons, not its empirical words."""
    if kind in EVIDENCE_KINDS:
        return kind
    quantitative = bool(re.search(r"\d|%|percent|百分", text, re.IGNORECASE))
    if _EMPIRICAL_RE.search(text):
        return ClaimKind.QUANTITATIVE if quantitative else ClaimKind.COMPARATIVE
    if _COMPARATIVE_RE.search(text) and not (kind is ClaimKind.THEORETICAL and argued_in_paper):
        return ClaimKind.QUANTITATIVE if quantitative else ClaimKind.COMPARATIVE
    return None


def _clean(text: Any, limit: int = _MAX_TEXT) -> str:
    return " ".join(str(text or "").split())[:limit]


def _norm_ref(kind: SupportKind, ref: str) -> str:
    text = ref.strip().strip("`").strip()
    if kind is SupportKind.LEDGER:
        m = re.fullmatch(r"\\ovn?\{([^{}]+)\}", text)
        text = m.group(1) if m else text.removeprefix("ledger:")
    elif kind is SupportKind.CITATION:
        m = re.fullmatch(r"\[@([^\]\s;,]+)\]", text)
        text = m.group(1) if m else text.removeprefix("@").removeprefix("cite:")
    elif kind is SupportKind.FIGURE:
        text = text.removeprefix("fig:").removeprefix("figure:")
    elif kind is SupportKind.SECTION:
        text = text.removeprefix("§").removeprefix("section:").removeprefix("sec:")
    return text.strip()


def ground_outline(
    draft: Mapping[str, Any],
    ctx: GroundingContext,
    *,
    paper_id: str,
    title: str,
    language: str,
) -> Outline:
    """Turn an outline draft (an :class:`~orange_core.papers.writing_schemas.OutlineDraft` as JSON)
    into the grounded :class:`Outline` (see the module docstring). Deterministic and total: a draft
    naming unknown sections, claim ids twice or nothing at all still gives a valid outline."""
    names = [name for name, _ in ctx.sections]
    headings = dict(ctx.sections)
    values, citable, figures = set(ctx.value_keys), set(ctx.citable), set(ctx.figures)

    def resolves(s: Support) -> bool:
        if s.kind is SupportKind.LEDGER:
            return s.ref in values
        if s.kind is SupportKind.CITATION:
            return s.ref in citable
        if s.kind is SupportKind.FIGURE:
            return s.ref in figures
        return s.ref in headings

    claims: list[Claim] = []
    seen: set[str] = set()
    for raw in list(draft.get("claims") or [])[:30]:
        if not isinstance(raw, Mapping):
            continue
        text = _clean(raw.get("text"))
        if not text:
            continue
        try:
            kind = ClaimKind(str(raw.get("kind") or "qualitative"))
        except ValueError:
            kind = ClaimKind.QUALITATIVE
        cid = str(raw.get("id") or "").strip().upper()
        if not re.fullmatch(r"C\d{1,3}", cid) or cid in seen:
            cid = next(f"C{n}" for n in range(1, 1000) if f"C{n}" not in seen)
        seen.add(cid)
        good: list[Support] = []
        bad: list[Support] = []
        for item in list(raw.get("support") or [])[:8]:
            if not isinstance(item, Mapping):
                continue
            try:
                skind = SupportKind(str(item.get("kind")))
            except ValueError:
                continue
            ref = _norm_ref(skind, str(item.get("ref") or ""))
            if not ref:
                continue
            support = Support(kind=skind, ref=ref[:200])
            target = good if resolves(support) else bad
            if support not in target:
                target.append(support)
        section = str(raw.get("section") or "").strip() or None
        if section not in headings:
            section = None
        argued = any(s.kind is SupportKind.SECTION for s in good)
        needs = claim_needs_evidence(text, kind, argued_in_paper=argued)
        claim = Claim(id=cid, text=text, kind=needs or kind, support=good, section=section, rejected=bad)
        if needs is not None and needs is not kind:
            claim.labelled_as = kind  # the label said no evidence was needed; the text says otherwise
        if needs is not None:
            if any(s.kind is not SupportKind.SECTION for s in good):
                claim.status = "grounded"
            else:
                weaker = _clean(raw.get("weaker"))
                claim.original = text
                if (
                    weaker
                    and weaker.casefold() != text.casefold()
                    and claim_needs_evidence(weaker, ClaimKind.QUALITATIVE) is None
                ):
                    claim.text, claim.kind, claim.status = weaker, ClaimKind.QUALITATIVE, "weakened"
                else:
                    claim.status = "dropped"
        else:
            claim.status = "kept"
        claims.append(claim)
    active = {c.id for c in claims if c.active}

    plans: dict[str, SectionPlan] = {}
    for raw in list(draft.get("sections") or [])[:60]:
        if not isinstance(raw, Mapping):
            continue
        name = str(raw.get("name") or "").strip()
        if name not in headings or name in plans:
            continue
        plans[name] = SectionPlan(
            name=name,
            heading=headings[name],
            goal=_clean(raw.get("goal")),
            points=[p for p in (_clean(x, 300) for x in list(raw.get("points") or [])[:8]) if p],
            claims=[
                c
                for c in dict.fromkeys(str(x).strip().upper() for x in raw.get("claims") or [])
                if c in active
            ],
        )
    for claim in claims:  # a claim placed in a section is listed there
        if (
            claim.active
            and claim.section
            and claim.section in plans
            and claim.id not in plans[claim.section].claims
        ):
            plans[claim.section].claims.append(claim.id)
    sections = [plans.get(name) or SectionPlan(name=name, heading=headings[name]) for name in names]
    for claim in claims:  # a claim listed by a section is made there (the first one listing it)
        if claim.active and claim.section is None:
            claim.section = next((p.name for p in sections if claim.id in p.claims), None)
    notes = [n for n in (_clean(x, 300) for x in list(draft.get("notes") or [])[:10]) if n]
    return Outline(
        paper=paper_id,
        title=title,
        language=language,
        summary=_clean(draft.get("summary"), 800),
        sections=sections,
        claims=claims,
        notes=notes,
    )


def claims_grounding_json(outline: Outline) -> str | None:
    """``claims.json`` in the skill's claims-grounding format (``{"claims": [{"claim", "source_ids",
    "citation_keys"}]}``) for the claims with evidence; ``None`` when no claim has a source (the
    format needs at least one)."""
    items = []
    for claim in outline.active_claims():
        sources = [f"{s.kind.value}:{s.ref}" for s in claim.support]
        if not sources:
            continue
        item: dict[str, Any] = {"claim": claim.text, "source_ids": sources}
        cites = [s.ref for s in claim.support if s.kind is SupportKind.CITATION]
        if cites:
            item["citation_keys"] = cites
        items.append(item)
    if not items:
        return None
    return json.dumps({"claims": items}, ensure_ascii=False, indent=2) + "\n"


# ============================================================================================
# outline.md
# ============================================================================================

_KIND_LABEL = "papers.writing.claim_kind.{kind}"
_ANCHOR_RE = re.compile(r"\s*\{#([a-z0-9][a-z0-9_-]{0,39})\}\s*$")
_CLAIMS, _DROPPED, _NOTES = "claims", "dropped", "notes"
_SPECIAL = (_CLAIMS, _DROPPED, _NOTES)


def _token(s: Support) -> str:
    if s.kind is SupportKind.LEDGER:
        return f"`\\ov{{{s.ref}}}`"
    if s.kind is SupportKind.CITATION:
        return f"`[@{s.ref}]`"
    if s.kind is SupportKind.FIGURE:
        return f"`fig:{s.ref}`"
    return f"`§{s.ref}`"


def _labels(lang: str) -> dict[str, str]:
    keys = ("summary", "goal", "claims_line", "evidence", "claims", "dropped", "notes", "dropped_reason",
            "weakened_from")  # fmt: skip
    return {k: t(f"papers.writing.outline.{k}", lang) for k in keys}


def render_outline_md(outline: Outline, *, intro: str) -> str:
    """``outline.md`` in the outline's language. ``intro`` is the paragraph under the title (how to
    confirm or change the outline). Section headings carry ``{#name}`` anchors so an edited file can
    be read back (:func:`parse_outline_md`)."""
    lang = outline.language
    lab = _labels(lang)
    out = [f"# {t('papers.outline.title', lang, title=outline.title)}", "", intro, ""]
    if outline.summary:
        out += [f"**{lab['summary']}** {outline.summary}", ""]
    for plan in outline.sections:
        out += [f"## {plan.heading} {{#{plan.name}}}", ""]
        if plan.goal:
            out += [f"**{lab['goal']}** {plan.goal}", ""]
        out += [f"- {p}" for p in plan.points]
        if plan.points:
            out.append("")
        if plan.claims:
            out += [f"{lab['claims_line']} {', '.join(plan.claims)}", ""]
    out += [f"## {lab['claims']} {{#{_CLAIMS}}}", ""]
    active = outline.active_claims()
    for c in active:
        line = f"- **{c.id}** ({t(_KIND_LABEL.format(kind=c.kind.value), lang)}) {c.text}"
        if c.support:
            line += f" — {lab['evidence']} " + ", ".join(_token(s) for s in c.support)
        out.append(line)
        if c.status == "weakened" and c.original:
            out.append(f"  - {lab['weakened_from']} {c.original}")
    if not active:
        out.append("- —")
    out.append("")
    gone = [c for c in outline.claims if c.status == "dropped"]
    if gone:
        out += [f"## {lab['dropped']} {{#{_DROPPED}}}", ""]
        out += [f"- ~~{c.original or c.text}~~ — {lab['dropped_reason']}" for c in gone]
        out.append("")
    if outline.notes:
        out += [f"## {lab['notes']} {{#{_NOTES}}}", ""] + [f"- {n}" for n in outline.notes] + [""]
    return "\n".join(out).rstrip("\n") + "\n"


def _kind_lookup() -> dict[str, str]:
    out: dict[str, str] = {}
    for lang in ("en", "zh-CN"):
        for kind in ClaimKind:
            out[t(_KIND_LABEL.format(kind=kind.value), lang).casefold()] = kind.value
    for kind in ClaimKind:
        out[kind.value] = kind.value
    return out


def _all_labels() -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for lang in ("en", "zh-CN"):
        for key, value in _labels(lang).items():
            out.setdefault(key, set()).add(value.casefold().strip())
    return out


def _strip_label(line: str, labels: Iterable[str]) -> str | None:
    """``line`` without a leading ``**<label>**`` / ``<label>`` (any of ``labels``), else ``None``."""
    text = line.strip()
    for label in labels:
        for form in (f"**{label}**", label):
            if text.casefold().startswith(form):
                return text[len(form) :].strip()
    return None


_SUPPORT_RE = re.compile(r"\\ovn?\{([^{}\s]+)\}|\[@([^\]\s;,]+)\]|fig:(\S+)|§([a-z0-9][a-z0-9_-]*)")


def _supports(text: str) -> list[dict[str, str]]:
    out = []
    for m in _SUPPORT_RE.finditer(text.replace("`", " ")):
        ledger, cite, fig, sec = m.groups()
        if ledger:
            out.append({"kind": "ledger", "ref": ledger})
        elif cite:
            out.append({"kind": "citation", "ref": cite})
        elif fig:
            out.append({"kind": "figure", "ref": fig.rstrip(",.;")})
        elif sec:
            out.append({"kind": "section", "ref": sec})
    return out


def parse_outline_md(
    text: str, *, sections: Sequence[tuple[str, str]], placeholders: Iterable[str] = ()
) -> dict[str, Any]:
    """Read an ``outline.md`` (Orange's own format, an edited one, or the scaffold written when the
    paper was created) back into an outline draft (JSON of an ``OutlineDraft``), to be grounded with
    :func:`ground_outline`. Section blocks are found by their ``{#name}`` anchor, else by their
    heading text or name; bullets are the section's points; ``placeholders`` (the scaffold's hint
    bullets) are skipped. Claims are read from the claims block: ``- **C1** (kind) text — evidence:
    `\\ov{key}`, `[@citekey]`, `fig:path`, `§section```. Dropped claims stay dropped."""
    labels = _all_labels()
    kinds = _kind_lookup()
    by_heading = {h.casefold().strip(): n for n, h in sections}
    names = {n for n, _ in sections}
    skip = {p.casefold().strip() for p in placeholders if p}
    draft: dict[str, Any] = {"summary": "", "sections": [], "claims": [], "notes": []}
    current: dict[str, Any] | None = None
    block: str | None = None
    for raw_line in text.splitlines():
        line = raw_line.rstrip()
        if line.startswith("## "):
            heading = line[3:].strip()
            m = _ANCHOR_RE.search(heading)
            anchor = m.group(1) if m else None
            title = _ANCHOR_RE.sub("", heading).strip()
            key = anchor or by_heading.get(title.casefold()) or (title if title in names else None)
            if key is None:
                folded = title.casefold()
                key = next((k for k in _SPECIAL if folded in labels[k]), None)
            current, block = None, None
            if key in _SPECIAL:
                block = key
            elif key in names:
                block = "section"
                current = {"name": key, "goal": "", "points": [], "claims": []}
                draft["sections"].append(current)
            continue
        if not line.strip():
            continue
        if block is None:
            rest = _strip_label(line, labels["summary"])
            if rest is not None:
                draft["summary"] = rest
            continue
        if block == "section" and current is not None:
            rest = _strip_label(line, labels["goal"])
            if rest is not None:
                current["goal"] = rest
                continue
            rest = _strip_label(line, labels["claims_line"])
            if rest is not None:
                current["claims"] = [c for c in re.findall(r"C\d{1,3}", rest.upper())]
                continue
            if line.lstrip().startswith(("- ", "* ")):
                point = line.lstrip()[2:].strip()
                if point and point.casefold() not in skip and point != "—":
                    current["points"].append(point)
            elif not current["goal"]:
                current["goal"] = line.strip()
            continue
        if block == _CLAIMS and line.startswith(("- ", "* ")):
            body = line[2:].strip()
            m = re.match(r"^\*\*(C\d{1,3})\*\*\s*(?:\(([^)]*)\))?\s*(.*)$", body)
            if m is None:
                if body and body != "—":
                    draft["claims"].append({"text": body, "kind": "qualitative", "support": []})
                continue
            cid, kind_label, rest = m.group(1), (m.group(2) or "").strip(), m.group(3)
            evidence = ""
            for label in labels["evidence"]:
                idx = rest.casefold().find(" — " + label)
                if idx >= 0:
                    evidence = rest[idx + 3 + len(label) :]
                    rest = rest[:idx]
                    break
            draft["claims"].append(
                {
                    "id": cid,
                    "text": rest.strip(),
                    "kind": kinds.get(kind_label.casefold(), "qualitative"),
                    "support": _supports(evidence),
                }
            )
        elif block == _NOTES and line.startswith(("- ", "* ")):
            draft["notes"].append(line[2:].strip())
    # a claim line says where it is made only through the section's claim list
    for plan in draft["sections"]:
        for cid in plan["claims"]:
            for claim in draft["claims"]:
                if claim.get("id") == cid and not claim.get("section"):
                    claim["section"] = plan["name"]
    return draft
