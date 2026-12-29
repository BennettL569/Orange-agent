from __future__ import annotations

import hashlib
import threading
from typing import Any

import pytest
from orange_core.errors import ReadOnlyWorkspace
from orange_core.literature import Library, Work, WorkIds
from orange_core.literature.model import Author
from orange_core.literature.testing import FakeLiteratureService
from orange_core.references.errors import ImportChanged, ReferenceInputInvalid
from orange_core.references.service import ReferenceService
from orange_core.references.view import reference_json
from orange_core.workspace import Workspace

from .conftest import USER

SAMPLE_RIS = """TY  - JOUR
TI  - 构造样例：中文期刊论文
AU  - 张三
AU  - 李四等
T2  - 构造样例学报
PY  - 2024
VL  - 12
IS  - 3
SP  - 10
EP  - 20
LA  - 中文
DO  - 10.5555/imp-01
N1  - TOP_SECRET_NOTE_NEVER_STORED
L1  - file:///private/secret.pdf
ER  -

TY  - THES
TI  - 构造样例：无作者样例
T2  - 样例大学
M3  - 硕士学位论文
PY  - 2023
ER  -

TY  - JOUR
AU  - Ada Example
PY  - 2022
ER  -
"""


class _ExplodingLiterature:
    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"literature.{name} must never be touched during preview/import")


def test_preview_and_import_never_touch_literature_and_strip_notes(workspace: Workspace) -> None:
    svc = ReferenceService(workspace, _ExplodingLiterature())  # type: ignore[arg-type]
    raw = SAMPLE_RIS.encode("utf-8")

    preview = svc.import_preview(raw)
    assert preview["format"] == "ris"
    assert preview["counts"] == {"total": 3, "new": 2, "duplicate": 0, "invalid": 1}
    assert preview["ignored"] == {"attachments": 1, "notes": 1}
    assert not Library.for_workspace(workspace).path.exists()

    # Read-only workspace: preview still works, import is refused
    workspace.read_only = True
    assert svc.import_preview(raw)["sha256"] == preview["sha256"]
    with pytest.raises(ReadOnlyWorkspace):
        svc.import_entries(raw, sha256=preview["sha256"], entries=None, actor=USER)
    workspace.read_only = False

    # Wrong sha256 -> 409 ImportChanged
    with pytest.raises(ImportChanged):
        svc.import_entries(raw, sha256="0" * 64, entries=None, actor=USER)

    # Out-of-range entry number -> 422 ReferenceInputInvalid
    with pytest.raises(ReferenceInputInvalid) as bad_idx:
        svc.import_entries(raw, sha256=preview["sha256"], entries=[99], actor=USER)
    assert bad_idx.value.details["field"] == "entries"

    # Import only entry 1 and entry 2 (chosen entries)
    res = svc.import_entries(raw, sha256=preview["sha256"], entries=[1, 2], actor=USER)
    assert res["added"] == 2
    assert [i["outcome"] for i in res["items"]] == ["added", "added"]

    # Authorless entry uses ref + 6 hex of title SHA-1, not "anon"
    ck2 = res["items"][1]["citekey"]
    expected_stem = "ref" + hashlib.sha1("构造样例：无作者样例".encode()).hexdigest()[:6]
    assert ck2.startswith(expected_stem) and not ck2.startswith("anon")

    # Exactly one reference.imported event
    events = [e for e in workspace.events.read_all() if e.type == "reference.imported"]
    assert len(events) == 1
    assert events[0].subject is None
    assert events[0].data["citekeys"] == [res["items"][0]["citekey"], ck2]
    assert workspace.state.references.added == 2
    assert workspace.state.references.last_import is not None

    # Imported entries are unverified and not citable
    lib = Library.for_workspace(workspace)
    e1 = lib.require(res["items"][0]["citekey"])
    assert not e1.verified and not e1.citable
    view1 = reference_json(e1)
    assert view1["authors"] == ["张三", "李四"]
    assert view1["authors_incomplete"] is True
    assert view1["volume"] == "12"
    assert view1["issue"] == "3"
    assert view1["pages"] == "10-20"
    assert view1["language"] == "zh"
    assert view1["imported"] == {"format": "ris"}

    e2 = lib.require(ck2)
    assert reference_json(e2)["venue"] == "样例大学"

    # Notes and attachments never stored in library.json or event log
    lib_text = lib.path.read_text(encoding="utf-8")
    assert "TOP_SECRET_NOTE_NEVER_STORED" not in lib_text
    assert "secret.pdf" not in lib_text
    for ev_file in (workspace.root / ".orange" / "events").glob("*.jsonl"):
        ev_text = ev_file.read_text(encoding="utf-8")
        assert "TOP_SECRET_NOTE_NEVER_STORED" not in ev_text
        assert "secret.pdf" not in ev_text


