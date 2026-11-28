#!/usr/bin/env python3
"""Relax Orange's exact upstream pins for the weekly canary (upstream-canary.yml). Stdlib only.

orange-runtime pins ``pydantic-ai-slim[...]==X`` and ``pydantic-ai-harness==Y`` and orange-server pins
``dbos==Z`` (plan D2: exact versions, paired upgrade once a month). ``uv lock --upgrade-package``
can't move past an ``==`` pin, so the canary first rewrites them to ``>=`` *in its throwaway checkout*
and then re-locks with ``--exclude-newer now-7d``. dbos is relaxed too, so a new pydantic-ai-slim that
needs a newer dbos still resolves (uv keeps the locked dbos unless the upgrade requires another one).

Exit 1 if a pin was not found (the pyproject format changed): the canary must then say that it is
blocked by the pin instead of claiming there is nothing new. Never run this on a real checkout you
intend to commit; it edits pyproject.toml in place.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# (pyproject relative to the repo root, distribution name)
PINS: list[tuple[str, str]] = [
    ("packages/orange-runtime/pyproject.toml", "pydantic-ai-slim"),
    ("packages/orange-runtime/pyproject.toml", "pydantic-ai-harness"),
    ("packages/orange-server/pyproject.toml", "dbos"),
]


def relax(text: str, dist: str) -> tuple[str, str | None]:
    """Rewrite ``"<dist>[extras]==V"`` to ``"<dist>[extras]>=V"``; returns (text, V or None)."""
    pattern = re.compile(rf'(["\']{re.escape(dist)}(?:\[[^\]]*\])?\s*)==\s*([0-9][^"\',;\s]*)')
    m = pattern.search(text)
    if not m:
        return text, None
    return pattern.sub(r"\1>=\2", text, count=1), m.group(2)


def main() -> int:
    missing: list[str] = []
    for rel, dist in PINS:
        path = ROOT / rel
        text = path.read_text(encoding="utf-8")
        new, version = relax(text, dist)
        if version is None:
            missing.append(f"{dist} in {rel}")
            continue
        path.write_text(new, encoding="utf-8")
        print(f"{dist}: =={version} -> >={version} ({rel})")
    if missing:
        print("exact pin not found (format changed?): " + ", ".join(missing), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
