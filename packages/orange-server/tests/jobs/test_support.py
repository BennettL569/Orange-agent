"""Reminders, notifications, keep-awake, the orphan registry and the DBOS configuration."""

from __future__ import annotations

import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from orange_core.clock import frozen_clock
from orange_core.config import AppConfig
from orange_server.jobs import dbos_setup, notify
from orange_server.jobs.host import parse_workflow_id, workflow_id_for
from orange_server.jobs.keep_awake import KeepAwake, keep_awake_command
from orange_server.jobs.orphans import OrphanRegistry
from orange_server.jobs.reminders import run_reminders_once

# --- reminders ---------------------------------------------------------------------------------------


class _Manager:
    def __init__(self, items: list[Any]) -> None:
        self.items = items

    def opened(self) -> list[Any]:
        return self.items


class _Open:
    def __init__(self, workspace: Any) -> None:
        from orange_core.questions import QuestionService

        self.workspace = workspace
        self.id = workspace.id
        self.questions = QuestionService(workspace)


class _State:
    def __init__(self, items: list[Any], app_config: AppConfig) -> None:
        self.workspaces = _Manager(items)
        self.app_config = app_config


def test_reminders_every_12_hours_with_optional_notification(workspace: Any) -> None:
    from orange_core.questions import QuestionService

    start = datetime(2026, 11, 27, 8, tzinfo=UTC)
    sent: list[tuple[str, str]] = []
    with frozen_clock(start) as clock:
        q = QuestionService(workspace).ask(
            "Which dataset should be used for the baseline?\nDetails follow here and stay private.",
            "It changes the hypothesis test.",
            options=["A", "B"],
            category="dataset",
            asked_by="verifier",
        )
        state = _State([_Open(workspace)], AppConfig())
        assert run_reminders_once(state, notify=lambda t, b: sent.append((t, b)) or True) == []

        clock.advance(13 * 3600)
        done = run_reminders_once(state, notify=lambda t, b: sent.append((t, b)) or True)
        assert done == [(workspace.id, q.id)]
        assert sent == []  # notifications are off by default
        assert QuestionService(workspace).get(q.id).reminder_count == 1
        # not again within the next 12 hours
        clock.advance(3600)
        assert run_reminders_once(state) == []

        clock.advance(12 * 3600)
        enabled = AppConfig.model_validate({"notifications": {"os": True}})
        state = _State([_Open(workspace)], enabled)
        assert run_reminders_once(state, notify=lambda t, b: sent.append((t, b)) or True) == [
            (workspace.id, q.id)
        ]
    assert len(sent) == 1
    _title, body = sent[0]
    assert q.id in body and "Which dataset" in body
    assert "private" not in body  # only the first line of the question
    assert QuestionService(workspace).get(q.id).last_reminded_at == start + timedelta(hours=26)


# --- notifications -----------------------------------------------------------------------------------


def test_notifications_enabled_and_summary() -> None:
    assert notify.notifications_enabled(AppConfig()) is False
    assert notify.notifications_enabled(AppConfig.model_validate({"notifications": {"os": True}})) is True
    assert notify.notifications_enabled(None) is False
    assert notify.summarize("  first   line \nsecond") == "first line"
    long = notify.summarize("x" * 500)
    assert len(long) == notify.MAX_SUMMARY_CHARS and long.endswith("…")


