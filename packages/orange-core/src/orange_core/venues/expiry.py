"""List expired (and soon-expiring) fields of the built-in venue profiles (plan §5.21 "过期后，CI 会列出来",
§7 risk row "期刊画像过期").

Every dated field of a profile expires (§5.21: conference profiles 12 months, journal profiles 24
months, AI-policy fields 6 months after ``retrieved_at``, unless ``expires_at`` says otherwise; see
:func:`orange_core.venues.schema.field_expiry_dates`). CI and the nightly job run::

    uv run python -m orange_core.venues.expiry --github

which prints every field that has expired, and every field that expires within ``--within`` days
(default 60), with the file it lives in. ``--github`` adds GitHub Actions annotations (``::warning``
for expired, ``::notice`` for soon-expiring fields) so they show on the run summary. The exit code is
0 — stale data is a maintenance task, not a broken build — unless ``--strict`` is given and something
has expired (release checks).
"""

from __future__ import annotations

import argparse
import sys
from datetime import date, timedelta
from pathlib import Path

from pydantic import BaseModel

from orange_core.venues.schema import field_expiry_dates

__all__ = ["ExpiryItem", "expiry_report", "main"]


class ExpiryItem(BaseModel):
    """One dated field of one profile."""

    profile_id: str
    field: str
    expires_on: date
    path: str
    expired: bool


def expiry_report(root: Path | None = None, *, today: date, within_days: int = 60) -> list[ExpiryItem]:
    """Fields of the profiles below ``root`` (default: the built-in ``content/kb-venues``) that have
    expired at ``today`` or expire within ``within_days`` days, sorted by date, profile and field.
    Profile files that do not validate raise :class:`~orange_core.venues.errors.ProfileInvalid`."""
    from orange_core.venues.loader import _yaml_files, load_profile_file

    if root is None:
        from orange_core.resources import venues_root

        root = venues_root()
    horizon = today + timedelta(days=max(0, within_days))
    items: list[ExpiryItem] = []
    for path in _yaml_files(Path(root), recursive=True):
        for profile in load_profile_file(path):
            for field, limit in field_expiry_dates(profile).items():
                if limit <= horizon:
                    items.append(
                        ExpiryItem(
                            profile_id=profile.id,
                            field=field,
                            expires_on=limit,
                            path=str(path),
                            expired=today >= limit,
                        )
                    )
    return sorted(items, key=lambda i: (i.expires_on, i.profile_id, i.field))


def _rel(path: str) -> str:
    try:
        return Path(path).resolve().relative_to(Path.cwd().resolve()).as_posix()
    except ValueError:
        return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m orange_core.venues.expiry", description=__doc__)
    parser.add_argument(
        "--date", type=date.fromisoformat, default=None, help="check as of this day (YYYY-MM-DD)"
    )
    parser.add_argument("--within", type=int, default=60, help="also list fields expiring within N days")
    parser.add_argument(
        "--root", type=Path, default=None, help="profiles folder (default: content/kb-venues)"
    )
    parser.add_argument("--github", action="store_true", help="print GitHub Actions annotations too")
    parser.add_argument("--strict", action="store_true", help="exit 1 when any field has expired")
    args = parser.parse_args(argv)
    if args.date is None:
        from orange_core.clock import utcnow

        today = utcnow().date()
    else:
        today = args.date
    items = expiry_report(args.root, today=today, within_days=args.within)
    expired = [i for i in items if i.expired]
    soon = [i for i in items if not i.expired]
    print(f"Venue profile expiry as of {today.isoformat()} (plan §5.21):")
    if not items:
        print(f"  nothing has expired and nothing expires within {args.within} days")
    for title, group in (("expired", expired), (f"expiring within {args.within} days", soon)):
        if not group:
            continue
        print(f"  {title} ({len(group)}):")
        for item in group:
            print(f"    {item.profile_id}  {item.field}  {item.expires_on.isoformat()}  {_rel(item.path)}")
    if args.github:
        for item in items:
            kind = "warning" if item.expired else "notice"
            verb = "expired on" if item.expired else "expires on"
            print(
                f"::{kind} file={_rel(item.path)},title=Venue profile data::"
                f"{item.profile_id} field {item.field} {verb} {item.expires_on.isoformat()} "
                "(refresh it with its source, plan §5.21)"
            )
    print(f"{len(expired)} expired, {len(soon)} expiring soon")
    return 1 if args.strict and expired else 0


if __name__ == "__main__":
    sys.exit(main())
