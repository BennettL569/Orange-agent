from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

import pytest
from orange_core.shared_types import Confidence, Dimension
from orange_core.venues.schema import (
    AcceptanceRate,
    LocalizedText,
    VenueProfile,
    add_months,
    confidence_min,
    expired_fields,
    expiry_for,
    issn_checksum_ok,
    normalize_issn,
)
from pydantic import ValidationError


def base(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": "venue/test-conf",
        "kind": "venue",
        "profile_version": "1",
        "name": {"en": "Test Conference", "zh": "测试会议"},
        "venue_type": "conference",
        "discipline": "cs",
        "scope": {"summary": "Machine learning.", "topics": ["ml"]},
        "default_confidence": "medium",
    }
    data.update(overrides)
    return data


def tier(**overrides: Any) -> dict[str, Any]:
    return base(
        id="tier/test-tier",
        kind="tier",
        disclaimer={"en": "Orange-authored empirical profile, not an official standard."},
        **overrides,
    )


def test_minimal_venue_profile():
    p = VenueProfile.model_validate(base())
    assert p.slug == "test-conf"
    assert p.is_cs
    assert p.scope.summary.en == "Machine learning."
    assert p.display_name("zh-CN") == "测试会议"
    assert p.display_name("en") == "Test Conference"
    # no weights: equal over all six dimensions
    assert p.normalized_weights() == {d: pytest.approx(1 / 6) for d in Dimension}


@pytest.mark.parametrize(
    "bad_id", ["neurips", "venue/", "venue/Neurips", "venues/x", "tier/-x", "venue/x_y", "venue/a/b"]
)
def test_invalid_ids(bad_id):
    with pytest.raises(ValidationError):
        VenueProfile.model_validate(base(id=bad_id))


def test_id_prefix_must_match_kind():
    with pytest.raises(ValidationError, match="does not match kind"):
        VenueProfile.model_validate(base(kind="tier", disclaimer="x"))


def test_tier_requires_disclaimer():
    data = tier()
    del data["disclaimer"]
    with pytest.raises(ValidationError, match="disclaimer"):
        VenueProfile.model_validate(data)
    assert VenueProfile.model_validate(tier()).disclaimer is not None


@pytest.mark.parametrize("discipline", ["engineering", "science", "general"])
@pytest.mark.parametrize("confidence", ["medium", "high"])
def test_non_cs_profiles_must_default_to_low(discipline, confidence):
    with pytest.raises(ValidationError, match="default_confidence"):
        VenueProfile.model_validate(base(discipline=discipline, default_confidence=confidence))
    ok = VenueProfile.model_validate(base(discipline=discipline, default_confidence="low"))
    assert ok.default_confidence == Confidence.LOW
    assert not ok.is_cs


def test_systems_are_normalized_and_validated():
    p = VenueProfile.model_validate(
        base(systems={"ccf": {"tier": "ccf-a"}, "jcr": {"tier": "q1"}, "abdc": {"tier": "A*"}})
    )
    assert p.systems["ccf"].tier == "A"
    assert p.systems["jcr"].tier == "Q1"
    assert p.systems["abdc"].tier == "A*"  # unknown systems are kept as given
    with pytest.raises(ValidationError):
        VenueProfile.model_validate(base(systems={"ccf": {"tier": "D"}}))
    with pytest.raises(ValidationError):
        VenueProfile.model_validate(base(systems={"Bad System": {"tier": "x"}}))


def test_issn_normalization():
    p = VenueProfile.model_validate(base(issn="00219991", eissn="issn 1090-2716"))
    assert (p.issn, p.eissn) == ("0021-9991", "1090-2716")
    with pytest.raises(ValidationError):
        VenueProfile.model_validate(base(issn="12-34"))


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("0018-9448", "0018-9448"),
        ("0018 9448", "0018-9448"),
        ("2049-363x", "2049-363X"),
        ("ISSN:1557-9654", "1557-9654"),
        ("abc", None),
        ("", None),
        (None, None),
    ],
)
def test_normalize_issn(raw, expected):
    assert normalize_issn(raw) == expected


def test_issn_checksum():
    assert issn_checksum_ok("0018-9448")
    assert issn_checksum_ok("1557-9654")
    assert issn_checksum_ok("0021-9991")
    assert issn_checksum_ok("2049-3630")
    assert not issn_checksum_ok("0018-9447")
    assert not issn_checksum_ok("123")


