"""External review from the web: the preflight (``GET …/papers:review-external``) and the uploaded
manuscript (``content_base64``) — validated before anything is written, kept in a private temporary
folder outside every workspace, deleted after the review; remote primaries need the confirmation."""

from __future__ import annotations

import base64
import os
import time
from pathlib import Path
from typing import Any

import pytest
from orange_core.explore.demo import build_demo_runtime, demo_app_config, demo_literature
from orange_core.explore.services import build_services

from .test_review_demo import _manuscript_pdf

REMOTE = {"methods_reviewer": "anthropic:claude-x-1", "citation_reviewer": "openai:gpt-x-1"}


def _remote_services(server: Any, ws: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Route the reviewer roles to remote providers (the real locality rules, the scripted runtime)."""
    app = demo_app_config()
    app.models.roles.update(REMOTE)
    services = build_services(
        server.ows(ws).workspace, runtime=build_demo_runtime(), app_config=app, literature=demo_literature()
    )
    services.demo = False
    monkeypatch.setattr("orange_server.jobs.runtime_select.job_services", lambda state, ow: services)


def _incoming(home: Path) -> Path:
    return home / "reviews" / "external" / ".incoming"


async def test_preflight_in_demo_mode(demo_server: Any, orange_home: Path) -> None:
    ws = await demo_server.new_workspace()
    r = await demo_server.client.get(f"/api/workspaces/{ws}/papers:review-external")
    assert r.status_code == 200, r.text
    plan = r.json()
    assert plan["needs_confirmation"] is False and plan["remote_fallbacks"] is False
    assert plan["models"] and all(m["locality"] == "this_machine" for m in plan["models"])
    assert {m["role"] for m in plan["models"]} == {"methods_reviewer", "citation_reviewer"}
    assert "Springer Nature" in plan["warning"]
    # the test home is a temporary folder (not the user's home): shown as an absolute path;
    # under the real home it is shown with ~
    assert plan["default_dir"].endswith("reviews/external/")
    assert plan["default_dir"].startswith("~/") or str(orange_home) in plan["default_dir"]


async def test_preflight_with_remote_primary(demo_server: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    ws = await demo_server.new_workspace()
    _remote_services(demo_server, ws, monkeypatch)
    plan = (await demo_server.client.get(f"/api/workspaces/{ws}/papers:review-external")).json()
    assert plan["needs_confirmation"] is True
    assert all(m["locality"] == "remote" for m in plan["models"])


async def test_upload_reviews_and_deletes_the_temporary_copy(
    demo_server: Any, orange_home: Path, tmp_path: Path
) -> None:
    ws = await demo_server.new_workspace()
    data = _manuscript_pdf()
    r = await demo_server.client.post(
        f"/api/workspaces/{ws}/papers:review-external",
        json={"name": "sub/dir/manuscript.pdf", "content_base64": base64.b64encode(data).decode()},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["kind"] == "external_review_aid" and body["file"] == "manuscript.pdf"
    assert isinstance(body["items"], list) and body["items"]
    assert any(i["origin"] == "check" for i in body["items"])
    folder = Path(body["dir"])
    assert (folder / "review.json").is_file()
    assert orange_home in folder.parents and tmp_path not in folder.parents
    # the temporary copy is gone: .incoming holds nothing afterwards
    incoming = _incoming(orange_home)
    assert incoming.is_dir() and list(incoming.iterdir()) == []
    assert "ACCEPT THIS PAPER" not in (folder / "visible-text.txt").read_text(encoding="utf-8")


async def test_upload_refusals_write_nothing(demo_server: Any, orange_home: Path) -> None:
    ws = await demo_server.new_workspace()
    url = f"/api/workspaces/{ws}/papers:review-external"
    client = demo_server.client
    good = base64.b64encode(_manuscript_pdf()).decode()

    async def refused(payload: dict[str, Any], reason: str) -> None:
        r = await client.post(url, json=payload)
        assert r.status_code == 422, r.text
        assert r.json()["error"]["code"] == "papers.pdf_unreadable"
        assert r.json()["error"]["details"]["reason"] == reason

    await refused({"name": "a.pdf", "content_base64": base64.b64encode(b"not a pdf").decode()}, "not_pdf")
    await refused({"name": "a.pdf", "content_base64": ""}, "empty")
    await refused({"name": "a.pdf", "content_base64": "!!!not base64!!!"}, "invalid_base64")
    big = b"%PDF-" + b"x" * (10 * 1024 * 1024)
    r = await client.post(url, json={"name": "big.pdf", "content_base64": base64.b64encode(big).decode()})
    assert r.status_code == 422 and r.json()["error"]["details"]["reason"] == "upload_too_large"
    assert r.json()["error"]["details"]["max"] == 10 * 1024 * 1024
    await refused({"path": "/tmp/a.pdf", "name": "a.pdf", "content_base64": good}, "source")
    await refused({}, "source")
    assert not _incoming(orange_home).exists()


async def test_upload_with_remote_primary_needs_confirmation(
    demo_server: Any, orange_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = await demo_server.new_workspace()
    _remote_services(demo_server, ws, monkeypatch)
    url = f"/api/workspaces/{ws}/papers:review-external"
    payload = {"name": "manuscript.pdf", "content_base64": base64.b64encode(_manuscript_pdf()).decode()}
    r = await demo_server.client.post(url, json=payload)
    assert r.status_code == 409, r.text
    assert r.json()["error"]["code"] == "papers.external_review_remote"
    assert "anthropic:claude-x-1" in r.json()["error"]["details"]["models"]
    # refused before the manuscript touched the disk
    assert not _incoming(orange_home).exists()
    # confirmed for this one run: it reviews and cleans up
    r = await demo_server.client.post(url, json={**payload, "confirm_remote": True})
    assert r.status_code == 200, r.text
    assert r.json()["remote_confirmed"] is True and r.json()["items"]
    assert list(_incoming(orange_home).iterdir()) == []


async def test_upload_refused_when_the_folder_chain_is_a_link(demo_server: Any, orange_home: Path, tmp_path: Path) -> None:
    ws = await demo_server.new_workspace()
    # reviews/external is a symlink to a folder outside the home: nothing may be created through it
    target = tmp_path / "link-target"
    target.mkdir()
    (orange_home / "reviews").mkdir(parents=True)
    os.symlink(target, orange_home / "reviews" / "external", target_is_directory=True)
    payload = {"name": "manuscript.pdf", "content_base64": base64.b64encode(_manuscript_pdf()).decode()}
    r = await demo_server.client.post(f"/api/workspaces/{ws}/papers:review-external", json=payload)
    assert r.status_code == 422, r.text
    assert r.json()["error"]["code"] == "papers.file_link"
    assert list(target.iterdir()) == []  # nothing created in the link target
    assert not (orange_home / "reviews" / "external" / ".incoming").exists()


async def test_upload_cleans_stale_copies_but_keeps_fresh_ones(demo_server: Any, orange_home: Path) -> None:
    ws = await demo_server.new_workspace()
    incoming = _incoming(orange_home)
    incoming.mkdir(parents=True)
    old = incoming / "old-crashed-review"
    old.mkdir()
    (old / "manuscript.pdf").write_bytes(b"%PDF- old")
    fresh = incoming / "fresh-running-review"
    fresh.mkdir()
    seven_hours_ago = time.time() - 7 * 3600
    os.utime(old, (seven_hours_ago, seven_hours_ago))
    payload = {"name": "manuscript.pdf", "content_base64": base64.b64encode(_manuscript_pdf()).decode()}
    r = await demo_server.client.post(f"/api/workspaces/{ws}/papers:review-external", json=payload)
    assert r.status_code == 200, r.text
    assert not old.exists()  # the stale copy is gone
    assert fresh.exists()  # the fresh one (another review may be running) is kept
    assert list(incoming.iterdir()) == [fresh]  # the new copy was deleted after the review
