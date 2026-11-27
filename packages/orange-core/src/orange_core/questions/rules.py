"""The hard-coded blocking rule (plan §1.2 R6, §5.6).

Whether a gap blocks work is decided **here, in code** — never by an agent:

* anything that would change a research point's hypothesis, metric, dataset, target venue, budget
  or ethics judgement (and, in Orange, the research scope / direction, or anything we cannot
  classify) is **blocking**: it must be asked, has no default, and an agent may not answer it itself;
* only wording, ordering and cheap-to-revert default parameters are **non-blocking**; such a gap may
  be filled by a recorded assumption, and only if the assumption names its basis (a paper, an
  earlier answer, a setting or a user note);
* ``ask_policy = "strict"`` makes every gap a blocking question and forbids assumptions.

All functions are pure; the tables below are the single source of truth and are tested exhaustively.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from types import MappingProxyType

from orange_core.questions.model import AskPolicy, Basis
from orange_core.runtime_api import QuestionCategory

__all__ = [
    "BLOCKING_CATEGORIES",
    "CHANGE_PRIORITY",
    "FIELD_CATEGORIES",
    "NON_BLOCKING_CATEGORIES",
    "TRANSPARENT_PREFIXES",
    "category_for_field",
    "classify_change",
    "coerce_category",
    "coerce_policy",
    "is_blocking",
    "may_assume",
]

#: Categories that block under ``balanced`` (plan §5.6, first bullet; ``scope`` and ``other`` are
#: blocking because a direction choice changes every point and an unclassified gap is not provably cheap).
BLOCKING_CATEGORIES: frozenset[QuestionCategory] = frozenset(
    {
        QuestionCategory.HYPOTHESIS,
        QuestionCategory.METRIC,
        QuestionCategory.DATASET,
        QuestionCategory.VENUE,
        QuestionCategory.BUDGET,
        QuestionCategory.ETHICS,
        QuestionCategory.SCOPE,
        QuestionCategory.OTHER,
    }
)

#: Categories that may be non-blocking (plan §5.6, second bullet) — only under ``balanced``.
NON_BLOCKING_CATEGORIES: frozenset[QuestionCategory] = frozenset(
    {QuestionCategory.WORDING, QuestionCategory.ORDERING, QuestionCategory.DEFAULT_PARAM}
)

assert BLOCKING_CATEGORIES | NON_BLOCKING_CATEGORIES == frozenset(QuestionCategory)
assert not BLOCKING_CATEGORIES & NON_BLOCKING_CATEGORIES

#: When one change touches several fields, the reported category is the first one of this order
#: that applies (most consequential first). Blocking categories always precede non-blocking ones.
CHANGE_PRIORITY: tuple[QuestionCategory, ...] = (
    QuestionCategory.ETHICS,
    QuestionCategory.HYPOTHESIS,
    QuestionCategory.METRIC,
    QuestionCategory.DATASET,
    QuestionCategory.VENUE,
    QuestionCategory.BUDGET,
    QuestionCategory.SCOPE,
    QuestionCategory.OTHER,
    QuestionCategory.DEFAULT_PARAM,
    QuestionCategory.ORDERING,
    QuestionCategory.WORDING,
)

#: Research-point field (or dotted path) → category of a change to it. Names follow
#: :class:`orange_core.points.model.ResearchPoint` (plus common synonyms agents use). Lookup is
#: case-insensitive after ``-``/space → ``_``; a dotted path is classified by its longest known prefix
#: (``resources.datasets.0`` → ``resources.datasets`` → dataset; ``resources.compute`` → ``resources``
#: → budget), and list indices are ignored. Any field not covered here is ``other`` (blocking):
#: unknown changes are never assumed to be cheap.
FIELD_CATEGORIES: Mapping[str, QuestionCategory] = MappingProxyType(
    {
        # hypothesis and what the point claims
        "hypothesis": QuestionCategory.HYPOTHESIS,
        "hypotheses": QuestionCategory.HYPOTHESIS,
        "problem": QuestionCategory.HYPOTHESIS,
        "question": QuestionCategory.HYPOTHESIS,
        "research_question": QuestionCategory.HYPOTHESIS,
        "claimed_delta": QuestionCategory.HYPOTHESIS,
        "claimed_increment": QuestionCategory.HYPOTHESIS,
        "method": QuestionCategory.HYPOTHESIS,  # the hypothesis is "this method has this effect"
        "idea": QuestionCategory.HYPOTHESIS,  # user_inputs.idea
        # metrics and how success is judged (ResearchPoint.validation: kind, mve_plan,
        # success_threshold, kill_criteria, upgrade_experiment)
        "metric": QuestionCategory.METRIC,
        "metrics": QuestionCategory.METRIC,
        "primary_metric": QuestionCategory.METRIC,
        "validation": QuestionCategory.METRIC,
        "success_threshold": QuestionCategory.METRIC,
        "kill_criteria": QuestionCategory.METRIC,
        "stop_loss": QuestionCategory.METRIC,
        "mve_plan": QuestionCategory.METRIC,
        "baseline": QuestionCategory.METRIC,
        "baselines": QuestionCategory.METRIC,
        "evaluation": QuestionCategory.METRIC,
        # data
        "dataset": QuestionCategory.DATASET,
        "datasets": QuestionCategory.DATASET,
        "data": QuestionCategory.DATASET,
        "data_source": QuestionCategory.DATASET,
        "resources.datasets": QuestionCategory.DATASET,
        # target venues (``priority`` is a target's primary / secondary / fallback rank)
        "venue": QuestionCategory.VENUE,
        "venues": QuestionCategory.VENUE,
        "primary_venue": QuestionCategory.VENUE,
        "venue_fit": QuestionCategory.VENUE,
        "target": QuestionCategory.VENUE,
        "targets": QuestionCategory.VENUE,
        "target_venue": QuestionCategory.VENUE,
        "target_venues": QuestionCategory.VENUE,
        "primary_target": QuestionCategory.VENUE,
        "priority": QuestionCategory.VENUE,
        # money / resources (ResearchPoint.resources: datasets, compute, est_cost_cny)
        "budget": QuestionCategory.BUDGET,
        "cost_limit": QuestionCategory.BUDGET,
        "resources": QuestionCategory.BUDGET,
        "compute": QuestionCategory.BUDGET,
        "est_cost_cny": QuestionCategory.BUDGET,
        # ethics
        "ethics": QuestionCategory.ETHICS,
        "ethics_block": QuestionCategory.ETHICS,
        "ethics_flag": QuestionCategory.ETHICS,
        "ethical_risk": QuestionCategory.ETHICS,
        "human_subjects": QuestionCategory.ETHICS,
        # research scope / direction
        "direction": QuestionCategory.SCOPE,
        "direction_id": QuestionCategory.SCOPE,
        "sub_direction": QuestionCategory.SCOPE,
        "scope": QuestionCategory.SCOPE,
        # wording only
        "title": QuestionCategory.WORDING,
        "slug": QuestionCategory.WORDING,
        "summary": QuestionCategory.WORDING,
        "description": QuestionCategory.WORDING,
        "motivation": QuestionCategory.WORDING,
        "wording": QuestionCategory.WORDING,
        "notes": QuestionCategory.WORDING,
        "tags": QuestionCategory.WORDING,
        "keywords": QuestionCategory.WORDING,
        # ordering only
        "ordering": QuestionCategory.ORDERING,
        "order": QuestionCategory.ORDERING,
        "rank": QuestionCategory.ORDERING,
        "pinned": QuestionCategory.ORDERING,
        # cheap-to-revert defaults
        "default_param": QuestionCategory.DEFAULT_PARAM,
        "default_params": QuestionCategory.DEFAULT_PARAM,
        "params": QuestionCategory.DEFAULT_PARAM,
        "seed": QuestionCategory.DEFAULT_PARAM,
        "seeds": QuestionCategory.DEFAULT_PARAM,
        "batch_size": QuestionCategory.DEFAULT_PARAM,
        "learning_rate": QuestionCategory.DEFAULT_PARAM,
        "random_seed": QuestionCategory.DEFAULT_PARAM,
    }
)

#: Wrapper fields whose sub-fields are classified on their own: ``user_inputs.dataset`` is a
#: dataset change, ``user_inputs.venue`` a venue change (``ResearchPoint.user_inputs``).
TRANSPARENT_PREFIXES: frozenset[str] = frozenset({"user_inputs"})


def coerce_category(value: QuestionCategory | str) -> QuestionCategory:
    """``QuestionCategory`` from an enum or its string value; raises ``ValueError`` for unknown values."""
    if isinstance(value, QuestionCategory):
        return value
    try:
        return QuestionCategory(value)
    except ValueError:
        raise ValueError(
            f"unknown question category {value!r} (expected one of {[c.value for c in QuestionCategory]})"
        ) from None


def coerce_policy(value: AskPolicy | str | None) -> AskPolicy:
    """``AskPolicy`` from an enum, its string value or ``None`` (→ ``balanced``); ``ValueError`` otherwise."""
    if value is None:
        return AskPolicy.BALANCED
    if isinstance(value, AskPolicy):
        return value
    try:
        return AskPolicy(value)
    except ValueError:
        raise ValueError(f"unknown ask_policy {value!r} (expected 'balanced' or 'strict')") from None


def is_blocking(
    category: QuestionCategory | str, ask_policy: AskPolicy | str | None = AskPolicy.BALANCED
) -> bool:
    """Whether a question of ``category`` blocks the affected point / branch.

    ``strict`` → always ``True``. ``balanced`` → ``True`` for hypothesis, metric, dataset, venue,
    budget, ethics, scope and other; ``False`` for wording, ordering and default_param.
    """
    cat = coerce_category(category)
    if coerce_policy(ask_policy) is AskPolicy.STRICT:
        return True
    return cat in BLOCKING_CATEGORIES


def may_assume(
    category: QuestionCategory | str,
    basis: Basis | None,
    ask_policy: AskPolicy | str | None = AskPolicy.BALANCED,
) -> bool:
    """Whether an agent may fill a gap of ``category`` with a recorded assumption instead of asking.

    Only non-blocking categories, only with a basis, never under ``strict``.
    """
    if coerce_policy(ask_policy) is AskPolicy.STRICT:
        return False
    if is_blocking(category, AskPolicy.BALANCED):
        return False
    return isinstance(basis, Basis)


def _field_segments(name: str) -> list[str]:
    """Normalized, non-empty, non-index segments of a (dotted) field name."""
    segments = []
    for raw in name.strip().split("."):
        seg = raw.strip().lower().replace("-", "_").replace(" ", "_")
        if seg and not seg.isdigit():
            segments.append(seg)
    return segments


def category_for_field(name: str) -> QuestionCategory:
    """Category of a change to the research-point field ``name`` (unknown fields → ``other``).

    A dotted path is classified by its longest prefix listed in :data:`FIELD_CATEGORIES`; a leading
    :data:`TRANSPARENT_PREFIXES` segment (``user_inputs``) is skipped when the rest is known.
    """
    segments = _field_segments(name)
    while segments:
        for end in range(len(segments), 0, -1):
            found = FIELD_CATEGORIES.get(".".join(segments[:end]))
            if found is not None:
                return found
        if segments[0] in TRANSPARENT_PREFIXES and len(segments) > 1:
            segments = segments[1:]
            continue
        break
    return QuestionCategory.OTHER


def classify_change(fields_changed: Iterable[str] | str) -> QuestionCategory:
    """Category to use when an agent wants to change these research-point fields.

    Each field is mapped with :func:`category_for_field`; the most consequential category (see
    :data:`CHANGE_PRIORITY`) wins, so a change touching ``title`` and ``metric`` is a ``metric``
    change (blocking). A plain string is one field name (not a set of characters). Raises
    ``ValueError`` for an empty set (nothing to classify).
    """
    fields = (fields_changed,) if isinstance(fields_changed, str) else fields_changed
    categories = {category_for_field(f) for f in fields}
    if not categories:
        raise ValueError("classify_change() needs at least one changed field")
    for cat in CHANGE_PRIORITY:
        if cat in categories:
            return cat
    raise AssertionError("unreachable: CHANGE_PRIORITY covers every category")  # pragma: no cover
