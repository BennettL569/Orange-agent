from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest
from orange_core import resources
from orange_core.errors import PermissionDenied
from orange_core.paths import HomePaths, WorkspacePaths, home_paths, orange_home

REPO = Path(__file__).resolve().parents[4]


@pytest.fixture(autouse=True)
def _clear_resource_cache():
    resources.clear_cache()
    yield
    resources.clear_cache()


def test_content_root_in_repo_checkout():
    root = resources.content_root()
    assert root == REPO / "content"
    assert resources.prompts_root() == root / "prompts"
    assert resources.locales_root() == root / "locales"
    assert resources.venues_root() == root / "kb-venues"
    assert resources.catalog_root() == root / "catalog"
    assert resources.skills_root() == root / "skills"
    assert resources.templates_root() == root / "templates"


def test_content_root_env_override(tmp_path, monkeypatch):
    monkeypatch.setenv("ORANGE_CONTENT_ROOT", str(tmp_path))
    assert resources.content_root() == tmp_path.resolve()
    monkeypatch.setenv("ORANGE_CONTENT_ROOT", str(tmp_path / "missing"))
    with pytest.raises(resources.ContentMissing) as exc:
        resources.content_root()
    assert exc.value.code == "resources.content_missing"


def test_orange_home_respects_env_and_creates_0700(tmp_path, monkeypatch):
    target = tmp_path / "custom-home"
    monkeypatch.setenv("ORANGE_HOME", str(target))
    assert not target.exists()
    assert orange_home(create=False) == target
    assert not target.exists()
    assert orange_home() == target
    assert target.is_dir()
    assert stat.S_IMODE(target.stat().st_mode) == 0o700


def test_orange_home_default_is_dot_orange(monkeypatch, tmp_path):
    monkeypatch.delenv("ORANGE_HOME")
    monkeypatch.setenv("HOME", str(tmp_path))
    assert orange_home(create=False) == tmp_path / ".orange"


def test_test_isolation_points_home_to_tmp(orange_home):
    assert os.environ["ORANGE_HOME"] == str(orange_home)
    assert Path.home() / ".orange" != orange_home


def test_home_paths(orange_home):
    hp = home_paths()
    assert isinstance(hp, HomePaths)
    assert hp.config_toml == orange_home / "config.toml"
    assert hp.workspaces_json == orange_home / "workspaces.json"
    assert hp.server_json.name == "server.json"
    assert hp.durable_sqlite.name == "durable.sqlite"
    assert hp.venues_imports == orange_home / "venues" / "imports"
    assert hp.workspace_cache("abc") == orange_home / "workspaces" / "abc"
    made = hp.ensure(hp.skills)
    assert made.is_dir() and stat.S_IMODE(made.stat().st_mode) == 0o700


def test_workspace_paths_layout(tmp_path):
    wp = WorkspacePaths(tmp_path)
    assert wp.orange_toml == tmp_path / "orange.toml"
    assert wp.events_dir == tmp_path / ".orange" / "events"
    assert wp.kb_lock == tmp_path / ".orange" / "kb.lock.json"
    assert wp.state_db == tmp_path / ".orange-cache" / "state.db"
    assert wp.direction_reports == tmp_path / "direction" / "reports"
    expected = {
        ".orange/events", ".orange/skills", ".orange-cache/sessions", ".orange-cache/traces",
        ".orange-cache/index", ".orange-cache/llm", ".orange-cache/http", ".orange-cache/downloads",
        ".orange-cache/backups", "direction/reports", "points", "experiments", "data/raw",
        "data/processed", "results/figures", "results/tables", "papers", "references/pdf",
        "references/parsed", "references/notes", "knowledge",
    }  # fmt: skip
    rel = {str(p.relative_to(tmp_path)) for p in wp.layout_dirs()}
    assert expected <= rel
    created = wp.ensure_layout()
    assert all(p.is_dir() for p in wp.layout_dirs())
    assert len(created) == len(wp.layout_dirs())
    assert wp.ensure_layout() == []


def test_resolve_inside_blocks_escapes(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    (root / "data").mkdir()
    outside = tmp_path / "secret.txt"
    outside.write_text("x")
    (root / "link").symlink_to(outside)
    wp = WorkspacePaths(root)
    assert wp.resolve_inside("data/x.csv") == (root / "data" / "x.csv").resolve()
    assert wp.resolve_inside(".") == root.resolve()
    for bad in ("../secret.txt", "/etc/passwd", "link", "data/../../secret.txt"):
        with pytest.raises(PermissionDenied):
            wp.resolve_inside(bad)


def test_bundled_content_wins_over_unrelated_ancestor_folders(tmp_path):
    # an installed wheel below a folder that happens to contain content/ and packages/
    home = tmp_path / "home"
    (home / "content").mkdir(parents=True)
    (home / "packages").mkdir()
    module = home / ".local" / "venv" / "site-packages" / "orange_core" / "resources.py"
    module.parent.mkdir(parents=True)
    module.write_text("")
    assert resources.find_content_root(module) is None  # the loose folders are not an Orange checkout
    (module.parent / "_content").mkdir()
    assert resources.find_content_root(module) == module.parent / "_content"


def test_checkout_walk_up_requires_the_orange_repo_markers(tmp_path):
    repo = tmp_path / "repo"
    module = repo / "packages" / "orange-core" / "src" / "orange_core" / "resources.py"
    module.parent.mkdir(parents=True)
    module.write_text("")
    (repo / "content").mkdir()
    assert resources.find_content_root(module) is None
    (repo / "content" / "locales").mkdir()
    (repo / "packages" / "orange-core" / "pyproject.toml").write_text("[project]\n")
    assert resources.find_content_root(module) == repo / "content"