def test_notification_command_passes_text_as_arguments(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(notify.shutil, "which", lambda name: f"/usr/bin/{name}")
    cmd = notify._command('He said "hi"', "body; rm -rf /", "darwin")
    assert cmd is not None and cmd[0] == "/usr/bin/osascript"
    assert cmd[-2:] == ['He said "hi"', "body; rm -rf /"]  # argv, never interpolated into the script
    assert all("rm -rf" not in part for part in cmd[:-1])
    assert notify._command("t", "b", "linux")[0] == "/usr/bin/notify-send"  # type: ignore[index]
    assert notify._command("t", "b", "win32") is None
    calls: list[list[str]] = []
    monkeypatch.setattr(notify.subprocess, "run", lambda c, **kw: calls.append(c))
    assert notify.send_notification("t", "b", platform="linux") is True
    assert calls and calls[0][-2:] == ["t", "b"]


# --- keep awake --------------------------------------------------------------------------------------


def test_keep_awake_commands(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("orange_server.jobs.keep_awake.shutil.which", lambda name: f"/usr/bin/{name}")
    assert keep_awake_command(123, platform="darwin") == ["/usr/bin/caffeinate", "-i", "-w", "123"]
    linux = keep_awake_command(123, platform="linux")
    assert linux is not None and linux[0] == "/usr/bin/systemd-inhibit" and "--pid=123" in linux
    assert keep_awake_command(123, platform="win32") is None


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX sleep")
def test_keep_awake_start_stop_is_idempotent() -> None:
    ka = KeepAwake(command=["sleep", "30"])
    assert ka.start("wf-1") is True
    assert ka.start("wf-1") is True
    assert ka.active() == ["wf-1"]
    ka.stop("wf-1")
    ka.stop("wf-1")
    assert ka.active() == []
    assert ka.start("a") and ka.start("b")
    ka.stop_all()
    assert ka.active() == []


# --- orphan registry ---------------------------------------------------------------------------------


def test_orphan_registry(orange_home: Path) -> None:
    reg = OrphanRegistry(orange_home)
    assert reg.list() == []
    e = reg.mark(
        workspace_id="w1", job_id="J0001", workspace_path="/x", workflow_id="w1:J0001:1", kind="explore"
    )
    again = reg.mark(
        workspace_id="w1", job_id="J0001", workspace_path="/x", workflow_id="w1:J0001:1", kind="explore"
    )
    assert again == e
    assert reg.decide("w1", "J0001", "abandon").decision == "abandon"  # type: ignore[union-attr]
    # a new recovery episode keeps the decision
    moved = reg.mark(
        workspace_id="w1", job_id="J0001", workspace_path="/x", workflow_id="w1:J0001:2", kind="explore"
    )
    assert moved.decision == "abandon" and moved.episodes == 2
    assert (os.stat(reg.path).st_mode & 0o777) == 0o600
    assert [x.key for x in reg.for_workspace("w1")] == ["w1:J0001"]
    assert reg.decide("nope", "J1", "resume") is None
    assert reg.remove("w1", "J0001") is not None
    assert not reg.path.exists()
    reg.path.write_text("{broken", encoding="utf-8")
    assert reg.list() == []


# --- ids and configuration ---------------------------------------------------------------------------


def test_workflow_ids() -> None:
    wid = workflow_id_for("6f1c-uuid", "J0003", 2)
    assert wid == "6f1c-uuid:J0003:2"
    assert parse_workflow_id(wid) == ("6f1c-uuid", "J0003", 2)
    assert parse_workflow_id("ws:J0003:x") is None
    assert parse_workflow_id("plain") is None


def test_dbos_config_is_pinned_and_private(tmp_path: Path) -> None:
    cfg = dbos_setup.dbos_config(tmp_path / "durable.sqlite")
    assert cfg["application_version"] == "orange-wf-1" == dbos_setup.ORANGE_WF_VERSION
    assert cfg["executor_id"] == "orange-local"
    assert cfg["name"] == "orange"
    assert cfg["system_database_url"] == f"sqlite:///{tmp_path / 'durable.sqlite'}"
    assert cfg["notification_listener_polling_interval_sec"] == dbos_setup.DEFAULT_POLLING_INTERVAL_S
    # no Conductor, no OTLP
    assert not {"conductor_key", "conductor_url", "enable_otlp", "otlp_traces_endpoints"} & set(cfg)


async def test_launch_is_idempotent_and_private(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DBOS__CLOUD", "true")
    db = tmp_path / "home" / "durable.sqlite"
    try:
        assert dbos_setup.launch(db_path=db) == db
        assert dbos_setup.launch(db_path=db) == db
        assert dbos_setup.is_launched() and dbos_setup.launched_db_path() == db
        assert "DBOS__CLOUD" not in os.environ
        assert (os.stat(db).st_mode & 0o777) == 0o600
        with pytest.raises(RuntimeError):
            dbos_setup.launch(db_path=tmp_path / "other.sqlite")
    finally:
        dbos_setup.shutdown()
    assert not dbos_setup.is_launched()
    # the event loop's default executor still works after DBOS.destroy()
    import asyncio

    assert await asyncio.to_thread(lambda: 7) == 7
