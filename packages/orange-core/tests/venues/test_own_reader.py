"""Own profile files are read strictly: a broken or hostile file is listed once, with field and code,
never stops the others and never leaks its content; sources and versions of the extended schema."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from orange_core.venues.errors import VenueNotFound
from orange_core.venues.loader import MAX_LAYER_FILES, VenueRegistry
from orange_core.venues.reader import MAX_PROFILE_BYTES, field_error_text
from orange_core.venues.schema import VenueProfile
from pydantic import ValidationError

SECRET = "s3cr3t-content"


def profile(pid: str = "venue/mine", **over: Any) -> dict[str, Any]:
    kind = pid.split("/")[0]
    data: dict[str, Any] = {
        "id": pid,
        "kind": kind,
        "profile_version": "2026.12.0",
        "name": "Mine",
        "venue_type": "journal",
        "discipline": "cs",
        "scope": {"summary": "Things."},
    }
    data.update(over)
    return data


def dirs(tmp_path: Path) -> tuple[Path, Path]:
    user, ws = tmp_path / "user", tmp_path / "ws"
    user.mkdir()
    (ws / ".orange" / "venues").mkdir(parents=True)
    return user, ws


def test_each_broken_file_is_listed_once_and_nothing_else_is_lost(tmp_path: Path, orange_home: Path) -> None:
    user, ws = dirs(tmp_path)
    (user / "ok.yaml").write_text(yaml.safe_dump(profile()), encoding="utf-8")
    broken = {
        "date.yaml": f"a: {SECRET}\nretrieved_at: 2026-02-30\n".encode(),
        "deep.yaml": b"[" * 3000,
        "alias.yaml": f"a: &x {SECRET}\nb: *x\n".encode(),
        "big.yaml": b"#" * (MAX_PROFILE_BYTES + 1),
        "utf8.yaml": b"name: \xff\xfe",
        "twice.yaml": f"id: venue/a\nid: {SECRET}\n".encode(),
        "syntax.yaml": f"{SECRET}: [\n".encode(),
        "field.yaml": yaml.safe_dump(profile("venue/bad", issn=SECRET, extra_thing=SECRET)).encode(),
    }
    for name, data in broken.items():
        (user / name).write_bytes(data)
    registry = VenueRegistry(ws, user_root=user)
    assert registry.entry("venue/mine").layer == "user"
    assert registry.entry("venue/neurips").layer == "builtin"
    codes = {b.file: sorted((e.field, e.code) for e in b.errors) for b in registry.broken}
    assert codes == {
        "alias.yaml": [("", "yaml_alias")],
        "big.yaml": [("", "file_too_large")],
        "date.yaml": [("", "yaml_value")],
        "deep.yaml": [("", "yaml_too_deep")],
        "field.yaml": [("extra_thing", "extra_forbidden"), ("issn", "invalid_issn")],
        "syntax.yaml": [("", "yaml_syntax")],
        "twice.yaml": [("", "yaml_duplicate_key")],
        "utf8.yaml": [("", "file_unreadable")],
    }
    assert len(registry.problems) == len(broken)
    everything = " ".join(registry.problems) + " ".join(
        f"{e.message} {e.params} {field_error_text(e, 'zh-CN')}" for b in registry.broken for e in b.errors
    )
    assert SECRET not in everything


def test_only_the_first_files_of_a_layer_are_read(tmp_path: Path, orange_home: Path) -> None:
    user, ws = dirs(tmp_path)
    for i in range(MAX_LAYER_FILES + 2):
        (user / f"p{i:04d}.yaml").write_text(yaml.safe_dump(profile(f"venue/p{i}")), encoding="utf-8")
    registry = VenueRegistry(ws, user_root=user)
    assert registry.has("venue/p0") and not registry.has(f"venue/p{MAX_LAYER_FILES}")
    assert [e.code for b in registry.broken for e in b.errors] == ["too_many_files"]


def test_a_project_link_out_of_the_folder_is_refused(tmp_path: Path, orange_home: Path) -> None:
    user, ws = dirs(tmp_path)
    outside = tmp_path / "outside.yaml"
    outside.write_text(yaml.safe_dump(profile("venue/outside")), encoding="utf-8")
    (ws / ".orange" / "venues" / "link.yaml").symlink_to(outside)
    registry = VenueRegistry(ws, user_root=user)
    assert not registry.has("venue/outside")
    assert [(b.file, b.errors[0].code) for b in registry.broken] == [("link.yaml", "file_link")]


def test_a_linked_project_folder_is_refused(tmp_path: Path, orange_home: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "a.yaml").write_text(yaml.safe_dump(profile("venue/outside")), encoding="utf-8")
    ws = tmp_path / "ws"
    (ws / ".orange").mkdir(parents=True)
    (ws / ".orange" / "venues").symlink_to(elsewhere)
    assert not VenueRegistry(ws, user_root=False).has("venue/outside")


def test_layers_keep_every_definition(tmp_path: Path, orange_home: Path) -> None:
    user, ws = dirs(tmp_path)
    (user / "n.yaml").write_text(yaml.safe_dump(profile("venue/neurips")), encoding="utf-8")
    registry = VenueRegistry(ws, user_root=user)
    assert [e.layer for e in registry.layers_of("venue/neurips")] == ["user", "builtin"]
    assert registry.entry("venue/neurips", "builtin").profile.name.en != "Mine"
    with pytest.raises(VenueNotFound):
        registry.entry("venue/neurips", "workspace")
    before = (registry.signature(), registry.generation)
    assert not registry.refresh()
    (user / "n.yaml").write_text(yaml.safe_dump(profile("venue/neurips", name="Again")), encoding="utf-8")
    assert registry.signature() != before[0]
    assert registry.refresh() and registry.generation == before[1] + 1
    assert registry.get("venue/neurips").name.en == "Again"


def test_a_source_is_a_page_or_the_users_statement() -> None:
    base = {"retrieved_at": "2026-12-01"}
    for entry in ({"source_url": "https://a.org"}, {"own_statement": True}):
        VenueProfile.model_validate(profile(field_provenance={"scope": {**base, **entry}}))
    for entry in ({}, {"source_url": "https://a.org", "own_statement": True}, {"own_statement": False}):
        with pytest.raises(ValidationError, match="source_url"):
            VenueProfile.model_validate(profile(field_provenance={"scope": {**base, **entry}}))
    assert VenueProfile.model_validate(profile(acceptance_rate={"value": 0.2})).acceptance_rate.source is None
    assert VenueProfile.model_validate(profile(schema_version=1)).schema_version == 1
