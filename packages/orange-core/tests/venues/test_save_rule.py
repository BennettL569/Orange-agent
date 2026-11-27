from __future__ import annotations

import itertools

import pytest
from orange_core.config import VenueTarget
from orange_core.shared_types import VERDICT_ORDER, Priority, VenueVerdict, VerdictLevel
from orange_core.venues.errors import IncomparableTiers
from orange_core.venues.loader import VenueRegistry
from orange_core.venues.save_rule import (
    SaveDecision,
    TargetSpec,
    highest_met_tiers,
    normalize_targets,
    same_target,
    save_decision,
)

LEVELS = list(VerdictLevel)


def v(target: str, level: VerdictLevel | str) -> VenueVerdict:
    return VenueVerdict(target_id=target, level=VerdictLevel(level))


@pytest.mark.parametrize("threshold", ["borderline", "meets"])
def test_exhaustive_two_targets(threshold):
    minimum = VERDICT_ORDER[VerdictLevel(threshold)]
    targets = [
        {"id": "tier/ccf-a-ai-ml-conf", "priority": "primary"},
        {"id": "tier/sci-q1-comp-mechanics", "priority": "fallback"},
    ]
    for la, lb in itertools.product(LEVELS, repeat=2):
        d = save_decision([v(targets[0]["id"], la), v(targets[1]["id"], lb)], targets, threshold)
        met_a, met_b = VERDICT_ORDER[la] >= minimum, VERDICT_ORDER[lb] >= minimum
        assert d.saved == (met_a or met_b), (la, lb)
        assert d.met_targets == [t["id"] for t, m in zip(targets, (met_a, met_b), strict=True) if m]
        assert d.unmet_targets == [t["id"] for t, m in zip(targets, (met_a, met_b), strict=True) if not m]
        assert d.unassessed_targets == []
        assert d.primary_target == "tier/ccf-a-ai-ml-conf"
        assert d.threshold == threshold
        assert d.levels == {targets[0]["id"]: la, targets[1]["id"]: lb}


@pytest.mark.parametrize("level", LEVELS)
def test_single_target_threshold_table(level):
    borderline = save_decision([v("venue/neurips", level)], ["venue/neurips"])
    meets = save_decision([v("venue/neurips", level)], ["venue/neurips"], "meets")
    assert borderline.saved == (level in (VerdictLevel.BORDERLINE, VerdictLevel.MEETS))
    assert meets.saved == (level == VerdictLevel.MEETS)


def test_invalid_threshold():
    with pytest.raises(ValueError):
        save_decision([], [], "below")  # type: ignore[arg-type]


def test_unselected_targets_are_ignored():
    d = save_decision([v("venue/neurips", "meets"), v("venue/iclr", "below")], [{"id": "venue/iclr"}])
    assert not d.saved
    assert d.met_targets == [] and d.unmet_targets == ["venue/iclr"]


def test_unassessed_targets():
    d = save_decision([v("venue/iclr", "borderline")], ["venue/neurips", "venue/iclr"])
    assert d.saved
    assert d.met_targets == ["venue/iclr"]
    assert d.unassessed_targets == ["venue/neurips"]
    assert d.primary_target == "venue/neurips"


def test_last_verdict_for_a_target_wins():
    d = save_decision([v("venue/iclr", "meets"), v("venue/iclr", "below")], ["venue/iclr"])
    assert not d.saved and d.levels == {"venue/iclr": VerdictLevel.BELOW}


def test_bare_ids_match_prefixed_verdicts():
    d = save_decision([v("venue/neurips", "meets")], [VenueTarget(id="neurips")])
    assert d.saved and d.met_targets == ["neurips"]
    assert same_target("neurips", "venue/neurips")
    assert same_target("ccf-a-ai-ml-conf", "tier/ccf-a-ai-ml-conf")
    assert not same_target("venue/neurips", "tier/neurips")
    assert not same_target("neurips", "venue/iclr")
    assert same_target("custom/x", "custom/x")


@pytest.mark.parametrize(
    ("priorities", "expected"),
    [
        ([None, None, None], "a"),  # no priorities: all equal, the first is primary
        (["primary", "primary", "primary"], "a"),  # orange.toml default: all primary → first
        (["secondary", "primary", "fallback"], "b"),
        (["fallback", "secondary", "secondary"], "b"),
        (["fallback", "fallback", "primary"], "c"),
        ([None, "secondary", None], "b"),  # only set priorities rank
    ],
)
def test_primary_target(priorities, expected):
    targets = [{"id": i, "priority": p} for i, p in zip("abc", priorities, strict=True)]
    assert save_decision([], targets).primary_target == expected


def test_no_targets_selected_falls_back_to_verdict_order():
    d = save_decision([v("venue/iclr", "below"), v("venue/neurips", "borderline"), v("iclr", "below")], [])
    assert d.saved
    assert d.met_targets == ["venue/neurips"]
    assert d.unmet_targets == ["venue/iclr"]
    assert d.primary_target == "venue/iclr"
    empty = save_decision([], [])
    assert empty == SaveDecision(saved=False, threshold="borderline", primary_target=None)


def test_normalize_targets():
    specs = normalize_targets(
        [
            "x",
            {"id": "y", "priority": "secondary"},
            VenueTarget(id="z", priority="fallback"),
            TargetSpec(id="w"),
        ]
    )
    assert [(s.id, s.priority) for s in specs] == [
        ("x", None),
        ("y", Priority.SECONDARY),
        ("z", Priority.FALLBACK),
        ("w", None),
    ]


def test_highest_met_tiers_compares_only_within_a_system():
    reg = VenueRegistry(user_root=False)
    met = [
        reg.get("tier/ccf-b-ai-ml-conf"),
        reg.get("tier/ccf-a-ai-journal"),
        reg.get("tier/sci-q2-comp-mechanics"),
        reg.get("tier/sci-q1-comp-physics-chem"),
        reg.get("tier/ei-engineering-journal"),
    ]
    assert highest_met_tiers(met) == {"ccf": "A", "jcr": "Q1", "sci": "indexed", "ei": "indexed"}
    assert highest_met_tiers([]) == {}
    assert highest_met_tiers([reg.get("tier/workshop-preprint")]) == {}


def test_no_global_minimum_across_systems():
    from orange_core.venues.systems import compare_ranks

    with pytest.raises(IncomparableTiers):
        compare_ranks("ccf:C", "pku_core:core")


# ----------------------------------------------------------------------------- review regressions


def test_targets_naming_the_same_profile_count_once():
    d = save_decision(
        [v("venue/neurips", "meets"), v("tier/ccf-b-ai-ml-conf", "below")],
        [
            {"id": "neurips", "priority": "secondary"},
            {"id": "venue/neurips", "priority": "primary"},
            {"id": "NeurIPS"},
            {"id": "tier/ccf-b-ai-ml-conf", "priority": "fallback"},
        ],
    )
    assert d.met_targets == ["neurips"]
    assert d.unmet_targets == ["tier/ccf-b-ai-ml-conf"]
    assert list(d.levels) == ["neurips", "tier/ccf-b-ai-ml-conf"]
    assert d.primary_target == "neurips"  # the first spelling and its priority (secondary) are kept


def test_same_target_is_case_insensitive():
    assert same_target("NeurIPS", "venue/neurips")
    assert same_target("Venue/NeurIPS", "venue/neurips")
    assert not same_target("venue/neurips", "tier/neurips")
