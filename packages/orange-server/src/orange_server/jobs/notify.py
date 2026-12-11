"""Optional OS notifications (plan §5.6: inbox reminders "支持系统通知").

Off unless ``[notifications] os = true`` in ``~/.orange/config.toml``
(:class:`~orange_core.config.NotificationsSection`; a hand-written section from before the setting
existed keeps working). A notification carries only a short summary - the question id and the first
line of the question, truncated - never answers, paths, prompts or other workspace content. Delivery
is best effort and never raises:

* macOS: ``osascript`` (``display notification``; title and text are passed as ``argv``, never
  interpolated into the script);
* Linux: ``notify-send`` if installed (title and body HTML-escaped: daemons render markup, and the
  question text is untrusted);
* other systems: nothing.

:func:`notifications_enabled` is read fresh for every notification (the setting can change while the
server runs). The creation-time announcement lives in :mod:`orange_server.jobs.question_notify`;
the 12-hour reminders in :mod:`orange_server.jobs.reminders`.
"""

from __future__ import annotations

import html
import logging
import os
import shutil
import subprocess
import sys
from typing import Any

__all__ = ["MAX_BODY_CHARS", "MAX_SUMMARY_CHARS", "notifications_enabled", "send_notification", "summarize"]

log = logging.getLogger(__name__)

MAX_SUMMARY_CHARS = 120
#: The whole notification body (id + summary + count + blocking label); callers already summarize the
#: question text itself to ``MAX_SUMMARY_CHARS``, so the tail (count, label) survives a long first line.
MAX_BODY_CHARS = 240

_OSASCRIPT = (
    "on run argv",
    "display notification (item 2 of argv) with title (item 1 of argv)",
    "end run",
)


def notifications_enabled(app_config: Any) -> bool:
    """True if ``[notifications] os = true`` is set in the app config. Tolerates objects without the
    section (and the old hand-written ``model_extra`` dict from before it was a setting)."""
    if app_config is None:
        return False
    section = getattr(app_config, "notifications", None)
    if section is not None:
        return bool(getattr(section, "os", False))
    extra = getattr(app_config, "model_extra", None) or {}
    legacy = extra.get("notifications")
    if isinstance(legacy, dict):
        return bool(legacy.get("os", False))
    return False


def summarize(text: str, limit: int = MAX_SUMMARY_CHARS) -> str:
    """First non-empty line of ``text``, whitespace-collapsed and truncated to ``limit`` chars."""
    line = next((ln.strip() for ln in (text or "").splitlines() if ln.strip()), "")
    line = " ".join(line.split())
    return line if len(line) <= limit else line[: limit - 1].rstrip() + "…"


def _command(title: str, body: str, platform: str) -> list[str] | None:
    if platform == "darwin":
        exe = shutil.which("osascript")
        if exe:
            args = [exe]
            for line in _OSASCRIPT:
                args += ["-e", line]
            return [*args, title, body]
    elif platform.startswith("linux"):
        exe = shutil.which("notify-send")
        if exe:
            # most notification daemons interpret the body as markup; the question text is untrusted
            return [exe, "--app-name=Orange", html.escape(title, quote=False), html.escape(body, quote=False)]
    return None


def send_notification(title: str, body: str, *, platform: str | None = None) -> bool:
    """Show a desktop notification; returns False when unsupported or it failed."""
    command = _command(summarize(title, 80), summarize(body, MAX_BODY_CHARS), platform or sys.platform)
    if command is None:
        return False
    env = {
        k: os.environ[k]
        for k in ("PATH", "HOME", "LANG", "USER", "DISPLAY", "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR")
        if k in os.environ
    }
    try:
        subprocess.run(command, env=env, capture_output=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        log.info("desktop notification failed: %s", exc)
        return False
    return True
