"""Verdicts made against an own profile that has changed since are marked outdated; built-in releases
never outdate anything."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml
from orange_core.explore.pipelines import _record_assessed
from orange_core.points import PointService
from orange_core.points.staleness import profile_outdated
from orange_core.shared_types import VenueVerdict, VerdictLevel
from orange_core.venues import own
from orange_core.venues.loader import VenueRegistry
from orange_core.workspace import Workspace, open_workspace

TODAY = date(2026, 12, 29)


def data(pid: str = "venue/mine", **over: Any) -> dict[str, Any]:
    out = {
        "id": pid,
        "kind": "venue",
        "profile_version": "2026.12.0",
        "name": "Mine",
        "venue_type": "journal",
        "discipline": "cs",
        "scope": {"summary": "Things."},
    }
    out.update(over)
    return out


@pytest.fixture
def reg(tmp_path: Path, workspace: Workspace) -> VenueRegistry:
    return VenueRegistry(workspace.root, user_root=tmp_path / "user")


def put(reg: VenueRegistry, layer: str, payload: Any, name: str = "p.yaml") -> Path:
    root = reg.layer_root(layer)
    assert root is not None
    root.mkdir(parents=True, exist_ok=True)
    path = root / name
    path.write_text(payload if isinstance(payload, str) else yaml.safe_dump(payload), encoding="utf-8")
    reg.reload()
    return path


def verdict(reg: VenueRegistry, target: str = "venue/mine", *, legacy: bool = False) -> VenueVerdict:
    entry = reg.entry(target)
    return VenueVerdict(
        target_id=target,
        level=VerdictLevel.MEETS,
        profile_version=entry.profile.profile_version,
        profile_layer=None if legacy else entry.layer,
        profile_digest=None if legacy or entry.layer == "builtin" else own.profile_digest(entry.profile),
        profile_name=None if legacy else entry.profile.name.en,
    )


def test_replaced_and_deleted_replacements(reg: VenueRegistry) -> None:
    made_builtin = verdict(reg, "venue/neurips")
    assert not profile_outdated(made_builtin, reg)
    path = put(reg, "user", data("venue/neurips"))
    assert profile_outdated(made_builtin, reg)
    made_own = verdict(reg, "venue/neurips")
    assert not profile_outdated(made_own, reg)
    path.unlink()
    reg.reload()
    assert profile_outdated(made_own, reg)


def test_content_decides_not_the_layer_or_version(reg: VenueRegistry) -> None:
    path = put(reg, "user", data())
    made = verdict(reg)
    path.unlink()
    put(reg, "workspace", data(profile_version="2027.01.0"))
    assert not profile_outdated(made, reg)
    put(reg, "workspace", data(template="x"))  # a hand edit that forgot the version
    assert profile_outdated(made, reg)


@pytest.mark.parametrize(("target", "below"), [("venue/neurips", "builtin"), ("venue/mine", "user")])
def test_a_temporarily_broken_replacement_is_not_judged(reg: VenueRegistry, target: str, below: str) -> None:
    if below == "user":
        put(reg, "user", data(template="old"))
    put(reg, "workspace", data(target))
    made = verdict(reg, target)
    path = put(reg, "workspace", "id: [")
    assert reg.entry(target).layer == below
    assert not profile_outdated(made, reg)
    path.unlink()
    reg.reload()
    assert profile_outdated(made, reg)


def test_legacy_verdicts_no_profile_and_builtin_releases(reg: VenueRegistry) -> None:
    path = put(reg, "user", data())
    legacy = verdict(reg, legacy=True)
    assert not profile_outdated(legacy, reg)
    put(reg, "user", data(profile_version="2027.01.0"))
    assert profile_outdated(legacy, reg)
    path.unlink()
    reg.reload()
    assert not profile_outdated(legacy, reg)
    newer = verdict(reg, "venue/neurips").model_copy(update={"profile_version": "1999.01.0"})
    assert not profile_outdated(newer, reg)


def test_marking_replays_and_is_cleared_by_a_new_assessment(reg: VenueRegistry, workspace: Workspace) -> None:
    put(reg, "workspace", data())
    points = PointService(workspace)
    pid = points.create_candidate(title="T", problem="p", hypothesis="h", method="m").id
    points.record_venue_verdicts(pid, [verdict(reg), verdict(reg, "venue/neurips")])
    assert points.outdate_profile_verdicts(reg) == []
    def best(listed: PointService) -> str | None:
        return next(row for row in listed.list() if row.id == pid).best_target

    put(reg, "workspace", data(template="x"))
    assert points.outdate_profile_verdicts(reg) == [pid]
    point = points.get(pid)
    assert point.outdated_verdicts == ["venue/mine"]
    assert point.outdated_reasons == {"venue/mine": "profile_changed"}
    assert not point.flags.stale
    assert best(points) == "venue/neurips"  # nothing rests on the outdated verdict
    count = len(list(workspace.events.read_all()))
    assert points.outdate_profile_verdicts(reg) == []
    assert len(list(workspace.events.read_all())) == count

    root = workspace.root
    workspace.close()
    again = open_workspace(root)
    try:
        replayed = PointService(again)
        assert replayed.get(pid).outdated_reasons == {"venue/mine": "profile_changed"}
        replayed.record_venue_verdicts(pid, [verdict(reg)])
        assert replayed.get(pid).outdated_verdicts == [] and replayed.get(pid).outdated_reasons == {}
    finally:
        again.close()


def test_a_profile_saved_while_the_judges_worked(reg: VenueRegistry, workspace: Workspace) -> None:
    put(reg, "workspace", data())
    points = PointService(workspace)
    pid = points.create_candidate(title="T", problem="p", hypothesis="h", method="m").id
    services = SimpleNamespace(workspace=workspace, points=points, venues=reg)
    made = verdict(reg).model_dump(mode="json")
    saved = own.save_profile(
        VenueRegistry(workspace.root, user_root=False),
        "workspace",
        data(template="x"),
        expected_revision=own.file_revision((reg.layer_root("workspace") / "p.yaml").read_bytes()),
        today=TODAY,
    )
    assert saved.changed
    _record_assessed(services, pid, made, "idem-1")
    point = points.get(pid)
    assert point.venue_fit[0].profile_version == "2026.12.0"
    assert point.outdated_verdicts == ["venue/mine"]
    count = len(list(workspace.events.read_all()))
    _record_assessed(services, pid, made, "idem-1")
    assert len(list(workspace.events.read_all())) == count
