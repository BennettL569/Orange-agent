"""The JSON shape of a library entry that REST, the CLI and the web share (``docs/dev/REFERENCES.md`` §6)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from orange_core.clock import format_ts
from orange_core.literature.library import LibraryEntry
from orange_core.literature.model import Author
from orange_core.references.retractions import (
    needs_retraction_check,
    retraction_checked_at,
    retraction_fresh,
)

__all__ = ["entry_status", "reference_json"]

#: Authors shown per entry (the CSL item keeps all of them).
MAX_AUTHORS = 10


def _authors(csl: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for person in csl.get("author") or []:
        if not isinstance(person, dict):
            continue
        if person.get("literal"):
            name = str(person["literal"])
        else:
            family = person.get("family") if isinstance(person.get("family"), str) else None
            given = person.get("given") if isinstance(person.get("given"), str) else None
            name = Author(family=family, given=given).display_name
        if name:
            out.append(name)
        if len(out) >= MAX_AUTHORS:
            break
    return out


def _meta(entry: LibraryEntry) -> dict[str, Any]:
    custom = entry.csl.get("custom")
    meta = custom.get("orange") if isinstance(custom, dict) else None
    return meta if isinstance(meta, dict) else {}


def _ids(entry: LibraryEntry) -> dict[str, Any]:
    ids = _meta(entry).get("ids")
    return dict(ids) if isinstance(ids, dict) else {}


def entry_status(entry: LibraryEntry) -> str:
    """One word for lists: ``retracted``, ``verified``, ``unverified`` (in that order of precedence)."""
    if entry.retracted is True:
        return "retracted"
    return "verified" if entry.verified else "unverified"


def reference_json(entry: LibraryEntry, root: Path | None = None, *, csl: bool = False) -> dict[str, Any]:
    """``root``: the workspace (to tell whether the parsed full text is on disk)."""
    record = entry.verification
    meta = _meta(entry)
    ids = _ids(entry)
    fulltext = dict(entry.fulltext) if entry.fulltext else None
    available = False
    if fulltext and root is not None and isinstance(fulltext.get("parsed"), str):
        parsed = root / fulltext["parsed"]
        available = parsed.is_file() and not parsed.is_symlink()
    checked = retraction_checked_at(entry)
    issues = [
        {"code": i.code.value, "blocking": i.blocking, "details": dict(i.details)}
        for i in (record.issues if record else [])
    ]
    pub = entry.csl.get("publisher")
    venue = entry.csl.get("container-title") or (
        pub if isinstance(pub, str) and pub and pub != "arXiv" else None
    )
    imp = meta.get("imported")
    imported = {"format": imp["format"]} if isinstance(imp, dict) and isinstance(imp.get("format"), str) else None
    out: dict[str, Any] = {
        "citekey": entry.citekey,
        "key": entry.key,
        "title": entry.title,
        "authors": _authors(entry.csl),
        "authors_incomplete": bool(meta.get("et_al") is True),
        "year": entry.year,
        "venue": venue,
        "volume": entry.csl.get("volume") or None,
        "issue": entry.csl.get("issue") or None,
        "pages": entry.csl.get("page") or None,
        "language": entry.csl.get("language") or None,
        "type": entry.csl.get("type"),
        "doi": ids.get("doi") or entry.csl.get("DOI"),
        "arxiv": ids.get("arxiv"),
        "dblp": ids.get("dblp"),
        "openalex": ids.get("openalex"),
        "pmid": ids.get("pmid") or (str(entry.csl["PMID"]) if entry.csl.get("PMID") else None),
        "openreview": ids.get("openreview"),
        "url": entry.csl.get("URL"),
        "imported": imported,
        "status": entry_status(entry),
        "verified": entry.verified,
        "citable": entry.citable,
        "retracted": entry.retracted,
        "method": record.method.value if record else None,
        "note": record.note if record else None,
        "checked_at": format_ts(record.checked_at) if record else None,
        "issues": issues,
        "retraction": dict(entry.retraction) if entry.retraction else None,
        "retraction_checkable": needs_retraction_check(entry),
        "retraction_checked_at": format_ts(checked) if checked else None,
        "retraction_fresh": retraction_fresh(entry),
        "concern": any(i["code"] == "expression_of_concern" for i in issues)
        or bool(entry.retraction and entry.retraction.get("concern")),
        "fulltext": fulltext,
        "fulltext_available": available,
        "oa_pdf_url": entry.oa_pdf_url,
        "revision": entry.revision,
        "added_at": format_ts(entry.added_at) if entry.added_at else None,
        "updated_at": format_ts(entry.updated_at) if entry.updated_at else None,
    }
    if csl:
        out["csl"] = entry.csl
    return out
