"""``migrations/README.md`` stays honest (work package p15a-schemas gap E).

It must name the current workspace format version and event envelope version, and carry one row per
entry of ``MIGRATIONS``.
"""

from __future__ import annotations

import re
from pathlib import Path

from orange_core.config import SUPPORTED_SCHEMA_VERSION
from orange_core.events.envelope import ENVELOPE_VERSION
from orange_core.migrations import MIGRATIONS

REPO = Path(__file__).resolve().parents[4]
README = REPO / "migrations" / "README.md"
_STEP_ROW = re.compile(r"^\|\s*\d+\s*→\s*\d+\s*\|", re.MULTILINE)


def test_readme_names_the_current_versions() -> None:
    text = README.read_text(encoding="utf-8")
    assert "SUPPORTED_SCHEMA_VERSION" in text
    assert "ENVELOPE_VERSION" in text
    assert f"currently **{SUPPORTED_SCHEMA_VERSION}**" in text
    assert f"version **{ENVELOPE_VERSION}**" in text


def test_readme_has_one_row_per_migration() -> None:
    text = README.read_text(encoding="utf-8")
    rows = _STEP_ROW.findall(text)
    assert len(rows) == len(MIGRATIONS)
    if not MIGRATIONS:
        assert "none yet: every format is at version 1" in text
    for step in MIGRATIONS:
        assert f"{step.from_version} → {step.to_version}" in text
        assert step.description in text
