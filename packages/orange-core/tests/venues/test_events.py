from __future__ import annotations

from datetime import UTC, datetime

import pytest
from orange_core.config import load_project_config
from orange_core.errors import ConflictError, ValidationFailed
from orange_core.events import Actor, registered_slices
from orange_core.venues import events as venue_events
from orange_core.venues.importers import import_csv
from orange_core.venues.loader import VenueRegistry

NOW = datetime(2026, 11, 27, 13, tzinfo=UTC)


def test_slice_is_registered():
    spec = registered_slices()["venues"]
    assert set(spec.reducers) == {"venue.imported", "venue.targets_changed", "venue.profile_changed"}
    assert (
        "orange_core.venues.events"
        in __import__("orange_core.events", fromlist=["SLICE_MODULES"]).SLICE_MODULES
    )


def test_workspace_starts_with_empty_venues_slice(workspace):
    assert workspace.state.venues == venue_events.initial_state()


def test_record_import_is_projected_and_idempotent(workspace, tmp_path):
    csv_path = tmp_path / "jcr.csv"
    csv_path.write_text("name,issn,tier\nJ,0018-9448,Q1\n", encoding="utf-8")
    (result,) = import_csv(csv_path, system="jcr", edition="JCR 2025")
    event = venue_events.record_import(workspace, result)
    assert event.type == "venue.imported" and event.subject == "jcr-jcr-2025"
    entry = workspace.state.venues["imports"]["jcr-jcr-2025"]
    assert entry["count"] == 1 and entry["system"] == "jcr" and entry["warnings"] == ["jcr_year_warning"]
    assert entry["seq"] == event.seq
    again = venue_events.record_import(workspace, result)
    assert again.seq == event.seq  # same idempotency key: not written twice
    rows = workspace.query_entities("venue_import")
    assert [r["id"] for r in rows] == ["jcr-jcr-2025"]
    rebuilt = workspace.rebuild_state()
    assert rebuilt.venues["imports"]["jcr-jcr-2025"]["count"] == 1


def test_set_targets_writes_config_and_event(workspace):
    reg = VenueRegistry.for_workspace(workspace, user_root=False)
    event = venue_events.set_targets(
        workspace,
        [
            {"id": "neurips", "priority": "primary"},
            "ccf-b-ai-ml-conf",
            {"id": "tier/sci-q1-comp-mechanics", "priority": "fallback"},
        ],
        save_threshold="meets",
        systems=["ccf", "jcr"],
        registry=reg,
        actor=Actor.user("web"),
    )
    assert event.type == "venue.targets_changed" and event.subject == workspace.id
    assert event.actor.id == "web"
    expected = [
        {"id": "venue/neurips", "priority": "primary"},
        {"id": "tier/ccf-b-ai-ml-conf", "priority": "primary"},
        {"id": "tier/sci-q1-comp-mechanics", "priority": "fallback"},
    ]
    assert event.data["targets"] == expected
    state = workspace.state.venues
    assert state["targets"] == expected
    assert state["save_threshold"] == "meets" and state["systems"] == ["ccf", "jcr"]
    assert state["targets_revision"] == 1
    # orange.toml is the authority and was updated
    cfg = load_project_config(workspace.paths.orange_toml)
    assert [(t.id, t.priority) for t in cfg.venues.targets] == [(t["id"], t["priority"]) for t in expected]
    assert cfg.venues.save_threshold == "meets" and cfg.venues.systems == ["ccf", "jcr"]
    assert workspace.config.venues.save_threshold == "meets"
    types = [e.type for e in workspace.events.read_all()]
    assert types[-2:] == ["config.changed", "venue.targets_changed"]
    rows = workspace.query_entities("venue_targets")
    assert rows[0]["revision"] == 1

    # second change with the right revision; threshold/systems untouched when not given
    venue_events.set_targets(workspace, ["iclr"], expected_revision=1, registry=reg)
    assert workspace.state.venues["targets"] == [{"id": "venue/iclr", "priority": "primary"}]
    assert workspace.state.venues["save_threshold"] == "meets"
    assert workspace.state.venues["targets_revision"] == 2

    with pytest.raises(ConflictError):
        venue_events.set_targets(workspace, ["neurips"], expected_revision=1, registry=reg)


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"targets": ["no-such-venue"]}, "unknown venue target"),
        ({"targets": ["neurips", "venue/neurips"]}, "duplicate"),
        ({"targets": ["neurips"], "save_threshold": "below"}, "save_threshold"),
        ({"targets": ["neurips"], "systems": ["ccf", "impact"]}, "unknown evaluation systems"),
    ],
)
def test_set_targets_validation(workspace, kwargs, match):
    reg = VenueRegistry.for_workspace(workspace, user_root=False)
    targets = kwargs.pop("targets")
    with pytest.raises(ValidationFailed, match=match):
        venue_events.set_targets(workspace, targets, registry=reg, **kwargs)
    assert workspace.state.venues["targets_revision"] == 0


def test_set_targets_uses_workspace_registry_by_default(workspace):
    profile_dir = workspace.root / ".orange" / "venues"
    profile_dir.mkdir(parents=True)
    (profile_dir / "lab.yaml").write_text(
        "id: venue/lab-journal\nkind: venue\nprofile_version: '1'\nname: Lab Journal\nvenue_type: journal\n"
        "discipline: engineering\nscope: {summary: Lab work}\ndefault_confidence: low\n",
        encoding="utf-8",
    )
    event = venue_events.set_targets(workspace, ["lab-journal"])
    assert event.data["targets"] == [{"id": "venue/lab-journal", "priority": "primary"}]


def test_set_targets_canonicalises_system_aliases_and_id_case(workspace):
    reg = VenueRegistry.for_workspace(workspace, user_root=False)
    event = venue_events.set_targets(
        workspace, ["NeurIPS"], systems=["ccf", "cas", "CAS2025", "pku"], registry=reg
    )
    assert event.data["targets"] == [{"id": "venue/neurips", "priority": "primary"}]
    assert event.data["systems"] == ["ccf", "cas2025", "pku_core"]
    cfg = load_project_config(workspace.paths.orange_toml)
    assert cfg.venues.systems == ["ccf", "cas2025", "pku_core"]
