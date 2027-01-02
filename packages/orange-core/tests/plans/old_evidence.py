"""Evidence without an experiment plan, as it is stored. Runs with the code of 9b833b1 as well: that is how
``fixtures/evidence_9b833b1.json`` was made (``python old_evidence.py <empty folder> <file>``)."""

from __future__ import annotations

import json
import re
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from orange_core.clock import frozen_clock
from orange_core.experiments import ExperimentService
from orange_core.points.experiment_evidence import EvidenceRequest
from orange_core.points.service import PointService
from orange_core.points.views import render_views
from orange_core.workspace import init_workspace


def stored(folder: Path) -> str:
    """The stored events of one point with evidence, and its sheets in both languages."""
    with frozen_clock(datetime(2027, 1, 3, 12, tzinfo=UTC)):
        ws = init_workspace(folder / "ws", name="Test", git=False, register=False)
        points, runs, ids = PointService(ws), ExperimentService(ws), {}
        pid = points.add_user_point("does it keep accuracy?", hypothesis="H1", method="M").id
        for arm, base in (("method", 0.93), ("baseline", 0.9), ("ablation", 0.91)):
            for seed in (1, 2, 3):
                source = folder / f"{arm}-{seed}"
                source.mkdir()
                record: dict[str, Any] = {"exit_code": 0, "seed": seed, "started_at": "2027-01-02T09:00:00Z"}
                record["labels"] = {"plan": arm, "dataset": "CIFAR-100"}
                (source / "run.json").write_text(json.dumps(record), encoding="utf-8")
                (source / "metrics.json").write_text(json.dumps({"acc": base + seed / 1000}), encoding="utf-8")
                (source / "stdout.log").write_text(source.name, encoding="utf-8")
                ids.setdefault(arm, []).append(runs.import_run(source, point_id=pid, title="t").run.id)
        rigor = {"fair_baseline": True, "preregistered_metric": True, "no_leakage": False}
        notes = {"fair_baseline": "same budget"}
        points.record_evidence(
            pid, EvidenceRequest(metric="acc", better="higher", rigor=rigor, rigor_notes=notes, **ids)
        )
        events = [event.data for event in ws.events.iter_events() if event.type == "point.evidence_recorded"]
        sheets = {locale: render_views(points.get(pid), locale) for locale in ("en", "zh-CN")}
        ws.close()
    text = json.dumps({"events": events, "sheets": sheets}, ensure_ascii=False, indent=1) + "\n"
    known: dict[str, str] = {}  # the ids of values are random
    return re.sub(r"[0-9A-HJKMNP-TV-Z]{26}", lambda m: known.setdefault(m[0], f"ID{len(known) + 1}"), text)


if __name__ == "__main__":
    Path(sys.argv[2]).write_text(stored(Path(sys.argv[1])), encoding="utf-8")
