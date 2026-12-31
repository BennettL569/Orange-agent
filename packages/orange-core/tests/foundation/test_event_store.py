from __future__ import annotations

import errno
import json
import multiprocessing
import os
import threading
import warnings
from datetime import UTC, datetime
from pathlib import Path

import pytest
from orange_core.clock import frozen_clock
from orange_core.events import Actor, Event, EventLogCorrupted, EventStore, NewEvent
from pydantic import ValidationError


def ev(type_: str = "point.created", idem: str | None = None, **data) -> NewEvent:
    return NewEvent(type=type_, actor=Actor.user("cli"), subject=data.get("display_id"), data=data, idem=idem)


@pytest.fixture(autouse=True)
def _no_strict_payloads(monkeypatch: pytest.MonkeyPatch) -> None:
    # These tests exercise the store's mechanics (seq, locks, batches, repair) with synthetic minimal
    # payloads, not the payload contract — that is covered by tests/foundation/test_event_payloads.py.
    monkeypatch.delenv("ORANGE_STRICT_EVENT_PAYLOADS", raising=False)


@pytest.fixture
def store(tmp_path) -> EventStore:
    return EventStore(tmp_path / "events")


def test_envelope_validation():
    with pytest.raises(ValidationError):
        NewEvent(type="Point.Created", actor=Actor.user())
    with pytest.raises(ValidationError):
        NewEvent(type="pointcreated", actor=Actor.user())
    with pytest.raises(ValidationError):
        Actor(kind="robot", id="x")
    assert NewEvent(type="point.score.updated", actor=Actor.agent("judge")).type == "point.score.updated"
    assert Actor.system().model_dump() == {"kind": "system", "id": "orange"}


def test_append_assigns_seq_id_ts_and_writes_jsonl(store, tmp_path):
    with frozen_clock(datetime(2026, 11, 27, 12, tzinfo=UTC)):
        written = store.append(
            [ev(display_id="P0001", title="A"), ev("point.status_changed", status="queued")]
        )
    assert [e.seq for e in written] == [1, 2]
    assert all(e.id.startswith("evt_") for e in written)
    assert written[0].ts == datetime(2026, 11, 27, 12, tzinfo=UTC)
    files = store.files()
    assert [f.name for f in files] == ["2026-11.jsonl"]
    lines = files[0].read_text().splitlines()
    first = json.loads(lines[0])
    assert first == {
        "v": 1,
        "seq": 1,
        "id": written[0].id,
        "ts": "2026-11-27T12:00:00.000Z",
        "type": "point.created",
        "actor": {"kind": "user", "id": "cli"},
        "subject": "P0001",
        "data": {"display_id": "P0001", "title": "A"},
        "bend": 2,  # multi-event batch marker: seq of the batch's last event
    }
    assert json.loads(lines[1])["bend"] == 2
    assert store.last_seq == 2
    assert store.read_all() == written


def test_seq_continues_across_instances_and_months(tmp_path):
    root = tmp_path / "events"
    with frozen_clock(datetime(2026, 11, 30, 23, 59, tzinfo=UTC)) as fc:
        EventStore(root).append([ev(n=1)])
        fc.set(datetime(2026, 12, 1, 0, 1, tzinfo=UTC))
        EventStore(root).append([ev(n=2), ev(n=3)])
    s = EventStore(root)
    assert [f.name for f in s.files()] == ["2026-11.jsonl", "2026-12.jsonl"]
    assert [e.seq for e in s.iter_events()] == [1, 2, 3]
    assert [e.data["n"] for e in s.iter_events(since_seq=1)] == [2, 3]
    assert list(s.iter_events(since_seq=3)) == []


def test_clock_going_backwards_never_writes_into_older_file(tmp_path):
    root = tmp_path / "events"
    with frozen_clock(datetime(2026, 12, 1, tzinfo=UTC)) as fc:
        EventStore(root).append([ev(n=1)])
        fc.set(datetime(2026, 11, 15, tzinfo=UTC))
        EventStore(root).append([ev(n=2)])
    s = EventStore(root)
    assert [f.name for f in s.files()] == ["2026-12.jsonl"]
    assert [e.seq for e in s.iter_events()] == [1, 2]


