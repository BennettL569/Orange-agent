from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import pytest
import yaml
from orange_core.resources import venues_root
from orange_core.shared_types import Confidence
from orange_core.venues.errors import ProfileInvalid, VenueNotFound
from orange_core.venues.loader import VenueRegistry, load_profile_file, validate_profiles
from orange_core.venues.schema import Discipline, ProfileKind, VenueProfile, VenueType

REQUIRED_TIERS = {
    "tier/ccf-a-ai-ml-conf",
    "tier/ccf-b-ai-ml-conf",
    "tier/ccf-c-ai-ml-conf",
    "tier/ccf-a-ai-journal",
    "tier/ccf-a-data-conf",
    "tier/sci-q1-ml-datasci-journal",
    "tier/sci-q2-ml-datasci-journal",
    "tier/sci-q1-comp-mechanics",
    "tier/sci-q2-comp-mechanics",
    "tier/sci-q1-comp-physics-chem",
    "tier/sci-q1-signal-control",
    "tier/sci-q1-optimization-or",
    "tier/ei-engineering-journal",
    "tier/pku-core-engineering",
    "tier/workshop-preprint",
}
REQUIRED_VENUES = {"venue/neurips", "venue/iclr", "venue/jcp"}

# Fields that hold facts about a real venue (must carry field_provenance when non-null in a venue profile).
FACTUAL_FIELDS = (
    "name",
    "issn",
    "eissn",
    "publisher",
    "scope",
    "article_types",
    "contribution_types",
    "length",
    "template",
    "languages",
    "review_criteria",
    "acceptance_rate",
    "review_cycle",
    "apc",
    "ai_policy",
    "warnings",
    "exemplars",
)


def builtin() -> VenueRegistry:
    return VenueRegistry(user_root=False)


