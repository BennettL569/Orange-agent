"""A newer event log opens read-only (work package p15a-schemas gap D, plan §5.19).

Covers the store's version tracking and probe, ``open_workspace`` (tail and middle), the live switch,
append refusal, an unparseable newer line, ``orange import`` / ``orange migrate`` refusal and the
kb.lock downgrade guard. Test logs live only in tmp dirs; the frozen sample is never touched.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from orange_core.clock import utcnow
from orange_core.errors import ReadOnlyWorkspace
from orange_core.events import Actor, EventStore, NewEvent
from orange_core.events.envelope import ENVELOPE_VERSION
from orange_core.events.store import EventLogCorrupted, probe_event_log_version
from orange_core.workspace import init_workspace, open_workspace


def _raw_event(seq: int, v: int = 2, type_: str = "point.pinned") -> str:
    return json.dumps(
        {
            "v": v,
            "seq": seq,
            "id": f"evt_test_{seq}",
            "ts": utcnow().isoformat(),
            "type": type_,
            "actor": {"kind": "system", "id": "test"},
            "data": {},
        }
    )


def _append_raw(root: Path, line: str) -> Path:
    events = root / ".orange" / "events"
    files = sorted(events.glob("*.jsonl"))
    path = files[-1]
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(line + "\n")
    return path


def _workspace(tmp_path: Path) -> Path:
    ws = init_workspace(tmp_path / "ws", name="Demo", git=False)
    root = ws.root
    ws.close()
    return root


# --- probe --------------------------------------------------------------------------------------


def test_probe_reads_the_tail_version(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    events = root / ".orange" / "events"
    assert probe_event_log_version(events) == ENVELOPE_VERSION
    _append_raw(root, _raw_event(2, v=2))
    assert probe_event_log_version(events) == 2


def test_probe_ignores_a_torn_tail(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    events = root / ".orange" / "events"
    path = sorted(events.glob("*.jsonl"))[-1]
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(_raw_event(2, v=2))  # no trailing newline: torn
    assert probe_event_log_version(events) == ENVELOPE_VERSION


def test_probe_missing_dir_is_current(tmp_path: Path) -> None:
    assert probe_event_log_version(tmp_path / "nope") == ENVELOPE_VERSION


# --- store --------------------------------------------------------------------------------------


def test_append_refused_on_a_newer_log(tmp_path: Path) -> None:
    events = tmp_path / "events"
    events.mkdir()
    (events / "2026-12.jsonl").write_text(_raw_event(1, v=2) + "\n", encoding="utf-8")
    store = EventStore(events)
    assert store.max_event_version == 2
    with pytest.raises(ReadOnlyWorkspace) as exc:
        store.append([NewEvent(type="point.pinned", actor=Actor.user(), subject="P0001")])
    assert exc.value.details["event_version"] == 2
    assert exc.value.details["supported_event_version"] == ENVELOPE_VERSION


def test_unparseable_newer_line_raises_read_only(tmp_path: Path) -> None:
    events = tmp_path / "events"
    events.mkdir()
    # missing seq / id / ts / actor: not a valid Event, but a JSON object with a newer v
    (events / "2026-12.jsonl").write_text(
        json.dumps({"v": 2, "type": "point.created"}) + "\n", encoding="utf-8"
    )
    store = EventStore(events)
    with pytest.raises(ReadOnlyWorkspace):
        store.read_all()


def test_malformed_current_line_is_corruption(tmp_path: Path) -> None:
    events = tmp_path / "events"
    events.mkdir()
    (events / "2026-12.jsonl").write_text(
        json.dumps({"v": 1, "type": "point.created"}) + "\n", encoding="utf-8"
    )
    store = EventStore(events)
    with pytest.raises(EventLogCorrupted):
        store.read_all()


# --- open_workspace -----------------------------------------------------------------------------


def test_newer_tail_opens_read_only(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    _append_raw(root, _raw_event(2, v=2))
    ws = open_workspace(root, register=False)
    try:
        assert ws.read_only and ws.read_only_reason == "events"
        assert ws._projector.mirror is None  # read-only opens keep no state.db mirror
        with pytest.raises(ReadOnlyWorkspace) as exc:
            ws.commit(NewEvent(type="point.pinned", actor=Actor.user(), subject="P0001"))
        assert exc.value.details["event_version"] == 2
    finally:
        ws.close()


def test_newer_middle_event_opens_read_only(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    _append_raw(root, _raw_event(2, v=2))
    _append_raw(root, _raw_event(3, v=1))  # a current event after the newer one: not on the tail
    assert probe_event_log_version(root / ".orange" / "events") == ENVELOPE_VERSION
    ws = open_workspace(root, register=False)
    try:
        assert ws.read_only and ws.read_only_reason == "events"
        assert ws.events.max_event_version == 2
    finally:
        ws.close()


def test_live_switch_when_another_process_appends_newer(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    ws = open_workspace(root, register=False)
    try:
        assert not ws.read_only
        _append_raw(root, _raw_event(2, v=2))  # appended by "another process", bypassing append
        ws.refresh()
        assert ws.read_only and ws.read_only_reason == "events"
        with pytest.raises(ReadOnlyWorkspace):
            ws.commit(NewEvent(type="point.pinned", actor=Actor.user(), subject="P0001"))
    finally:
        ws.close()


def test_normal_workspace_is_unaffected(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    ws = open_workspace(root, register=False)
    try:
        assert not ws.read_only and ws.read_only_reason is None
        assert ws.events.max_event_version == ENVELOPE_VERSION
        ws.commit(NewEvent(type="point.pinned", actor=Actor.user(), subject="P0001"))
        assert ws.events.last_seq == 2
    finally:
        ws.close()


def test_live_switch_inside_a_transaction_stops_the_block(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    ws = open_workspace(root, register=False)
    try:
        assert not ws.read_only
        _append_raw(root, _raw_event(2, v=ENVELOPE_VERSION + 1))  # another process appends a newer event
        ran = False
        with pytest.raises(ReadOnlyWorkspace) as exc:
            with ws.transaction():
                ran = True
                ws.commit(NewEvent(type="point.pinned", actor=Actor.user(), subject="P0001"))
        assert ran is False  # the block never started
        assert exc.value.details["event_version"] == ENVELOPE_VERSION + 1
        assert exc.value.details["supported_event_version"] == ENVELOPE_VERSION
        assert ws.read_only and ws.read_only_reason == "events"
        # the transaction bookkeeping still ran: a later read-only refresh is clean
        assert ws.refresh() == []
    finally:
        ws.close()


def test_live_unparseable_newer_line_switches_and_refresh_stays_clean(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    ws = open_workspace(root, register=False)
    try:
        assert not ws.read_only
        # a newer line missing required envelope fields: not parseable as an Event
        _append_raw(root, json.dumps({"v": 99, "seq": 2}))
        assert ws.refresh() == []  # does not raise
        assert ws.read_only and ws.read_only_reason == "events"
        assert ws.read_only_event_version == 99
        assert ws.refresh() == []  # a second refresh also stays clean
        with pytest.raises(ReadOnlyWorkspace) as exc:
            ws.commit(NewEvent(type="point.pinned", actor=Actor.user(), subject="P0001"))
        assert exc.value.details["event_version"] == 99
        assert exc.value.details["supported_event_version"] == ENVELOPE_VERSION
    finally:
        ws.close()


def test_store_locked_and_append_carry_the_version(tmp_path: Path) -> None:
    events = tmp_path / "events"
    events.mkdir()
    (events / "2026-12.jsonl").write_text(_raw_event(1, v=2) + "\n", encoding="utf-8")
    store = EventStore(events)
    store.refresh()
    store.read_only = True  # as a workspace would set it after noticing the newer log
    with pytest.raises(ReadOnlyWorkspace) as locked_exc:
        with store.locked():
            pass
    assert locked_exc.value.details["event_version"] == 2
    assert locked_exc.value.details["supported_event_version"] == ENVELOPE_VERSION
    with pytest.raises(ReadOnlyWorkspace) as append_exc:
        store.append([NewEvent(type="point.pinned", actor=Actor.user(), subject="P0001")])
    assert append_exc.value.details["event_version"] == 2


# --- import / migrate ---------------------------------------------------------------------------


def test_import_refuses_a_newer_event_log(tmp_path: Path) -> None:
    from orange_core.archive import ArchiveNewerEvents, export_workspace, import_workspace

    root = _workspace(tmp_path)
    _append_raw(root, _raw_event(2, v=2))
    archive = tmp_path / "copy.orange.zip"
    export_workspace(root, archive, manifest={"workspace_id": "x"})
    dest = tmp_path / "imported"
    with pytest.raises(ArchiveNewerEvents) as exc:
        import_workspace(archive, dest, git=False)
    assert exc.value.details["event_version"] == 2
    assert not dest.exists()  # never half-imported


def test_migrate_refuses_a_newer_event_log(tmp_path: Path) -> None:
    from orange_core.migrations import migrate_workspace

    root = _workspace(tmp_path)
    _append_raw(root, _raw_event(2, v=2))
    with pytest.raises(ReadOnlyWorkspace) as exc:
        migrate_workspace(root, dry_run=True)
    assert exc.value.details["event_version"] == 2


def test_import_refuses_a_newer_event_in_the_middle(tmp_path: Path) -> None:
    from orange_core.archive import ArchiveNewerEvents, export_workspace, import_workspace

    root = _workspace(tmp_path)
    _append_raw(root, _raw_event(2, v=2))
    _append_raw(root, _raw_event(3, v=1))  # a current event after the newer one: the tail probe misses it
    archive = tmp_path / "copy.orange.zip"
    export_workspace(root, archive, manifest={"workspace_id": "x"})
    dest = tmp_path / "imported"
    with pytest.raises(ArchiveNewerEvents) as exc:
        import_workspace(archive, dest, git=False)
    assert exc.value.details["event_version"] == 2
    assert exc.value.details["supported_event_version"] == ENVELOPE_VERSION
    assert not dest.exists()  # never half-imported


def test_migrate_refuses_a_newer_event_in_the_middle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import orange_core.config as config_mod
    import orange_core.workspace as workspace_mod
    from orange_core.migrations import Migration, migrate_workspace

    root = _workspace(tmp_path)
    _append_raw(root, _raw_event(2, v=2))
    _append_raw(root, _raw_event(3, v=1))  # newer event in the middle, current tail
    # make the workspace "older" so migrate runs the steps on a copy and verifies it (the earliest open)
    monkeypatch.setattr(config_mod, "SUPPORTED_SCHEMA_VERSION", 2)
    monkeypatch.setattr(workspace_mod, "SUPPORTED_SCHEMA_VERSION", 2)
    step = Migration(from_version=1, description="test step", apply=lambda _root: None)
    with pytest.raises(ReadOnlyWorkspace) as exc:
        migrate_workspace(root, dry_run=True, migrations=[step])
    assert exc.value.details["event_version"] == 2
    assert exc.value.details["supported_event_version"] == ENVELOPE_VERSION


# --- kb.lock ------------------------------------------------------------------------------------


def test_write_kb_lock_never_downgrades_a_newer_lock(tmp_path: Path) -> None:
    from orange_core.kb.lock import LOCK_SCHEMA_VERSION, KbLock, LockedIndex, write_kb_lock

    path = tmp_path / "kb.lock.json"
    newer = {"schema_version": LOCK_SCHEMA_VERSION + 1, "index": {"chunker": "future"}}
    path.write_text(json.dumps(newer), encoding="utf-8")
    lock = KbLock(index=LockedIndex(chunker="md-heading-v2:800:100"))
    assert write_kb_lock(path, lock) is False
    assert json.loads(path.read_text(encoding="utf-8")) == newer  # kept


def test_write_kb_lock_writes_a_current_lock(tmp_path: Path) -> None:
    from orange_core.kb.lock import KbLock, LockedIndex, write_kb_lock

    path = tmp_path / "kb.lock.json"
    lock = KbLock(index=LockedIndex(chunker="md-heading-v2:800:100"))
    assert write_kb_lock(path, lock) is True
    assert write_kb_lock(path, lock) is False  # unchanged
