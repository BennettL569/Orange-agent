from __future__ import annotations

import sqlite3
import sys
import types
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from orange_core.events import (
    Actor,
    EntityRow,
    EventStore,
    NewEvent,
    Projector,
    StateContainer,
    load_all_slices,
    register_slice,
    registered_slices,
    unregister_slice,
)
from orange_core.events.registry_modules import SLICE_MODULES
from orange_core.events.slices import SliceSpec


@dataclass
class Item:
    id: str
    title: str
    status: str = "candidate"
    revision: int = 1


@dataclass
class Items:
    items: dict[str, Item] = field(default_factory=dict)


def _created(state: Items, e) -> None:
    state.items[e.subject] = Item(id=e.subject, title=e.data["title"])


def _status(state: Items, e) -> None:
    it = state.items[e.subject]
    it.status = e.data["status"]
    it.revision += 1


def _deleted(state: Items, e) -> None:
    state.items.pop(e.subject, None)


def _rows(state: Items):
    for it in state.items.values():
        yield EntityRow(
            kind="item", id=it.id, status=it.status, revision=it.revision, data={"title": it.title}
        )


ITEMS = SliceSpec(
    name="items",
    initial=Items,
    reducers={"item.created": _created, "item.status_changed": _status, "item.deleted": _deleted},
    entity_rows=_rows,
)


def ne(type_: str, subject: str, **data) -> NewEvent:
    return NewEvent(type=type_, actor=Actor.user(), subject=subject, data=data)


@pytest.fixture
def store(tmp_path) -> EventStore:
    return EventStore(tmp_path / "events")


def test_state_container_access_and_unknown_events(store):
    from orange_core.events.foundation import WorkspaceMeta

    slices = {
        "items": ITEMS,
        **{k: v for k, v in registered_slices().items() if k in ("workspace", "counters")},
    }
    state = StateContainer(slices=slices)
    events = store.append(
        [
            ne("item.created", "I0001", title="a", display_id="I0001"),
            ne("future.thing_happened", "x", whatever=1),  # unknown: ignored
            ne("item.status_changed", "I0001", status="queued"),
        ]
    )
    applied = state.apply_all(events)
    assert len(applied) == 3
    assert state.last_seq == 3
    assert state.items is state["items"]
    assert state.items.items["I0001"].status == "queued"
    assert state.counters == {"I": 1}
    assert isinstance(state.workspace, WorkspaceMeta)
    assert "items" in state and "nope" not in state
    assert set(state.names()) == {"items", "workspace", "counters"}
    with pytest.raises(AttributeError):
        _ = state.nope
    with pytest.raises(KeyError):
        _ = state["nope"]
    # replaying the same events is a no-op
    assert state.apply_all(events) == []


def test_counters_take_max_and_ignore_non_created():
    from orange_core.events import Event

    state = StateContainer(slices={"counters": registered_slices()["counters"]})

    def mk(seq, type_, did):
        return Event(
            seq=seq,
            id=f"evt_{seq}",
            ts="2026-11-27T00:00:00Z",
            type=type_,
            actor=Actor.system(),
            data={"display_id": did},
        )

    state.apply(mk(1, "point.created", "P0007"))
    state.apply(mk(2, "point.created", "P0003"))
    state.apply(mk(3, "point.updated", "P0099"))
    state.apply(mk(4, "question.created", "Q0002"))
    state.apply(mk(5, "job.created", "not-an-id"))
    state.apply(mk(6, "run.imported", "R0004"))
    state.apply(mk(7, "assumption.recorded", "A0003"))
    state.apply(mk(8, "workspace.imported", "R0009"))
    assert state.counters == {"P": 7, "Q": 2, "R": 4, "A": 3}


def test_reducer_errors_strict_and_lenient(store):
    def boom(state, e):
        raise RuntimeError("bad reducer")

    spec = SliceSpec(name="fragile", initial=dict, reducers={"x.happened": boom})
    events = store.append([NewEvent(type="x.happened", actor=Actor.system())])
    lenient = StateContainer(slices={"fragile": spec})
    lenient.apply_all(events)
    assert lenient.last_seq == 1
    assert lenient.errors[0].slice == "fragile"
    assert "bad reducer" in lenient.errors[0].error
    strict = StateContainer(slices={"fragile": spec}, strict=True)
    with pytest.raises(RuntimeError):
        strict.apply_all(events)


