from __future__ import annotations

from datetime import date
from pathlib import Path

import yaml
from orange_core.venues.expiry import expiry_report, main
from orange_core.venues.loader import VenueRegistry
from orange_core.venues.schema import VenueProfile, expired_fields, field_expiry_dates


def test_field_expiry_dates_agree_with_expired_fields():
    for profile in VenueRegistry(user_root=False).list():
        dates = field_expiry_dates(profile)
        for day in (date(2026, 12, 1), date(2027, 5, 27), date(2027, 12, 1), date(2029, 1, 1)):
            assert expired_fields(profile, day) == sorted(f for f, d in dates.items() if day >= d), profile.id


def test_report_lists_the_ai_policy_fields_after_six_months():
    items = expiry_report(today=date(2027, 6, 1), within_days=0)
    expired = {(i.profile_id, i.field) for i in items if i.expired}
    assert {
        ("venue/neurips", "ai_policy"),
        ("venue/iclr", "ai_policy"),
        ("venue/jcp", "ai_policy"),
    } <= expired
    assert all(i.expires_on == date(2027, 5, 27) for i in items if i.field == "ai_policy")
    assert all(Path(i.path).name.endswith(".yaml") for i in items)


def test_report_lists_soon_expiring_fields_without_marking_them_expired():
    items = expiry_report(today=date(2027, 5, 1), within_days=60)
    soon = [i for i in items if i.field == "ai_policy"]
    assert soon and not any(i.expired for i in soon)
    assert expiry_report(today=date(2027, 5, 1), within_days=0) == []


def test_cli_lists_and_annotates_but_only_fails_when_strict(capsys):
    assert main(["--date", "2027-06-01", "--github"]) == 0
    out = capsys.readouterr().out
    assert "expired (" in out and "venue/jcp  ai_policy  2027-05-27" in out
    assert "::warning file=" in out and "venues/jcp.yaml" in out
    assert main(["--date", "2027-06-01", "--strict"]) == 1
    capsys.readouterr()
    assert main(["--date", "2026-12-01", "--within", "1", "--strict"]) == 0
    assert "nothing has expired" in capsys.readouterr().out


def test_custom_root_with_explicit_expiry(tmp_path):
    data = {
        "id": "venue/x",
        "kind": "venue",
        "profile_version": "1",
        "name": "X",
        "venue_type": "conference",
        "scope": {"summary": "x"},
        "field_provenance": {
            "scope": {
                "source_url": "https://example.org",
                "retrieved_at": "2026-01-01",
                "expires_at": "2026-03-01",
            }
        },
    }
    VenueProfile.model_validate(data)
    (tmp_path / "x.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
    items = expiry_report(tmp_path, today=date(2026, 3, 1), within_days=0)
    assert [(i.profile_id, i.field, i.expired) for i in items] == [("venue/x", "scope", True)]
