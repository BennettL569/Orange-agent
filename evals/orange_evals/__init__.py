"""Orange evaluation framework: gold sets, metrics, §5.14 gates and the eval runner.

Run with ``uv run python evals/run.py <set>|all --runtime demo|real [--offline] [--limit N]``
(see ``evals/README.md``). This directory is not a workspace package; ``evals/run.py`` and
``evals/tests/conftest.py`` put it on ``sys.path``.
"""

from __future__ import annotations

__version__ = "0.1.0"