def test_register_slice_rules():
    try:
        register_slice("tmp_slice", dict, {"a.b": lambda s, e: None})
        register_slice("tmp_slice", dict, {"a.b": lambda s, e: None})  # same module: re-registration ok
        assert "tmp_slice" in registered_slices()
        mod = types.ModuleType("someone_else")
        exec("def r(s, e):\n    pass\n", mod.__dict__)
        with pytest.raises(ValueError, match="already registered"):
            register_slice("tmp_slice", dict, {"a.b": mod.r})
    finally:
        unregister_slice("tmp_slice")
    for bad in ("last_seq", "_private", "not valid", "errors"):
        with pytest.raises(ValueError):
            register_slice(bad, dict, {})


def test_projector_load_and_mirror(store, tmp_path):
    db = tmp_path / "cache" / "state.db"
    store.append([ne("item.created", "I0001", title="a"), ne("item.created", "I0002", title="b")])
    proj = Projector(store, db, slices={"items": ITEMS})
    state = proj.load()
    assert set(state.items.items) == {"I0001", "I0002"}
    rows = proj.query("item")
    assert [(r["id"], r["status"], r["revision"], r["data"], r["updated_seq"]) for r in rows] == [
        ("I0001", "candidate", 1, {"title": "a"}, 2),
        ("I0002", "candidate", 1, {"title": "b"}, 2),
    ]
    conn = sqlite3.connect(db)
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    meta = dict(conn.execute("SELECT key, value FROM meta").fetchall())
    assert meta["last_seq"] == "2"
    assert meta["schema_version"] == "1"
    conn.close()

    # incremental: only the changed row gets a new updated_seq; deletions are mirrored
    new = store.append([ne("item.status_changed", "I0001", status="queued"), ne("item.deleted", "I0002")])
    applied = proj.apply(state, new)
    assert [e.seq for e in applied] == [3, 4]
    rows = proj.query("item")
    assert [(r["id"], r["status"], r["revision"], r["updated_seq"]) for r in rows] == [
        ("I0001", "queued", 2, 4)
    ]
    assert proj.query("item", status="candidate") == []
    assert proj.mirror.meta()["last_seq"] == "4"
    proj.close()


def test_projector_catch_up_reads_other_writers(store, tmp_path):
    proj = Projector(store, tmp_path / "state.db", slices={"items": ITEMS})
    state = proj.load()
    EventStore(store.root).append([ne("item.created", "I0009", title="z")])
    applied = proj.catch_up(state)
    assert [e.subject for e in applied] == ["I0009"]
    assert proj.catch_up(state) == []
    assert proj.query("item")[0]["id"] == "I0009"
    proj.close()


def test_mirror_rewritten_only_when_stale(store, tmp_path):
    db = tmp_path / "state.db"
    store.append([ne("item.created", "I0001", title="a")])
    p1 = Projector(store, db, slices={"items": ITEMS})
    p1.load()
    p1.close()
    # tamper with a row: an up-to-date mirror (same last_seq + fingerprint) is not rewritten...
    conn = sqlite3.connect(db)
    conn.execute("UPDATE entities SET status = 'tampered'")
    conn.commit()
    conn.close()
    p2 = Projector(store, db, slices={"items": ITEMS})
    p2.load()
    assert p2.query("item")[0]["status"] == "tampered"
    # ...but a stale one is, and rebuild() always is
    store.append([ne("item.created", "I0002", title="b")])
    p3 = Projector(store, db, slices={"items": ITEMS})
    p3.load()
    assert [r["status"] for r in p3.query("item")] == ["candidate", "candidate"]
    conn = sqlite3.connect(db)
    conn.execute("UPDATE entities SET status = 'tampered'")
    conn.commit()
    conn.close()
    state = p3.rebuild()
    assert len(state.items.items) == 2
    assert [r["status"] for r in p3.query("item")] == ["candidate", "candidate"]
    for p in (p2, p3):
        p.close()


def test_corrupt_state_db_is_recreated(store, tmp_path):
    db = tmp_path / "state.db"
    db.write_bytes(b"this is not a sqlite database at all" * 100)
    store.append([ne("item.created", "I0001", title="a")])
    proj = Projector(store, db, slices={"items": ITEMS})
    state = proj.load()
    assert state.items.items["I0001"].title == "a"
    assert proj.query("item")[0]["id"] == "I0001"
    proj.close()


def test_projector_without_mirror(store):
    store.append([ne("item.created", "I0001", title="a")])
    proj = Projector(store, None, slices={"items": ITEMS})
    state = proj.load()
    assert "I0001" in state.items.items
    assert proj.query("item") == []


# --- registry_modules --------------------------------------------------------------------------


def test_slice_modules_list():
    assert SLICE_MODULES == [
        "orange_core.points.events",
        "orange_core.questions.events",
        "orange_core.budget.events",
        "orange_core.explore.events",
        "orange_core.venues.events",
        "orange_core.kb.events",
        "orange_core.experiments.events",
        "orange_core.plans.events",
        "orange_core.papers.events",
        "orange_core.references.events",
        "orange_core.datasets.events",
    ]


