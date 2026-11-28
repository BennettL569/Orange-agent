"""Regressions from the acceptance run, REST side (integrator pass)."""

from __future__ import annotations

from pathlib import Path
from typing import Any


def test_relative_workspace_paths_are_refused(api: Any, err: Any, tmp_path: Path, monkeypatch: Any) -> None:
    """A relative path was resolved against the server's working directory (the repo root)."""
    monkeypatch.chdir(tmp_path)
    e = err(api.post("/api/workspaces", {"path": "relative/dir", "init": True}), 422, "workspace.path_not_absolute")
    assert e["details"]["field"] == "path"
    assert not (tmp_path / "relative").exists()


def test_home_relative_paths_still_work(api: Any, tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    r = api.post("/api/workspaces", {"path": "~/research/x", "init": True, "name": "x"})
    assert r.status_code == 201, r.text
    assert r.json()["path"] == str((tmp_path / "research" / "x").resolve())


def test_app_config_patch_refuses_unknown_keys(api: Any, err: Any, state: Any) -> None:
    """``{"server": {"host": "0.0.0.0"}}`` was saved to config.toml (an unused, misleading key)."""
    e = err(api.patch("/api/config", {"server": {"host": "0.0.0.0"}}), 422, "config.unknown_key")
    assert e["details"]["key"] == "server.host"
    config_toml = Path(state.settings.home) / "config.toml"
    assert not config_toml.exists() or "0.0.0.0" not in config_toml.read_text(encoding="utf-8")
    ok = api.patch("/api/config", {"locale": {"ui_locale": "zh-CN"}})
    assert ok.status_code == 200, ok.text


def test_routing_is_not_marked_demo_outside_demo_mode(api: Any) -> None:
    routing = api.get("/api/models/routing").json()
    assert routing["demo"] is False
    assert all(r["source"] != "demo" for r in routing["roles"])
