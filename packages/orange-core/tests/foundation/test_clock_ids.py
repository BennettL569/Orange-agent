from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta, timezone

import pytest
from orange_core import clock, ids


def test_utcnow_is_aware_utc():
    now = clock.utcnow()
    assert now.tzinfo is not None
    assert now.utcoffset() == timedelta(0)


def test_frozen_clock_and_advance():
    start = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)
    with clock.frozen_clock(start) as fc:
        assert clock.utcnow() == start
        fc.advance(90)
        assert clock.utcnow() == start + timedelta(seconds=90)
        fc.advance(timedelta(hours=1))
        assert clock.utcnow() == start + timedelta(hours=1, seconds=90)
        fc.set(datetime(2020, 1, 1))  # naive -> UTC
        assert clock.utcnow() == datetime(2020, 1, 1, tzinfo=UTC)
    assert clock.utcnow() > start  # restored to system clock


def test_frozen_clock_converts_other_timezones():
    tz = timezone(timedelta(hours=8))
    with clock.frozen_clock(datetime(2026, 1, 1, 8, 0, tzinfo=tz)):
        assert clock.utcnow() == datetime(2026, 1, 1, 0, 0, tzinfo=UTC)


def test_set_clock_custom_function():
    clock.set_clock(lambda: datetime(2030, 5, 5, 5, 5))
    try:
        assert clock.utcnow() == datetime(2030, 5, 5, 5, 5, tzinfo=UTC)
    finally:
        clock.set_clock(None)


def test_frozen_clock_visible_from_threads():
    seen = []
    with clock.frozen_clock(datetime(2026, 2, 2, tzinfo=UTC)):
        t = threading.Thread(target=lambda: seen.append(clock.utcnow()))
        t.start()
        t.join()
    assert seen == [datetime(2026, 2, 2, tzinfo=UTC)]


def test_format_and_parse_ts():
    dt = datetime(2026, 11, 27, 12, 0, 0, 123456, tzinfo=UTC)
    text = clock.format_ts(dt)
    assert text == "2026-11-27T12:00:00.123Z"
    assert clock.parse_ts(text) == dt.replace(microsecond=123000)
    assert clock.parse_ts("2026-11-27T20:00:00+08:00") == datetime(2026, 11, 27, 12, tzinfo=UTC)
    assert clock.parse_ts("2026-11-27T12:00:00") == datetime(2026, 11, 27, 12, tzinfo=UTC)


# --- ids ----------------------------------------------------------------------------------------


def test_event_id_format():
    eid = ids.new_event_id()
    assert eid.startswith("evt_")
    ulid = eid[4:]
    assert len(ulid) == 26
    assert set(ulid) <= set(ids.CROCKFORD32)


def test_ulids_are_strictly_increasing_even_with_frozen_clock():
    with clock.frozen_clock(datetime(2026, 11, 27, tzinfo=UTC)):
        values = [ids.new_ulid() for _ in range(2000)]
    assert values == sorted(values)
    assert len(set(values)) == len(values)


def test_ulid_time_sortable_across_milliseconds():
    with clock.frozen_clock(datetime(2026, 11, 27, tzinfo=UTC)) as fc:
        a = ids.new_ulid()
        fc.advance(0.002)
        b = ids.new_ulid()
    assert a < b
    assert ids.ulid_timestamp(b) - ids.ulid_timestamp(a) == timedelta(milliseconds=2)


def test_ulid_timestamp_roundtrip():
    dt = datetime(2026, 11, 27, 12, 34, 56, 789000, tzinfo=UTC)
    with clock.frozen_clock(dt):
        eid = ids.new_event_id()
    assert ids.ulid_timestamp(eid) == dt
    with pytest.raises(ValueError):
        ids.ulid_timestamp("evt_notaulid")


def test_ulid_unique_across_threads():
    out: list[str] = []
    lock = threading.Lock()

    def work():
        local = [ids.new_ulid() for _ in range(500)]
        with lock:
            out.extend(local)

    threads = [threading.Thread(target=work) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(set(out)) == len(out) == 4000


def test_new_id_prefix_validation():
    assert ids.new_id("job").startswith("job_")
    for bad in ("", "Job", "1x", "a-b", "x" * 17):
        with pytest.raises(ValueError):
            ids.new_id(bad)


def test_display_ids():
    assert ids.format_display_id("P", 7) == "P0007"
    assert ids.format_display_id("Q", 12345) == "Q12345"
    assert ids.parse_display_id("J0003") == ("J", 3)
    assert ids.parse_display_id("P10000") == ("P", 10000)
    assert ids.is_display_id("X0001")
    for bad in ("P7", "p0007", "PP0007x", "", None, 7):
        assert not ids.is_display_id(bad)
    with pytest.raises(ValueError):
        ids.parse_display_id("P12")
    with pytest.raises(ValueError):
        ids.format_display_id("P", 0)
    with pytest.raises(ValueError):
        ids.format_display_id("p", 1)


def test_next_display_id_uses_counters_and_reservations():
    assert ids.next_display_id({}, "P") == "P0001"
    assert ids.next_display_id({"P": 6}, "P") == "P0007"
    assert ids.next_display_id({"P": 6}, "P", {"P": 9}) == "P0010"
    assert ids.next_display_id({"P": 6}, "Q") == "Q0001"