def write_profile(path: Path, data: dict[str, Any] | list[dict[str, Any]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    return path


def minimal(id_: str = "venue/my-journal", **kw: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": id_,
        "kind": id_.split("/")[0],
        "profile_version": "1",
        "name": {"en": kw.pop("name", "My Journal")},
        "venue_type": "journal",
        "discipline": "engineering",
        "scope": {"summary": "Anything."},
        "default_confidence": "low",
    }
    if data["kind"] == "tier":
        data["disclaimer"] = "Orange-authored empirical profile, not an official standard."
    data.update(kw)
    return data


# ----------------------------------------------------------------------------- builtin content


def test_all_builtin_profiles_validate():
    assert validate_profiles() == []


def test_required_builtin_ids_present():
    reg = builtin()
    ids = set(reg.ids())
    assert REQUIRED_TIERS <= ids
    assert REQUIRED_VENUES <= ids
    assert {p.id for p in reg.list(ProfileKind.TIER)} == REQUIRED_TIERS
    assert {p.id for p in reg.list("venue")} == REQUIRED_VENUES
    assert len(reg.list()) == len(REQUIRED_TIERS) + len(REQUIRED_VENUES)
    assert all(e.layer == "builtin" for e in reg.entries())


@pytest.mark.parametrize("profile_id", sorted(REQUIRED_TIERS))
def test_tier_profiles_follow_authoring_rules(profile_id):
    p = builtin().get(profile_id)
    assert p.kind == ProfileKind.TIER
    assert p.disclaimer is not None
    assert "Orange-authored empirical profile, not an official standard" in p.disclaimer.en
    assert p.disclaimer.zh and "非官方标准" in p.disclaimer.zh
    assert p.name.zh and p.scope.summary.zh
    assert p.acceptance_rate is None  # no invented statistics
    assert p.review_cycle is None and p.apc is None
    assert p.review_criteria and p.weights
    assert p.scope.summary.en
    if p.discipline != Discipline.CS:
        assert p.default_confidence == Confidence.LOW
    for system_id in p.systems:
        # tier classes are defined by known systems only
        from orange_core.venues.systems import is_known_system

        assert is_known_system(system_id)


def test_engineering_and_non_cs_tiers_are_low_confidence():
    reg = builtin()
    for pid in (
        "tier/sci-q1-comp-mechanics",
        "tier/sci-q2-comp-mechanics",
        "tier/sci-q1-comp-physics-chem",
        "tier/sci-q1-signal-control",
        "tier/sci-q1-optimization-or",
        "tier/ei-engineering-journal",
        "tier/pku-core-engineering",
        "tier/workshop-preprint",
        "venue/jcp",
    ):
        p = reg.get(pid)
        assert not p.is_cs, pid
        assert p.default_confidence == Confidence.LOW, pid


def test_tier_systems_and_evidence_bars_are_ordered_sensibly():
    reg = builtin()
    a, b, c = (reg.get(f"tier/ccf-{x}-ai-ml-conf") for x in "abc")
    assert (a.systems["ccf"].tier, b.systems["ccf"].tier, c.systems["ccf"].tier) == ("A", "B", "C")
    assert a.evidence_bar.N_min >= b.evidence_bar.N_min >= c.evidence_bar.N_min
    q1, q2 = reg.get("tier/sci-q1-comp-mechanics"), reg.get("tier/sci-q2-comp-mechanics")
    assert q1.systems["jcr"].tier == "Q1" and q2.systems["jcr"].tier == "Q2"
    assert q1.evidence_bar.N_min >= q2.evidence_bar.N_min
    assert reg.get("tier/pku-core-engineering").systems["pku_core"].tier == "core"
    assert reg.get("tier/pku-core-engineering").languages == ["zh-CN"]
    assert reg.get("tier/ei-engineering-journal").systems["ei"].tier == "indexed"
    assert reg.get("tier/workshop-preprint").evidence_bar.E_min is None


@pytest.mark.parametrize("profile_id", sorted(REQUIRED_VENUES))
def test_venue_profiles_have_provenance_for_every_factual_field(profile_id):
    p = builtin().get(profile_id)
    assert p.kind == ProfileKind.VENUE
    prov = p.field_provenance
    for field in FACTUAL_FIELDS:
        value = getattr(p, field)
        if value in (None, [], {}):
            continue
        assert field in prov, f"{profile_id}: {field} has no field_provenance"
    for system_id, rank in p.systems.items():
        assert f"systems.{system_id}" in prov
        assert rank.source and rank.source.startswith("https://")
        assert rank.retrieved_at is not None
    for name, entry in prov.items():
        assert entry.source_url.startswith(("https://", "http://"))
        # the auto-generated fields (orange-venue-builder, plan 5.21) were drafted a week after the others
        auto = name in ("openalex_id", "scope.topic_distribution", "exemplars")
        assert entry.retrieved_at == (date(2026, 12, 4) if auto else date(2026, 11, 27))
    if p.acceptance_rate is not None:
        assert p.acceptance_rate.source.startswith("https://")
    if p.ai_policy is not None:
        assert p.ai_policy.url and p.ai_policy.retrieved_at


def test_specific_venue_facts():
    reg = builtin()
    neurips, iclr, jcp = reg.get("neurips"), reg.get("iclr"), reg.get("jcp")
    assert neurips.systems["ccf"].tier == "A" and iclr.systems["ccf"].tier == "A"
    assert neurips.venue_type == VenueType.CONFERENCE
    assert jcp.venue_type == VenueType.JOURNAL
    assert (jcp.issn, jcp.eissn) == ("0021-9991", "1090-2716")
    assert neurips.ai_policy is not None and neurips.ai_policy.ai_authorship_allowed is False
    assert iclr.ai_policy is not None and iclr.ai_policy.disclosure_required is True


def test_builtin_profiles_expire_on_schedule():
    reg = builtin()
    assert reg.expired(date(2026, 12, 1)) == {}
    later = reg.expired(date(2027, 5, 27))  # AI policies: 6 months
    assert set(later) == REQUIRED_VENUES
    assert all(fields == ["ai_policy"] for fields in later.values())
    conf_year = reg.expired(date(2027, 11, 27))  # conferences: 12 months
    assert "name" in conf_year["venue/neurips"] and "name" not in conf_year["venue/jcp"]
    assert "name" in reg.expired(date(2028, 11, 27))["venue/jcp"]  # journals: 24 months


# ----------------------------------------------------------------------------- lookup


def test_get_by_bare_slug_and_not_found():
    reg = builtin()
    assert reg.get("neurips").id == "venue/neurips"
    assert reg.get("ccf-a-ai-ml-conf").id == "tier/ccf-a-ai-ml-conf"
    assert reg.resolve_id(" venue/iclr ") == "venue/iclr"
    assert reg.has("iclr") and not reg.has("icml")
    with pytest.raises(VenueNotFound) as exc:
        reg.get("venue/icml")
    assert exc.value.code == "venues.not_found"


def test_search():
    reg = builtin()
    assert reg.search("neurips")[0].id == "venue/neurips"
    assert reg.search("0021-9991")[0].id == "venue/jcp"
    assert reg.search("Journal of Computational Physics")[0].id == "venue/jcp"
    assert {p.id for p in reg.search("计算力学")} == {
        "tier/sci-q1-comp-mechanics",
        "tier/sci-q2-comp-mechanics",
    }
    assert {p.id for p in reg.search("ccf-a", kind="tier")} == {
        "tier/ccf-a-ai-ml-conf",
        "tier/ccf-a-ai-journal",
        "tier/ccf-a-data-conf",
    }
    assert reg.search("jcr q1 mechanics")[0].id == "tier/sci-q1-comp-mechanics"
    assert reg.search("zzz-no-match") == []
    assert len(reg.search("", limit=3)) == 3


# ----------------------------------------------------------------------------- layering


def test_layers_user_then_workspace_override(tmp_path, orange_home):
    builtin_root = tmp_path / "builtin"
    write_profile(builtin_root / "tiers" / "a.yaml", minimal("venue/a", name="Builtin A"))
    write_profile(builtin_root / "b.yaml", minimal("venue/b", name="Builtin B"))
    write_profile(orange_home / "venues" / "a.yaml", minimal("venue/a", name="User A"))
    write_profile(orange_home / "venues" / "c.yml", minimal("venue/c", name="User C"))
    ws_root = tmp_path / "ws"
    write_profile(ws_root / ".orange" / "venues" / "a.yaml", minimal("venue/a", name="Workspace A"))
    write_profile(ws_root / ".orange" / "venues" / "c.yaml", minimal("venue/c", name="Workspace C"))

    reg = VenueRegistry(ws_root, builtin_root=builtin_root)
    assert reg.get("a").name.en == "Workspace A"
    assert reg.entry("a").layer == "workspace"
    assert reg.entry("a").shadowed == ("builtin", "user")
    assert reg.layer_of("b") == "builtin" and reg.entry("b").shadowed == ()
    assert reg.get("c").name.en == "Workspace C" and reg.entry("c").shadowed == ("user",)

    user_only = VenueRegistry(builtin_root=builtin_root)
    assert user_only.get("a").name.en == "User A" and user_only.layer_of("a") == "user"
    no_user = VenueRegistry(builtin_root=builtin_root, user_root=False)
    assert no_user.get("a").name.en == "Builtin A"
    assert not no_user.has("c")


def test_for_workspace(workspace):
    write_profile(workspace.root / ".orange" / "venues" / "x.yaml", minimal("venue/x-local"))
    reg = VenueRegistry.for_workspace(workspace, user_root=False)
    assert reg.layer_of("x-local") == "workspace"
    assert reg.has("neurips")


def test_imports_dir_and_nested_files_are_not_profiles_in_user_layer(tmp_path, orange_home):
    builtin_root = tmp_path / "builtin"
    write_profile(builtin_root / "a.yaml", minimal("venue/a"))
    write_profile(orange_home / "venues" / "imports" / "nested.yaml", minimal("venue/nested"))
    reg = VenueRegistry(builtin_root=builtin_root)
    assert not reg.has("nested")


def test_invalid_override_is_skipped_and_reported(tmp_path, orange_home):
    builtin_root = tmp_path / "builtin"
    write_profile(builtin_root / "a.yaml", minimal("venue/a", name="Builtin A"))
    (orange_home / "venues").mkdir(parents=True)
    (orange_home / "venues" / "broken.yaml").write_text("id: [unclosed\n", encoding="utf-8")
    write_profile(orange_home / "venues" / "a.yaml", {**minimal("venue/a"), "default_confidence": "high"})
    write_profile(orange_home / "venues" / "notmap.yaml", ["just a string"])
    reg = VenueRegistry(builtin_root=builtin_root)
    assert reg.get("a").name.en == "Builtin A"
    assert len(reg.problems) == 3
    assert any("default_confidence" in p for p in reg.problems)


def test_invalid_builtin_raises(tmp_path):
    builtin_root = tmp_path / "builtin"
    write_profile(builtin_root / "a.yaml", {**minimal("venue/a"), "kind": "tier"})
    with pytest.raises(ProfileInvalid) as exc:
        VenueRegistry(builtin_root=builtin_root, user_root=False).ids()
    assert exc.value.code == "venues.profile_invalid"
    assert validate_profiles(builtin_root)


def test_duplicate_ids_in_one_layer(tmp_path):
    builtin_root = tmp_path / "builtin"
    write_profile(builtin_root / "a.yaml", minimal("venue/a"))
    write_profile(builtin_root / "sub" / "a2.yaml", minimal("venue/a"))
    with pytest.raises(ProfileInvalid, match="duplicate"):
        VenueRegistry(builtin_root=builtin_root, user_root=False).ids()
    assert any("duplicate" in p for p in validate_profiles(builtin_root))


def test_file_with_list_of_profiles(tmp_path):
    path = write_profile(tmp_path / "many.yaml", [minimal("venue/a"), minimal("tier/b")])
    profiles = load_profile_file(path)
    assert [p.id for p in profiles] == ["venue/a", "tier/b"]
    assert all(isinstance(p, VenueProfile) for p in profiles)


def test_reload_picks_up_new_files(tmp_path):
    builtin_root = tmp_path / "builtin"
    write_profile(builtin_root / "a.yaml", minimal("venue/a"))
    reg = VenueRegistry(builtin_root=builtin_root, user_root=False)
    assert reg.ids() == ["venue/a"]
    write_profile(builtin_root / "b.yaml", minimal("venue/b"))
    assert reg.ids() == ["venue/a"]
    reg.reload()
    assert reg.ids() == ["venue/a", "venue/b"]


def test_builtin_root_is_content_kb_venues():
    assert venues_root().name == "kb-venues"
    assert (venues_root() / "tiers").is_dir() and (venues_root() / "venues").is_dir()


# ----------------------------------------------------------------------------- review regressions


def test_skipped_user_file_does_not_poison_a_later_valid_file(tmp_path, orange_home):
    builtin_root = tmp_path / "builtin"
    builtin_root.mkdir()
    user = orange_home / "venues"
    write_profile(user / "a.yaml", minimal("venue/x"))
    write_profile(user / "b.yaml", [minimal("venue/y"), minimal("venue/x")])  # duplicate → whole file skipped
    write_profile(user / "c.yaml", minimal("venue/y"))
    reg = VenueRegistry(builtin_root=builtin_root)
    assert reg.ids() == ["venue/x", "venue/y"]
    assert reg.entry("venue/y").path.endswith("c.yaml")
    assert len(reg.problems) == 1 and "b.yaml" in reg.problems[0]


def test_lookup_is_case_insensitive_and_lists_candidates():
    reg = builtin()
    assert reg.get("NeurIPS").id == "venue/neurips"
    assert reg.resolve_id(" Venue/ICLR ") == "venue/iclr"
    assert reg.has("TIER/CCF-A-AI-ML-CONF")
    with pytest.raises(VenueNotFound) as exc:
        reg.get("ccf-a")  # ambiguous shorthand (orange.toml example) → candidates
    assert exc.value.details["candidates"] == [
        "tier/ccf-a-ai-journal",
        "tier/ccf-a-ai-ml-conf",
        "tier/ccf-a-data-conf",
    ]


def test_tier_profiles_carry_dated_ranks_and_expire():
    reg = builtin()
    for p in reg.list(ProfileKind.TIER):
        if p.id == "tier/workshop-preprint":
            assert p.systems == {}
            continue
        assert p.systems and all(r.retrieved_at == date(2026, 11, 27) for r in p.systems.values()), p.id
    stale = reg.expired(date(2040, 1, 1))
    assert set(stale) == (REQUIRED_TIERS - {"tier/workshop-preprint"}) | REQUIRED_VENUES
    # conference tiers after 12 months, journal tiers after 24 months (§5.21)
    year = reg.expired(date(2027, 11, 27))
    assert year["tier/ccf-a-ai-ml-conf"] == ["systems.ccf"]
    assert "tier/ccf-a-ai-journal" not in year
    assert reg.expired(date(2028, 11, 27))["tier/ccf-a-ai-journal"] == ["systems.ccf"]


def test_builtin_profiles_respect_confidence_and_vocabulary_rules():
    from orange_core.venues.schema import ArticleType

    reg = builtin()
    for p in reg.list():
        if p.low_confidence_only:
            assert p.default_confidence == Confidence.LOW, p.id
        if p.default_confidence != Confidence.LOW:
            # only ML-conference profiles have calibration data (plan §1.2)
            assert p.id in {
                "tier/ccf-a-ai-ml-conf",
                "tier/ccf-b-ai-ml-conf",
                "venue/neurips",
                "venue/iclr",
            }, p.id
    neurips = reg.get("venue/neurips")
    assert neurips.article_types == [ArticleType.FULL_PAPER]
    assert neurips.contribution_types == [
        "general",
        "theory",
        "use_inspired",
        "concept_and_feasibility",
        "negative_results",
    ]
    assert "2026-05-06 AoE" in (neurips.review_cycle or "")
    assert "2026-09-24 AoE" in (neurips.review_cycle or "")
    assert (
        neurips.field_provenance["review_cycle"].source_url
        == "https://neurips.cc/Conferences/2026/CallForPapers"
    )


def test_jcr_tier_names_do_not_use_cas_zone_words():
    for p in builtin().list(ProfileKind.TIER):
        if "jcr" in p.systems:
            assert p.name.zh and "一区" not in p.name.zh and "二区" not in p.name.zh, p.id
            assert f"JCR {p.systems['jcr'].tier}" in p.name.zh


# ----------------------------------------------------------------------------- schema_version (§5.19)


def test_builtin_profiles_carry_schema_version():
    from orange_core.venues.schema import VENUE_PROFILE_SCHEMA_VERSION

    for path in sorted(venues_root().rglob("*.yaml")):
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        # a file says the lowest version that has all it uses: two say what their page limit counts
        assert raw.get("schema_version") == (3 if "counts" in (raw["length"] or {}) else 1), path
    assert VENUE_PROFILE_SCHEMA_VERSION == 3
    limits = {i: (p.length.pages, p.length.counts, p.length.uncounted_sections) for i in ("iclr", "neurips") if (p := builtin().get(f"venue/{i}")).length}
    assert limits == {"iclr": (9, "main_text", ["ethics", "reproducibility"]), "neurips": (9, "main_text", None)}


def test_newer_schema_version_is_refused(tmp_path, orange_home):
    with pytest.raises(ValueError, match="newer Orange"):
        VenueProfile.model_validate(minimal(schema_version=99))
    user = tmp_path / "user"
    write_profile(user / "future.yaml", minimal("venue/future", schema_version=99))
    reg = VenueRegistry(user_root=user)
    assert not reg.has("venue/future")
    assert any("schema_version" in p and "upgrade Orange" in p for p in reg.problems)


def test_builtin_profiles_validate_against_the_exported_json_schema():
    jsonschema = pytest.importorskip("jsonschema")
    import json

    repo = Path(__file__).resolve().parents[4]
    schema = json.loads((repo / "schemas" / "venues" / "profile.schema.json").read_text(encoding="utf-8"))
    validator = jsonschema.Draft202012Validator(schema)
    for path in sorted(venues_root().rglob("*.yaml")):
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        # YAML dates arrive as date objects; the JSON form of a profile file carries ISO strings
        doc = json.loads(json.dumps(raw, default=str))
        errors = sorted(validator.iter_errors(doc), key=lambda e: list(e.path))
        assert not errors, f"{path}: {errors[0].message} at {list(errors[0].path)}"


# ----------------------------------------------------------------------------- L0 integrity (§5.8)


def _copy_builtin(tmp_path: Path) -> Path:
    import shutil

    root = tmp_path / "kb-venues"
    shutil.copytree(venues_root(), root)
    return root


def test_shipped_manifest_is_up_to_date_and_every_builtin_profile_is_verified():
    from orange_core.venues.manifest import main as manifest_main

    assert manifest_main(["--check"]) == 0
    reg = builtin()
    entries = reg.entries()
    assert reg.problems == []
    assert reg.integrity is not None and reg.integrity.ok
    assert {e.verified for e in entries} == {True}


def test_modified_builtin_profile_is_not_loaded(tmp_path):
    root = _copy_builtin(tmp_path)
    path = root / "tiers" / "ccf-b-ai-ml-conf.yaml"
    path.write_text(path.read_text(encoding="utf-8").replace("N_min: 3", "N_min: 0"), encoding="utf-8")
    reg = VenueRegistry(builtin_root=root, user_root=False)
    assert not reg.has("tier/ccf-b-ai-ml-conf")
    assert reg.has("tier/ccf-a-ai-ml-conf")
    assert any("ccf-b-ai-ml-conf.yaml" in p and "SHA-256 mismatch" in p for p in reg.problems)
    assert reg.integrity is not None and reg.integrity.modified == ["tiers/ccf-b-ai-ml-conf.yaml"]


def test_unlisted_and_missing_builtin_files_are_reported(tmp_path):
    root = _copy_builtin(tmp_path)
    write_profile(root / "tiers" / "extra.yaml", minimal("tier/extra"))
    (root / "venues" / "jcp.yaml").unlink()
    reg = VenueRegistry(builtin_root=root, user_root=False)
    assert not reg.has("tier/extra") and not reg.has("venue/jcp")
    assert any("extra.yaml" in p and "not listed" in p for p in reg.problems)
    assert any("jcp.yaml" in p and "missing" in p for p in reg.problems)


def test_crlf_checkout_still_verifies(tmp_path):
    root = _copy_builtin(tmp_path)
    path = root / "venues" / "neurips.yaml"
    path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    reg = VenueRegistry(builtin_root=root, user_root=False)
    assert reg.has("venue/neurips") and reg.problems == []


def test_explicit_builtin_root_without_manifest_is_not_checked(tmp_path):
    root = tmp_path / "builtin"
    write_profile(root / "a.yaml", minimal("venue/a"))
    reg = VenueRegistry(builtin_root=root, user_root=False)
    assert reg.has("venue/a") and reg.problems == [] and reg.integrity is None
    assert reg.entry("venue/a").verified is None


def test_default_builtin_root_without_manifest_is_reported_unverified(tmp_path, monkeypatch):
    root = _copy_builtin(tmp_path)
    (root / "SHA256SUMS.json").unlink()
    monkeypatch.setattr("orange_core.resources.venues_root", lambda: root)
    reg = VenueRegistry(user_root=False)
    assert reg.has("tier/ccf-a-ai-ml-conf")
    assert any("unverified" in p for p in reg.problems)
    assert reg.integrity is not None and not reg.integrity.manifest


def test_manifest_cli_check_and_write(tmp_path, capsys):
    from orange_core.venues.manifest import main as manifest_main

    root = _copy_builtin(tmp_path)
    assert manifest_main(["--check", "--root", str(root)]) == 0
    write_profile(root / "tiers" / "extra.yaml", minimal("tier/extra"))
    assert manifest_main(["--check", "--root", str(root)]) == 1
    assert "out of date" in capsys.readouterr().err
    assert manifest_main(["--root", str(root)]) == 0
    assert VenueRegistry(builtin_root=root, user_root=False).has("tier/extra")