def test_exemplars_must_be_dois():
    p = VenueProfile.model_validate(
        base(exemplars=["https://doi.org/10.1038/Nature14539", "doi:10.48550/arXiv.1706.03762"])
    )
    assert p.exemplars == ["10.1038/nature14539", "10.48550/arxiv.1706.03762"]
    with pytest.raises(ValidationError, match="DOI"):
        VenueProfile.model_validate(base(exemplars=["Attention is all you need"]))


def test_weights():
    p = VenueProfile.model_validate(base(weights={"N": 2, "E": 2, "F": 0}))
    assert p.normalized_weights() == {Dimension.N: 0.5, Dimension.E: 0.5}
    with pytest.raises(ValidationError):
        VenueProfile.model_validate(base(weights={"N": -1}))
    with pytest.raises(ValidationError):
        VenueProfile.model_validate(base(weights={"X": 1}))
    with pytest.raises(ValidationError):
        VenueProfile.model_validate(base(weights={"N": 0}))


def test_acceptance_rate_source_is_a_public_url_or_absent():
    # only the user's own profiles leave it out; every built-in rate has one (test_loader)
    assert AcceptanceRate.model_validate({"value": 0.2}).source is None
    with pytest.raises(ValidationError):
        AcceptanceRate.model_validate({"value": 0.2, "source": "my memory"})
    with pytest.raises(ValidationError):
        AcceptanceRate.model_validate({"value": 1.2, "source": "https://example.org"})
    ok = AcceptanceRate.model_validate(
        {"value": 0.25, "source": "https://example.org/facts.pdf", "year": 2025}
    )
    assert ok.year == 2025


def test_extra_fields_rejected():
    with pytest.raises(ValidationError):
        VenueProfile.model_validate(base(acceptance_probability=0.3))


def test_review_criteria_unique_ids():
    crit = {"id": "novelty", "name": "Novelty", "weight": 1}
    with pytest.raises(ValidationError, match="unique"):
        VenueProfile.model_validate(base(review_criteria=[crit, crit]))


def test_field_provenance_must_name_known_fields():
    prov = {"source_url": "https://example.org", "retrieved_at": "2026-11-27"}
    VenueProfile.model_validate(base(field_provenance={"systems.ccf": prov, "name": prov}))
    with pytest.raises(ValidationError, match="unknown field"):
        VenueProfile.model_validate(base(field_provenance={"impact_factor": prov}))
    with pytest.raises(ValidationError):
        VenueProfile.model_validate(base(field_provenance={"name": {**prov, "source_url": "not a url"}}))


def test_languages_are_normalized():
    p = VenueProfile.model_validate(
        base(languages=["EN", "zh_CN", "zh-Hans", "en-US"], default_confidence="low")
    )
    assert p.languages == ["en", "zh-CN"]  # normalised and deduplicated


def test_localized_text():
    assert LocalizedText.model_validate("hi").en == "hi"
    text = LocalizedText(en="Hello", zh="你好")
    assert text.get("zh-CN") == "你好"
    assert text.get("zh") == "你好"
    assert text.get("en") == "Hello"
    assert text.get(None) == "Hello"
    assert LocalizedText(en="Hello").get("zh-CN") == "Hello"


# ----------------------------------------------------------------------------- expiry


@pytest.mark.parametrize(
    ("day", "months", "expected"),
    [
        (date(2026, 1, 31), 1, date(2026, 2, 28)),
        (date(2024, 1, 31), 1, date(2024, 2, 29)),
        (date(2026, 11, 27), 12, date(2027, 11, 27)),
        (date(2026, 11, 27), 6, date(2027, 5, 27)),
        (date(2026, 11, 27), 24, date(2028, 11, 27)),
        (date(2026, 8, 31), 6, date(2027, 2, 28)),
    ],
)
def test_add_months(day, months, expected):
    assert add_months(day, months) == expected


def _prov(day: str, expires: str | None = None) -> dict[str, Any]:
    return {"source_url": "https://example.org", "retrieved_at": day, "expires_at": expires}


