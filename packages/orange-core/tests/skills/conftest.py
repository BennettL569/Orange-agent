"""Helpers for skills tests: writing SKILL.md folders and a temporary builtin content root."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from orange_core import resources

_SAME = object()


def write_skill(
    library: Path,
    folder: str,
    *,
    name: object = _SAME,
    description: str = "A test skill. 测试用的技能。",
    extra: str = "",
    body: str = "# Body\n\nDo the thing carefully.\n",
    files: dict[str, str | bytes] | None = None,
) -> Path:
    """Create ``library/folder/SKILL.md``; ``name=None`` omits the field, default = folder name."""
    skill = library / folder
    skill.mkdir(parents=True, exist_ok=True)
    lines = ["---"]
    if name is _SAME:
        lines.append(f"name: {folder}")
    elif name is not None:
        lines.append(f"name: {name}")
    if description is not None:
        lines.append(f"description: {description!r}" if ":" in description else f"description: {description}")
    if extra:
        lines.append(extra.rstrip("\n"))
    lines.append("---")
    (skill / "SKILL.md").write_text("\n".join(lines) + "\n" + body, encoding="utf-8")
    for rel, content in (files or {}).items():
        path = skill / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8")
    return skill


@pytest.fixture
def make_skill() -> Callable[..., Path]:
    return write_skill


@pytest.fixture
def builtin_skills(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A temporary ``content/`` (real locales linked in) whose ``skills/`` folder is returned."""
    real_locales = resources.locales_root()
    content = tmp_path / "content"
    (content / "skills").mkdir(parents=True)
    (content / "locales").symlink_to(real_locales, target_is_directory=True)
    monkeypatch.setenv(resources.ENV_CONTENT_ROOT, str(content))
    resources.clear_cache()
    yield content / "skills"
    monkeypatch.delenv(resources.ENV_CONTENT_ROOT, raising=False)
    resources.clear_cache()