def test_idempotent_append(store):
    a = store.append([ev(idem="job1:step:1", n=1)])
    b = store.append([ev(idem="job1:step:1", n=999), ev(n=2)])
    assert b[0] == a[0]
    assert b[0].data == {"n": 1}
    assert b[1].seq == 2
    assert store.last_seq == 2
    # duplicates within one batch
    c = store.append([ev(idem="k", n=3), ev(idem="k", n=4)])
    assert c[0] == c[1]
    assert store.last_seq == 3
    # survives reopening
    again = EventStore(store.root)
    assert again.append([ev(idem="k")])[0].seq == 3
    assert again.get_by_idem("job1:step:1").seq == 1
    assert again.get_by_idem("nope") is None


def test_append_empty_and_data_isolated_from_caller(store):
    assert store.append([]) == []
    payload = {"nested": {"x": [1, 2]}}
    written = store.append([NewEvent(type="a.happened", actor=Actor.system(), data=payload)])
    payload["nested"]["x"].append(3)
    assert written[0].data == {"nested": {"x": [1, 2]}}


def test_unicode_and_none_values_roundtrip(store):
    store.append([ev(title="图神经网络", parent=None)])
    e = EventStore(store.root).read_all()[0]
    assert e.data == {"title": "图神经网络", "parent": None}


def test_truncated_last_line_is_ignored_then_repaired(store):
    store.append([ev(n=1), ev(n=2)])
    path = store.files()[0]
    good = path.read_bytes()
    with open(path, "ab") as fh:
        fh.write(b'{"v":1,"seq":3,"id":"evt_x","ts":"2026-')  # crash mid-write
    reader = EventStore(store.root)
    assert [e.seq for e in reader.iter_events()] == [1, 2]
    assert reader.last_seq == 2
    written = reader.append([ev(n=3)])
    assert written[0].seq == 3
    assert path.read_bytes().startswith(good)
    assert [e.data["n"] for e in EventStore(store.root).iter_events()] == [1, 2, 3]


def test_partial_line_only_file(tmp_path):
    root = tmp_path / "events"
    root.mkdir()
    (root / "2026-11.jsonl").write_bytes(b'{"v":1,"seq"')
    s = EventStore(root)
    assert s.last_seq == 0
    with frozen_clock(datetime(2026, 11, 2, tzinfo=UTC)):
        assert s.append([ev()])[0].seq == 1
    assert (root / "2026-11.jsonl").read_text().count("\n") == 1


def test_corrupted_complete_line_raises(store):
    store.append([ev(n=1)])
    with open(store.files()[0], "ab") as fh:
        fh.write(b"<<<<<<< HEAD\n")
    with pytest.raises(EventLogCorrupted) as exc:
        EventStore(store.root).read_all()
    assert exc.value.code == "events.corrupted"
    assert "offset" in exc.value.details


def test_non_increasing_seq_raises(store):
    written = store.append([ev(n=1)])
    with open(store.files()[0], "ab") as fh:
        fh.write((written[0].to_json() + "\n").encode())
    with pytest.raises(EventLogCorrupted):
        _ = EventStore(store.root).last_seq


def test_blank_lines_are_skipped(store):
    store.append([ev(n=1)])
    with open(store.files()[0], "ab") as fh:
        fh.write(b"\n\n")
    s = EventStore(store.root)
    assert s.last_seq == 1
    assert s.append([ev(n=2)])[0].seq == 2
    assert [e.seq for e in EventStore(store.root).iter_events()] == [1, 2]


def test_reader_sees_appends_from_other_instances(store):
    other = EventStore(store.root)
    store.append([ev(n=1)])
    assert other.last_seq == 1
    other.append([ev(n=2)])
    assert [e.seq for e in store.iter_events()] == [1, 2]
    assert store.refresh() == []


def test_iter_events_from_disk_when_beyond_recent_cache(tmp_path):
    root = tmp_path / "events"
    writer = EventStore(root, recent_size=3)
    with frozen_clock(datetime(2026, 10, 31, tzinfo=UTC)) as fc:
        writer.append([ev(n=i) for i in range(1, 6)])
        fc.set(datetime(2026, 11, 2, tzinfo=UTC))
        writer.append([ev(n=i) for i in range(6, 11)])
    reader = EventStore(root, recent_size=2)
    assert [e.seq for e in reader.iter_events(since_seq=4)] == [5, 6, 7, 8, 9, 10]
    assert [e.seq for e in reader.iter_events(since_seq=7)] == [8, 9, 10]
    assert [e.seq for e in reader.iter_events(since_seq=9)] == [10]


