from __future__ import annotations

from datetime import UTC, datetime

from orange_core.events import Actor, Event, StateContainer, registered_slices
from orange_core.kb.events import EVENT_TYPES, KB_FILES_ADDED, KB_INDEXED, KB_PACK_ADDED, SLICE_NAME, KbState

TS = datetime(2026, 11, 27, 12, tzinfo=UTC)


def ev(seq: int, type_: str, subject: str | None = None, **data: object) -> Event:
    return Event(
        seq=seq, id=f"evt_{seq}", ts=TS, type=type_, actor=Actor.system("kb"), subject=subject, data=data
    )


def container() -> StateContainer:
    specs = registered_slices()
    return StateContainer(slices={SLICE_NAME: specs[SLICE_NAME]}, strict=True)


def test_slice_registered() -> None:
    spec = registered_slices()[SLICE_NAME]
    assert spec.module == "orange_core.kb.events"
    assert set(spec.reducers) == set(EVENT_TYPES)
    assert EVENT_TYPES == ("kb.pack_added", "kb.files_added", "kb.indexed")


def test_reducers_full_events() -> None:
    state = container()
    state.apply(
        ev(
            1,
            KB_PACK_ADDED,
            "fem",
            pack_id="fem",
            layer="project",
            name="FEM",
            version="1.0",
            path="fem",
            content_sha256="abc",
            license="CC0-1.0",
            source="s",
            replaced=False,
        )
    )
    state.apply(
        ev(2, KB_PACK_ADDED, "fem", pack_id="fem", layer="project", name="FEM", version="2.0", replaced=True)
    )
    state.apply(ev(3, KB_FILES_ADDED, "project", layer="project", files=["a.md", "b.pdf"], count=2))
    state.apply(ev(4, KB_INDEXED, "project", layer="project", added=2, chunks=7, rebuilt=False))
    kb: KbState = state.kb
    rec = kb.packs["project/fem"]
    assert rec.version == "2.0" and rec.revision == 2 and rec.added_seq == 2 and rec.content_sha256 is None
    assert kb.files_added == {"project": 2}
    assert kb.indexed["project"]["chunks"] == 7 and kb.indexed["project"]["seq"] == 4
    assert kb.index_runs == 1


def test_reducers_tolerate_partial_events() -> None:
    state = container()
    state.apply(ev(1, KB_PACK_ADDED, None))  # no id at all: ignored
    state.apply(ev(2, KB_PACK_ADDED, "only-subject"))  # id from subject, layer defaults to project
    state.apply(ev(3, KB_PACK_ADDED, None, pack_id="p", layer=7, name=None, content_sha256=5))
    state.apply(ev(4, KB_FILES_ADDED, None, files=["x", "y", "z"]))  # count derived, layer default
    state.apply(ev(5, KB_FILES_ADDED, "user", count="many"))
    state.apply(ev(6, KB_INDEXED, None))  # no layer: ignored
    state.apply(ev(7, KB_INDEXED, "user"))
    kb: KbState = state.kb
    assert set(kb.packs) == {"project/only-subject", "project/p"}
    assert kb.packs["project/p"].name == "" and kb.packs["project/p"].content_sha256 is None
    assert kb.files_added == {"project": 3, "user": 0}
    assert set(kb.indexed) == {"user"} and kb.index_runs == 1
    assert state.errors == []


def test_entity_rows() -> None:
    state = container()
    state.apply(ev(1, KB_PACK_ADDED, "b", pack_id="b", layer="user", version="1"))
    state.apply(ev(2, KB_PACK_ADDED, "a", pack_id="a", layer="project", version="3"))
    rows = list(registered_slices()[SLICE_NAME].entity_rows(state.kb))  # type: ignore[misc]
    assert [(r.kind, r.id, r.status, r.revision, r.updated_seq) for r in rows] == [
        ("kb_pack", "project/a", "installed", 1, 2),
        ("kb_pack", "user/b", "installed", 1, 1),
    ]
    assert rows[0].data["version"] == "3"
