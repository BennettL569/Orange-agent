"""The record of research points that were shown with their score."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from orange_core.clock import frozen_clock
from orange_core.explore.scores_seen import mark_scores_seen, score_seen, start_record
from orange_core.points import PointStatus
from orange_core.points.model import ResearchPoint
from orange_core.shared_types import Origin

NOW = datetime(2027, 1, 1, 12, tzinfo=UTC)
WS = "4b0c2f2e-6d9f-4d0e-9a55-0d2b8a5f2f10"


def point(pid: str, created: datetime | None) -> ResearchPoint:
    return ResearchPoint(id=pid, title="t", origin=Origin.AGENT, status=PointStatus.CANDIDATE, created_at=created)


def test_the_first_time_counts(orange_home: Path) -> None:
    with frozen_clock(NOW) as clock:
        start_record(WS)
        clock.advance(60)
        new = point("P0002", NOW + timedelta(seconds=30))
        assert score_seen(WS, new) == ("no", None)
        mark_scores_seen(WS, ["P0002", "P0002"])
        clock.advance(60)
        mark_scores_seen(WS, ["P0002", "P0003"])
        start_record(WS)  # every opening of the project
        assert score_seen(WS, new) == ("yes", NOW + timedelta(seconds=60))
        assert score_seen(WS, point("P0003", NOW)) == ("yes", NOW + timedelta(seconds=120))
        assert score_seen("another", new) == ("unknown", None)


@pytest.mark.parametrize("created", [NOW - timedelta(seconds=1), None])
def test_an_older_point_is_not_known(orange_home: Path, created: datetime | None) -> None:
    with frozen_clock(NOW):
        start_record(WS)
    assert score_seen(WS, point("P0001", created)) == ("unknown", None)


def test_a_damaged_or_blocked_record_lets_the_page_ask(orange_home: Path, caplog: pytest.LogCaptureFixture) -> None:
    folder = orange_home / "scores-seen"
    folder.mkdir(parents=True)
    (folder / f"{WS}.json").write_text("{")
    assert score_seen(WS, point("P0001", NOW)) == ("unknown", None)
    with frozen_clock(NOW):
        start_record(WS)
    assert score_seen(WS, point("P0001", NOW)) == ("no", None)
    (folder / f"{WS}.json").unlink()
    folder.rmdir()
    folder.write_text("a file is in the way")
    mark_scores_seen(WS, ["P0001"])  # nothing breaks
    assert score_seen(WS, point("P0001", NOW)) == ("unknown", None)
    assert "cannot be written" in caplog.text
