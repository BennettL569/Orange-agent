"""Local crash reports (plan §5.18): scrubbed, opt-in, rotated, never raising."""

from __future__ import annotations

import stat
from pathlib import Path

import pytest
from orange_core.errors import OrangeError
from orange_core.privacy import crash
from orange_core.privacy.crash import (
    MAX_REPORTS,
    CrashReportNotFound,
    build_crash_report,
    clear_crash_reports,
    list_crash_reports,
    read_crash_report,
    record_crash,
)

PROMPT = "SENTINEL-PROMPT: a graph-neural surrogate for crack growth in composite laminates"
POINT = "P0042 Sentinel point title about unpublished idea"
SECRET_PATH = "/Users/alice/secret.pdf"


class _Boom(OrangeError):
    code = "testing.boom"


def _explode(prompt: str, point: str, path: str) -> None:
    local_copy = f"{prompt} {point} {path}"  # a local that must not leak
    raise _Boom(f"failed on {local_copy}", details={"path": path, "prompt": prompt})


def _raise_chained() -> None:
    try:
        open(SECRET_PATH)
    except OSError as exc:
        try:
            _explode(PROMPT, POINT, SECRET_PATH)
        except _Boom as boom:
            raise boom from exc


def _caught() -> BaseException:
    try:
        _raise_chained()
    except BaseException as exc:
        return exc
    raise AssertionError("no exception")


def test_report_is_scrubbed(orange_home: Path) -> None:
    exc = _caught()
    path = record_crash(
        exc, enabled=True, kind="server_request", method="post", route="/api/workspaces/{ws}/points"
    )
    assert path is not None and path.parent == orange_home / "crash-reports"
    text = path.read_text(encoding="utf-8")
    for sentinel in (PROMPT, "SENTINEL", POINT, "P0042", SECRET_PATH, "alice", "secret.pdf", "/Users/"):
        assert sentinel not in text, sentinel
    report = read_crash_report(path.stem.rsplit("-", 1)[-1])
    assert report.error_code == "testing.boom"
    assert report.exception_type.endswith("_Boom")
    assert report.causes == ["builtins.FileNotFoundError"]
    assert report.where.kind == "server_request" and report.where.method == "POST"
    assert report.where.route == "/api/workspaces/{ws}/points"
    assert report.frames and report.frames[-1].function == "_explode"
    for frame in report.frames:
        assert "/" not in frame.module and "\\" not in frame.module and not frame.module.endswith(".py")
    # private file in a private folder
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


def test_nothing_written_when_off(orange_home: Path) -> None:
    assert record_crash(_caught(), enabled=False) is None
    assert not (orange_home / "crash-reports").exists()
    assert list_crash_reports() == []


def test_rotation_keeps_newest(orange_home: Path) -> None:
    exc = _caught()
    for _ in range(MAX_REPORTS + 5):
        assert record_crash(exc, enabled=True, kind="job", job_kind="explore") is not None
    files = list((orange_home / "crash-reports").glob("*.json"))
    assert len(files) == MAX_REPORTS
    reports = list_crash_reports()
    assert len(reports) == MAX_REPORTS and reports[0].created_at >= reports[-1].created_at
    assert reports[0].where.job_kind == "explore"
    assert clear_crash_reports() == MAX_REPORTS and list_crash_reports() == []


def test_ids_are_validated(orange_home: Path) -> None:
    for bad in ("../config", "..%2f", "", "ABCDEF123456", "x" * 12):
        with pytest.raises(CrashReportNotFound):
            read_crash_report(bad)
    with pytest.raises(CrashReportNotFound):
        read_crash_report("0123456789ab")


def test_never_raises(orange_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_a: object, **_k: object) -> Path:
        raise PermissionError("read-only home")

    monkeypatch.setattr(crash, "ensure_private_dir", broken)
    assert record_crash(_caught(), enabled=True) is None


def test_frames_bounded() -> None:
    def deep(n: int) -> None:
        if n == 0:
            raise ValueError("bottom")
        deep(n - 1)

    try:
        deep(80)
    except ValueError as exc:
        report = build_crash_report(exc, kind="cli", command="explore.start")
    assert len(report.frames) == crash.MAX_FRAMES
    assert report.where.command == "explore.start" and report.error_code is None