def test_load_all_slices_skips_only_missing_modules(monkeypatch):
    loaded = load_all_slices(["orange_core.definitely_missing.events", "orange_core.events.slices"])
    assert loaded == ["orange_core.events.foundation", "orange_core.events.slices"]
    assert {"workspace", "counters"} <= set(registered_slices())

    broken = types.ModuleType("orange_core_test_broken_slice")
    sys.modules.pop("orange_core_test_broken_slice", None)

    class Finder:
        @staticmethod
        def find_spec(name, path=None, target=None):
            if name == "orange_core_test_broken_slice":
                import importlib.machinery

                class Loader:
                    def create_module(self, spec):
                        return broken

                    def exec_module(self, module):
                        import some_third_party_package_that_is_missing  # noqa: F401

                return importlib.machinery.ModuleSpec(name, Loader())
            return None

    monkeypatch.setattr(sys, "meta_path", [Finder, *sys.meta_path])
    with pytest.raises(ModuleNotFoundError) as exc:
        load_all_slices(["orange_core_test_broken_slice"])
    assert exc.value.name == "some_third_party_package_that_is_missing"


def test_load_all_slices_reraises_other_errors(monkeypatch):
    mod_name = "orange_core_test_raising_slice"

    class Finder:
        @staticmethod
        def find_spec(name, path=None, target=None):
            if name == mod_name:
                import importlib.machinery

                class Loader:
                    def create_module(self, spec):
                        return None

                    def exec_module(self, module):
                        raise ImportError("bug inside the module")

                return importlib.machinery.ModuleSpec(name, Loader())
            return None

    monkeypatch.setattr(sys, "meta_path", [Finder, *sys.meta_path])
    with pytest.raises(ImportError, match="bug inside"):
        load_all_slices([mod_name])


# --- regressions from review ------------------------------------------------------------------


def _tags_spec() -> SliceSpec:
    def created(state, e):
        state[e.subject] = {"tags": e.data["tags"]}  # keeps a reference into event.data …

    def tagged(state, e):
        state[e.subject]["tags"].append(e.data["tag"])  # … and later mutates it in place

    return SliceSpec(name="tags", initial=dict, reducers={"tag.created": created, "tag.added": tagged})


def test_rebuild_from_cache_equals_replay_from_disk_with_aliasing_reducer(store):
    spec = _tags_spec()
    proj = Projector(store, None, slices={"tags": spec})
    state = proj.load()
    proj.apply(state, store.append([ne("tag.created", "a", tags=["x"])]))
    proj.catch_up(state)
    store.append([ne("tag.added", "a", tag="y")])
    proj.catch_up(state)
    assert state.tags == {"a": {"tags": ["x", "y"]}}
    rebuilt = proj.rebuild()  # served from the store's in-memory cache
    rebuilt_again = proj.rebuild()
    fresh = Projector(EventStore(store.root), None, slices={"tags": spec}).load()  # from disk
    assert rebuilt.tags == rebuilt_again.tags == fresh.tags == {"a": {"tags": ["x", "y"]}}


def _blocker(db):
    conn = sqlite3.connect(db, isolation_level=None)
    conn.execute("BEGIN IMMEDIATE")  # e.g. another Orange process, a DB browser, `sqlite3 state.db`
    return conn


def test_busy_state_db_is_never_deleted_or_disabled(store, tmp_path, caplog):
    db = tmp_path / "state.db"
    store.append([ne("item.created", "I0001", title="a")])
    Projector(store, db, slices={"items": ITEMS}).load()
    inode = db.stat().st_ino
    store.append([ne("item.created", "I0002", title="b")])  # the mirror is now stale
    blocker = _blocker(db)
    proj = Projector(store, db, slices={"items": ITEMS})
    proj.mirror.timeout = 0.1
    try:
        state = proj.load()  # needs a full rewrite, but the database is busy
        assert set(state.items.items) == {"I0001", "I0002"}
        proj.apply(state, store.append([ne("item.created", "I0003", title="c")]))  # still busy
    finally:
        blocker.execute("ROLLBACK")
        blocker.close()
    assert db.stat().st_ino == inode  # not unlinked / recreated under the other connection
    assert proj.mirror is not None  # not disabled either
    assert "busy" in caplog.text and "corrupt" not in caplog.text
    assert not list(tmp_path.glob("state.db.corrupt-*"))
    proj.apply(state, store.append([ne("item.created", "I0004", title="d")]))  # busy no more: full rewrite
    assert [r["id"] for r in proj.query("item")] == ["I0001", "I0002", "I0003", "I0004"]
    assert proj.mirror.meta()["last_seq"] == "4"
    proj.close()


