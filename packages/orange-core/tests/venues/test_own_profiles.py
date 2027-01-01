"""Writing own profiles: unconfirmed fields, the digest, save / delete / import, path safety."""

from __future__ import annotations

import hashlib
from datetime import date
from pathlib import Path
from typing import Any

import pytest
import yaml
from orange_core.resources import venues_root
from orange_core.venues import own
from orange_core.venues.errors import (
    ProfileBuiltin,
    ProfileCollision,
    ProfileConflict,
    ProfileFileLink,
    ProfileInvalid,
    ProfileSharedFile,
    VenueNotFound,
)
from orange_core.venues.loader import VenueRegistry
from orange_core.venues.schema import VenueProfile

TODAY = date(2026, 12, 29)
URL = {"source_url": "https://example.org/cfp", "retrieved_at": "2026-12-01"}
OWN = {"own_statement": True, "retrieved_at": "2026-12-02"}


def data(pid: str = "venue/mine", **over: Any) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": pid,
        "kind": pid.split("/")[0],
        "name": {"en": "Mine"},
        "venue_type": "journal",
        "discipline": "cs",
        "scope": {"summary": {"en": "Things."}},
    }
    out.update(over)
    return out


@pytest.fixture
def reg(tmp_path: Path, orange_home: Path) -> VenueRegistry:
    (tmp_path / "ws").mkdir()
    return VenueRegistry(tmp_path / "ws", user_root=tmp_path / "user")


def save(reg: VenueRegistry, payload: Any, layer: str = "workspace", **kw: Any) -> own.SaveResult:
    kw.setdefault("expected_revision", None)
    return own.save_profile(reg, layer, payload, today=TODAY, **kw)


def folder(reg: VenueRegistry, layer: str = "workspace") -> Path:
    root = reg.layer_root(layer)
    assert root is not None
    return root


def tree(root: Path) -> dict[str, str]:
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


# ----------------------------------------------------------------------------- unconfirmed fields

