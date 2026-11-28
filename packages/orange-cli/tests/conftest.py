"""Make CLI output tests independent of the terminal the test run happens in.

CI exports ``FORCE_COLOR=1`` for readable logs, and Typer forces a terminal for its help output when it
sees ``GITHUB_ACTIONS``, ``FORCE_COLOR`` or ``PY_COLORS`` at import time. Either turns the CliRunner
output into ANSI-styled, Markdown-rendered text, which the plain-text assertions are not written for.
The CLI under test must render exactly as it does for a pipe.
"""

from __future__ import annotations

import pytest

# Environment variables that make Rich or Typer treat a pipe as a colour terminal.
_TERMINAL_FORCING_VARS = ("FORCE_COLOR", "PY_COLORS", "CLICOLOR_FORCE", "TTY_COMPATIBLE", "TTY_INTERACTIVE")


@pytest.fixture(autouse=True)
def _plain_pipe_output(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _TERMINAL_FORCING_VARS:
        monkeypatch.delenv(name, raising=False)
    # Typer reads the variables once, when typer.rich_utils is first imported, which may already
    # have happened by now: set the value it derived from them as well.
    import typer.rich_utils

    monkeypatch.setattr(typer.rich_utils, "FORCE_TERMINAL", False)
