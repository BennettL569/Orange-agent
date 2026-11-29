"""``results/ledger.jsonl`` — the evidence ledger (plan §5.10).

One JSON object per line (:class:`~orange_core.experiments.model.LedgerEntry`). The file is
**append-only** and written only by Orange code paths: ``orange run import`` today, analysis
scripts run by Orange later. Nothing in Orange edits or rewrites a line; this module has no
function that could. Papers will cite ledger values (``\\ov{...}``), never numbers typed by hand.

Appends happen while the workspace lock is held (inside ``Workspace.transaction``), each batch is
flushed and fsynced. Entries carry the ``import_id`` of their run: entries whose run was never
committed (a crash between the append and the event) do not match any run and are ignored by
:func:`read_ledger` callers that pass ``runs``.

JSON Schema: ``schemas/compute/ledger-entry.schema.json``.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path

from pydantic import ValidationError

from orange_core.experiments.model import LedgerEntry, RunSummary

__all__ = ["append_entries", "read_ledger"]

log = logging.getLogger(__name__)


def append_entries(path: Path, entries: Iterable[LedgerEntry]) -> int:
    """Append ``entries`` to the ledger at ``path`` (created if missing); returns how many."""
    lines = [
        json.dumps(e.model_dump(mode="json", exclude_none=True), ensure_ascii=False, sort_keys=True) + "\n"
        for e in entries
    ]
    if not lines:
        return 0
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8", newline="\n") as fh:
        if fh.tell() > 0:
            # a previous writer may have died mid-line: never glue a new entry onto a partial line
            with open(path, "rb") as check:
                check.seek(-1, os.SEEK_END)
                if check.read(1) != b"\n":
                    fh.write("\n")
        fh.write("".join(lines))
        fh.flush()
        os.fsync(fh.fileno())
    return len(lines)


def read_ledger(path: Path, *, runs: Mapping[str, RunSummary] | None = None) -> Iterator[LedgerEntry]:
    """Entries of the ledger in file order; malformed lines are skipped (and logged).

    With ``runs`` (the projected runs), only entries of known runs whose ``import_id`` matches are
    returned — leftovers of an import that never committed are dropped.
    """
    try:
        fh = open(path, encoding="utf-8")
    except FileNotFoundError:
        return
    with fh:
        for number, line in enumerate(fh, start=1):
            text = line.strip()
            if not text:
                continue
            try:
                entry = LedgerEntry.model_validate(json.loads(text))
            except (ValueError, ValidationError) as exc:
                log.warning("ledger %s line %d is not a valid entry: %s", path, number, str(exc)[:200])
                continue
            if runs is not None:
                run = runs.get(entry.run_id)
                if run is None or (run.import_id and entry.import_id != run.import_id):
                    continue
            yield entry
