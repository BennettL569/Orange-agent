"""The 7-day rule (plan §5.16 "更新", §7 supply-chain poisoning): a newly released package must be at least
seven days old before it can enter a lock file. This offline check (standard library only) verifies the
settings that enforce it; docs/dev/CI.md §4.

    uv run python scripts/check_release_age.py                  # exit 1 on a violation
    uv run python scripts/check_release_age.py --now 2026-12-04T00:00:00Z --root DIR

Checks:

1. ``web/pnpm-workspace.yaml`` sets ``minimumReleaseAge`` to at least 10080 minutes. pnpm then refuses a
   newer version when it resolves, and verifies every locked version on each ``pnpm install
   --frozen-lockfile`` (the CI web job), so the npm side needs nothing more here.
2. ``[tool.uv] exclude-newer`` in ``pyproject.toml`` is at least 7 days before now (UTC).
3. ``uv.lock`` was resolved with that cutoff (its ``[options] exclude-newer`` is the same instant).
4. every ``upload-time`` recorded in ``uv.lock`` is not after the cutoff (a package named in
   ``[tool.uv] exclude-newer-package`` is judged by its own cutoff, which must also be 7 days old).
5. the optional components (``docs/dev/COMPONENTS.md``): ``EXCLUDE_NEWER`` in
   ``orange_core/components/definitions.py`` is at least 7 days before now, and every hash lock in
   ``content/components/locks/`` records a cutoff that is (``# Exclude newer: …``).

The cutoff only moves when someone bumps it (the monthly upgrade), so the check is stable over time: it
fails when a date is set less than 7 days in the past, or when a lock file no longer matches its cutoff.
In GitHub Actions (``GITHUB_ACTIONS=true``) each violation is also an ``::error`` annotation.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import tomllib
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
MIN_AGE = timedelta(days=7)
MIN_PNPM_MINUTES = 7 * 24 * 60  # 10080

PNPM_WORKSPACE = "web/pnpm-workspace.yaml"
PYPROJECT = "pyproject.toml"
UV_LOCK = "uv.lock"
COMPONENT_DEFINITIONS = "packages/orange-core/src/orange_core/components/definitions.py"
COMPONENT_LOCKS = "content/components/locks"

_PNPM_AGE_RE = re.compile(r"^minimumReleaseAge\s*:\s*['\"]?(\d+)['\"]?\s*(?:#.*)?$", re.MULTILINE)
_EXCLUDE_NEWER_CONST_RE = re.compile(r"^EXCLUDE_NEWER\s*(?::\s*\w+\s*)?=\s*['\"]([^'\"]+)['\"]", re.MULTILINE)
_LOCK_HEADER_RE = re.compile(r"^# Exclude newer:\s*(\S+)\s*$", re.MULTILINE)
_UPLOAD_TIME_RE = re.compile(r'upload-time\s*=\s*"([^"]+)"')
_PACKAGE_NAME_RE = re.compile(r'^name\s*=\s*"([^"]+)"\s*$')


class Problem:
    """One violation: the file it is about and what is wrong."""

    def __init__(self, file: str, message: str) -> None:
        self.file = file
        self.message = message

    def __str__(self) -> str:
        return f"{self.file}: {self.message}"


def parse_time(value: str) -> datetime:
    """An RFC 3339 time (``2026-11-20T00:00:00Z``) or a date (``2026-11-20``, midnight UTC)."""
    text = value.strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        text += "T00:00:00Z"
    parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _old_enough(value: datetime, now: datetime) -> bool:
    return now - value >= MIN_AGE


def _days(delta: timedelta) -> str:
    return f"{delta.total_seconds() / 86400:.1f} days"


def check_pnpm(root: Path) -> Iterator[Problem]:
    path = root / PNPM_WORKSPACE
    if not path.is_file():
        yield Problem(PNPM_WORKSPACE, "missing (it must set minimumReleaseAge)")
        return
    match = _PNPM_AGE_RE.search(path.read_text(encoding="utf-8"))
    if match is None:
        yield Problem(PNPM_WORKSPACE, f"minimumReleaseAge is not set (needs >= {MIN_PNPM_MINUTES} minutes)")
    elif int(match.group(1)) < MIN_PNPM_MINUTES:
        yield Problem(
            PNPM_WORKSPACE,
            f"minimumReleaseAge is {match.group(1)} minutes; the 7-day rule needs >= {MIN_PNPM_MINUTES}",
        )


def check_uv(root: Path, now: datetime) -> tuple[list[Problem], datetime | None, int]:
    """Checks 2–4; returns the problems, the cutoff and the number of upload times checked."""
    problems: list[Problem] = []
    try:
        uv_config = tomllib.loads((root / PYPROJECT).read_text(encoding="utf-8")).get("tool", {}).get("uv", {})
    except (OSError, tomllib.TOMLDecodeError) as exc:
        return [Problem(PYPROJECT, f"cannot be read: {exc}")], None, 0
    raw = uv_config.get("exclude-newer")
    if not isinstance(raw, str):
        return [Problem(PYPROJECT, "[tool.uv] exclude-newer is not set (the 7-day rule for Python packages)")], None, 0
    try:
        cutoff = parse_time(raw)
    except ValueError:
        return [Problem(PYPROJECT, f"[tool.uv] exclude-newer = {raw!r} is not a date")], None, 0
    if not _old_enough(cutoff, now):
        problems.append(
            Problem(
                PYPROJECT,
                f"[tool.uv] exclude-newer = {raw} is only {_days(now - cutoff)} before now; "
                "it must be at least 7 days in the past",
            )
        )
    per_package: dict[str, datetime] = {}
    for name, value in (uv_config.get("exclude-newer-package") or {}).items():
        try:
            when = parse_time(str(value))
        except ValueError:
            problems.append(Problem(PYPROJECT, f"exclude-newer-package {name} = {value!r} is not a date"))
            continue
        per_package[_norm(name)] = when
        if not _old_enough(when, now):
            problems.append(
                Problem(PYPROJECT, f"exclude-newer-package {name} = {value} is less than 7 days before now")
            )

    lock_path = root / UV_LOCK
    try:
        lock_text = lock_path.read_text(encoding="utf-8")
        lock = tomllib.loads(lock_text)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        problems.append(Problem(UV_LOCK, f"cannot be read: {exc}"))
        return problems, cutoff, 0
    locked = (lock.get("options") or {}).get("exclude-newer")
    if not isinstance(locked, str):
        problems.append(Problem(UV_LOCK, "[options] exclude-newer is missing: run uv lock"))
    else:
        try:
            same = parse_time(locked) == cutoff
        except ValueError:
            same = False
        if not same:
            problems.append(
                Problem(UV_LOCK, f"[options] exclude-newer = {locked}, pyproject.toml says {raw}: run uv lock")
            )

    checked = 0
    for package in lock.get("package") or []:
        name = str(package.get("name", "?"))
        limit = per_package.get(_norm(name), cutoff)
        for when_text in _upload_times(package):
            checked += 1
            try:
                when = parse_time(when_text)
            except ValueError:
                problems.append(Problem(UV_LOCK, f"{name}: upload-time {when_text!r} is not a time"))
                continue
            if when > limit:
                problems.append(
                    Problem(
                        UV_LOCK,
                        f"{name} {package.get('version', '?')}: a file was uploaded {when_text}, after the "
                        f"cutoff {limit.strftime('%Y-%m-%dT%H:%M:%SZ')}",
                    )
                )
                break
    return problems, cutoff, checked


def _upload_times(package: dict) -> Iterator[str]:
    sdist = package.get("sdist")
    if isinstance(sdist, dict) and isinstance(sdist.get("upload-time"), str):
        yield sdist["upload-time"]
    for wheel in package.get("wheels") or []:
        if isinstance(wheel, dict) and isinstance(wheel.get("upload-time"), str):
            yield wheel["upload-time"]


def check_components(root: Path, now: datetime) -> Iterator[Problem]:
    path = root / COMPONENT_DEFINITIONS
    if path.is_file():
        match = _EXCLUDE_NEWER_CONST_RE.search(path.read_text(encoding="utf-8"))
        if match is None:
            yield Problem(COMPONENT_DEFINITIONS, "EXCLUDE_NEWER is not set")
        else:
            yield from _cutoff_problem(COMPONENT_DEFINITIONS, "EXCLUDE_NEWER", match.group(1), now)
    locks = root / COMPONENT_LOCKS
    for lock in sorted(locks.glob("*.txt")) if locks.is_dir() else []:
        rel = f"{COMPONENT_LOCKS}/{lock.name}"
        match = _LOCK_HEADER_RE.search(lock.read_text(encoding="utf-8"))
        if match is None:
            yield Problem(rel, "the header records no '# Exclude newer:' cutoff")
        else:
            yield from _cutoff_problem(rel, "the lock's cutoff", match.group(1), now)


def _cutoff_problem(file: str, what: str, value: str, now: datetime) -> Iterator[Problem]:
    try:
        when = parse_time(value)
    except ValueError:
        yield Problem(file, f"{what} {value!r} is not a date")
        return
    if not _old_enough(when, now):
        yield Problem(file, f"{what} {value} is only {_days(now - when)} before now; it must be at least 7 days")


def run(root: Path, now: datetime) -> tuple[list[Problem], list[str]]:
    """All checks; returns the problems and the lines of the summary."""
    problems = list(check_pnpm(root))
    uv_problems, cutoff, checked = check_uv(root, now)
    problems += uv_problems
    problems += list(check_components(root, now))
    summary = [f"now (UTC): {now.strftime('%Y-%m-%dT%H:%M:%SZ')}"]
    if cutoff is not None:
        summary.append(
            f"uv exclude-newer: {cutoff.strftime('%Y-%m-%dT%H:%M:%SZ')} ({_days(now - cutoff)} ago); "
            f"{checked} upload times in uv.lock checked"
        )
    return problems, summary


def _gh_escape(text: str) -> str:
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help="repository root (default: this checkout)")
    parser.add_argument("--now", help="the current time, RFC 3339 (default: the clock; for tests)")
    args = parser.parse_args(argv)
    now = parse_time(args.now) if args.now else datetime.now(UTC)
    problems, summary = run(args.root, now)
    for line in summary:
        print(line)
    if os.environ.get("GITHUB_ACTIONS") == "true":
        for problem in problems:
            print(f"::error file={problem.file},title=7-day rule::{_gh_escape(problem.message)}")
    if problems:
        print(f"check_release_age: {len(problems)} violation(s) of the 7-day rule:", file=sys.stderr)
        for problem in problems:
            print(f"  {problem}", file=sys.stderr)
        return 1
    print("check_release_age: OK (pnpm minimumReleaseAge, uv exclude-newer, uv.lock, component locks)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
