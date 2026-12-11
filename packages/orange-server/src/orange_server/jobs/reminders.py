"""Inbox reminders (plan §5.6: an unanswered question is re-announced every 12 hours).

:func:`reminder_loop` runs hourly in the server (started by
:func:`~orange_server.jobs.runner.jobs_lifespan`); :func:`run_reminders_once` checks every open
workspace: ``QuestionService.due_reminders(now)`` -> optional desktop notification ->
``mark_reminded`` (event ``question.reminded``, which the web inbox and ``orange inbox`` show).

A notification only says that a question is waiting and gives its id plus a one-line summary of the
question (:func:`orange_server.jobs.notify.summarize`); it never contains answers, workspace paths or
other content. Notifications are off unless ``[notifications] os = true`` in the app config
(:class:`~orange_core.config.NotificationsSection`). The creation-time announcement is separate
(:mod:`orange_server.jobs.question_notify`); this loop is unchanged by it and still re-announces
every unanswered question every 12 hours.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import datetime
from typing import Any

from orange_core.clock import utcnow
from orange_core.i18n import t
from orange_core.secrets import redact

from orange_server.jobs.notify import notifications_enabled, send_notification, summarize

__all__ = ["REMINDER_INTERVAL_S", "open_workspaces", "reminder_loop", "run_reminders_once"]

log = logging.getLogger(__name__)

#: How often the server looks for due reminders.
REMINDER_INTERVAL_S = 3600.0
#: First check shortly after start-up (lets recovery and reconciliation go first).
FIRST_CHECK_DELAY_S = 60.0


def open_workspaces(state: Any) -> list[Any]:
    """The ``OpenWorkspace`` objects the server currently has open."""
    manager = state.workspaces
    for name in ("open_workspaces", "opened", "all_open"):
        fn = getattr(manager, name, None)
        if callable(fn):
            return list(fn())
    out: list[Any] = []
    for item in manager.list():
        ws_id = item.get("id") if isinstance(item, dict) else getattr(item, "id", None)
        is_open = item.get("open", True) if isinstance(item, dict) else True
        if not ws_id or not is_open:
            continue
        try:
            out.append(manager.get(ws_id))
        except Exception:  # closed or gone meanwhile
            continue
    return out


def run_reminders_once(
    state: Any,
    *,
    now: datetime | None = None,
    notify: Callable[[str, str], bool] | None = None,
) -> list[tuple[str, str]]:
    """Send / record due reminders; returns ``[(workspace_id, question_id), ...]``."""
    now = now or utcnow()
    enabled = notifications_enabled(getattr(state, "app_config", None))
    notify = notify or send_notification
    done: list[tuple[str, str]] = []
    for ows in open_workspaces(state):
        try:
            due = ows.questions.due_reminders(now)
        except Exception as exc:
            log.warning(
                "reminders: cannot read the inbox of %s: %s", getattr(ows, "id", "?"), redact(str(exc))[:200]
            )
            continue
        locale = _locale(ows)
        for q in due:
            if enabled:
                title = t("jobs.reminder.title", locale)
                body = t("jobs.reminder.body", locale, id=q.id, summary=summarize(q.text))
                try:
                    notify(title, body)
                except Exception as exc:  # pragma: no cover - notify never raises by contract
                    log.info("reminder notification failed: %s", exc)
            try:
                ows.questions.mark_reminded(q.id, now)
            except Exception as exc:
                log.warning("reminders: cannot mark %s: %s", q.id, redact(str(exc))[:200])
                continue
            done.append((ows.id, q.id))
    return done


def _locale(ows: Any) -> str | None:
    try:
        return ows.workspace.config.locale.ui_locale
    except AttributeError:
        return None


async def reminder_loop(
    state: Any, *, interval_s: float = REMINDER_INTERVAL_S, first_delay_s: float = FIRST_CHECK_DELAY_S
) -> None:
    """Hourly :func:`run_reminders_once` until cancelled."""
    await asyncio.sleep(first_delay_s)
    while True:
        try:
            sent = await asyncio.to_thread(run_reminders_once, state)
            if sent:
                log.info("sent %d inbox reminder(s)", len(sent))
        except Exception as exc:
            log.warning("reminder check failed: %s", redact(str(exc))[:200])
        await asyncio.sleep(interval_s)
