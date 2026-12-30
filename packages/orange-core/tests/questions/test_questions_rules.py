"""Exhaustive tests of the hard-coded blocking rule (plan §5.6)."""

from __future__ import annotations

import itertools

import pytest
from hypothesis import given
from hypothesis import strategies as st
from orange_core.questions.model import AskPolicy, Basis, BasisKind
from orange_core.questions.rules import (
    BLOCKING_CATEGORIES,
    CHANGE_PRIORITY,
    FIELD_CATEGORIES,
    NON_BLOCKING_CATEGORIES,
    category_for_field,
    classify_change,
    coerce_category,
    coerce_policy,
    is_blocking,
    may_assume,
)
from orange_core.runtime_api import QuestionCategory as C

# The table from the brief / plan §5.6, written out independently of the implementation.
EXPECTED_BALANCED = {
    C.HYPOTHESIS: True,
    C.METRIC: True,
    C.DATASET: True,
    C.VENUE: True,
    C.BUDGET: True,
    C.ETHICS: True,
    C.SCOPE: True,
    C.OTHER: True,
    C.WORDING: False,
    C.ORDERING: False,
    C.DEFAULT_PARAM: False,
}

BASIS = Basis(kind=BasisKind.PAPER, ref="doi:10.1000/xyz")


def test_expected_table_covers_every_category():
    assert set(EXPECTED_BALANCED) == set(C)


def test_category_sets_partition_the_enum():
    assert BLOCKING_CATEGORIES | NON_BLOCKING_CATEGORIES == frozenset(C)
    assert not BLOCKING_CATEGORIES & NON_BLOCKING_CATEGORIES
    assert {c for c, b in EXPECTED_BALANCED.items() if b} == BLOCKING_CATEGORIES


@pytest.mark.parametrize(
    ("category", "policy"), list(itertools.product(list(C), [*AskPolicy, "balanced", "strict", None]))
)
def test_is_blocking_full_table(category, policy):
    strict = policy in (AskPolicy.STRICT, "strict")
    expected = True if strict else EXPECTED_BALANCED[category]
    assert is_blocking(category, policy) is expected
    assert is_blocking(category.value, policy) is expected  # string form


def test_is_blocking_default_policy_is_balanced():
    for cat, expected in EXPECTED_BALANCED.items():
        assert is_blocking(cat) is expected


@pytest.mark.parametrize(
    ("category", "policy", "with_basis"),
    list(itertools.product(list(C), list(AskPolicy), [True, False])),
)
def test_may_assume_full_table(category, policy, with_basis):
    expected = policy is AskPolicy.BALANCED and not EXPECTED_BALANCED[category] and with_basis
    assert may_assume(category, BASIS if with_basis else None, policy) is expected


@pytest.mark.parametrize("kind", list(BasisKind))
def test_every_basis_kind_is_accepted(kind):
    assert may_assume(C.WORDING, Basis(kind=kind, ref="x"), "balanced") is True


def test_may_assume_rejects_non_basis_objects():
    assert may_assume(C.WORDING, {"kind": "paper", "ref": "x"}, "balanced") is False  # type: ignore[arg-type]


def test_unknown_category_and_policy_raise():
    with pytest.raises(ValueError, match="unknown question category"):
        is_blocking("vibes")
    with pytest.raises(ValueError, match="unknown ask_policy"):
        is_blocking(C.WORDING, "lenient")
    with pytest.raises(ValueError):
        may_assume("vibes", BASIS)
    with pytest.raises(ValueError):
        may_assume(C.WORDING, BASIS, "lenient")


def test_coercions():
    assert coerce_category("metric") is C.METRIC
    assert coerce_category(C.METRIC) is C.METRIC
    assert coerce_policy(None) is AskPolicy.BALANCED
    assert coerce_policy("strict") is AskPolicy.STRICT
    assert coerce_policy(AskPolicy.STRICT) is AskPolicy.STRICT


# --- classify_change -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("field", "expected"),
    [
        ("hypothesis", C.HYPOTHESIS),
        ("metric", C.METRIC),
        ("metrics", C.METRIC),
        ("dataset", C.DATASET),
        ("datasets", C.DATASET),
        ("venue", C.VENUE),
        ("target_venues", C.VENUE),
        ("budget", C.BUDGET),
        ("ethics", C.ETHICS),
        ("direction_id", C.SCOPE),
        ("title", C.WORDING),
        ("summary", C.WORDING),
        ("pinned", C.ORDERING),
        ("priority", C.VENUE),  # a target's primary / secondary / fallback rank, not list order
        ("seed", C.DEFAULT_PARAM),
        ("brand_new_field", C.OTHER),
        ("Hypothesis", C.HYPOTHESIS),  # case-insensitive
        ("target-venues", C.VENUE),  # dashes
        ("hypothesis.text", C.HYPOTHESIS),  # dotted path → longest known prefix
        ("  metric ", C.METRIC),
        ("", C.OTHER),
        (" . ", C.OTHER),
    ],
)
def test_category_for_field(field, expected):
    assert category_for_field(field) is expected


