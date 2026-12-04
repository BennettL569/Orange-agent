from __future__ import annotations

import itertools

import pytest
from hypothesis import given
from hypothesis import strategies as st
from orange_core.venues.errors import IncomparableTiers, InvalidTier, UnknownSystem
from orange_core.venues.systems import (
    SYSTEMS,
    DataAvailability,
    QualifiedTier,
    SystemKind,
    at_least,
    best_tier,
    compare_ranks,
    compare_tiers,
    get_system,
    list_systems,
    normalize_tier,
    parse_qualified,
    system_label,
    tier_index,
)

EXPECTED_TIERS = {
    "ccf": ("A", "B", "C"),
    "core": ("A*", "A", "B", "C"),
    "jcr": ("Q1", "Q2", "Q3", "Q4"),
    "cas2025": ("1", "2", "3", "4"),
    "xinrui2026": ("1", "2", "3", "4"),
    "sjr": ("Q1", "Q2", "Q3", "Q4"),
    "sci": ("indexed",),
    "scopus": ("indexed",),
    "ei": ("indexed",),
    "pku_core": ("core",),
    "cssci": ("core", "extended"),
    "cscd": ("core", "extended"),
    "doaj": ("listed",),
    "openalex": ("listed",),
}


def test_registry_has_exactly_the_planned_systems():
    assert {s.id: s.tiers for s in list_systems()} == EXPECTED_TIERS


def test_cas2025_label_marks_final_edition():
    assert "final edition" in get_system("cas2025").label
    assert system_label("cas2025", "zh-CN") == "中科院分区 2025（最终版）"
    assert system_label("cas2025", "en") == "CAS journal ranking 2025 (final edition)"


def test_system_label_falls_back_to_id_for_unknown():
    assert system_label("abdc", "en") == "abdc"


def test_licensed_systems_are_user_import_only():
    for sid in ("jcr", "cas2025", "xinrui2026", "sci", "ei", "pku_core", "cscd"):
        assert get_system(sid).data == DataAvailability.USER_IMPORT
    for sid in ("openalex", "doaj", "ccf"):
        assert get_system(sid).data == DataAvailability.BUNDLED
    assert get_system("ccf").cs_only and get_system("core").cs_only
    assert get_system("ccf").kind == SystemKind.RANKED
    assert get_system("sci").kind == SystemKind.MEMBERSHIP


@pytest.mark.parametrize(
    ("system", "raw", "expected"),
    [
        ("ccf", "A", "A"),
        ("ccf", "a", "A"),
        ("ccf", "CCF-A", "A"),
        ("ccf", "ccf b", "B"),
        ("ccf", "C类", "C"),
        ("core", "a*", "A*"),
        ("core", "Astar", "A*"),
        ("core", "CORE A", "A"),
        ("jcr", "q1", "Q1"),
        ("jcr", "JCR Q2", "Q2"),
        ("jcr", "3", "Q3"),
        ("cas2025", "1区", "1"),
        ("cas2025", "二区", "2"),
        ("cas2025", "三", "3"),
        ("cas2025", "4", "4"),
        ("xinrui2026", "一区", "1"),
        ("sci", "SCIE", "indexed"),
        ("sci", "收录", "indexed"),
        ("sci", "Indexed", "indexed"),
        ("ei", "yes", "indexed"),
        ("pku_core", "北大核心", "core"),
        ("pku_core", "Core", "core"),
        ("cscd", "核心库", "core"),
        ("cscd", "扩展库", "extended"),
        ("cscd", "E", "extended"),
        ("doaj", "listed", "listed"),
        ("openalex", "yes", "listed"),
    ],
)
def test_normalize_tier(system, raw, expected):
    assert normalize_tier(system, raw) == expected


@pytest.mark.parametrize(
    ("system", "raw"),
    [
        ("ccf", "D"),
        ("ccf", ""),
        ("jcr", "Q5"),
        ("core", "A**"),
        ("cas2025", "5区"),
        ("sci", "no"),
        ("cscd", "x"),
    ],
)
def test_normalize_tier_rejects_unknown(system, raw):
    with pytest.raises(InvalidTier) as exc:
        normalize_tier(system, raw)
    assert exc.value.code == "venues.invalid_tier"


def test_unknown_system():
    with pytest.raises(UnknownSystem) as exc:
        normalize_tier("abdc", "A*")
    assert exc.value.code == "venues.unknown_system"
    with pytest.raises(UnknownSystem):
        compare_tiers("nope", "A", "B")


@pytest.mark.parametrize("system", sorted(EXPECTED_TIERS))
def test_compare_tiers_is_exhaustively_ordered_within_each_system(system):
    tiers = EXPECTED_TIERS[system]
    for (i, a), (j, b) in itertools.product(enumerate(tiers), repeat=2):
        expected = (i < j) - (i > j)  # earlier = better
        assert compare_tiers(system, a, b) == expected, (system, a, b)
        assert at_least(system, a, b) == (i <= j)
        assert tier_index(system, a) == i