async def test_idempotent_after_verification_and_reimporting_own_library_bib(workspace: Workspace) -> None:
    ris = (
        "TY  - JOUR\n"
        "TI  - Constructed sample original title\n"
        "AU  - Ada Example\n"
        "T2  - Constructed Journal\n"
        "PY  - 2023\n"
        "VL  - 4\n"
        "IS  - 1\n"
        "SP  - 5\n"
        "EP  - 15\n"
        "ER  -\n"
        "TY  - THES\n"
        "TI  - 构造样例：中文学位论文\n"
        "AU  - 张三\n"
        "PB  - 样例大学\n"
        "M3  - 硕士学位论文\n"
        "PY  - 2024\n"
        "ER  -\n"
    ).encode()
    svc = ReferenceService(workspace)
    prev = svc.import_preview(ris)
    first = svc.import_entries(ris, sha256=prev["sha256"], entries=None, actor=USER)
    assert first["added"] == 2

    lib = Library.for_workspace(workspace)
    before_bytes = lib.path.read_bytes()
    before_events = len(workspace.events.read_all())

    # Importing the same file twice adds nothing: no event, library.json byte-identical
    second = svc.import_entries(ris, sha256=prev["sha256"], entries=None, actor=USER)
    assert second["added"] == 0
    assert all(i["outcome"] == "already" for i in second["items"])
    assert lib.path.read_bytes() == before_bytes
    assert len(workspace.events.read_all()) == before_events

    # Even after verification changes title and year, fingerprint still makes re-import idempotent
    ck1 = first["items"][0]["citekey"]
    updated_work = Work(
        ids=WorkIds(doi="10.5555/verified-renamed"),
        title="Constructed sample original title",
        authors=[Author(family="Example", given="Ada")],
        year=2024,
        venue="Constructed Journal",
    )
    lit = FakeLiteratureService([updated_work])
    vsvc = ReferenceService(workspace, lit)
    vres = await vsvc.verify_entries([ck1], actor=USER)
    assert vres["items"][0]["outcome"] == "verified"

    after_verify_bytes = lib.path.read_bytes()
    third = svc.import_entries(ris, sha256=prev["sha256"], entries=None, actor=USER)
    assert third["added"] == 0
    assert lib.path.read_bytes() == after_verify_bytes

    # Importing Orange's own library.bib into the same library adds nothing
    bib_bytes = lib.bib_path.read_bytes()
    bib_prev = svc.import_preview(bib_bytes)
    assert bib_prev["counts"]["new"] == 0
    assert bib_prev["counts"]["duplicate"] == 2
    bib_res = svc.import_entries(bib_bytes, sha256=bib_prev["sha256"], entries=None, actor=USER)
    assert bib_res["added"] == 0
    assert lib.path.read_bytes() == after_verify_bytes


def test_bibtex_key_validation_and_concurrent_import(workspace: Workspace) -> None:
    bib = (
        b"@article{valid_key_2024,\n"
        b"  title = {Constructed sample valid key},\n"
        b"  author = {Example, Ada},\n"
        b"  year = {2024}\n"
        b"}\n"
        b"@article{bad.trailing.,\n"
        b"  title = {Constructed sample trailing dot},\n"
        b"  author = {Example, Ada},\n"
        b"  year = {2024}\n"
        b"}\n"
    )
    svc = ReferenceService(workspace)
    sha = svc.import_preview(bib)["sha256"]

    results: list[dict[str, Any]] = []
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            results.append(svc.import_entries(bib, sha256=sha, entries=None, actor=USER))
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == []
    added_counts = sorted(r["added"] for r in results)
    assert added_counts == [0, 0, 0, 2]
    keys = Library.for_workspace(workspace).citekeys()
    assert len(keys) == 2
    assert "valid_key_2024" in keys
    assert "bad.trailing." not in keys


def test_changed_and_unreadable_content_is_reported_as_changed(workspace: Workspace) -> None:
    svc = ReferenceService(workspace)
    sha = svc.import_preview(b"TY  - JOUR\nTI  - Constructed sample\nER  -\n")["sha256"]
    with pytest.raises(ImportChanged):
        svc.import_entries(b"not a reference file", sha256=sha, entries=None, actor=USER)