#: field → (a set value, its sub-fields)
CASES: dict[str, tuple[Any, list[str]]] = {
    "scope": ({"summary": "S."}, []),
    "article_types": (["research_article"], []),
    "contribution_types": (["theory"], []),
    "length": ({"pages": 8, "words": 5000}, ["pages", "words"]),
    "template": ("LNCS", []),
    "languages": (["en"], []),
    "review_criteria": ([{"id": "a", "name": "A", "weight": 1}], []),
    "evidence_bar": ({"N_min": 3, "S_min": 2}, ["N_min", "S_min"]),
    "weights": ({"N": 1, "S": 2}, ["N", "S"]),
    "acceptance_rate": ({"value": 0.2}, []),
    "review_cycle": ("3 months", []),
    "author_names": ("hidden", []),
    "apc": ({"amount": 10, "currency": "EUR"}, ["amount", "currency"]),
    "ai_policy": ({"summary": "Disclose."}, []),
    "warnings": ([{"code": "discontinued"}], []),
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_unconfirmed_fields_table(name: str) -> None:
    value, subs = CASES[name]

    def missing(provenance: dict[str, Any]) -> bool:
        payload = data(profile_version="1", **{name: value}, field_provenance=provenance)
        return name in own.unconfirmed_fields(VenueProfile.model_validate(payload))

    assert missing({})
    assert not missing({name: OWN})
    assert not missing({name: URL})
    if subs:
        assert not missing({f"{name}.{sub}": URL for sub in subs})
        assert missing({f"{name}.{subs[0]}": URL})


def test_inline_sources_systems_and_unset_fields() -> None:
    def fields(**over: Any) -> list[str]:
        return own.unconfirmed_fields(VenueProfile.model_validate(data(profile_version="1", **over)))

    assert fields() == ["scope"]  # nothing else is set
    scope = {"field_provenance": {"scope": OWN}}
    dated = {"tier": "A", "source": "https://a.org", "retrieved_at": "2026-12-01"}
    assert fields(systems={"ccf": dated}, **scope) == []
    assert fields(systems={"ccf": {"tier": "A", "source": "https://a.org"}}, **scope) == ["systems.ccf"]
    assert fields(systems={"ccf": {"tier": "A"}}, field_provenance={"scope": OWN, "systems.ccf": OWN}) == []
    policy = {"summary": "x", "url": "https://a.org", "retrieved_at": "2026-12-01"}
    assert fields(ai_policy=policy, **scope) == []
    assert fields(ai_policy={"summary": "x", "url": "https://a.org"}, **scope) == ["ai_policy"]


def test_digest_ignores_version_and_defaults_but_not_content() -> None:
    a = VenueProfile.model_validate(data(profile_version="1"))
    b = VenueProfile.model_validate(data(profile_version="2", schema_version=2, warnings=[]))
    c = VenueProfile.model_validate(data(profile_version="1", template="x"))
    assert own.profile_digest(a) == own.profile_digest(b) != own.profile_digest(c)
    assert len(own.profile_digest(a)) == 16


# ----------------------------------------------------------------------------- saving


def test_create_update_unchanged(reg: VenueRegistry) -> None:
    first = save(reg, data(name={"zh": "中文刊"}, scope={"summary": {"zh": "范围"}}))
    assert (first.action, first.changed, first.file) == ("created", True, "venue-mine.yaml")
    profile = first.entry.profile
    assert (profile.profile_version, profile.schema_version) == ("2026.12.0", 1)
    assert profile.name.en == profile.name.zh == "中文刊"
    same = save(reg, profile.model_dump(mode="json"), expected_revision=first.revision)
    assert (same.changed, same.action, same.revision) == (False, "unchanged", first.revision)
    changed = profile.model_dump(mode="json") | {"field_provenance": {"scope": OWN}}
    second = save(reg, changed, expected_revision=first.revision)
    assert (second.action, second.previous_version) == ("updated", "2026.12.0")
    assert (second.entry.profile.profile_version, second.entry.profile.schema_version) == ("2026.12.1", 2)


@pytest.mark.parametrize(
    ("more", "version"),
    [
        ({"length": {"pages": 9, "uncounted_sections": []}}, 1),
        ({"length": {"pages": 9}, "field_provenance": {"scope": OWN}}, 2),
        ({"length": {"pages": 9, "counts": "with_references"}, "field_provenance": {"scope": OWN}}, 3),
        ({"length": {"pages": 9, "uncounted_sections": ["Ethics Statement", "data_availability", " "]}}, 3),
        ({"author_names": "hidden"}, 3),
    ],
)
def test_a_profile_says_the_lowest_version_that_has_what_it_uses(reg: VenueRegistry, more: dict[str, Any], version: int) -> None:
    """An older Orange still reads a file that uses nothing newer: no trace of the fields that are not set."""
    first = save(reg, data(**more))
    raw = yaml.safe_load((folder(reg) / first.file).read_text("utf-8"))
    assert raw["schema_version"] == version
    assert version == 3 or not {"counts", "uncounted_sections", "author_names"} & {*raw, *raw["length"]}
    profile = first.entry.profile
    if (names := more.get("length", {}).get("uncounted_sections")) is not None:
        assert profile.length.uncounted_sections == (["ethics-statement", "data-availability"] if names else None)
    again = save(reg, profile.model_dump(mode="json"), expected_revision=first.revision)
    assert not again.changed


@pytest.mark.parametrize("counts", ["with_references", "all"])
def test_sections_cannot_be_left_out_of_a_limit_that_counts_the_references(reg: VenueRegistry, counts: str) -> None:
    length = {"pages": 2, "counts": counts, "uncounted_sections": ["ethics"]}
    with pytest.raises(ProfileInvalid) as info:
        save(reg, data(length=length))
    assert [(e["field"], e["code"]) for e in info.value.details["errors"]] == [("length.uncounted_sections", "uncounted_sections")]
    assert not save(reg, data(length=length | {"uncounted_sections": []})).entry.profile.length.uncounted_sections


def test_second_save_of_one_revision_and_a_hand_edit_conflict(reg: VenueRegistry) -> None:
    first = save(reg, data())
    save(reg, data(template="a"), expected_revision=first.revision)
    path = folder(reg) / first.file
    before = path.read_bytes()
    with pytest.raises(ProfileConflict):
        save(reg, data(template="b"), expected_revision=first.revision)
    assert path.read_bytes() == before
    path.write_bytes(before + b"# mine\n")
    with pytest.raises(ProfileConflict):
        save(reg, data(template="b"), expected_revision=own.file_revision(before))
    assert path.read_bytes() == before + b"# mine\n"


def test_an_id_of_a_lower_layer_needs_replace(reg: VenueRegistry) -> None:
    built = reg.get("venue/neurips")
    with pytest.raises(ProfileCollision) as info:
        save(reg, data("venue/neurips"))
    assert info.value.details["layers"] == ["builtin"]
    result = save(reg, data("venue/neurips"), replace=True)
    assert own._version_key(result.entry.profile.profile_version) > own._version_key(built.profile_version)
    assert reg.get("venue/neurips").name.en == "Mine"
    assert reg.entry("venue/neurips", "builtin").profile == built
    own.delete_profile(reg, "workspace", "venue/neurips")
    assert reg.get("venue/neurips") == built
    with pytest.raises(ProfileBuiltin):
        save(reg, data(), layer="builtin")


def test_invalid_data_writes_nothing(reg: VenueRegistry) -> None:
    with pytest.raises(ProfileInvalid) as info:
        save(reg, data(review_cycle="x" * 2001, warnings=[{"code": "a"}] * 11, issn="nope"))
    assert {(e["field"], e["code"]) for e in info.value.details["errors"]} == {("issn", "invalid_issn")}
    with pytest.raises(ProfileInvalid) as info:
        save(reg, data(review_cycle="x" * 2001, warnings=[{"code": "a"}] * 11))
    assert {(e["field"], e["code"]) for e in info.value.details["errors"]} == {
        ("review_cycle", "too_long"),
        ("warnings", "too_many"),
    }
    assert not list(folder(reg).glob("*.yaml"))


def test_tier_gets_the_own_disclaimer(reg: VenueRegistry) -> None:
    result = save(reg, data("tier/school-a", systems={"school": {"tier": "A"}}))
    assert result.entry.profile.disclaimer.zh and "user" in result.entry.profile.disclaimer.en


def test_text_save_keeps_comments_and_bumps_a_forgotten_version(reg: VenueRegistry) -> None:
    first = save(reg, data())
    text, revision, errors = own.read_file(reg, "workspace", first.file)
    assert errors == [] and revision == first.revision
    edited = "# keep me\n" + text.replace("en: Things.", "en: Other things.")
    result = own.save_file_text(reg, "workspace", first.file, edited, expected_revision=revision, today=TODAY)
    saved = (folder(reg) / first.file).read_text(encoding="utf-8")
    assert result.changed and saved.startswith("# keep me\n")
    assert reg.get("venue/mine").profile_version == "2026.12.1"
    assert saved == edited.replace("profile_version: 2026.12.0", "profile_version: '2026.12.1'")


def test_text_save_bumps_each_changed_profile_of_a_shared_file(reg: VenueRegistry) -> None:
    root = folder(reg)
    root.mkdir(parents=True)
    ids = ["venue/a", "venue/b", "venue/c"]
    both = [data(ref, profile_version="2026.12.0", template="old-" + ref[-1]) for ref in ids]
    both[2]["profile_version"] = "2026.12.4"
    text = "# keep me\n" + yaml.safe_dump(both, sort_keys=False)
    (root / "many.yaml").write_text(text, encoding="utf-8")
    revision = own.file_revision(text.encode())
    edited = text.replace("template: old-a", "template: new-a").replace("template: old-c", "template: new-c")
    own.save_file_text(reg, "workspace", "many.yaml", edited, expected_revision=revision, today=TODAY)
    saved = (root / "many.yaml").read_text(encoding="utf-8")
    assert saved.startswith("# keep me\n")
    assert [reg.get(ref).profile_version for ref in ids] == ["2026.12.1", "2026.12.0", "2026.12.5"]


def test_a_shared_file_is_text_only(reg: VenueRegistry) -> None:
    root = folder(reg)
    root.mkdir(parents=True)
    both = [data("venue/a", profile_version="1"), data("venue/b", profile_version="1")]
    (root / "many.yaml").write_text(yaml.safe_dump(both), encoding="utf-8")
    with pytest.raises(ProfileSharedFile):
        own.delete_profile(reg, "workspace", "venue/a")
    with pytest.raises(ProfileSharedFile):
        save(reg, data("venue/a", template="z"), expected_revision=own.file_revision((root / "many.yaml").read_bytes()))


@pytest.mark.parametrize("name", ["../x.yaml", "a/b.yaml", "x\x00.yaml", "absent.yaml", "..", "x.txt"])
def test_file_names_never_leave_the_folder(reg: VenueRegistry, tmp_path: Path, name: str) -> None:
    save(reg, data())
    victim = folder(reg).parent / "x.yaml"
    victim.write_text("keep", encoding="utf-8")
    before = tree(tmp_path / "ws")
    with pytest.raises(VenueNotFound):
        own.read_file(reg, "workspace", name)
    with pytest.raises(VenueNotFound):
        own.delete_file(reg, "workspace", name)
    if name != "absent.yaml":
        with pytest.raises(ProfileInvalid):
            own.save_file_text(
                reg, "workspace", name, yaml.safe_dump(data(profile_version="1")), expected_revision=None, today=TODAY
            )
    assert tree(tmp_path / "ws") == before


def test_nothing_is_written_through_a_link(reg: VenueRegistry, tmp_path: Path) -> None:
    root = folder(reg)
    root.mkdir(parents=True)
    outside = tmp_path / "outside.yaml"
    outside.write_text("keep", encoding="utf-8")
    (root / "venue-mine.yaml").symlink_to(outside)
    with pytest.raises(ProfileFileLink):
        save(reg, data())
    with pytest.raises(ProfileFileLink):
        own.delete_file(reg, "workspace", "venue-mine.yaml")
    (root / "venue-mine.yaml").unlink()
    (root / ".profiles.lock").unlink()
    (root / ".profiles.lock").symlink_to(outside)
    with pytest.raises(ProfileFileLink):
        save(reg, data())
    assert outside.read_text(encoding="utf-8") == "keep"


# ----------------------------------------------------------------------------- export / import / drafts


def test_export_imports_without_the_senders_statements(reg: VenueRegistry, tmp_path: Path) -> None:
    built_before = tree(venues_root())
    save(
        reg,
        data(
            template="t",
            review_cycle="2 months",
            field_provenance={"scope": OWN, "template": URL, "review_cycle": OWN},
        ),
    )
    name, text = own.export_text(reg.entry("venue/mine"))
    assert name == "venue-mine.yaml" and str(tmp_path) not in text
    other = VenueRegistry(user_root=tmp_path / "clean")
    result, dropped = own.import_text(other, "user", text, today=TODAY)
    profile = result.entry.profile
    assert dropped == ["review_cycle", "scope"]
    assert own.unconfirmed_fields(profile) == ["review_cycle", "scope"]
    assert {k: v.verified_by for k, v in profile.field_provenance.items()} == {"template": "imported"}
    assert tree(venues_root()) == built_before


@pytest.mark.parametrize(
    ("text", "code"),
    [
        (yaml.safe_dump([data(profile_version="1")]), "import_one_profile"),
        ("a: &x 1\nb: *x\n", "yaml_alias"),
        ("#" * 300_000, "file_too_large"),
        ("just text", "not_mapping"),
    ],
)
def test_import_refuses(reg: VenueRegistry, text: str, code: str) -> None:
    with pytest.raises(ProfileInvalid) as info:
        own.import_text(reg, "user", text, today=TODAY)
    assert [e["code"] for e in info.value.details["errors"]] == [code]


def test_drafts_and_suggested_ids(reg: VenueRegistry) -> None:
    assert own.suggest_id(reg, "venue", "My Journal!") == "venue/my-journal"
    assert own.suggest_id(reg, "venue", "NeurIPS") == "venue/neurips-2"
    assert own.suggest_id(reg, "venue", "中文刊") == "venue/own-1"
    copy = own.draft_copy(reg.entry("venue/neurips"), "venue/my-neurips")
    built = reg.get("venue/neurips")
    assert copy["id"] == "venue/my-neurips" and "Based on venue/neurips" in copy["disclaimer"]["en"]
    saved = save(reg, copy).entry.profile
    assert saved.scope == built.scope and saved.field_provenance == built.field_provenance


def test_a_rank_source_confirms_only_as_a_web_address(reg: VenueRegistry, tmp_path: Path) -> None:
    ranked = {"tier": "A", "source": "https://example.org/list", "retrieved_at": "2026-12-01"}
    profile = VenueProfile.model_validate(data(profile_version="1", systems={"school": ranked}))
    assert "systems.school" not in own.unconfirmed_fields(profile)
    worded = {**ranked, "source": "my own statement"}
    profile = VenueProfile.model_validate(data(profile_version="1", systems={"school": worded}))
    assert "systems.school" in own.unconfirmed_fields(profile)
    result, dropped = own.import_text(
        reg, "user", yaml.safe_dump(data(profile_version="1", systems={"school": worded})), today=TODAY
    )
    assert dropped == ["systems.school"]
    assert result.entry.profile.systems["school"].source is None
    assert "systems.school" in own.unconfirmed_fields(result.entry.profile)


def test_a_file_name_that_differs_in_case_is_not_overwritten(reg: VenueRegistry) -> None:
    root = folder(reg)
    root.mkdir(parents=True)
    (root / "Venue-Mine.yaml").write_text(yaml.safe_dump(data("venue/other", profile_version="1")), encoding="utf-8")
    insensitive = (root / "venue-mine.yaml").exists()
    for attempt in (
        lambda: save(reg, data()),
        lambda: own.save_file_text(
            reg,
            "workspace",
            "venue-mine.yaml",
            yaml.safe_dump(data(profile_version="1")),
            expected_revision=None,
            today=TODAY,
        ),
    ):
        if insensitive:
            with pytest.raises(ProfileConflict) as info:
                attempt()
            assert info.value.details["reason"] == "file_exists"
    reg.reload()
    assert reg.get("venue/other").name.en == "Mine"


def test_profile_conflict_file_exists_message_says_file_exists() -> None:
    from orange_core.i18n import error_message

    en_exists = error_message("venues.profile_conflict", locale="en", file="venue-mine.yaml", reason="file_exists")
    zh_exists = error_message("venues.profile_conflict", locale="zh-CN", file="venue-mine.yaml", reason="file_exists")
    assert "already exists" in en_exists and "venue-mine.yaml" in en_exists
    assert "changed or removed" not in en_exists
    assert "已存在" in zh_exists and "venue-mine.yaml" in zh_exists
    assert "修改或删除" not in zh_exists

    en_changed = error_message("venues.profile_conflict", locale="en", file="venue-mine.yaml", reason="changed")
    zh_changed = error_message("venues.profile_conflict", locale="zh-CN", file="venue-mine.yaml", reason="changed")
    assert "changed or removed" in en_changed
    assert "修改或删除" in zh_changed


@pytest.mark.parametrize(
    ("over", "field", "code"),
    [
        ("apc: {amount: .inf, currency: USD}", "apc.amount", "finite_number"),
        ("weights: {N: .inf}", "weights.N", "finite_number"),
        ("length: {pages: 0x" + "f" * 5000 + "}", "length.pages", "less_than_equal"),
    ],
)
def test_impossible_numbers_are_field_errors(reg: VenueRegistry, over: str, field: str, code: str) -> None:
    text = yaml.safe_dump(data(profile_version="1")) + over + "\n"
    with pytest.raises(ProfileInvalid) as info:
        own.import_text(reg, "user", text, today=TODAY)
    assert (field, code) in {(e["field"], e["code"]) for e in info.value.details["errors"]}
    with pytest.raises(ProfileInvalid):
        own.save_file_text(reg, "user", "x.yaml", text, expected_revision=None, today=TODAY)
    assert not list(folder(reg, "user").glob("*.yaml"))


def test_a_wrong_tier_names_its_system() -> None:
    result = own.check_profile(data(profile_version="1", systems={"ccf": {"tier": "Z"}}), today=TODAY)
    assert [(e.field, e.code) for e in result.errors] == [("systems.ccf.tier", "invalid_tier")]


def test_the_projects_lock_file_is_ignored_by_git(reg: VenueRegistry, tmp_path: Path) -> None:
    save(reg, data())
    assert ".orange/venues/.profiles.lock" in (tmp_path / "ws" / ".gitignore").read_text(encoding="utf-8")


@pytest.mark.parametrize("value", ['"it\'s 9999"', "|- # keep\n  2026.12.0", ">-\n  2026.12.0", "merged"])
def test_raise_versions_without_losing_comments(reg: VenueRegistry, value: str) -> None:
    version = "<<: {profile_version: 2026.12.0}" if value == "merged" else f"profile_version: {value}"
    text = version + "\n# note\n" + yaml.safe_dump(data())
    first = own.save_file_text(reg, "workspace", "x.yaml", text, expected_revision=None, today=TODAY)
    edited = text.replace("Things.", "Other.")
    own.save_file_text(reg, "workspace", "x.yaml", edited, expected_revision=first.revision, today=TODAY)
    saved = (folder(reg) / "x.yaml").read_text()
    assert "# note" in saved and ("# keep" not in text or "# keep" in saved)
    assert reg.get("venue/mine").profile_version == ("it's 10000" if "9999" in value else "2026.12.1")


def test_quoted_version_in_shared_file(reg: VenueRegistry) -> None:
    text = yaml.safe_dump([data("venue/a", profile_version="3000's.2"), data("venue/b", profile_version="1")])
    result = own.save_file_text(reg, "workspace", "x.yaml", text, expected_revision=None, today=TODAY)
    own.save_file_text(reg, "workspace", "x.yaml", text.replace("Things.", "Other.", 1),
                       expected_revision=result.revision, today=TODAY)
    assert [reg.get(pid).profile_version for pid in result.ids] == ["3000's.3", "1"]


@pytest.mark.parametrize("code", ["file_too_large", "too_long"])
def test_bump_respects_limits(reg: VenueRegistry, code: str) -> None:
    version = "2026.12.0" if code == "file_too_large" else "2027-" + "x" * 1995
    text = yaml.safe_dump(data(profile_version=version))
    if code == "file_too_large":
        text += "#" + "x" * (262144 - len(text) - 1)
    first = own.save_file_text(reg, "workspace", "x.yaml", text, expected_revision=None, today=TODAY)
    with pytest.raises(ProfileInvalid) as exc:
        own.save_file_text(reg, "workspace", "x.yaml", text.replace("Things.", "Others."),
                           expected_revision=first.revision, today=TODAY)
    assert code in [e["code"] for e in exc.value.details["errors"]]
    assert (folder(reg) / "x.yaml").read_text() == text


def test_rank_confirmation_follows_canonical_spelling() -> None:
    for entries in [{"systems.CCF": OWN}, {"systems.ccf": OWN, "systems.CCF": URL}]:
        p = VenueProfile.model_validate(data(profile_version="1", systems={"CCF": {"tier": "A"}},
                                             field_provenance=entries))
        assert "systems.ccf" not in own.unconfirmed_fields(p)
        assert list(p.field_provenance) == ["systems.ccf"] and p.field_provenance["systems.ccf"].own_statement


def test_zh_cn_catalogs_use_huaxiang_not_dangan_for_venue_profiles() -> None:
    import json
    from pathlib import Path

    from orange_core.i18n import t

    assert t("web.settings.venues.unknown", "zh-CN") == "未知画像"
    assert "画像" in t("capabilities.tool.list_venue_profiles", "zh-CN")
    assert "画像" in t("capabilities.tool.get_venue_profile", "zh-CN")
    locales_dir = Path(__file__).resolve().parents[4] / "content" / "locales" / "zh-CN"
    for path in sorted(locales_dir.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        for key, value in data.items():
            if isinstance(value, str) and "档案" in value and any(w in key for w in ("venue", "profile")):
                raise AssertionError(f"{path.name} {key!r} still uses 档案: {value!r}")