def test_corrupt_state_db_is_moved_aside_not_unlinked(store, tmp_path):
    db = tmp_path / "state.db"
    junk = b"this is not a sqlite database at all" * 100
    db.write_bytes(junk)
    store.append([ne("item.created", "I0001", title="a")])
    proj = Projector(store, db, slices={"items": ITEMS})
    proj.load()
    assert proj.query("item")[0]["id"] == "I0001"
    [backup] = tmp_path.glob("state.db.corrupt-*[0-9]")
    assert backup.read_bytes() == junk  # kept for inspection; -wal / -shm would be moved along with it
    proj.close()


def test_rebuild_rewrites_the_mirror_in_place(store, tmp_path):
    db = tmp_path / "state.db"
    store.append([ne("item.created", "I0001", title="a")])
    proj = Projector(store, db, slices={"items": ITEMS})
    proj.load()
    reader = sqlite3.connect(db)  # e.g. `orange doctor` / the server reading the mirror
    inode = db.stat().st_ino
    reader.execute("SELECT count(*) FROM entities").fetchone()
    proj.rebuild()
    assert db.stat().st_ino == inode
    assert reader.execute("SELECT id FROM entities").fetchall() == [("I0001",)]
    reader.close()
    proj.close()


def test_state_db_deleted_while_running_is_rewritten_in_full(store, tmp_path):
    db = tmp_path / "state.db"
    store.append([ne("item.created", "I0001", title="a")])
    proj = Projector(store, db, slices={"items": ITEMS})
    state = proj.load()
    for suffix in ("", "-wal", "-shm"):
        Path(f"{db}{suffix}").unlink(missing_ok=True)  # "the cache can be deleted at any time"
    proj.apply(state, store.append([ne("item.created", "I0002", title="b")]))
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT id FROM entities ORDER BY id").fetchall() == [("I0001",), ("I0002",)]
    assert dict(conn.execute("SELECT key, value FROM meta"))["last_seq"] == "2"
    conn.close()
    proj.close()


def test_incremental_sync_records_fingerprint(store, tmp_path):
    db = tmp_path / "state.db"
    proj = Projector(store, db, slices={"items": ITEMS})
    state = proj.load()
    conn = sqlite3.connect(db)
    conn.execute("UPDATE meta SET value = 'other-version' WHERE key = 'fingerprint'")
    conn.commit()
    proj.apply(state, store.append([ne("item.created", "I0001", title="a")]))
    meta = dict(conn.execute("SELECT key, value FROM meta"))
    assert meta["fingerprint"] == proj._fingerprint(state)
    assert meta["last_seq"] == "1"
    conn.close()
    proj.close()


def test_incremental_write_detects_an_older_snapshot(store, tmp_path, caplog):
    db = tmp_path / "state.db"
    proj = Projector(store, db, slices={"items": ITEMS})
    state = proj.load()
    proj.apply(state, store.append([ne("item.created", "I0001", title="a")]))
    conn = sqlite3.connect(db)  # someone wrote an older snapshot (e.g. a pre-fix Orange racing an open)
    conn.execute("DELETE FROM entities")
    conn.execute("UPDATE meta SET value = '0' WHERE key = 'last_seq'")
    conn.commit()
    conn.close()
    proj.apply(state, store.append([ne("item.created", "I0002", title="b")]))
    assert [r["id"] for r in proj.query("item")] == ["I0001", "I0002"]
    assert "older snapshot" in caplog.text
    proj.close()


def test_updated_seq_survives_full_rewrites(store, tmp_path):
    db = tmp_path / "state.db"
    proj = Projector(store, db, slices={"items": ITEMS})
    state = proj.load()
    proj.apply(state, store.append([ne("item.created", "I0001", title="a")]))  # seq 1
    proj.apply(state, store.append([ne("item.created", "I0002", title="b")]))  # seq 2
    proj.apply(state, store.append([ne("item.status_changed", "I0001", status="queued")]))  # seq 3

    def stamps(p):
        return {r["id"]: r["updated_seq"] for r in p.query("item")}

    assert stamps(proj) == {"I0001": 3, "I0002": 2}
    proj.rebuild()  # `orange doctor --rebuild`
    assert stamps(proj) == {"I0001": 3, "I0002": 2}
    proj.close()
    # another writer changes I0002 while this mirror is not updated; the next open rewrites in full
    EventStore(store.root).append([ne("item.status_changed", "I0002", status="queued")])  # seq 4
    again = Projector(EventStore(store.root), db, slices={"items": ITEMS})
    again.load()
    assert stamps(again) == {"I0001": 3, "I0002": 4}
    again.close()
