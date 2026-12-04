"""scripts/check_release_age.py: the 7-day rule for npm and Python packages (plan §5.16, §7)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

REPO = Path(__file__).resolve().parents[4]


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_release_age", REPO / "scripts" / "check_release_age.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


check_release_age = _load()

NOW = "2026-12-04T12:00:00Z"
CUTOFF = "2026-11-20T00:00:00Z"


def _tree(
    root: Path,
    *,
    pnpm: str | None = "packages:\n  - sdk\n  - app\n\nminimumReleaseAge: 10080 # seven days\n",
    cutoff: str = CUTOFF,
    lock_cutoff: str | None = CUTOFF,
    upload: str = "2026-11-19T10:00:00Z",
    package_cutoffs: str = "",
    component_cutoff: str = CUTOFF,
    lock_header: str | None = CUTOFF,
) -> Path:
    if pnpm is not None:
        (root / "web").mkdir(parents=True, exist_ok=True)
        (root / "web" / "pnpm-workspace.yaml").write_text(pnpm)
    (root / "pyproject.toml").write_text(f'[tool.uv]\nexclude-newer = "{cutoff}"\n{package_cutoffs}')
    options = f'[options]\nexclude-newer = "{lock_cutoff}"\n\n' if lock_cutoff is not None else ""
    (root / "uv.lock").write_text(
        "version = 1\n"
        + options
        + '[[package]]\nname = "orange-core"\nversion = "0.1.0"\nsource = { editable = "packages/orange-core" }\n\n'
        + '[[package]]\nname = "Some_Pkg"\nversion = "1.0"\n'
        + f'sdist = {{ url = "https://x/s.tar.gz", hash = "sha256:00", upload-time = "{upload}" }}\n'
        + f'wheels = [\n    {{ url = "https://x/s.whl", hash = "sha256:11", upload-time = "{upload}" }},\n]\n'
    )
    definitions = root / "packages/orange-core/src/orange_core/components/definitions.py"
    definitions.parent.mkdir(parents=True)
    definitions.write_text(f'"""Components."""\n\nEXCLUDE_NEWER = "{component_cutoff}"\n')
    locks = root / "content/components/locks"
    locks.mkdir(parents=True)
    header = f"# Exclude newer: {lock_header}\n" if lock_header is not None else ""
    (locks / "demo.txt").write_text(f"# Hash lock of the Orange optional component 'demo'\n{header}x==1 \\\n")
    return root


def _messages(root: Path, now: str = NOW) -> list[str]:
    problems, _ = check_release_age.run(root, check_release_age.parse_time(now))
    return [str(p) for p in problems]


def test_a_tree_that_follows_the_rule_passes(tmp_path: Path, capsys) -> None:
    root = _tree(tmp_path)
    assert _messages(root) == []
    assert check_release_age.main(["--root", str(root), "--now", NOW]) == 0
    out = capsys.readouterr().out
    assert "2 upload times in uv.lock checked" in out and "OK" in out


def test_the_repository_follows_the_rule() -> None:
    # the real files, today: fails only right after exclude-newer was bumped to a date less than 7 days ago
    assert check_release_age.main(["--root", str(REPO)]) == 0


@pytest.mark.parametrize(
    ("pnpm", "expected"),
    [
        (None, "missing"),
        ("packages:\n  - app\n", "minimumReleaseAge is not set"),
        ("minimumReleaseAge: 1440\n", "minimumReleaseAge is 1440 minutes"),
    ],
)
def test_pnpm_needs_a_minimum_release_age_of_seven_days(tmp_path: Path, pnpm: str | None, expected: str) -> None:
    (message,) = _messages(_tree(tmp_path, pnpm=pnpm))
    assert message.startswith("web/pnpm-workspace.yaml") and expected in message


def test_a_recent_uv_cutoff_fails(tmp_path: Path) -> None:
    root = _tree(tmp_path, cutoff="2026-12-01T00:00:00Z", lock_cutoff="2026-12-01T00:00:00Z")
    (message,) = _messages(root)
    assert message.startswith("pyproject.toml") and "only 3.5 days before now" in message
    # exactly seven days is enough
    assert _messages(root, now="2026-12-08T00:00:00Z") == []


def test_the_lock_must_be_resolved_with_the_cutoff(tmp_path: Path) -> None:
    (message,) = _messages(_tree(tmp_path, lock_cutoff="2026-11-10T00:00:00Z"))
    assert message.startswith("uv.lock") and "run uv lock" in message
    (missing,) = _messages(_tree(tmp_path / "b", lock_cutoff=None))
    assert "[options] exclude-newer is missing" in missing
    # the same instant written differently is the same cutoff
    assert _messages(_tree(tmp_path / "c", cutoff="2026-11-20", lock_cutoff="2026-11-20T00:00:00Z")) == []


def test_a_file_uploaded_after_the_cutoff_fails(tmp_path: Path) -> None:
    (message,) = _messages(_tree(tmp_path, upload="2026-11-21T08:00:00Z"))
    assert message.startswith("uv.lock") and "Some_Pkg 1.0" in message and "after the cutoff" in message


def test_a_package_exception_has_its_own_cutoff(tmp_path: Path) -> None:
    allowed = '[tool.uv.exclude-newer-package]\nsome-pkg = "2026-11-22T00:00:00Z"\n'
    assert _messages(_tree(tmp_path, upload="2026-11-21T08:00:00Z", package_cutoffs=allowed)) == []
    too_new = '[tool.uv.exclude-newer-package]\nsome-pkg = "2026-12-02T00:00:00Z"\n'
    (message,) = _messages(_tree(tmp_path / "b", upload="2026-11-21T08:00:00Z", package_cutoffs=too_new))
    assert "exclude-newer-package some-pkg" in message


def test_component_cutoffs(tmp_path: Path) -> None:
    messages = _messages(_tree(tmp_path, component_cutoff="2026-12-03T00:00:00Z", lock_header="2026-12-03T00:00:00Z"))
    assert [m.split(":")[0] for m in messages] == [
        "packages/orange-core/src/orange_core/components/definitions.py",
        "content/components/locks/demo.txt",
    ]
    (no_header,) = _messages(_tree(tmp_path / "b", lock_header=None))
    assert "records no '# Exclude newer:' cutoff" in no_header


def test_github_annotations_and_exit_code(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    root = _tree(tmp_path, upload="2026-11-21T08:00:00Z")
    assert check_release_age.main(["--root", str(root), "--now", NOW]) == 1
    captured = capsys.readouterr()
    assert "::error file=uv.lock,title=7-day rule::Some_Pkg 1.0" in captured.out
    assert "1 violation(s)" in captured.err