def test_event_extra_fields_preserved():
    line = (
        '{"v":2,"seq":5,"id":"evt_X","ts":"2026-11-27T12:00:00Z","type":"x.done",'
        '"actor":{"kind":"system","id":"o"},"future":"yes"}'
    )
    e = Event.from_json(line)
    assert e.v == 2
    assert e.model_extra == {"future": "yes"}
    assert json.loads(e.to_json())["future"] == "yes"


def test_lock_is_reentrant_and_blocks_other_threads(store):
    order: list[str] = []
    with store.locked():
        with store.locked():
            t = threading.Thread(target=lambda: (store.append([ev(n=2)]), order.append("thread")))
            t.start()
            t.join(timeout=0.3)
            assert t.is_alive()  # blocked by our lock
            store.append([ev(n=1)])
            order.append("main")
    t.join(timeout=5)
    assert order == ["main", "thread"]
    assert [e.data["n"] for e in store.iter_events()] == [1, 2]


def test_lock_file_location(store):
    store.append([ev()])
    assert (store.root / ".lock").exists()
    assert all(f.suffix == ".jsonl" for f in store.files())
    assert os.listdir(store.root).count(".lock") == 1


# --- regressions from review ------------------------------------------------------------------


def test_events_handed_out_are_never_shared(store):
    """The store caches raw lines: mutating a returned / iterated event changes nothing else."""
    [written] = store.append([ev(display_id="P0001", items=[1])])
    written.data["items"].append(2)
    first = next(store.iter_events(0))
    assert first.data == {"display_id": "P0001", "items": [1]}
    first.data["items"].append(3)
    assert next(store.iter_events(0)).data == {"display_id": "P0001", "items": [1]}
    assert EventStore(store.root).read_all()[0].data == {"display_id": "P0001", "items": [1]}
    [keyed] = store.append([ev(idem="k", x=[1])])
    keyed.data["x"].append(9)
    store.get_by_idem("k").data["x"].append(8)
    assert store.get_by_idem("k").data == {"x": [1]}
    assert store.append([ev(idem="k")])[0].data == {"x": [1]}


def test_readers_never_see_a_write_that_is_rolled_back(tmp_path, monkeypatch):
    from orange_core.events import store as store_mod

    writer, reader = EventStore(tmp_path / "ev"), EventStore(tmp_path / "ev")
    writer.append([ev(n=1)])
    assert reader.last_seq == 1
    seen: list[list[tuple[int, int]]] = []
    readers: list[threading.Thread] = []
    blocked: list[bool] = []
    real_fsync = os.fsync

    def failing_fsync(fd):
        # bytes are written but not durable yet: a concurrent reader must wait, not read them
        t = threading.Thread(target=lambda: seen.append([(e.seq, e.data["n"]) for e in reader.iter_events()]))
        t.start()
        t.join(timeout=0.3)
        readers.append(t)
        blocked.append(t.is_alive())
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(store_mod.os, "fsync", failing_fsync)
    with pytest.raises(OSError):
        writer.append([ev(n=2)])
    monkeypatch.setattr(store_mod.os, "fsync", real_fsync)
    readers[0].join(timeout=5)
    assert blocked == [True]  # the reader waited for the writer's lock
    assert seen == [[(1, 1)]]  # ...and never saw the rolled-back event
    writer.append([ev(n=3)])
    assert [(e.seq, e.data["n"]) for e in reader.iter_events()] == [(1, 1), (2, 3)]


def test_log_rewritten_underneath_is_reread_not_fatal(tmp_path, caplog):
    root = tmp_path / "ev"
    writer = EventStore(root)
    writer.append([ev(n=1)])
    writer.append([ev(n=2)])
    reader = EventStore(root)
    assert reader.last_seq == 2
    path = writer.files()[0]
    path.write_bytes(path.read_bytes().splitlines(keepends=True)[0])  # e.g. `git checkout` of an older log
    assert reader.last_seq == 1
    assert reader.generation == 1
    assert "re-reading" in caplog.text
    assert writer.append([ev(n=3)])[0].seq == 2
    assert [(e.seq, e.data["n"]) for e in reader.iter_events()] == [(1, 1), (2, 3)]


