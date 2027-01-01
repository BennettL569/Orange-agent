"""The clock and the point of the tests that compare results with a plan."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from orange_core.clock import frozen_clock
from orange_core.workspace import Workspace

from .lab import HOUR, LOCK, Lab


@pytest.fixture
def lab(workspace: Workspace, tmp_path: Path) -> Iterator[Lab]:
    """A point ten hours before its plan is locked."""
    with frozen_clock(LOCK - 10 * HOUR) as clock:
        yield Lab(workspace, tmp_path, clock)
