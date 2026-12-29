"""Knowledge packs, skills, doctor and the static web UI."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from orange_core.jobs import JobState


def make_pack(root: Path, pack_id: str = "fem-basics") -> Path:
    pack = root / f"src-{pack_id}"
    (pack / "notes").mkdir(parents=True, exist_ok=True)
    (pack / "kbpack.toml").write_text(
        f'id = "{pack_id}"\nname = "Pack {pack_id}"\nversion = "1.0.0"\nlicense = "CC0-1.0"\n'
        'source = "test"\n[description]\nen = "Test pack"\nzh = "测试包"\n',
        encoding="utf-8",
    )
    (pack / "notes" / "fem.md").write_text("# FEM\n\nThe finite element method.\n", encoding="utf-8")
    return pack


def make_skill(root: Path, name: str = "lit-review") -> Path:
    skill = root / name
    skill.mkdir(parents=True, exist_ok=True)
    (skill / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: Review literature carefully.\n---\n# Body\n\nSteps.\n",
        encoding="utf-8",
    )
    return skill


# --- knowledge base ---------------------------------------------------------------------------
def test_kb_add_and_list(api: Any, ws_id: str, ow: Any, tmp_path: Path, err: Any) -> None:
    pack = make_pack(tmp_path / "src")
    added = api.post("/api/kb", {"path": str(pack), "scope": "project", "workspace": ws_id})
    assert added.status_code == 201, added.text
    info = added.json()
    assert info["id"] == "fem-basics" and info["layer"] == "project" and info["files"] == 1
    assert (ow.workspace.paths.knowledge / "fem-basics" / "kbpack.toml").is_file()
    listed = api.get("/api/kb", params={"workspace": ws_id, "locale": "zh-CN"}).json()
    assert [p["id"] for p in listed["items"]] == ["fem-basics"]
    assert listed["items"][0]["description"] == "测试包"
    assert "project" in listed["layers"]
    # without a workspace only the user / builtin layers are listed
    assert api.get("/api/kb").json()["items"] == []
    err(
        api.post("/api/kb", {"path": str(pack), "scope": "project", "workspace": ws_id}),
        409,
        "kb.pack_exists",
    )
    err(api.post("/api/kb", {"path": str(pack), "scope": "project"}), 422, "kb.no_workspace")
    err(api.post("/api/kb", {"path": str(tmp_path / "nothing"), "scope": "user"}), 422, "kb.pack_invalid")
    user = api.post("/api/kb", {"path": str(make_pack(tmp_path / "src2", "user-pack")), "scope": "user"})
    assert user.status_code == 201 and user.json()["layer"] == "user"


# --- skills -----------------------------------------------------------------------------------
def test_skills_add_and_list(api: Any, ws_id: str, tmp_path: Path, err: Any) -> None:
    before = api.get("/api/skills").json()
    assert set(before["by_layer"]) == {"builtin", "user", "project"}
    added = api.post(
        "/api/skills", {"path": str(make_skill(tmp_path / "s")), "scope": "project", "workspace": ws_id}
    )
    assert added.status_code == 201, added.text
    assert added.json()["name"] == "lit-review" and added.json()["layer"] == "project"
    listed = api.get("/api/skills", params={"workspace": ws_id}).json()
    assert "lit-review" in listed["by_layer"]["project"]
    assert any(s["name"] == "lit-review" for s in listed["items"])
    assert "lit-review" not in api.get("/api/skills").json()["by_layer"]["project"]
    err(
        api.post(
            "/api/skills",
            {"path": str(tmp_path / "s" / "lit-review"), "scope": "project", "workspace": ws_id},
        ),
        409,
        "skills.exists",
    )
    err(
        api.post("/api/skills", {"path": str(tmp_path / "s" / "lit-review"), "scope": "project"}),
        422,
        "skills.no_workspace",
    )


# --- doctor -----------------------------------------------------------------------------------
def test_doctor(api: Any, ws_id: str, ow: Any) -> None:
    ow.jobs.add(JobState.ORPHANED)
    report = api.get("/api/doctor").json()
    checks = {c["id"]: c for c in report["checks"]}
    assert {
        "server",
        "keyring",
        "web_assets",
        "telemetry",
        "tex",
        "matlab",
        "schema",
        "state_mirror",
        "orphaned_jobs",
        "storage",
        "venue_profiles",
    } <= set(checks)
    assert checks["schema"]["status"] == "ok"
    assert checks["state_mirror"]["status"] == "ok"
    assert checks["orphaned_jobs"]["status"] == "warn" and checks["orphaned_jobs"]["details"]["jobs"] == [
        "J0001"
    ]
    assert checks["web_assets"]["status"] == "warn"  # tests use an empty web root
    assert checks["telemetry"]["status"] == "ok"
    assert checks["keyring"]["details"]["backend"] == "memory"
    assert report["status"] == "warn" and report["ok"] is True
    one = api.get("/api/doctor", params={"workspace": ws_id}).json()
    assert any(c["id"] == "storage" and c["details"]["workspace_id"] == ws_id for c in one["checks"])


def test_doctor_reports_a_web_build_older_than_its_sources(tmp_path: Path) -> None:
    import os

    from orange_server.webui import build_outdated

    root = tmp_path / "packages" / "orange-server" / "src" / "orange_server" / "static"
    page = tmp_path / "web" / "app" / "src" / "App.tsx"
    page_test = tmp_path / "web" / "app" / "src" / "__tests__" / "App.test.tsx"
    catalog = tmp_path / "content" / "locales" / "en" / "web.json"
    index = root / "index.html"
    for path in (index, page_test, catalog):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x", encoding="utf-8")
        os.utime(path, (1_000, 1_000))
    os.utime(catalog, (2_000, 2_000))
    page.write_text("x", encoding="utf-8")
    os.utime(page, (1_000, 1_000))
    assert build_outdated(root) is True  # the catalog is part of the build
    os.utime(index, (3_000, 3_000))
    os.utime(page_test, (4_000, 4_000))
    assert build_outdated(root) is False  # tests are not
    os.utime(page, (4_000, 4_000))
    assert build_outdated(root) is True
    installed = tmp_path / "site-packages" / "orange_server" / "static"
    installed.mkdir(parents=True)
    (installed / "index.html").write_text("x", encoding="utf-8")
    assert build_outdated(installed) is False  # no sources next to an installed Orange


def test_doctor_without_job_engine(api: Any, ws_id: str, ow: Any, monkeypatch: Any) -> None:
    monkeypatch.setattr(ow, "_jobs", None)
    checks = {c["id"]: c for c in api.get("/api/doctor").json()["checks"]}
    assert checks["orphaned_jobs"]["status"] == "info"


def test_doctor_venue_profiles_check(api: Any, monkeypatch: Any, tmp_path: Path) -> None:
    import shutil

    from orange_core.resources import venues_root

    checks = {c["id"]: c for c in api.get("/api/doctor").json()["checks"]}
    assert checks["venue_profiles"]["status"] == "ok"
    assert checks["venue_profiles"]["details"]["count"] >= 18
    # expired profile data is counted (§5.21) but never changes the status
    from datetime import UTC, datetime

    monkeypatch.setattr("orange_core.clock.utcnow", lambda: datetime(2027, 6, 1, tzinfo=UTC))
    check = {c["id"]: c for c in api.get("/api/doctor").json()["checks"]}["venue_profiles"]
    assert check["status"] == "ok" and check["message_key"] == "server.doctor.msg.venue_profiles_ok_stale"
    assert check["details"]["stale"] >= 1 and "ai_policy" in check["details"]["stale_profiles"]["venue/jcp"]
    monkeypatch.undo()
    root = tmp_path / "kb-venues"
    shutil.copytree(venues_root(), root)
    path = root / "tiers" / "ccf-b-ai-ml-conf.yaml"
    path.write_text(path.read_text(encoding="utf-8") + "\n# edited\n", encoding="utf-8")
    monkeypatch.setattr("orange_core.resources.venues_root", lambda: root)
    checks = {c["id"]: c for c in api.get("/api/doctor").json()["checks"]}
    check = checks["venue_profiles"]
    assert check["status"] == "error" and check["code"] == "doctor.venue_profiles_modified"
    assert check["details"]["paths"] == ["tiers/ccf-b-ai-ml-conf.yaml"]
    assert "ccf-b-ai-ml-conf.yaml" in check["message"]
    (root / "SHA256SUMS.json").unlink()
    checks = {c["id"]: c for c in api.get("/api/doctor").json()["checks"]}
    assert checks["venue_profiles"]["status"] == "warn"
    assert checks["venue_profiles"]["code"] == "doctor.venue_profiles_unverified"


def test_doctor_workspace_broken_profile_names_fields(api: Any, ws_id: str, ow: Any) -> None:
    venues_dir = ow.workspace.root / ".orange" / "venues"
    venues_dir.mkdir(parents=True, exist_ok=True)
    (venues_dir / "broken.yaml").write_text("kind: venue\n", encoding="utf-8")
    for locale, expected_word in (("en", "is required"), ("zh-CN", "必填")):
        checks = api.get(f"/api/doctor?workspace={ws_id}&locale={locale}").json()["checks"]
        proj = [
            c
            for c in checks
            if c["id"] == "venue_profiles"
            and c.get("details", {}).get("workspace_id") == ws_id
            and c.get("code") == "doctor.venue_profiles_invalid"
        ]
        assert len(proj) == 1, checks
        msg = proj[0]["message"]
        assert "broken.yaml:" in msg
        assert expected_word in msg
        for field in ("id", "name", "venue_type", "scope"):
            assert f"{field}: {expected_word}" in msg, msg


# --- static web UI ----------------------------------------------------------------------------
def test_missing_web_build_page(client: TestClient) -> None:
    en = client.get("/", headers={"Accept-Language": "en-US,en;q=0.9"})
    assert en.status_code == 200
    assert "scripts/build_web.sh" in en.text and "not built" in en.text
    zh = client.get("/board", headers={"Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"})
    assert "尚未构建" in zh.text and 'lang="zh-CN"' in zh.text


def test_built_web_is_served_with_spa_fallback(client: TestClient, settings: Any, tmp_path: Path) -> None:
    root = settings.web_root
    (root / "assets").mkdir(parents=True)
    (root / "index.html").write_text(
        "<!doctype html><title>Orange</title><div id=root></div>", encoding="utf-8"
    )
    (root / "assets" / "index-abc123.js").write_text("console.log('hi')", encoding="utf-8")
    (root / "favicon.svg").write_text("<svg/>", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("outside", encoding="utf-8")

    index = client.get("/?code=abc")
    assert index.status_code == 200 and "<title>Orange</title>" in index.text
    assert index.headers["cache-control"] == "no-cache"
    assert "content-security-policy" in index.headers
    asset = client.get("/assets/index-abc123.js")
    assert asset.status_code == 200 and "immutable" in asset.headers["cache-control"]
    assert client.get("/favicon.svg").status_code == 200
    deep = client.get("/workspaces/123/points/P0001")
    assert deep.status_code == 200 and "<title>Orange</title>" in deep.text
    assert client.get("/assets/missing.js").status_code == 404
    assert client.get("/missing.png").status_code == 404
    # no escape from the web root
    for path in ("/../secret.txt", "/%2e%2e/secret.txt", "/assets/../../secret.txt"):
        response = client.get(path)
        assert "outside" not in response.text
    # API paths never fall back to the page
    assert client.get("/api/nothing").status_code == 401
    assert client.post("/", headers={"X-Orange-Client": "web"}).status_code == 405