def test_complete_last_event_without_newline_is_kept(store, caplog):
    store.append([ev(display_id="P0001")])
    store.append([ev(display_id="P0002"), ev(display_id="P0003")])
    [path] = store.files()
    path.write_bytes(path.read_bytes().rstrip(b"\n"))  # an editor / merge tool dropped the final newline
    other = EventStore(store.root)
    assert other.last_seq == 1  # not newline-terminated yet: not visible
    assert other.append([ev(display_id="P0004")])[0].seq == 4
    events = EventStore(store.root).read_all()
    assert [(e.seq, e.data["display_id"]) for e in events] == [
        (1, "P0001"),
        (2, "P0002"),
        (3, "P0003"),
        (4, "P0004"),
    ]
    assert "final newline was missing" in caplog.text
    assert not list(store.root.glob("*.discarded-*"))


def test_torn_tail_is_saved_aside_before_it_is_cut_off(store):
    store.append([ev(n=1)])
    [path] = store.files()
    torn = b'{"v":1,"seq":2,"id":"evt_x","ts":"2026-'
    with open(path, "ab") as fh:
        fh.write(torn)
    other = EventStore(store.root)
    assert other.append([ev(n=2)])[0].seq == 2
    [backup] = store.root.glob(f"{path.name}.discarded-*")
    assert backup.read_bytes() == torn
    assert other.files() == [path]  # the backup is not part of the log
    assert [e.data["n"] for e in EventStore(store.root).read_all()] == [1, 2]


def test_torn_batch_on_a_line_boundary_is_never_half_visible(store):
    store.append([ev(n=1)])
    store.append([ev(n=2), ev(n=3), ev(n=4)])
    [path] = store.files()
    lines = path.read_bytes().splitlines(keepends=True)
    assert len(lines) == 4
    path.write_bytes(b"".join(lines[:3]))  # crash after 2 of the batch's 3 lines, exactly at a newline
    reader = EventStore(store.root)
    assert [e.data["n"] for e in reader.iter_events()] == [1]
    assert reader.last_seq == 1
    assert reader.append([ev(n=5)])[0].seq == 2
    assert [(e.seq, e.data["n"]) for e in EventStore(store.root).read_all()] == [(1, 1), (2, 5)]
    [backup] = store.root.glob("*.discarded-*")
    assert backup.read_bytes() == b"".join(lines[1:3])


def test_single_event_appends_carry_no_batch_marker(store):
    store.append([ev(n=1)])
    store.append([ev(idem="a", n=2), ev(idem="a", n=3)])  # duplicates collapse to one written event
    lines = [json.loads(line) for line in store.files()[0].read_text().splitlines()]
    assert all("bend" not in line for line in lines)


def test_incomplete_batch_followed_by_more_events_is_corruption(store):
    store.append([ev(n=1), ev(n=2)])
    [path] = store.files()
    first = path.read_bytes().splitlines(keepends=True)[0]
    third = Event(
        seq=3, id="evt_3", ts=datetime(2026, 11, 27, tzinfo=UTC), type="x.happened", actor=Actor.system()
    )
    path.write_bytes(first + third.to_json().encode() + b"\n")
    with pytest.raises(EventLogCorrupted, match="incomplete batch"):
        EventStore(store.root).read_all()


def test_read_only_store_refuses_writes_and_never_creates_the_lock(tmp_path):
    from orange_core.errors import ReadOnlyWorkspace

    root = tmp_path / "ev"
    EventStore(root).append([ev(n=1)])
    (root / ".lock").unlink()
    ro = EventStore(root, read_only=True)
    assert [e.data["n"] for e in ro.read_all()] == [1]
    assert ro.last_seq == 1
    with pytest.raises(ReadOnlyWorkspace):
        ro.append([ev(n=2)])
    with pytest.raises(ReadOnlyWorkspace):
        with ro.locked():
            pass
    assert not (root / ".lock").exists()
    assert ro.last_seq == 1


def _append_in_child(root: str, n: int) -> None:
    store = EventStore(Path(root))
    for i in range(n):
        store.append([ev(n=i)])


@pytest.mark.slow
@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs os.fork")
def test_store_works_in_forked_children(tmp_path):
    root = tmp_path / "ev"
    EventStore(root).append([ev(n=-1)])  # the parent created and used the process lock
    ctx = multiprocessing.get_context("fork")
    procs = [ctx.Process(target=_append_in_child, args=(str(root), 10)) for _ in range(3)]
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)  # "process is multi-threaded" (pytest)
        for p in procs:
            p.start()
    for p in procs:
        p.join(timeout=60)
    assert [p.exitcode for p in procs] == [0, 0, 0]
    assert [e.seq for e in EventStore(root).read_all()] == list(range(1, 32))