def test_expiry_rules_conference_journal_ai_policy():
    conf = VenueProfile.model_validate(
        base(field_provenance={"name": _prov("2026-01-15"), "ai_policy": _prov("2026-01-15")})
    )
    journal = VenueProfile.model_validate(
        base(
            venue_type="journal",
            field_provenance={"name": _prov("2026-01-15"), "ai_policy.url": _prov("2026-01-15")},
        )
    )
    assert expiry_for(conf, "name", date(2026, 1, 15)) == date(2027, 1, 15)
    assert expiry_for(journal, "name", date(2026, 1, 15)) == date(2028, 1, 15)
    assert expiry_for(conf, "ai_policy", date(2026, 1, 15)) == date(2026, 7, 15)
    assert expiry_for(journal, "ai_policy.url", date(2026, 1, 15)) == date(2026, 7, 15)
    assert expiry_for(conf, "name", date(2026, 1, 15), date(2026, 2, 1)) == date(2026, 2, 1)

    assert expired_fields(conf, date(2026, 7, 14)) == []
    assert expired_fields(conf, date(2026, 7, 15)) == ["ai_policy"]  # expires on its expiry date
    assert expired_fields(conf, date(2027, 1, 15)) == ["ai_policy", "name"]
    assert expired_fields(journal, date(2027, 6, 1)) == ["ai_policy.url"]
    assert expired_fields(journal, datetime(2028, 1, 15, 0, 0, tzinfo=UTC)) == ["ai_policy.url", "name"]


def test_explicit_expires_at_wins():
    p = VenueProfile.model_validate(base(field_provenance={"name": _prov("2026-01-01", "2026-02-01")}))
    assert expired_fields(p, date(2026, 1, 31)) == []
    assert expired_fields(p, date(2026, 2, 1)) == ["name"]


def test_ai_policy_and_systems_dates_expire():
    p = VenueProfile.model_validate(
        base(
            ai_policy={"summary": "x", "retrieved_at": "2026-01-01"},
            systems={"ccf": {"tier": "A", "retrieved_at": "2026-01-01"}, "core": {"tier": "A"}},
        )
    )
    assert expired_fields(p, date(2026, 6, 30)) == []
    assert expired_fields(p, date(2026, 7, 1)) == ["ai_policy"]
    assert expired_fields(p, date(2027, 1, 1)) == ["ai_policy", "systems.ccf"]
    p2 = VenueProfile.model_validate(base(ai_policy={"summary": "x", "expires_at": "2026-03-01"}))
    assert expired_fields(p2, date(2026, 3, 1)) == ["ai_policy"]
    p3 = VenueProfile.model_validate(base(ai_policy={"summary": "x"}))
    assert expired_fields(p3, date(2100, 1, 1)) == []


def test_naive_datetime_is_utc():
    p = VenueProfile.model_validate(base(field_provenance={"name": _prov("2026-01-15")}))
    assert expired_fields(p, datetime(2027, 1, 14, 23, 59)) == []
    assert expired_fields(p, datetime(2027, 1, 15, 0, 0)) == ["name"]


def test_confidence_min():
    assert confidence_min(Confidence.HIGH, Confidence.LOW) == Confidence.LOW
    assert confidence_min(Confidence.MEDIUM, Confidence.HIGH) == Confidence.MEDIUM
    assert confidence_min(Confidence.LOW, Confidence.LOW) == Confidence.LOW


# ----------------------------------------------------------------------------- review regressions


def test_missing_discipline_defaults_to_general_and_forbids_high_confidence():
    data = base(id="venue/cmame", venue_type="journal", default_confidence="high")
    del data["discipline"]
    with pytest.raises(ValidationError, match="default_confidence"):
        VenueProfile.model_validate(data)
    del data["default_confidence"]
    p = VenueProfile.model_validate(data)
    assert p.discipline.value == "general" and not p.is_cs and p.low_confidence_only
    assert p.default_confidence == Confidence.LOW


@pytest.mark.parametrize(
    ("languages", "systems"),
    [
        (["zh-CN"], {}),
        (["en", "zh"], {}),
        ([], {"pku_core": {"tier": "core"}}),
        ([], {"cscd": {"tier": "扩展库"}}),
    ],
)
def test_chinese_language_profiles_must_be_low_confidence(languages, systems):
    with pytest.raises(ValidationError, match="Chinese-language"):
        VenueProfile.model_validate(base(languages=languages, systems=systems))
    ok = VenueProfile.model_validate(base(languages=languages, systems=systems, default_confidence="low"))
    assert ok.is_cs and ok.is_chinese_language and ok.low_confidence_only


