"""Evaluation systems (plan §1.2 R3, D9): CCF, CORE, JCR, 中科院分区, 新锐分区, SJR, SCI, Scopus, EI,
北大核心, CSSCI, CSCD, DOAJ, OpenAlex.

Every system has its own ordered tier list (best first). **Tiers are ordered only within one system**:
CCF-A vs CCF-B is a valid comparison, CCF-A vs JCR Q1 is not — :func:`compare_tiers` raises
:class:`~orange_core.venues.errors.IncomparableTiers` for such pairs, and there is deliberately no
"global minimum tier".

Tier labels are normalised with :func:`normalize_tier` (``"ccf-a"``, ``"A类"`` → ``"A"``; ``"一区"`` →
``"1"``; ``"收录"`` → ``"indexed"``), so imported lists and hand-written profiles agree.

Localized system names: i18n keys ``venues.system.<id>`` (namespace ``venues``).
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from enum import StrEnum
from typing import Any, NamedTuple

from pydantic import BaseModel, ConfigDict, Field

from orange_core.venues.errors import IncomparableTiers, InvalidTier, UnknownSystem

__all__ = [
    "SYSTEMS",
    "SYSTEM_ALIASES",
    "DataAvailability",
    "EvaluationSystem",
    "QualifiedTier",
    "SystemKind",
    "at_least",
    "best_tier",
    "canonical_system_id",
    "compare_ranks",
    "compare_tiers",
    "get_system",
    "is_known_system",
    "list_systems",
    "normalize_tier",
    "parse_qualified",
    "system_label",
    "tier_index",
]


class SystemKind(StrEnum):
    """``ranked``: tiers form a quality ladder (A > B > C). ``membership``: being listed is the signal
    (SCI indexed, 北大核心); some membership systems still have ordered levels (CSCD core > extended)."""

    RANKED = "ranked"
    MEMBERSHIP = "membership"


class DataAvailability(StrEnum):
    """How Orange obtains the list (plan D9 option A)."""

    BUNDLED = "bundled"  # open data Orange may fetch and keep (CC0 / MIT / CC BY-SA)
    DOWNLOAD_AT_INIT = "download_at_init"  # fetched on the user's machine, never shipped
    USER_IMPORT = "user_import"  # licensed data the user imports (CSV)


class EvaluationSystem(BaseModel):
    """One evaluation system. ``tiers`` are ordered best first."""

    model_config = ConfigDict(frozen=True)

    id: str
    label: str  # English fallback; localized name is ``venues.system.<id>``
    tiers: tuple[str, ...]
    kind: SystemKind
    data: DataAvailability
    license: str | None = None
    source_url: str | None = None
    cs_only: bool = False  # CCF / CORE cover computing venues only
    aliases: dict[str, str] = Field(default_factory=dict)  # extra spellings (casefolded) → tier
    notes: str = ""

    @property
    def ordered(self) -> bool:
        """True when the system has more than one tier (so tiers can be compared)."""
        return len(self.tiers) > 1

    @property
    def name_key(self) -> str:
        return f"venues.system.{self.id}"


_INDEXED_ALIASES = {
    "yes": "indexed",
    "y": "indexed",
    "true": "indexed",
    "1": "indexed",
    "included": "indexed",
    "收录": "indexed",
    "是": "indexed",
}
_LISTED_ALIASES = {
    "yes": "listed",
    "y": "listed",
    "true": "listed",
    "1": "listed",
    "收录": "listed",
    "是": "listed",
}
_ZONE_ALIASES = {
    **{f"{n}区": str(n) for n in range(1, 5)},
    **{f"{cn}区": str(n) for n, cn in enumerate("一二三四", start=1)},
    **{cn: str(n) for n, cn in enumerate("一二三四", start=1)},
    **{f"zone{n}": str(n) for n in range(1, 5)},
    **{f"tier{n}": str(n) for n in range(1, 5)},
}

SYSTEMS: dict[str, EvaluationSystem] = {
    s.id: s
    for s in (
        EvaluationSystem(
            id="ccf",
            label="CCF recommended list",
            tiers=("A", "B", "C"),
            kind=SystemKind.RANKED,
            data=DataAvailability.BUNDLED,
            license="OpenAlex lists: CC0; ccf-deadlines: MIT; official CCF PDF: no licence stated",
            source_url="https://www.ccf.org.cn/Academic_Evaluation/By_category/",
            cs_only=True,
            aliases={"a类": "A", "b类": "B", "c类": "C"},
            notes="7th edition (2026). Journals via OpenAlex source-lists, conferences via ccf-deadlines; "
            "the official list is a PDF downloaded at init and never bundled.",
        ),
        EvaluationSystem(
            id="core",
            label="CORE conference ranking",
            tiers=("A*", "A", "B", "C"),
            kind=SystemKind.RANKED,
            data=DataAvailability.BUNDLED,
            license="ccf-deadlines rank.core: MIT; CORE portal data: user import",
            source_url="https://portal.core.edu.au/conf-ranks/",
            cs_only=True,
            aliases={"astar": "A*", "a+": "A*", "a-star": "A*"},
        ),
        EvaluationSystem(
            id="jcr",
            label="JCR quartile",
            tiers=("Q1", "Q2", "Q3", "Q4"),
            kind=SystemKind.RANKED,
            data=DataAvailability.USER_IMPORT,
            license="Clarivate, proprietary (user import only)",
            source_url="https://jcr.clarivate.com/",
            aliases={"1": "Q1", "2": "Q2", "3": "Q3", "4": "Q4"},
            notes="Tools such as ShowJCR label the June 2026 release by its data year ('JCR 2025').",
        ),
        EvaluationSystem(
            id="cas2025",
            label="CAS journal ranking 2025 (final edition)",
            tiers=("1", "2", "3", "4"),
            kind=SystemKind.RANKED,
            data=DataAvailability.USER_IMPORT,
            license="Proprietary (user import only)",
            aliases=dict(_ZONE_ALIASES),
            notes="中科院分区 2025 is the final edition; the table is no longer published.",
        ),
        EvaluationSystem(
            id="xinrui2026",
            label="XinRui journal ranking 2026",
            tiers=("1", "2", "3", "4"),
            kind=SystemKind.RANKED,
            data=DataAvailability.USER_IMPORT,
            license="Proprietary (user import only)",
            aliases=dict(_ZONE_ALIASES),
        ),
        EvaluationSystem(
            id="sjr",
            label="SCImago Journal Rank quartile",
            tiers=("Q1", "Q2", "Q3", "Q4"),
            kind=SystemKind.RANKED,
            data=DataAvailability.USER_IMPORT,
            license="SCImago Journal & Country Rank (Scopus data); user import only",
            source_url="https://www.scimagojr.com/",
            # no "1".."4" aliases: a scimagojr.com export has an overall "Rank" column (1, 2, 3, …) that
            # must never be read as a quartile; the quartile is the "SJR Best Quartile" column (Q1..Q4)
            notes=(
                "Best quartile of the journal over its subject categories: the 'SJR Best Quartile' column "
                "of a scimagojr.com export (journals without a quartile are skipped)."
            ),
        ),
        EvaluationSystem(
            id="sci",
            label="Science Citation Index Expanded",
            tiers=("indexed",),
            kind=SystemKind.MEMBERSHIP,
            data=DataAvailability.USER_IMPORT,
            license="Clarivate, proprietary (user import only)",
            source_url="https://mjl.clarivate.com/",
            aliases={**_INDEXED_ALIASES, "scie": "indexed", "sci-e": "indexed", "sci": "indexed"},
        ),
        EvaluationSystem(
            id="scopus",
            label="Scopus",
            tiers=("indexed",),
            kind=SystemKind.MEMBERSHIP,
            data=DataAvailability.USER_IMPORT,
            license="Elsevier, proprietary (user import only)",
            source_url="https://www.scopus.com/sources",
            aliases={**_INDEXED_ALIASES, "scopus": "indexed"},
        ),
        EvaluationSystem(
            id="ei",
            label="Engineering Index (Compendex)",
            tiers=("indexed",),
            kind=SystemKind.MEMBERSHIP,
            data=DataAvailability.USER_IMPORT,
            license="Elsevier, proprietary (user import only)",
            aliases={**_INDEXED_ALIASES, "ei": "indexed", "compendex": "indexed"},
        ),
        EvaluationSystem(
            id="pku_core",
            label="Peking University core journals",
            tiers=("core",),
            kind=SystemKind.MEMBERSHIP,
            data=DataAvailability.USER_IMPORT,
            license="Proprietary (user import only)",
            aliases={**{k: "core" for k in _INDEXED_ALIASES}, "核心": "core", "北大核心": "core"},
        ),
        EvaluationSystem(
            id="cssci",
            label="Chinese Social Sciences Citation Index",
            tiers=("core", "extended"),
            kind=SystemKind.MEMBERSHIP,
            data=DataAvailability.USER_IMPORT,
            license="Proprietary (user import only)",
            aliases={
                "来源期刊": "core",
                "来源": "core",
                "核心": "core",
                "c": "core",
                "扩展版": "extended",
                "扩展版来源期刊": "extended",
                "扩展": "extended",
                "e": "extended",
            },
            notes="南大核心 (CSSCI): source journals (core) and the extended list.",
        ),
        EvaluationSystem(
            id="cscd",
            label="Chinese Science Citation Database",
            tiers=("core", "extended"),
            kind=SystemKind.MEMBERSHIP,
            data=DataAvailability.USER_IMPORT,
            license="Proprietary (user import only)",
            aliases={
                "核心库": "core",
                "核心": "core",
                "c": "core",
                "扩展库": "extended",
                "扩展": "extended",
                "e": "extended",
            },
        ),
        EvaluationSystem(
            id="doaj",
            label="Directory of Open Access Journals",
            tiers=("listed",),
            kind=SystemKind.MEMBERSHIP,
            data=DataAvailability.BUNDLED,
            license="CC BY-SA 4.0 (journal metadata; attribution + share-alike)",
            source_url="https://doaj.org/",
            aliases=dict(_LISTED_ALIASES),
        ),
        EvaluationSystem(
            id="openalex",
            label="OpenAlex",
            tiers=("listed",),
            kind=SystemKind.MEMBERSHIP,
            data=DataAvailability.BUNDLED,
            license="CC0",
            source_url="https://openalex.org/",
            aliases=dict(_LISTED_ALIASES),
        ),
    )
}


#: Other spellings of system ids (casefolded) → canonical id. Used by CSV imports, ``orange.toml``
#: ``[venues] systems`` and qualified tiers (``"cas:1"``), so ``cas`` means ``cas2025`` everywhere.
SYSTEM_ALIASES: dict[str, str] = {
    "cas": "cas2025",
    "cas_2025": "cas2025",
    "中科院": "cas2025",
    "中科院分区": "cas2025",
    "xinrui": "xinrui2026",
    "xinrui_2026": "xinrui2026",
    "新锐": "xinrui2026",
    "新锐分区": "xinrui2026",
    "pku": "pku_core",
    "pkucore": "pku_core",
    "北大核心": "pku_core",
    "scie": "sci",
    "sci_e": "sci",
    "ei_compendex": "ei",
    "compendex": "ei",
    "icore": "core",
    "scimago": "sjr",
    "南大核心": "cssci",
}


def canonical_system_id(value: str) -> str:
    """Canonical id for ``value``: casefolded, ``-`` / spaces → ``_``, aliases resolved (``"CAS"`` →
    ``"cas2025"``, ``"PKU-core"`` → ``"pku_core"``). Unknown ids are returned normalised, not rejected
    (custom systems are allowed in imports)."""
    text = re.sub(r"[\s\-]+", "_", str(value).strip().casefold()).strip("_")
    return SYSTEM_ALIASES.get(text, text)


class QualifiedTier(NamedTuple):
    """A tier together with its system, e.g. ``QualifiedTier("ccf", "A")``."""

    system: str
    tier: str

    def __str__(self) -> str:  # pragma: no cover - trivial
        return f"{self.system}:{self.tier}"


def is_known_system(system_id: str) -> bool:
    """True for a registered system id or one of its aliases (:data:`SYSTEM_ALIASES`)."""
    return canonical_system_id(system_id) in SYSTEMS


def get_system(system_id: str) -> EvaluationSystem:
    """The registered system (aliases accepted); raises :class:`UnknownSystem`."""
    try:
        return SYSTEMS[canonical_system_id(system_id)]
    except KeyError:
        raise UnknownSystem(
            f"unknown evaluation system {system_id!r}",
            details={"system": system_id, "known": sorted(SYSTEMS)},
        ) from None


def list_systems() -> list[EvaluationSystem]:
    """All systems in registry order."""
    return list(SYSTEMS.values())


def system_label(system_id: str, locale: str | None = None) -> str:
    """Localized system name (falls back to the English label, then to the id)."""
    from orange_core.i18n import t

    key = f"venues.system.{system_id}"
    text = t(key, locale)
    if text != key:
        return text
    system = SYSTEMS.get(system_id)
    return system.label if system else system_id


_SEP_RE = re.compile(r"[\s_\-·.]+")


def _clean(value: str) -> str:
    return _SEP_RE.sub("", value.strip().casefold())


def normalize_tier(system_id: str, tier: Any) -> str:
    """Canonical tier label of ``system_id`` for ``tier``; raises :class:`InvalidTier` / :class:`UnknownSystem`.

    Accepts the canonical labels in any case, a ``<system>`` prefix (``"CCF-A"``, ``"jcr q2"``) and the
    system's aliases (``"A类"``, ``"二区"``, ``"收录"``).
    """
    system = get_system(system_id)
    raw = str(tier).strip() if tier is not None else ""
    if not raw:
        raise InvalidTier(f"empty tier for system {system_id!r}", details={"system": system_id, "tier": raw})
    lookup: dict[str, str] = {_clean(t): t for t in system.tiers}
    lookup.update({_clean(k): v for k, v in system.aliases.items()})
    candidates = [_clean(raw)]
    prefix = _clean(system.id)
    if candidates[0].startswith(prefix) and len(candidates[0]) > len(prefix):
        candidates.append(candidates[0][len(prefix) :])
    for cand in candidates:
        if cand in lookup:
            return lookup[cand]
    raise InvalidTier(
        f"{raw!r} is not a tier of {system_id} (tiers: {', '.join(system.tiers)})",
        details={"system": system_id, "tier": raw, "tiers": list(system.tiers)},
    )


def tier_index(system_id: str, tier: str) -> int:
    """Position of ``tier`` in its system (0 = best)."""
    canonical = normalize_tier(system_id, tier)
    return get_system(system_id).tiers.index(canonical)


def parse_qualified(value: Any, default_system: str | None = None) -> QualifiedTier:
    """Parse ``"ccf:A"`` / ``("ccf", "A")`` / an object with ``system`` and ``tier`` attributes, or a bare
    tier label (then ``default_system`` is the system). The tier is normalised."""
    if isinstance(value, QualifiedTier):
        system, tier = value.system, value.tier
    elif isinstance(value, tuple) and len(value) == 2:
        system, tier = str(value[0]), str(value[1])
    elif hasattr(value, "system") and hasattr(value, "tier"):
        system, tier = str(value.system), str(value.tier)
    elif isinstance(value, str):
        head, sep, tail = value.partition(":")
        key = canonical_system_id(head) if sep else ""
        if sep and key in SYSTEMS:
            system, tier = key, tail
        elif default_system is not None:
            system, tier = default_system, value
        else:
            raise InvalidTier(f"tier {value!r} has no system", details={"tier": value})
    else:
        raise InvalidTier(f"cannot read a tier from {value!r}", details={"tier": repr(value)})
    system = get_system(system).id
    return QualifiedTier(system, normalize_tier(system, tier))


def compare_tiers(system: str, a: Any, b: Any) -> int:
    """Compare two tiers of ``system``: ``1`` if ``a`` is higher (better) than ``b``, ``0`` if equal, ``-1`` if lower.

    ``a`` / ``b`` may be bare labels of ``system`` or qualified (``"jcr:Q1"``, ``("jcr", "Q1")``). A
    qualified tier of another system raises :class:`IncomparableTiers` — tiers are only ordered within
    one system.
    """
    system = get_system(system).id
    qa = parse_qualified(a, default_system=system)
    qb = parse_qualified(b, default_system=system)
    for q in (qa, qb):
        if q.system != system:
            raise IncomparableTiers(
                f"{q.system}:{q.tier} cannot be compared with tiers of {system}: evaluation systems "
                "have no common order",
                details={"system": system, "a": f"{qa.system}:{qa.tier}", "b": f"{qb.system}:{qb.tier}"},
            )
    ia, ib = tier_index(system, qa.tier), tier_index(system, qb.tier)
    return (ia < ib) - (ia > ib)


def compare_ranks(a: Any, b: Any) -> int:
    """Like :func:`compare_tiers` for two qualified tiers; raises :class:`IncomparableTiers` when the
    systems differ."""
    qa, qb = parse_qualified(a), parse_qualified(b)
    if qa.system != qb.system:
        raise IncomparableTiers(
            f"{qa.system}:{qa.tier} and {qb.system}:{qb.tier} belong to different evaluation systems",
            details={"a": f"{qa.system}:{qa.tier}", "b": f"{qb.system}:{qb.tier}"},
        )
    return compare_tiers(qa.system, qa, qb)


def at_least(system: str, tier: Any, minimum: Any) -> bool:
    """True if ``tier`` is equal to or better than ``minimum`` (both of ``system``)."""
    return compare_tiers(system, tier, minimum) >= 0


def best_tier(system: str, tiers: Iterable[Any]) -> str | None:
    """Highest of ``tiers`` (all of ``system``), or ``None`` if empty."""
    system = get_system(system).id
    best: str | None = None
    for tier in tiers:
        canonical = parse_qualified(tier, default_system=system)
        if canonical.system != system:
            raise IncomparableTiers(
                f"{canonical.system}:{canonical.tier} is not a tier of {system}",
                details={"system": system, "tier": f"{canonical.system}:{canonical.tier}"},
            )
        if best is None or compare_tiers(system, canonical.tier, best) > 0:
            best = canonical.tier
    return best