# --- replaced log detection (same length, longer, shorter, other month) -------------------------


def _swap_dirs(a: Path, b: Path, tmp_path: Path) -> None:
    holder = tmp_path / f"swap-{a.name}-{b.name}"
    a.rename(holder)
    b.rename(a)
    holder.rename(b)


def test_replaced_flag_for_empty_unchanged_appended_and_missing(tmp_path: Path) -> None:
    root = tmp_path / "ev"
    s = EventStore(root)
    assert s.replaced() is False  # empty index
    s.append([ev(n=1)])
    assert s.replaced() is False
    # blank lines after the last event are allowed
    [path] = s.files()
    with open(path, "ab") as fh:
        fh.write(b"\n\n")
    s.refresh()
    assert s.replaced() is False
    # another writer appends: still same history
    EventStore(root).append([ev(n=2)])
    assert s.replaced() is False
    s.refresh()
    assert s.replaced() is False
    # missing tail file -> replaced, never raises
    path.unlink()
    assert s.replaced() is True


@pytest.mark.parametrize("read_only", [False, True])
def test_replaced_log_same_length_longer_shorter_and_other_month(tmp_path: Path, read_only: bool) -> None:
    import shutil

    base_time = datetime(2026, 11, 10, 12, tzinfo=UTC)
    a = tmp_path / "a"
    with frozen_clock(base_time):
        EventStore(a).append([ev(display_id="P0001", title="shared", idem="shared")])
        b_same = tmp_path / "b_same"
        shutil.copytree(a, b_same)
        b_long = tmp_path / "b_long"
        shutil.copytree(a, b_long)
        b_short = tmp_path / "b_short"
        shutil.copytree(a, b_short)
        b_other_month = tmp_path / "b_other_month"

        EventStore(a).append([ev(display_id="P0002", title="AAAA", idem="old-only")])
        EventStore(b_same).append([ev(display_id="P0002", title="BBBB", idem="new-only")])
        EventStore(b_long).append([ev(display_id="P0002", title="B1"), ev(display_id="P0003", title="B2")])
    with frozen_clock(datetime(2026, 12, 15, 12, tzinfo=UTC)):
        EventStore(b_other_month).append([ev(display_id="P0001", title="DecOnly")])

    # same length (identical byte size to guarantee size-only check misses it)
    assert (a / "2026-11.jsonl").stat().st_size == (b_same / "2026-11.jsonl").stat().st_size

    store = EventStore(a, read_only=read_only)
    assert [e.data["title"] for e in store.read_all()] == ["shared", "AAAA"]
    assert store.replaced() is False
    gen = store.generation

    # 1. same-length swap
    _swap_dirs(a, b_same, tmp_path)
    assert store.replaced() is True
    store.refresh()
    assert store.generation == gen + 1
    assert store.replaced() is False
    assert [e.data["title"] for e in store.read_all()] == ["shared", "BBBB"]
    if not read_only:
        assert store.get_by_idem("old-only") is None
        appended = store.append([ev(display_id="P0003", title="after-same", idem="old-only")])
        assert appended[0].seq == 3 and appended[0].data["title"] == "after-same"
    gen = store.generation

    # 2. longer log swap (must not raise EventLogCorrupted)
    _swap_dirs(a, b_long, tmp_path)
    assert store.replaced() is True
    store.refresh()
    assert store.generation == gen + 1
    assert [e.data["title"] for e in store.read_all()] == ["shared", "B1", "B2"]
    if not read_only:
        appended = store.append([ev(display_id="P0004", title="after-long")])
        assert appended[0].seq == 4
    gen = store.generation

    # 3. shorter log swap
    _swap_dirs(a, b_short, tmp_path)
    assert store.replaced() is True
    store.refresh()
    assert store.generation == gen + 1
    assert [e.data["title"] for e in store.read_all()] == ["shared"]
    if not read_only:
        appended = store.append([ev(display_id="P0002", title="after-short")])
        assert appended[0].seq == 2
    gen = store.generation

    # 4. other month file swap
    _swap_dirs(a, b_other_month, tmp_path)
    assert store.replaced() is True
    store.refresh()
    assert store.generation == gen + 1
    assert [e.data["title"] for e in store.read_all()] == ["DecOnly"]
    if not read_only:
        appended = store.append([ev(display_id="P0002", title="after-month")])
        assert appended[0].seq == 2
