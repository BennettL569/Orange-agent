"""Shared integration contract, server side (no durable jobs here; see tests/jobs for those):

* (a) ``GET / PATCH /api/config`` - app-level settings, never secrets;
* (c) orphaned jobs are listed with the running jobs of a workspace;
* (f) generated point views and ``contract.yaml`` are written on every change and when a workspace is opened;
* budget ``by_day``; doctor messages are catalog messages (``message_key`` + ``args``) and the
  home-level orphan check lists every orphaned job; demo-mode services are dropped with the
  exploration services after a config change; the real runtime uses the live provider resolver.
"""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from orange_core.budget.events import ChargeData
from orange_core.clock import frozen_clock
from orange_core.config import load_app_config, patch_config, save_app_config
from orange_core.i18n import t
from orange_core.jobs import JobState
from orange_core.plans import PlanService
from orange_core.points import PointService
from orange_core.points.views import parse_point_md
from orange_core.workspace import init_workspace
from orange_server import workspaces

# --- (a) app-level settings ------------------------------------------------------------------------


def test_get_app_config_never_shows_secrets(api: Any, orange_home: Path) -> None:
    path = orange_home / "config.toml"
    hand_written = patch_config(
        load_app_config(path),
        {
            "providers": {
                "deepseek": {"kind": "openai-compatible", "key_ref": "provider.deepseek", "api_key": "sk-x"}
            },
            "telemetry": {"token": "abc"},
        },
    )
    save_app_config(hand_written, path)
    body = api.get("/api/config").json()
    assert body["schema_version"] >= 1 and body["locale"]["ui_locale"] == "en"
    provider = body["providers"]["deepseek"]
    assert provider["key_ref"] == "provider.deepseek" and "api_key" not in provider
    assert "token" not in body["telemetry"]
    assert "sk-x" not in str(body)