def test_compare_specific_orders():
    assert compare_tiers("ccf", "A", "B") == 1
    assert compare_tiers("ccf", "C", "B") == -1
    assert compare_tiers("core", "A*", "A") == 1
    assert compare_tiers("jcr", "Q1", "Q4") == 1
    assert compare_tiers("cas2025", "1", "2") == 1
    assert compare_tiers("xinrui2026", "4", "3") == -1
    assert compare_tiers("cscd", "core", "extended") == 1
    assert compare_tiers("sci", "indexed", "indexed") == 0


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("jcr:Q1", "A"),
        ("A", "jcr:Q1"),
        (("cas2025", "1"), "B"),
        (QualifiedTier("sci", "indexed"), "A"),
    ],
)
def test_compare_tiers_across_systems_raises(a, b):
    with pytest.raises(IncomparableTiers) as exc:
        compare_tiers("ccf", a, b)
    assert exc.value.code == "venues.incomparable_tiers"


def test_compare_ranks():
    assert compare_ranks("ccf:A", ("ccf", "B")) == 1
    assert compare_ranks(QualifiedTier("jcr", "Q2"), "jcr:q2") == 0
    with pytest.raises(IncomparableTiers):
        compare_ranks("ccf:A", "jcr:Q1")
    with pytest.raises(IncomparableTiers):
        compare_ranks("cas2025:1", "xinrui2026:1")  # same labels, different systems


def test_qualified_same_system_is_fine():
    assert compare_tiers("ccf", "ccf:A", "ccf:B") == 1


def test_parse_qualified():
    assert parse_qualified("jcr:q1") == QualifiedTier("jcr", "Q1")
    assert parse_qualified("B", default_system="ccf") == QualifiedTier("ccf", "B")

    class Rank:
        system = "core"
        tier = "a*"

    assert parse_qualified(Rank()) == QualifiedTier("core", "A*")
    with pytest.raises(InvalidTier):
        parse_qualified("B")
    with pytest.raises(InvalidTier):
        parse_qualified(42)


def test_best_tier():
    assert best_tier("ccf", ["C", "A", "B"]) == "A"
    assert best_tier("jcr", ["Q3", "q2"]) == "Q2"
    assert best_tier("ccf", []) is None
    with pytest.raises(IncomparableTiers):
        best_tier("ccf", ["A", "jcr:Q1"])


ranked = [s for s, t in EXPECTED_TIERS.items() if len(t) > 1]


@given(
    system=st.sampled_from(ranked),
    data=st.data(),
)
def test_compare_is_antisymmetric_and_transitive(system, data):
    tiers = EXPECTED_TIERS[system]
    a, b, c = (data.draw(st.sampled_from(tiers)) for _ in range(3))
    assert compare_tiers(system, a, b) == -compare_tiers(system, b, a)
    if compare_tiers(system, a, b) >= 0 and compare_tiers(system, b, c) >= 0:
        assert compare_tiers(system, a, c) >= 0


def test_every_system_has_i18n_names():
    from orange_core.i18n import t

    for sid in SYSTEMS:
        for loc in ("en", "zh-CN"):
            assert t(f"venues.system.{sid}", loc) != f"venues.system.{sid}"


# ----------------------------------------------------------------------------- review regressions


def test_qualified_system_prefix_is_case_insensitive():
    with pytest.raises(IncomparableTiers):
        compare_tiers("ccf", "JCR:Q1", "A")
    assert compare_tiers("ccf", "CCF:A", "B") == 1
    assert parse_qualified("Jcr : q2") == QualifiedTier("jcr", "Q2")


@pytest.mark.parametrize(
    ("alias", "canonical"),
    [
        ("cas", "cas2025"),
        ("CAS", "cas2025"),
        ("中科院分区", "cas2025"),
        ("xinrui", "xinrui2026"),
        ("pku", "pku_core"),
        ("PKU-core", "pku_core"),
        ("SCIE", "sci"),
        ("EI Compendex", "ei"),
        ("ccf", "ccf"),
        ("my_list", "my_list"),
    ],
)
def test_system_aliases(alias, canonical):
    from orange_core.venues.systems import canonical_system_id, is_known_system

    assert canonical_system_id(alias) == canonical
    assert is_known_system(alias) is (canonical in SYSTEMS)
    if canonical in SYSTEMS:
        assert get_system(alias).id == canonical


def test_aliases_work_in_comparisons():
    assert compare_tiers("cas", "一区", "2") == 1
    assert parse_qualified("cas:二区") == QualifiedTier("cas2025", "2")
    assert compare_ranks("cas:1", "cas2025:2") == 1
    assert best_tier("CAS", ["3", "cas2025:1"]) == "1"
    with pytest.raises(IncomparableTiers):
        compare_ranks("cas:1", "xinrui:1")


def test_d9_user_import_systems_sjr_scopus_cssci():
    assert normalize_tier("sjr", "Q2") == "Q2"
    with pytest.raises(InvalidTier):  # an overall SJR rank ("2") is never a quartile
        normalize_tier("sjr", "2")
    assert normalize_tier("scimago", "sjr q1") == "Q1"
    assert normalize_tier("scopus", "收录") == "indexed"
    assert normalize_tier("cssci", "扩展版") == "extended"
    assert normalize_tier("南大核心", "来源期刊") == "core"
    assert compare_tiers("sjr", "Q1", "Q3") == 1
    assert compare_tiers("cssci", "core", "extended") == 1
    for sid in ("sjr", "scopus", "cssci"):
        assert get_system(sid).data == DataAvailability.USER_IMPORT
        assert system_label(sid, "zh-CN") != f"venues.system.{sid}"
        assert system_label(sid, "en") != sid