def test_english_cs_profile_is_not_low_only():
    p = VenueProfile.model_validate(base(languages=["en"], systems={"ccf": {"tier": "A"}}))
    assert not p.is_chinese_language and not p.low_confidence_only


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (["English"], ["en"]),
        (["中文"], ["zh-CN"]),
        (["Chinese", "英文"], ["zh-CN", "en"]),
        (["de-DE"], ["de-DE"]),
    ],
)
def test_language_names_are_mapped(raw, expected):
    assert VenueProfile.model_validate(base(languages=raw, default_confidence="low")).languages == expected


@pytest.mark.parametrize("bad", ["Klingon language", "englisch", "", "e"])
def test_language_values_must_be_tags(bad):
    with pytest.raises(ValidationError, match="language tag"):
        VenueProfile.model_validate(base(languages=[bad]))


def test_article_types_use_the_controlled_vocabulary():
    from orange_core.venues.schema import ArticleType, normalize_article_type

    p = VenueProfile.model_validate(
        base(article_types=["Full Paper", "full-paper", "Research_Article", "survey", "letter"])
    )
    assert p.article_types == [
        ArticleType.FULL_PAPER,
        ArticleType.RESEARCH_ARTICLE,
        ArticleType.REVIEW_ARTICLE,
        ArticleType.SHORT_COMMUNICATION,
    ]
    with pytest.raises(ValidationError, match="unknown article type"):
        VenueProfile.model_validate(base(article_types=["general"]))
    # venue-specific contribution types live in their own free-form field
    q = VenueProfile.model_validate(
        base(article_types=["full_paper"], contribution_types=["general", "theory"])
    )
    assert q.contribution_types == ["general", "theory"]
    assert normalize_article_type("  Short Communication ") == ArticleType.SHORT_COMMUNICATION
    assert normalize_article_type("poster") is None and normalize_article_type("") is None


def test_article_type_equivalence():
    from orange_core.venues.schema import ArticleType as A
    from orange_core.venues.schema import article_type_accepted

    assert article_type_accepted([A.RESEARCH_ARTICLE], A.FULL_PAPER)
    assert article_type_accepted([A.FULL_PAPER], A.RESEARCH_ARTICLE)
    assert article_type_accepted([A.SHORT_COMMUNICATION], A.SHORT_PAPER)
    assert not article_type_accepted([A.FULL_PAPER], A.SHORT_PAPER)
    assert not article_type_accepted([A.RESEARCH_ARTICLE], A.REVIEW_ARTICLE)
    assert not article_type_accepted([A.FULL_PAPER], A.PREPRINT)


def test_explicit_provenance_expiry_wins_for_rank_and_policy():
    p = VenueProfile.model_validate(
        base(
            systems={"ccf": {"tier": "A", "retrieved_at": "2026-01-01"}},
            ai_policy={"summary": "x", "retrieved_at": "2026-01-01"},
            field_provenance={
                "ai_policy": {
                    "source_url": "https://example.org/ai",
                    "retrieved_at": "2026-01-01",
                    "expires_at": "2030-01-01",
                },
                "systems.ccf": {
                    "source_url": "https://example.org/ccf",
                    "retrieved_at": "2026-01-01",
                    "expires_at": "2030-01-01",
                },
            },
        )
    )
    assert expired_fields(p, date(2027, 6, 1)) == []
    assert expired_fields(p, date(2030, 1, 1)) == ["ai_policy", "systems.ccf"]
    # without an explicit expiry the inline dates still count
    q = VenueProfile.model_validate(
        base(
            systems={"ccf": {"tier": "A", "retrieved_at": "2026-01-01"}},
            field_provenance={
                "systems.ccf": {"source_url": "https://example.org/ccf", "retrieved_at": "2026-06-01"}
            },
        )
    )
    assert expired_fields(q, date(2027, 1, 1)) == ["systems.ccf"]


def test_system_alias_keys_are_canonicalised():
    p = VenueProfile.model_validate(
        base(systems={"CAS": {"tier": "一区"}, "pku": {"tier": "核心"}}, default_confidence="low")
    )
    assert {k: v.tier for k, v in p.systems.items()} == {"cas2025": "1", "pku_core": "core"}
    with pytest.raises(ValidationError, match="listed twice"):
        VenueProfile.model_validate(base(systems={"cas": {"tier": "1"}, "cas2025": {"tier": "2"}}))


def test_add_months_stops_at_the_last_date() -> None:
    assert add_months(date(9999, 1, 1), 24) == date.max
    assert add_months(date(9999, 12, 31), 6) == date.max
