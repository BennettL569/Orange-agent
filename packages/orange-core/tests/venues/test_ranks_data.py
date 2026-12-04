from __future__ import annotations

import json

import pytest
from orange_core.venues.data import import_rank_csv, list_rank_lists, remove_rank_list, search_ranks
from orange_core.venues.errors import RankListNotFound, VenueImportError
from orange_core.venues.loader import VenueRegistry
from orange_core.venues.ranks import effective_ranks, order_systems, rank_json, ranks_for_profile
from orange_core.venues.summary import available_systems, profile_summary

JCR_CSV = (
    "Journal name,ISSN,eISSN,JIF Quartile,Edition\n"
    "JOURNAL OF COMPUTATIONAL PHYSICS,0021-9991,1090-2716,Q1,SCIE\n"
    "Some Namesake Journal,1234-5679,,Q3,SCIE\n"
)


@pytest.fixture
def reg() -> VenueRegistry:
    return VenueRegistry(user_root=False)


def test_jcr_csv_gives_jcp_a_q1_rank(tmp_path, reg):
    (tmp_path / "jcr.csv").write_text(JCR_CSV, encoding="utf-8")
    results = import_rank_csv(tmp_path / "jcr.csv", system="jcr", edition="JCR 2025", home=tmp_path)
    assert [(r.system, r.edition, r.count) for r in results] == [("jcr", "JCR 2025", 2)]
    jcp = reg.get("jcp")
    ranks = ranks_for_profile(jcp, home=tmp_path)
    assert [(r.system, r.tier) for r in ranks] == [("jcr", "Q1")]
    # tier profiles and conferences without a match have no imported ranks
    assert ranks_for_profile(reg.get("tier/sci-q1-comp-mechanics"), home=tmp_path) == []
    assert ranks_for_profile(reg.get("neurips"), home=tmp_path) == []
    eff = effective_ranks(jcp, ranks, systems=["jcr"])
    assert eff[0].system == "jcr" and eff[0].origin == "import" and eff[0].in_basis
    assert any(r.origin == "profile" for r in eff)


def test_conference_matches_by_short_name_without_issn(tmp_path, reg):
    csv = "Name,Abbr,System,Tier,Edition,Type\nNeural Information Processing Systems,NeurIPS,core,A*,CORE2023,conference\n"
    (tmp_path / "core.csv").write_text(csv, encoding="utf-8")
    import_rank_csv(tmp_path / "core.csv", home=tmp_path)
    ranks = ranks_for_profile(reg.get("neurips"), home=tmp_path)
    assert [(r.system, r.tier) for r in ranks] == [("core", "A*")]


def test_order_systems_puts_the_basis_first():
    assert order_systems(["jcr", "ccf", "cas2025"], ["cas", "ccf"]) == ["cas2025", "ccf", "jcr"]
    assert order_systems(["b", "a"], None) == ["a", "b"]


def test_list_and_remove_rank_lists(tmp_path):
    (tmp_path / "jcr.csv").write_text(JCR_CSV, encoding="utf-8")
    import_rank_csv(tmp_path / "jcr.csv", system="jcr", edition="JCR 2025", home=tmp_path)
    lists = list_rank_lists(tmp_path)
    assert [(i.key, i.system, i.count, i.custom) for i in lists] == [("jcr-jcr-2025", "jcr", 2, False)]
    assert lists[0].licenses and lists[0].attribution is None
    assert [r.tier for r in search_ranks("0021-9991", home=tmp_path)] == ["Q1"]
    removed = remove_rank_list("jcr-jcr-2025", home=tmp_path)
    assert removed.count == 2 and list_rank_lists(tmp_path) == []
    assert search_ranks("0021-9991", home=tmp_path) == []
    with pytest.raises(RankListNotFound):
        remove_rank_list("jcr-jcr-2025", home=tmp_path)
    with pytest.raises(RankListNotFound):
        remove_rank_list("../../etc/passwd", home=tmp_path)


def test_missing_edition_error_carries_a_hint(tmp_path):
    (tmp_path / "x.csv").write_text("Name,ISSN,Quartile\nA journal,0021-9991,Q1\n", encoding="utf-8")
    with pytest.raises(VenueImportError) as exc:
        import_rank_csv(tmp_path / "x.csv", system="jcr", home=tmp_path)
    assert exc.value.details["hint"] == "edition"


def test_import_in_a_workspace_records_the_event(tmp_path, workspace):
    (tmp_path / "jcr.csv").write_text(JCR_CSV, encoding="utf-8")
    import_rank_csv(
        tmp_path / "jcr.csv", system="jcr", edition="JCR 2025", home=tmp_path, workspace=workspace
    )
    events = [e for e in workspace.events.read_all() if e.type == "venue.imported"]
    assert len(events) == 1 and events[0].data["system"] == "jcr" and events[0].data["count"] == 2


def test_profile_summary_and_available_systems(tmp_path, reg):
    (tmp_path / "jcr.csv").write_text(JCR_CSV, encoding="utf-8")
    import_rank_csv(tmp_path / "jcr.csv", system="jcr", edition="JCR 2025", home=tmp_path)
    custom = "Name,System,Tier,Edition\nSome Journal,abdc,A*,2025\n"
    (tmp_path / "abdc.csv").write_text(custom, encoding="utf-8")
    import_rank_csv(tmp_path / "abdc.csv", home=tmp_path)
    summary = profile_summary(reg.entry("jcp"), "en", systems=["jcr"], home=tmp_path)
    assert summary["schema_version"] == 1 and summary["verified"] is True
    assert summary["stale_fields"] == [] or isinstance(summary["stale_fields"], list)
    assert [(r["system"], r["tier"], r["in_basis"]) for r in summary["imported_ranks"]] == [
        ("jcr", "Q1", True)
    ]
    json.dumps(summary)  # wire-safe
    systems = {s["id"]: s for s in available_systems("en", home=tmp_path)}
    assert systems["jcr"]["imported"] == 2 and not systems["jcr"]["custom"]
    assert systems["abdc"]["custom"] and systems["abdc"]["imported"] == 1
    assert {"sjr", "scopus", "cssci"} <= set(systems)


def test_rank_json_marks_attribution_and_unconfirmed():
    from datetime import UTC, datetime

    from orange_core.venues.importers import RankRecord

    rec = RankRecord(
        name="X",
        system="doaj",
        tier="listed",
        edition="2026-12-01",
        source="https://doaj.org/csv",
        retrieved_at=datetime(2026, 12, 1, tzinfo=UTC),
        extra={"unconfirmed": True},
    )
    data = rank_json(rec)
    assert data["attribution"] == "doaj" and data["unconfirmed"] and data["retrieved_at"] == "2026-12-01"
