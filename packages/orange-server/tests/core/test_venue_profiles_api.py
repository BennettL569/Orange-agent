"""Own venue profiles over HTTP: save / copy / import / export, conflicts, deletion of a profile in
use, outdated verdicts, the OpenAlex draft and the file routes."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import yaml
from orange_core.paths import orange_home
from orange_core.shared_types import VenueVerdict, VerdictLevel
from orange_core.venues import own

OWN = {"own_statement": True, "retrieved_at": "2026-12-01"}
BASE = "/api/venues/profiles"


def profile(pid: str = "venue/mine", **over: Any) -> dict[str, Any]:
    out = {
        "id": pid,
        "kind": pid.split("/")[0],
        "name": {"en": "Mine"},
        "venue_type": "journal",
        "discipline": "cs",
        "default_confidence": "medium",
        "scope": {"summary": {"en": "Things."}},
        "field_provenance": {"scope": OWN},
    }
    out.update(over)
    return out


def create(api: Any, ws_id: str | None, pid: str = "venue/mine", layer: str = "workspace", **over: Any) -> Any:
    return api.put(
        f"{BASE}/{pid}", {"layer": layer, "workspace": ws_id, "profile": profile(pid, **over)}
    )


def events(ow: Any, kind: str) -> list[Any]:
    return [e for e in ow.workspace.events.read_all() if e.type == kind]


def judged(ow: Any, target: str, title: str = "Point") -> str:
    """A scored point with a verdict against ``target`` as it is now."""
    ow.check_venue_files()
    entry = ow.venues.entry(target)
    pid = ow.points.add_user_point(title).id
    ow.points.record_venue_verdicts(
        pid,
        [
            VenueVerdict(
                target_id=target,
                level=VerdictLevel.MEETS,
                profile_version=entry.profile.profile_version,
                profile_layer=entry.layer,
                profile_digest=own.profile_digest(entry.profile) if entry.layer != "builtin" else None,
                profile_name=entry.profile.name.en,
            )
        ],
    )
    return pid


def test_create_update_export_import_round_trip(api: Any, ws_id: str, ow: Any, err: Any, tmp_path: Path) -> None:
    made = create(api, ws_id)
    assert made.status_code == 201, made.text
    body = made.json()
    assert (body["layer"], body["file"], body["changed"]) == ("workspace", "venue-mine.yaml", True)
    assert body["summary"]["editable"] is True and body["unconfirmed_fields"] == []
    assert body["expiry"] == {"scope": "2028-12-01"}
    assert str(tmp_path) not in made.text
    update = {
        "layer": "workspace",
        "workspace": ws_id,
        "profile": body["profile"],
        "expected_revision": body["revision"],
    }
    same = api.put(f"{BASE}/venue/mine", update)
    assert same.status_code == 200 and same.json()["changed"] is False
    update["profile"] = body["profile"] | {"template": "LNCS"}
    changed = api.put(f"{BASE}/venue/mine", update).json()
    assert changed["summary"]["profile_version"].endswith(".1") and changed["unconfirmed_fields"] == ["template"]
    err(api.put(f"{BASE}/venue/mine", update), 409, "venues.profile_conflict")
    assert [e.data["action"] for e in events(ow, "venue.profile_changed")] == ["created", "updated"]

    exported = api.get(f"{BASE}/venue/mine/export", params={"workspace": ws_id}).json()
    assert exported["filename"] == "venue-mine.yaml"
    err(
        api.post(f"{BASE}/import", {"yaml": exported["yaml"], "layer": "workspace", "workspace": ws_id}),
        409,
        "venues.profile_collision",
    )
    taken = api.post(f"{BASE}/import", {"yaml": exported["yaml"], "layer": "user", "id": "venue/other"})
    assert taken.status_code == 201, taken.text
    assert taken.json()["dropped_statements"] == ["scope"]
    assert taken.json()["unconfirmed_fields"] == ["scope", "template"]
    assert (orange_home() / "venues" / "venue-other.yaml").is_file()

    listed = api.get(f"/api/workspaces/{ws_id}/venues").json()
    mine = {p["id"]: p for p in listed["profiles"] if p["id"] in ("venue/mine", "venue/other")}
    assert {(p["layer"], p["editable"]) for p in mine.values()} == {("workspace", True), ("user", True)}
    assert listed["broken"] == []


def test_replacing_a_builtin_keeps_the_original(api: Any, ws_id: str, err: Any) -> None:
    refused = err(create(api, ws_id, "venue/neurips"), 409, "venues.profile_collision")
    assert refused["details"]["layers"] == ["builtin"]
    made = api.put(
        f"{BASE}/venue/neurips",
        {"layer": "workspace", "workspace": ws_id, "profile": profile("venue/neurips"), "replace": True},
    )
    assert made.status_code == 201, made.text
    assert made.json()["summary"]["replaces"] == ["builtin"]
    query = {"workspace": ws_id}
    original = api.get(f"{BASE}/venue/neurips", params=query | {"layer": "builtin"}).json()
    assert original["layer"] == "builtin" and original["revision"] is None
    assert original["profile"]["name"]["en"] != "Mine"
    gone = api.delete(f"{BASE}/venue/neurips", params=query | {"layer": "workspace"})
    assert gone.status_code == 200, gone.text
    assert api.get(f"{BASE}/venue/neurips", params=query).json()["layer"] == "builtin"


def test_invalid_profiles_and_check(api: Any, ws_id: str, err: Any) -> None:
    bad = err(create(api, ws_id, issn="secret-value"), 422, "venues.profile_invalid")
    assert [(e["field"], e["code"]) for e in bad["details"]["errors"]] == [("issn", "invalid_issn")]
    assert "secret-value" not in str(bad)
    err(api.put(f"{BASE}/venue/other", {"layer": "user", "profile": profile()}), 422, "venues.profile_invalid")
    err(api.put(f"{BASE}/venue/mine", {"layer": "workspace", "profile": profile()}), 422, "validation_failed")
    check = api.post(f"{BASE}/check", {"yaml": "a: [\n"}, params={"locale": "zh-CN"}).json()
    assert check["ok"] is False and check["errors"][0]["code"] == "yaml_syntax"
    assert "YAML" in check["errors"][0]["message"]
    ok = api.post(f"{BASE}/check", {"profile": profile(profile_version="1")}).json()
    assert ok == {"ok": True, "errors": [], "unconfirmed_fields": [], "stale_fields": []}


def test_delete_in_use_lists_every_use(api: Any, ws_id: str, ow: Any, err: Any) -> None:
    assert create(api, ws_id).status_code == 201
    target = {"targets": [{"id": "venue/mine", "priority": "primary"}]}
    assert api.patch(f"/api/workspaces/{ws_id}/config", {"venues": target}).status_code == 200
    pid = judged(ow, "venue/mine")
    wanted = ow.points.add_user_point("Wants it", venue="venue/mine").id
    paper = ow.papers.create(title="A paper", venue="venue/mine")
    url = f"{BASE}/venue/mine"
    params = {"layer": "workspace", "workspace": ws_id}
    refused = err(api.delete(url, params=params), 409, "venues.profile_in_use")
    usage = refused["details"]["usage"]
    assert [t["target"] for t in usage["targets"]] == ["venue/mine"]
    assert [p["id"] for p in usage["points"]] == [wanted]
    assert [p["id"] for p in usage["papers"]] == [paper.id]
    assert usage["verdicts"] == 1 and usage["falls_back_to"] is None
    done = api.delete(url, params=params | {"force": True})
    assert done.status_code == 200, done.text
    kept = ow.points.get(pid)
    assert kept.venue_fit[0].profile_name == "Mine" and kept.outdated_verdicts == []
    folder = next(d for d in (ow.root / "points").iterdir() if d.name.startswith(pid))
    view = (folder / "venue-fit.md").read_text(encoding="utf-8")
    assert "venue/mine" in view and "Profile: venue/mine" in view
    assert api.patch(f"/api/workspaces/{ws_id}/config", {"venues": {"targets": []}}).status_code == 200


def test_changes_outdate_only_that_targets_verdicts(api: Any, ws_id: str, ow: Any, state: Any, tmp_path: Path) -> None:
    assert create(api, None, layer="user").status_code == 201
    second = api.post("/api/workspaces", {"path": str(tmp_path / "second"), "init": True, "name": "Second"})
    other = state.workspaces.get(second.json()["id"])
    pid = judged(ow, "venue/mine")
    ow.points.record_venue_verdicts(
        pid, [VenueVerdict(target_id="venue/neurips", level=VerdictLevel.BELOW, profile_layer="builtin")]
    )
    other_pid = judged(other, "venue/mine")
    detail = api.get(f"{BASE}/venue/mine").json()
    saved = api.put(
        f"{BASE}/venue/mine",
        {"layer": "user", "profile": detail["profile"] | {"template": "x"}, "expected_revision": detail["revision"]},
    )
    assert saved.status_code == 200, saved.text
    for workspace, point_id in ((ow, pid), (other, other_pid)):
        point = workspace.points.get(point_id)
        assert point.outdated_verdicts == ["venue/mine"], workspace.id
        assert point.outdated_reasons == {"venue/mine": "profile_changed"}
        assert not point.flags.stale
    shown = api.get(f"/api/workspaces/{ws_id}/points/{pid}").json()
    assert shown["outdated_reasons"] == {"venue/mine": "profile_changed"}

    # a hand edit that keeps the version is seen on the next request
    third = judged(ow, "venue/mine", "Third")
    assert ow.points.get(third).outdated_verdicts == []
    path = orange_home() / "venues" / "venue-mine.yaml"
    path.write_text(path.read_text(encoding="utf-8").replace("Things.", "Other."), encoding="utf-8")
    assert api.get(f"/api/workspaces/{ws_id}/points/{third}").json()["outdated_verdicts"] == ["venue/mine"]


def test_profile_files_repair_and_delete(api: Any, ws_id: str, ow: Any, err: Any) -> None:
    folder = ow.root / ".orange" / "venues"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "bad.yaml").write_text("id: [\n", encoding="utf-8")
    listed = api.get(f"/api/workspaces/{ws_id}/venues").json()
    assert [(b["layer"], b["file"], b["errors"][0]["code"]) for b in listed["broken"]] == [
        ("workspace", "bad.yaml", "yaml_syntax")
    ]
    url = "/api/venues/profile-files/workspace/bad.yaml"
    query = {"workspace": ws_id}
    got = api.get(url, params=query).json()
    assert got["yaml"] == "id: [\n" and got["errors"][0]["code"] == "yaml_syntax"
    fixed = yaml.safe_dump(profile(profile_version="1"))
    saved = api.put(url, {"yaml": fixed, "expected_revision": got["revision"]}, params=query)
    assert saved.status_code == 200, saved.text
    assert saved.json()["errors"] == [] and saved.json()["ids"] == ["venue/mine"]
    assert api.delete(url, params=query).status_code == 200
    assert not (folder / "bad.yaml").exists()
    err(api.get(url, params=query), 404, "venues.not_found")
    err(api.get("/api/venues/profile-files/workspace/..%2Fx.yaml", params=query), 404, "not_found")


def test_openalex_draft(api: Any, ws_id: str, state: Any, err: Any) -> None:
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        source = {
            "id": "https://openalex.org/S1",
            "display_name": "Journal of Things",
            "issn_l": "0021-9991",
            "type": "journal",
            "works_count": 3,
        }
        if request.url.path.startswith("/sources/"):
            return httpx.Response(200, json=source)
        if request.url.path == "/sources":
            twin = source | {"id": "https://openalex.org/S2", "display_name": "Journal of Other Things"}
            return httpx.Response(200, json={"results": [source, twin]})
        return httpx.Response(200, json={"results": [], "group_by": [], "meta": {"count": 0}})

    state.extras["venues.http_transport"] = httpx.MockTransport(handler)
    url = f"{BASE}/draft"
    several = api.post(url, {"from": "openalex", "query": "Things"}).json()
    assert several["profile"] is None and [c["openalex_id"] for c in several["candidates"]] == ["S1", "S2"]
    one = api.post(url, {"from": "openalex", "query": "journal of things"}).json()
    assert one["profile"]["openalex_id"] == "S1" and one["suggested_id"] == "venue/journal-of-things"
    assert api.get(f"{BASE}/venue/journal-of-things").status_code == 404
    seen = len(requests)
    assert api.patch(f"/api/workspaces/{ws_id}/config", {"literature": {"external_search": "off"}}).status_code == 200
    err(api.post(url, {"from": "openalex", "query": "x", "workspace": ws_id}), 409, "venues.offline")
    assert len(requests) == seen


def test_openalex_draft_by_issn_nothing_found_and_no_request_when_off(
    api: Any, ws_id: str, state: Any, err: Any, monkeypatch: Any
) -> None:
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        source = {"id": "https://openalex.org/S1", "display_name": "Journal of Things", "issn_l": "0021-9991"}
        if request.url.path == "/sources" and "0021-9991" in str(request.url):
            return httpx.Response(200, json={"results": [source]})
        if request.url.path.startswith("/sources/"):
            return httpx.Response(200, json=source)
        return httpx.Response(200, json={"results": [], "group_by": [], "meta": {"count": 0}})

    state.extras["venues.http_transport"] = httpx.MockTransport(handler)
    url = f"{BASE}/draft"
    found = api.post(url, {"from": "openalex", "query": "0021-9991"}).json()
    assert found["profile"]["openalex_id"] == "S1" and found["candidates"] == []
    assert api.post(url, {"from": "openalex", "query": "Nothing like it"}).json() == {
        "profile": None,
        "suggested_id": None,
        "candidates": [],
    }
    seen = len(requests)
    sources = {"literature": {"sources": ["arxiv"]}}
    assert api.patch(f"/api/workspaces/{ws_id}/config", sources).status_code == 200
    off = err(api.post(url, {"from": "openalex", "query": "x", "workspace": ws_id}), 409, "venues.offline")
    assert off["details"]["reason"] == "openalex_disabled"
    monkeypatch.setattr(state.settings, "runtime_mode", "demo")
    demo = err(api.post(url, {"from": "openalex", "query": "x"}), 409, "venues.offline")
    assert demo["details"]["reason"] == "demo"
    assert len(requests) == seen


def test_copy_draft_saved_over_http(api: Any, ws_id: str) -> None:
    body = {"from": "copy", "source_id": "venue/neurips", "new_id": "venue/my-neurips", "workspace": ws_id}
    draft = api.post(f"{BASE}/draft", body).json()["profile"]
    made = api.put(f"{BASE}/venue/my-neurips", {"layer": "workspace", "workspace": ws_id, "profile": draft})
    assert made.status_code == 201, made.text
    original = api.get(f"{BASE}/venue/neurips").json()["profile"]
    assert made.json()["profile"]["scope"] == original["scope"]
    assert made.json()["profile"]["field_provenance"] == original["field_provenance"]
