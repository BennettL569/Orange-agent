"""``uv run python -m orange_core.skills.manifest [--check] [--root DIR]`` — regenerate or verify
``content/skills/SHA256SUMS.json`` (see :mod:`orange_core.skills.integrity`). A separate module so
that ``-m`` does not re-execute a module the package already imported."""

from __future__ import annotations

from orange_core.skills.integrity import main

if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