def test_patch_app_config_persists_and_refreshes_the_server(
    api: Any, state: Any, orange_home: Path, ws_id: str
) -> None:
    built: list[int] = []
    state.workspaces.factories.services = lambda open_ws, app_state: built.append(1) or object()
    ow = state.workspaces.get(ws_id)
    before = ow.services

    r = api.patch(
        "/api/config",
        {
            "locale": {"ui_locale": "zh-CN"},
            "models": {"roles": {"explorer": "openai:gpt-4.1"}},
            "providers": {"localai": {"kind": "openai-compatible", "base_url": "http://127.0.0.1:9/v1"}},
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["locale"]["ui_locale"] == "zh-CN"
    assert body["models"]["roles"] == {"explorer": "openai:gpt-4.1"}
    on_disk = load_app_config(orange_home / "config.toml")
    assert on_disk.locale.ui_locale == "zh-CN" and on_disk.models.roles["explorer"] == "openai:gpt-4.1"
    assert state.app_config.locale.ui_locale == "zh-CN"
    # the provider resolver and the cached exploration services follow at once
    assert "localai" in {p.id for p in state.provider_resolver.list_providers(include_presets=False)}
    assert ow.services is not before and len(built) == 2
    assert api.get("/api/config").json() == body

    # deep merge: other keys stay; null resets a key to its default
    r = api.patch("/api/config", {"locale": {"ui_locale": None}})
    assert r.status_code == 200, r.text
    assert r.json()["locale"]["ui_locale"] == "en"
    assert r.json()["models"]["roles"] == {"explorer": "openai:gpt-4.1"}


@pytest.mark.parametrize(
    ("patch", "status", "code"),
    [
        ({"schema_version": 9}, 422, "validation_failed"),
        (
            {"providers": {"x": {"kind": "openai-compatible", "key_ref": "other.secret"}}},
            422,
            "config.read_only_key",
        ),
        (
            {"providers": {"x": {"kind": "openai-compatible", "api_key": "sk-123"}}},
            422,
            "config.secret_not_allowed",
        ),
        ({"apis": {"zotero": {"kind": "zotero", "token": "abc"}}}, 422, "config.secret_not_allowed"),
        ({"locale": {"ui_locale": "fr"}}, 422, "config.invalid"),
        ({"models": {"roles": {"explorer": "not a model ref"}}}, 422, "config.invalid"),
        # mirror URLs (plan §5.16): no credentials in a plain-text file, only http(s)
        ({"mirrors": {"pypi_index": "https://u:pw@mirror.example/simple"}}, 422, "config.invalid"),
        ({"mirrors": {"hf_endpoint": "file:///models"}}, 422, "config.invalid"),
        ({"mirrors": {"cdn": "https://x.example"}}, 422, "config.unknown_key"),
    ],
)
def test_refused_app_config_patches(
    api: Any, err: Any, orange_home: Path, patch: dict[str, Any], status: int, code: str
) -> None:
    before = (orange_home / "config.toml").read_bytes() if (orange_home / "config.toml").exists() else None
    err(api.patch("/api/config", patch), status, code)
    after = (orange_home / "config.toml").read_bytes() if (orange_home / "config.toml").exists() else None
    assert after == before  # nothing was written


def test_mirror_settings_are_app_settings(api: Any, orange_home: Path) -> None:
    """``orange config set --app mirrors.hf_endpoint …`` goes through this endpoint (plan §5.16)."""
    r = api.patch("/api/config", {"mirrors": {"hf_endpoint": "https://hf-mirror.com", "model_source": "modelscope"}})
    assert r.status_code == 200, r.text
    assert r.json()["mirrors"]["hf_endpoint"] == "https://hf-mirror.com"
    assert load_app_config(orange_home / "config.toml").mirrors.model_source == "modelscope"


def test_patch_app_config_needs_the_client_header(api: Any, err: Any) -> None:
    err(
        api.client.patch("/api/config", json={"locale": {"ui_locale": "zh-CN"}}, headers=api.headers),
        403,
        "security.client_header_missing",
    )


def test_refused_patch_messages_are_localized() -> None:
    for code in ("config.secret_not_allowed", "config.read_only_key"):
        for locale in ("en", "zh-CN"):
            assert t(f"errors.{code}", locale) != f"errors.{code}"


# --- (c) orphaned jobs are active ------------------------------------------------------------------


def test_summary_lists_orphaned_jobs_as_running(api: Any, ws_id: str, ow: Any) -> None:
    from orange_core.explore.jobs import ACTIVE_STATES
    from orange_server.routes.workspaces import ACTIVE_JOB_STATES

    assert set(ACTIVE_JOB_STATES) == {s.value for s in ACTIVE_STATES}
    ow.jobs.add(JobState.ORPHANED)
    ow.jobs.add(JobState.COMPLETED)
    summary = api.get(f"/api/workspaces/{ws_id}").json()
    assert [(j["id"], j["state"]) for j in summary["running_jobs"]] == [("J0001", "orphaned")]


# --- (f) point views ---------------------------------------------------------------------------------


def _views(root: Path, pid: str) -> list[Path]:
    return sorted((root / "points").glob(f"{pid}-*/*.md"))


def test_point_views_follow_every_point_change(api: Any, ws_id: str, ow: Any) -> None:
    created = api.post(f"/api/workspaces/{ws_id}/points", {"idea": "Physics-informed crack growth operator"})
    assert created.status_code == 201, created.text
    pid = created.json()["id"]
    files = _views(ow.root, pid)
    assert {f.name for f in files} == {"point.md", "evidence.md", "critique.md", "venue-fit.md"}
    point_md = next(f for f in files if f.name == "point.md")
    header, fields = parse_point_md(point_md.read_text(encoding="utf-8"))
    assert header is not None and header.id == pid and header.revision == created.json()["revision"]

    revision = created.json()["revision"]
    edited = api.patch(
        f"/api/workspaces/{ws_id}/points/{pid}",
        {"revision": revision, "hypothesis": "It halves the error of FEM surrogates."},
    )
    assert edited.status_code == 200, edited.text
    header, fields = parse_point_md(point_md.read_text(encoding="utf-8"))
    assert header is not None and header.revision == edited.json()["revision"]
    assert fields["hypothesis"] == "It halves the error of FEM surrogates."

    # a hand edit of point.md is imported by `point sync`
    text = point_md.read_text(encoding="utf-8").replace(
        "It halves the error of FEM surrogates.", "It cuts the error of FEM surrogates by 30%."
    )
    point_md.write_text(text, encoding="utf-8")
    synced = api.post(f"/api/workspaces/{ws_id}/points/{pid}/sync")
    assert synced.status_code == 200, synced.text
    detail = api.get(f"/api/workspaces/{ws_id}/points/{pid}").json()
    assert detail["hypothesis"] == "It cuts the error of FEM surrogates by 30%."


def test_opening_a_workspace_writes_missing_views(api: Any, tmp_path: Path) -> None:
    ws = init_workspace(tmp_path / "offline", name="offline")
    try:
        pid = PointService(ws).add_user_point("Idea written while the server was not running").id
    finally:
        ws.close()
    assert _views(tmp_path / "offline", pid) == []
    opened = api.post("/api/workspaces", {"path": str(tmp_path / "offline")})
    assert opened.status_code in (200, 201), opened.text
    assert len(_views(tmp_path / "offline", pid)) == 4


def test_closing_the_workspace_stops_writing_views(state: Any, ws_id: str, ow: Any) -> None:
    assert ow._unsubscribe_views is not None
    assert ow._unsubscribe_plan_files is not None
    assert ow._unsubscribe_snapshots is not None
    workspace = ow.workspace
    subscribers = len(workspace._subscribers)
    ow.close()
    # the point views, the plan files and the git snapshots all stop
    assert ow._unsubscribe_views is None and ow._unsubscribe_snapshots is None
    assert ow._unsubscribe_plan_files is None
    assert len(workspace._subscribers) == subscribers - 3


PLAN = {
    "hypothesis": "Sparse is as good.",
    "metrics": [{"name": "accuracy", "better": "higher"}],
    "baselines": [{"name": "Dense"}],
    "datasets": [{"name": "CIFAR-100"}],
    "seeds": 3,
    "success": "Within 0.5 points.",
    "stop": "After 40 hours.",
}


def test_plan_files_are_written_on_opening_and_after_each_lock(api: Any, state: Any, tmp_path: Path) -> None:
    root = tmp_path / "offline"
    ws = init_workspace(root, name="offline")
    try:
        pid = PointService(ws).add_user_point("Idea planned while the server was not running").id
        PlanService(ws).lock(pid, plan=PLAN, draft_seq=0, plan_seq=0)
        locked = ws.state.plans.of(pid)
    finally:
        ws.close()
    folder = root / locked.versions[0].dir
    assert not folder.exists()
    opened = api.post("/api/workspaces", {"path": str(root)})
    assert opened.status_code in (200, 201), opened.text
    assert (folder / "contract.yaml").read_text("utf-8") == locked.versions[0].contract

    live = state.workspaces.get(opened.json()["id"]).workspace
    changed = {**PLAN, "seeds": 5}
    PlanService(live).lock(
        pid, plan=changed, draft_seq=locked.draft_seq, plan_seq=locked.plan_seq, reason="more seeds"
    )
    assert (folder / "contract.yaml").read_text("utf-8") == live.state.plans.of(pid).versions[1].contract


def test_plan_files_are_written_before_the_git_version_is_taken(
    api: Any, state: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    there: list[bool] = []

    def watch(ws: Any) -> Any:
        return ws.subscribe(
            lambda events: there.extend(
                (ws.root / e.data["dir"] / "contract.yaml").is_file() for e in events if e.type == "plan.locked"
            )
        )

    monkeypatch.setattr(workspaces, "subscribe_snapshots", watch)
    opened = api.post("/api/workspaces", {"path": str(tmp_path / "new"), "init": True, "name": "new"})
    assert opened.status_code in (200, 201), opened.text
    live = state.workspaces.get(opened.json()["id"]).workspace
    pid = PointService(live).add_user_point("Idea with a plan").id
    PlanService(live).lock(pid, plan=PLAN, draft_seq=0, plan_seq=0)
    assert there == [True]


# --- budget by_day -----------------------------------------------------------------------------------


def test_budget_summary_by_day(api: Any, ws_id: str, ow: Any) -> None:
    def charge(cost: float) -> None:
        ow.budget.record_charge(ChargeData(role="explorer", model="openai:gpt-4.1", cost_usd=cost))

    with frozen_clock(datetime(2026, 11, 26, 23, 30, tzinfo=UTC)):
        charge(0.5)
    with frozen_clock(datetime(2026, 11, 27, 9, 0, tzinfo=UTC)):
        charge(0.25)
        charge(0.25)
    body = api.get(f"/api/workspaces/{ws_id}/budget").json()
    rate = body["usd_to_cny"] if body["currency"] == "CNY" else 1.0
    assert list(body["by_day"]) == ["2026-11-26", "2026-11-27"]
    assert body["by_day"]["2026-11-26"] == pytest.approx(0.5 * rate)
    assert body["by_day"]["2026-11-27"] == pytest.approx(0.5 * rate)


# --- doctor --------------------------------------------------------------------------------------------


def test_every_doctor_message_is_a_catalog_message(api: Any, ws_id: str, ow: Any) -> None:
    ow.jobs.add(JobState.ORPHANED)
    for locale in ("en", "zh-CN"):
        checks = api.get("/api/doctor", params={"locale": locale}).json()["checks"]
        for check in checks:
            key = check["message_key"]
            assert t(key, locale, **check["args"]) == check["message"], check
            assert t(key, locale) != key  # the key exists
            assert all(isinstance(v, str | int | float) for v in check["args"].values())
            if check["code"]:
                assert key == f"errors.{check['code']}"
    zh = api.get("/api/doctor", params={"locale": "zh-CN"}).json()["checks"]
    en = api.get("/api/doctor", params={"locale": "en"}).json()["checks"]
    # every message really is translated (no English fallback in the zh-CN report)
    for zh_check, en_check in zip(zh, en, strict=True):
        assert zh_check["message_key"] == en_check["message_key"]
        assert zh_check["message"] != en_check["message"], zh_check


def test_doctor_home_check_lists_registry_and_workspace_orphans(
    api: Any, ws_id: str, ow: Any, orange_home: Path
) -> None:
    orphans = pytest.importorskip("orange_server.jobs.orphans")
    orphans.OrphanRegistry(orange_home).mark(
        workspace_id="gone-ws",
        job_id="J0007",
        workspace_path="/Volumes/USB/thesis",
        workflow_id="w",
        kind="verify",
    )
    ow.jobs.add(JobState.ORPHANED)  # J0001, orphaned in an open workspace
    checks = api.get("/api/doctor", params={"locale": "en"}).json()["checks"]
    home = next(c for c in checks if c["id"] == "orphaned_jobs" and c["details"].get("scope") == "home")
    assert home["status"] == "warn" and home["details"]["count"] == 2
    listed = {(o["workspace_id"], o["job_id"], o["source"]) for o in home["details"]["orphans"]}
    assert listed == {("gone-ws", "J0007", "registry"), (ws_id, "J0001", "workspace")}
    assert "J0007 (thesis)" in home["message"] and f"J0001 ({ow.root.name})" in home["message"]
    workspace = next(
        c for c in checks if c["id"] == "orphaned_jobs" and c["details"].get("workspace_id") == ws_id
    )
    assert workspace["details"]["jobs"] == ["J0001"] and "J0001" in workspace["message"]


# --- demo services / provider resolver ---------------------------------------------------------------


def test_demo_services_are_dropped_with_the_exploration_services(state: Any, ws_id: str, ow: Any) -> None:
    pytest.importorskip("orange_core.explore.demo")
    from orange_server.jobs import runtime_select

    state.settings = dataclasses.replace(state.settings, runtime_mode="demo")
    built: list[Any] = []
    real_build = runtime_select.build_demo_services

    def counting(workspace: Any, *, app_config: Any, secrets: Any, venues: Any) -> Any:
        built.append(app_config)
        assert venues is ow.venues
        return real_build(workspace, app_config=app_config, secrets=secrets, venues=venues)

    runtime_select.build_demo_services = counting  # type: ignore[assignment]
    try:
        first = runtime_select.job_services(state, ow)
        assert runtime_select.job_services(state, ow) is first and len(built) == 1
        state.edit_app_config(lambda current: patch_config(current, {"locale": {"ui_locale": "zh-CN"}}))
        second = runtime_select.job_services(state, ow)
        assert second is not first and len(built) == 2
        assert built[1].locale.ui_locale == "zh-CN"
        assert runtime_select.job_services(state, ow) is second
    finally:
        runtime_select.build_demo_services = real_build  # type: ignore[assignment]


def test_real_runtime_uses_the_live_provider_resolver(state: Any, orange_home: Path) -> None:
    pytest.importorskip("orange_runtime.runtime")
    from orange_server.jobs.runtime_select import runtime_factory_for

    runtime = runtime_factory_for(state)()
    assert runtime.resolver is state.provider_resolver
    save_app_config(
        patch_config(
            load_app_config(orange_home / "config.toml"),
            {"providers": {"later": {"kind": "openai-compatible", "base_url": "http://127.0.0.1:9/v1"}}},
        ),
        orange_home / "config.toml",
    )
    # an edit made after the runtime was built is visible through the same resolver object
    assert "later" in {p.id for p in state.provider_resolver.list_providers(include_presets=False)}
    assert runtime.resolver is state.provider_resolver


def test_put_direction_without_jobs_starts_no_analysis(api: Any, ws_id: str, ow: Any) -> None:
    r = api.put(f"/api/workspaces/{ws_id}/direction", {"text": "Neural operators for fatigue", "revision": 0})
    assert r.status_code == 200, r.text
    assert r.json()["analysis_pending"] is False and r.json()["analyze_job_id"] is None
    assert ow.direction.text == "Neural operators for fatigue"
