"""The read-only paper values view (``GET …/papers/{pid}/values``): keys used in the body, unknown
keys, excluded runs, and the guarantee that nothing is written and no event is appended."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any


def _run_source(root: Path, metrics: dict[str, Any], seed: int = 7) -> Path:
    root.mkdir(parents=True)
    (root / "run.json").write_text(json.dumps({"seed": seed, "exit_code": 0}), "utf-8")
    (root / "metrics.json").write_text(json.dumps(metrics), "utf-8")
    (root / "stdout.log").write_text("done\n", "utf-8")
    return root


def _folder_state(folder: Path) -> dict[str, tuple[str, float]]:
    return {
        p.relative_to(folder).as_posix(): (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns)
        for p in sorted(folder.rglob("*"))
        if p.is_file()
    }


def test_values_view_is_read_only_and_scans_the_body(api: Any, ws_id: str, ow: Any, tmp_path: Path) -> None:
    point = api.post(f"/api/workspaces/{ws_id}/points", {"idea": "Rank matters"}).json()["id"]
    imported = api.post(
        f"/api/workspaces/{ws_id}/runs:import",
        {
            "path": str(_run_source(tmp_path / "run", {"acc": 0.93})),
            "title": "Sweep",
            "point": point,
            "mark": "for_paper",
        },
    ).json()
    rid = imported["run"]["id"]
    paper = api.post(f"/api/workspaces/{ws_id}/papers", {"title": "Graph transfer", "points": [point]}).json()
    folder = Path(ow.workspace.root) / paper["dir"]
    (folder / "sections" / "introduction.tex").write_text(
        f"\\section{{Introduction}}\nWe reach \\ov{{{rid}.acc.s7}} and \\ovn{{{rid}.nope}}.\n",
        encoding="utf-8",
    )
    before_events = len(ow.workspace.events.read_all())
    before_files = _folder_state(folder)
    view = api.get(f"/api/workspaces/{ws_id}/papers/{paper['id']}/values").json()
    assert view["paper"] == paper["id"] and view["file"] == f"{paper['dir']}/orange-values.tex"
    assert [v["key"] for v in view["values"]] == [f"{rid}.acc.s7"]
    value = view["values"][0]
    assert value["run"] == rid and value["text"] == "0.93" and value["entry"]
    assert view["runs"] == [rid] and view["excluded"] == [] and view["unused_formats"] == []
    assert view["keys_used"] == [f"{rid}.acc.s7", f"{rid}.nope"]  # sorted
    assert view["unknown_keys"] == [f"{rid}.nope"]
    # nothing written, no event appended
    assert len(ow.workspace.events.read_all()) == before_events
    assert _folder_state(folder) == before_files
    # the POST still writes (and is a different route)
    posted = api.post(f"/api/workspaces/{ws_id}/papers/{paper['id']}/values", {}).json()
    assert posted["values"] == view["values"] and "keys_used" not in posted


def test_values_view_excluded_runs(api: Any, ws_id: str, ow: Any, tmp_path: Path) -> None:
    point = api.post(f"/api/workspaces/{ws_id}/points", {"idea": "Rank matters"}).json()["id"]
    marked = api.post(
        f"/api/workspaces/{ws_id}/runs:import",
        {
            "path": str(_run_source(tmp_path / "a", {"acc": 0.9})),
            "title": "A",
            "point": point,
            "mark": "for_paper",
        },
    ).json()["run"]["id"]
    unmarked = api.post(
        f"/api/workspaces/{ws_id}/runs:import",
        {"path": str(_run_source(tmp_path / "b", {"acc": 0.5})), "title": "B", "point": point},
    ).json()["run"]["id"]
    voided = api.post(
        f"/api/workspaces/{ws_id}/runs:import",
        {"path": str(_run_source(tmp_path / "c", {"acc": 0.1})), "title": "C", "point": point},
    ).json()["run"]["id"]
    api.post(f"/api/workspaces/{ws_id}/runs/{voided}/mark", {"mark": "void", "reason": "bug"})
    paper = api.post(f"/api/workspaces/{ws_id}/papers", {"title": "T", "points": [point]}).json()
    folder = Path(ow.workspace.root) / paper["dir"]
    toml_path = folder / "paper.toml"
    toml_path.write_text(toml_path.read_text("utf-8").replace("runs = []", 'runs = ["R0099"]'), "utf-8")
    view = api.get(f"/api/workspaces/{ws_id}/papers/{paper['id']}/values").json()
    assert view["runs"] == [marked]
    assert {e["run"]: e["reason"] for e in view["excluded"]} == {
        unmarked: "not_marked",
        voided: "void",
        "R0099": "not_found",
    }
    assert all(v["run"] == marked for v in view["values"])


def test_values_view_linked_section_reports_keys_error(api: Any, ws_id: str, ow: Any, tmp_path: Path) -> None:
    paper = api.post(f"/api/workspaces/{ws_id}/papers", {"title": "T"}).json()
    folder = Path(ow.workspace.root) / paper["dir"]
    intro = folder / "sections" / "introduction.tex"
    intro.unlink()
    outside = tmp_path / "outside.tex"
    outside.write_text("\\section{Intro}\n\\ov{R0001.acc}\n", encoding="utf-8")
    os.symlink(outside, intro)
    before = len(ow.workspace.events.read_all())
    view = api.get(f"/api/workspaces/{ws_id}/papers/{paper['id']}/values").json()
    assert view["values"] == [] and view["keys_used"] is None and view["unknown_keys"] is None
    assert view["keys_error"]["code"] == "papers.file_link"
    assert view["keys_error"]["details"]["file"] == "sections/introduction.tex"
    assert len(ow.workspace.events.read_all()) == before
    assert outside.read_text("utf-8") == "\\section{Intro}\n\\ov{R0001.acc}\n"


def test_values_view_invalid_toml_is_the_post_error(api: Any, ws_id: str, ow: Any, err: Any) -> None:
    paper = api.post(f"/api/workspaces/{ws_id}/papers", {"title": "T"}).json()
    folder = Path(ow.workspace.root) / paper["dir"]
    (folder / "paper.toml").write_text("not a toml [", encoding="utf-8")
    err(api.get(f"/api/workspaces/{ws_id}/papers/{paper['id']}/values"), 422, "papers.config_invalid")
    err(api.get(f"/api/workspaces/{ws_id}/papers/W0042/values"), 404, "papers.not_found")
