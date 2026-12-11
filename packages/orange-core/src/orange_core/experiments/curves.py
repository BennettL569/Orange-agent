"""Metric curves of one imported run (``GET …/runs/{rid}/curves``; plan §5.10, ``docs/dev/COMPUTE.md``).

Reads **only** the run's own ``metrics.jsonl`` (the copy made at import, kept at the run root by
``destination_name``) — never the source folder, never another run's files. The file is opened like
the importer opens its files (``O_NOFOLLOW``, regular-file check via ``fstat``, real path inside the
run directory): a symlink or a special file planted after the import is treated as *absent* (no
curves, ``source: null``), never followed.

Each line is interpreted exactly like the import (:func:`~orange_core.experiments.importer.metrics_of_line`):
the ``{"name", "value", …}`` row form and the wide form, with ``split`` / ``seed`` / ``unit`` / ``step``
and the run's single seed as the default. One series per ``(name, split, seed)``; ``x`` is ``"step"``
when every point of the series logged one (points sorted by step, stable), else ``"index"`` (the
1-based position in the series). Non-finite values are skipped as at import.

Limits (read-only view, no event, no file written):

* bytes: at most ``ImportLimits.max_meta_file_bytes`` — a bigger file is read up to the limit and
  ``truncated`` is set;
* lines: at most ``ImportLimits.max_metric_lines`` (then ``truncated``);
* series: at most 100 (first seen; then ``truncated``);
* points per series: at most 2 000 — first and last point kept, the rest downsampled into min/max
  buckets so spikes survive (``downsampled``). Two passes over the file: the first counts the points
  of every series, the second keeps at most the cap per series in memory.

``source.sha256`` is the ledger's hash of the file when an entry names it, else computed while reading.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

from orange_core.experiments.importer import ImportLimits, MetricValue, metrics_of_line

__all__ = ["read_curves"]

_MAX_SERIES = 100
_MAX_POINTS = 2_000
_BUCKETS = 998  # min + max per bucket, plus first and last: at most 2 000 points
_OPEN_FLAGS = (
    os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
)

#: ``(name, split, seed)`` — the series key, as in the importer.
_Key = tuple[str, str | None, int | None]


def _open_metrics(path: Path, run_dir: Path) -> tuple[int, int] | None:
    """``(fd, size)`` of the run's regular ``metrics.jsonl`` inside ``run_dir``; ``None`` when it is
    absent, a link (never followed) or a special file."""
    try:
        real = Path(os.path.realpath(path))
        root = Path(os.path.realpath(run_dir))
    except (OSError, ValueError):
        return None
    if real != root and root not in real.parents:
        return None
    try:
        fd = os.open(path, _OPEN_FLAGS)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            os.close(fd)
            return None
        return fd, st.st_size
    except BaseException:
        os.close(fd)
        raise


def _iter_lines(
    fh: Any, max_bytes: int, max_lines: int, flags: dict[str, bool]
) -> Iterator[tuple[int, bytes]]:
    """``(line number, raw bytes)`` up to the byte and line caps; a line cut by the byte cap is
    yielded partial (its JSON then fails to parse and counts as skipped)."""
    bytes_read = 0
    for number, raw in enumerate(fh, start=1):
        if number > max_lines:
            flags["truncated"] = True
            return
        if bytes_read + len(raw) > max_bytes:
            raw = raw[: max_bytes - bytes_read]
            flags["truncated"] = True
            bytes_read += len(raw)
            yield number, raw
            return
        bytes_read += len(raw)
        yield number, raw


def _values_of(
    raw: bytes, number: int, default_seed: int | None, wanted: set[str] | None, stats: dict[str, int]
) -> list[MetricValue]:
    text = raw.decode("utf-8", errors="replace").strip()
    if not text:
        return []
    stats["lines"] += 1
    try:
        obj = json.loads(text)
    except (ValueError, RecursionError):
        stats["skipped"] += 1
        return []
    if not isinstance(obj, dict):
        stats["skipped"] += 1
        return []
    values = metrics_of_line(obj, number, default_seed)
    if not values:
        stats["skipped"] += 1
        return []
    if wanted is not None:
        values = [v for v in values if v.name in wanted]
    return values


def read_curves(
    path: Path,
    *,
    run_dir: Path,
    file_rel: str,
    default_seed: int | None = None,
    metrics: Sequence[str] | None = None,
    sha256: str | None = None,
    limits: ImportLimits | None = None,
) -> dict[str, Any]:
    """The curves of ``path`` (the run's ``metrics.jsonl``); see the module docstring. ``file_rel``
    is the workspace-relative path shown as ``source.file``; ``sha256`` the ledger's hash of it."""
    limits = limits or ImportLimits()
    wanted = set(metrics) if metrics else None
    opened = _open_metrics(path, run_dir)
    if opened is None:
        return {"source": None, "metrics": [], "series": [], "truncated": False, "skipped": 0, "lines": 0}
    fd, size = opened
    max_bytes = min(size, limits.max_meta_file_bytes)
    flags = {"truncated": size > limits.max_meta_file_bytes}
    stats = {"lines": 0, "skipped": 0}

    # pass 1: count the points of every series (first-seen order), their unit and step completeness
    counts: dict[_Key, int] = {}
    names: list[str] = []
    units: dict[_Key, str | None] = {}
    all_step: dict[_Key, bool] = {}
    hasher = hashlib.sha256() if sha256 is None else None
    with os.fdopen(fd, "rb") as fh:
        for number, raw in _iter_lines(fh, max_bytes, limits.max_metric_lines, flags):
            if hasher is not None:
                hasher.update(raw)
            for v in _values_of(raw, number, default_seed, wanted, stats):
                key = v.key_tuple
                if key not in counts:
                    if len(counts) >= _MAX_SERIES:
                        flags["truncated"] = True
                        continue
                    counts[key] = 0
                    units[key] = v.unit
                    all_step[key] = True
                    if v.name not in names:
                        names.append(v.name)
                counts[key] += 1
                if v.unit and not units[key]:
                    units[key] = v.unit
                if v.step is None:
                    all_step[key] = False

    # pass 2: keep at most the cap per series (all points, or first/last + min/max buckets)
    kept: dict[_Key, dict[str, Any]] = {
        key: {"points": [], "buckets": {}, "first": None, "last": None, "seen": 0} for key in counts
    }
    opened2 = _open_metrics(path, run_dir)
    if opened2 is not None:
        fd2, _size2 = opened2
        flags2 = {"truncated": size > limits.max_meta_file_bytes}
        stats2 = {"lines": 0, "skipped": 0}
        with os.fdopen(fd2, "rb") as fh:
            for number, raw in _iter_lines(fh, max_bytes, limits.max_metric_lines, flags2):
                for v in _values_of(raw, number, default_seed, wanted, stats2):
                    state = kept.get(v.key_tuple)
                    if state is None:
                        continue
                    total = counts[v.key_tuple]
                    state["seen"] += 1
                    x: int | float = v.step if all_step[v.key_tuple] and v.step is not None else state["seen"]
                    point = [x, v.value]
                    if total <= _MAX_POINTS:
                        state["points"].append(point)
                        continue
                    if state["first"] is None:
                        state["first"] = point
                    state["last"] = point
                    bucket = (state["seen"] - 1) * _BUCKETS // total
                    pair = state["buckets"].setdefault(bucket, [point, point])
                    if point[1] < pair[0][1]:
                        pair[0] = point
                    if point[1] > pair[1][1]:
                        pair[1] = point

    if hasher is not None:
        sha256 = hasher.hexdigest()

    series: list[dict[str, Any]] = []
    for key, total in counts.items():
        name, split, seed = key
        state = kept[key]
        downsampled = total > _MAX_POINTS
        if not downsampled:
            points = state["points"]
        else:
            raw_points = [
                state["first"],
                *[p for b in sorted(state["buckets"]) for p in state["buckets"][b]],
                state["last"],
            ]
            points = []
            seen: set[tuple[int | float, float]] = set()
            for p in raw_points:
                mark = (p[0], p[1])
                if mark not in seen:
                    seen.add(mark)
                    points.append(p)
        points.sort(key=lambda p: p[0])  # stable: equal steps keep their file order
        series.append(
            {
                "name": name,
                "split": split,
                "seed": seed,
                "unit": units[key],
                "x": "step" if all_step[key] else "index",
                "points": points,
                "count": total,
                "downsampled": downsampled,
            }
        )
    return {
        "source": {"file": file_rel, "sha256": sha256},
        "metrics": names,
        "series": series,
        "truncated": flags["truncated"],
        "skipped": stats["skipped"],
        "lines": stats["lines"],
    }