#: Every field ``point.updated`` may patch (orange_core.points.model.PATCHABLE_FIELDS), the fields
#: set by transitions, and their real nested paths → the category the user should see.
REAL_POINT_FIELDS = [
    # EDITABLE_FIELDS
    ("title", C.WORDING),
    ("problem", C.HYPOTHESIS),
    ("hypothesis", C.HYPOTHESIS),
    ("motivation", C.WORDING),
    ("closest_work", C.OTHER),
    ("claimed_delta", C.HYPOTHESIS),
    ("method", C.HYPOTHESIS),
    ("validation", C.METRIC),
    ("resources", C.BUDGET),
    ("risks", C.OTHER),
    ("direction_id", C.SCOPE),
    # SYSTEM_FIELDS
    ("refuted_by", C.OTHER),
    ("ethics_block", C.ETHICS),
    ("provenance", C.OTHER),
    ("evidence_type", C.OTHER),
    ("reasoning_check", C.OTHER),
    ("reasoning_reviews", C.OTHER),
    ("revisions", C.OTHER),
    ("rigor", C.OTHER),
    ("draft", C.OTHER),
    ("user_inputs", C.OTHER),
    ("slug", C.WORDING),
    # set by transitions / assessments
    ("primary_venue", C.VENUE),
    ("venue_fit", C.VENUE),
    ("pinned", C.ORDERING),
    # ValidationPlan
    ("validation.kind", C.METRIC),
    ("validation.mve_plan", C.METRIC),
    ("validation.success_threshold", C.METRIC),
    ("validation.kill_criteria", C.METRIC),
    ("validation.upgrade_experiment", C.METRIC),
    # Resources
    ("resources.datasets", C.DATASET),
    ("resources.datasets.0", C.DATASET),  # list index ignored
    ("resources.compute", C.BUDGET),
    ("resources.est_cost_cny", C.BUDGET),
    # UserInputs (a wrapper: classified by the sub-field)
    ("user_inputs.idea", C.HYPOTHESIS),
    ("user_inputs.hypothesis", C.HYPOTHESIS),
    ("user_inputs.method", C.HYPOTHESIS),
    ("user_inputs.dataset", C.DATASET),
    ("user_inputs.venue", C.VENUE),
    ("user_inputs.papers", C.OTHER),
    # a known leaf under an unknown parent is not trusted to be cheap
    ("closest_work.0.title", C.OTHER),
    ("unknown.title", C.OTHER),
]


@pytest.mark.parametrize(("field", "expected"), REAL_POINT_FIELDS)
def test_real_research_point_fields(field, expected):
    assert category_for_field(field) is expected
    assert classify_change({field}) is expected


def test_real_point_field_table_covers_every_patchable_field():
    from orange_core.points.model import PATCHABLE_FIELDS

    assert PATCHABLE_FIELDS <= {f for f, _ in REAL_POINT_FIELDS}


def test_combined_real_fields_pick_the_most_consequential():
    assert classify_change({"ethics_block", "hypothesis"}) is C.ETHICS
    assert classify_change({"resources.datasets", "resources.compute"}) is C.DATASET
    assert classify_change({"title", "primary_venue"}) is C.VENUE


def test_classify_change_treats_a_string_as_one_field():
    assert classify_change("title") is C.WORDING
    assert classify_change("resources.datasets") is C.DATASET


@pytest.mark.parametrize("field", ["hypothesis", "metric", "dataset", "venue", "budget", "ethics"])
def test_plan_fields_are_blocking(field):
    """Plan §5.6: changing hypothesis / metric / dataset / venue / budget / ethics always blocks."""
    cat = classify_change({field})
    assert cat in BLOCKING_CATEGORIES
    assert is_blocking(cat, "balanced")
    # ... whatever else changes at the same time
    assert is_blocking(classify_change({field, "title", "priority", "seed"}), "balanced")


@pytest.mark.parametrize("field", ["title", "summary", "pinned", "seed", "params", "slug", "motivation"])
def test_cheap_fields_alone_are_not_blocking(field):
    assert not is_blocking(classify_change({field}), "balanced")
    assert is_blocking(classify_change({field}), "strict")


def test_unknown_fields_are_blocking():
    assert classify_change({"some_new_thing"}) is C.OTHER
    assert is_blocking(classify_change({"title", "some_new_thing"}))


def test_priority_order():
    assert classify_change({"title", "metric"}) is C.METRIC
    assert classify_change({"metric", "ethics"}) is C.ETHICS
    assert classify_change({"dataset", "hypothesis"}) is C.HYPOTHESIS
    assert classify_change({"title", "pinned"}) is C.ORDERING
    assert classify_change({"title", "priority"}) is C.VENUE
    assert classify_change({"seed", "title"}) is C.DEFAULT_PARAM


def test_priority_covers_every_category_and_puts_blocking_first():
    assert set(CHANGE_PRIORITY) == set(C)
    assert len(CHANGE_PRIORITY) == len(set(CHANGE_PRIORITY))
    n_blocking = len(BLOCKING_CATEGORIES)
    assert set(CHANGE_PRIORITY[:n_blocking]) == BLOCKING_CATEGORIES


def test_field_table_values_are_categories():
    assert all(isinstance(v, C) for v in FIELD_CATEGORIES.values())
    # every category except OTHER is reachable from a named field
    assert set(FIELD_CATEGORIES.values()) == set(C) - {C.OTHER}


def test_classify_change_accepts_any_iterable_and_rejects_empty():
    assert classify_change(["metric"]) is C.METRIC
    assert classify_change(iter(["title"])) is C.WORDING
    with pytest.raises(ValueError):
        classify_change(set())


_FIELDS = st.sampled_from([*FIELD_CATEGORIES, "unknown_a", "unknown_b"])


@given(st.sets(_FIELDS, min_size=1, max_size=8))
def test_classify_change_blocking_iff_any_field_blocks(fields):
    cat = classify_change(fields)
    per_field = {category_for_field(f) for f in fields}
    assert cat in per_field
    assert is_blocking(cat, "balanced") == any(is_blocking(c, "balanced") for c in per_field)
    # the chosen category is the highest-priority one among the fields
    assert CHANGE_PRIORITY.index(cat) == min(CHANGE_PRIORITY.index(c) for c in per_field)
