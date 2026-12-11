"""Desktop notification when a question is created (plan §5.6: the inbox "支持系统通知").

:class:`QuestionNotifier` watches the open writable workspaces (``Workspace.subscribe``) and, for a
batch with fresh ``question.created`` events, sends ONE desktop notification in the workspace's UI
locale: the most urgent open question's id and one-line summary (blocking questions headline), how
many more are waiting, and whether the headline one blocks work. It never marks anything reminded —
the 12-hour reminder loop (:mod:`orange_server.jobs.reminders`) is unchanged and still re-announces
unanswered questions.

Rules:

* off unless ``[notifications] os = true`` (re-read from the current app config for every batch);
  with notifications off the callback returns before any throttle bookkeeping or worker submission,
  so no worker thread is ever created;
* events older than :data:`MAX_EVENT_AGE_S` are skipped (a catch-up refresh must not replay old
  questions); answered / cancelled questions are dropped when the worker looks them up;
* at most one creation notification per workspace per :data:`THROTTLE_S` (monotonic clock); a
  throttled batch is dropped, not queued — the inbox and the reminders still announce it;
* the subscribe callback runs synchronously in the committing thread: it only filters the batch and
  hands work to ``submit`` (a single worker thread by default); it never blocks and never raises.
  Exceptions in the worker are logged with ``redact`` and never propagate.

Notifications stay on this computer and show only the question id and its first line
(``docs/dev/PRIVACY.md``).
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any

from orange_core.clock import utcnow
from orange_core.events import Event
from orange_core.i18n import t
from orange_core.questions.events import QUESTION_CREATED
from orange_core.questions.model import QuestionStatus
from orange_core.secrets import redact

from orange_server.jobs.notify import notifications_enabled, send_notification, summarize

__all__ = ["MAX_EVENT_AGE_S", "THROTTLE_S", "QuestionNotifier"]

log = logging.getLogger(__name__)

#: A ``question.created`` event older than this is not announced (catch-up refresh / recovery).
MAX_EVENT_AGE_S = 600.0
#: At most one creation notification per workspace in this many seconds (monotonic).
THROTTLE_S = 60.0


class QuestionNotifier:
    """Announce newly created inbox questions as desktop notifications (see the module docstring).

    ``notify``, ``clock`` and ``submit`` are injectable for tests (a synchronous ``submit`` runs the
    worker in the calling thread). The default executor is owned by the notifier and shut down on
    :meth:`stop`.
    """

    def __init__(
        self,
        state: Any,
        *,
        notify: Callable[[str, str], bool] | None = None,
        clock: Callable[[], float] | None = None,
        submit: Callable[[Callable[[], None]], None] | None = None,
    ) -> None:
        self._state = state
        self._notify = notify or send_notification
        self._clock = clock or time.monotonic
        self._executor: ThreadPoolExecutor | None = None
        self._executor_lock = threading.Lock()
        self._submit = submit or self._submit_default
        self._unsubscribe: dict[str, Callable[[], None]] = {}
        self._last: dict[str, float] = {}
        self._stopped = False

    def _submit_default(self, fn: Callable[[], None]) -> None:
        with self._executor_lock:
            if self._stopped:
                return  # no executor may be created after stop()
            if self._executor is None:
                self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="orange-notify")
            self._executor.submit(fn)

    def watch(self, ows: Any) -> None:
        """Subscribe to a workspace's commits (writable workspaces only; idempotent per id)."""
        if self._stopped or ows.id in self._unsubscribe:
            return
        try:
            if ows.workspace.read_only:
                return
            self._unsubscribe[ows.id] = ows.workspace.subscribe(lambda events: self._on_events(ows, events))
        except Exception as exc:  # a workspace that cannot be watched must not break opening it
            log.warning("cannot watch %s for question notifications: %s", ows.id, redact(str(exc))[:200])

    def unwatch(self, ows: Any) -> None:
        unsubscribe = self._unsubscribe.pop(ows.id, None)
        if unsubscribe is not None:
            try:
                unsubscribe()
            except Exception as exc:
                log.warning("cannot unwatch %s: %s", ows.id, redact(str(exc))[:200])

    def stop(self) -> None:
        """Unwatch every workspace and shut down the owned worker."""
        for ows_id in list(self._unsubscribe):
            unsubscribe = self._unsubscribe.pop(ows_id, None)
            if unsubscribe is not None:
                try:
                    unsubscribe()
                except Exception:
                    pass
        with self._executor_lock:
            self._stopped = True
            if self._executor is not None:
                self._executor.shutdown(wait=False)
                self._executor = None

    def _on_events(self, ows: Any, events: Sequence[Event]) -> None:
        """Committing-thread callback: filter, throttle, hand off. Never blocks, never raises."""
        try:
            if self._stopped:
                return
            cutoff = utcnow() - timedelta(seconds=MAX_EVENT_AGE_S)
            qids = [
                e.subject or str(e.data.get("display_id") or "")
                for e in events
                if e.type == QUESTION_CREATED and e.ts >= cutoff and (e.subject or e.data.get("display_id"))
            ]
            if not qids:
                return
            qids = list(dict.fromkeys(qids))
            # cheap early exit (attribute read only, no I/O): with notifications off no worker is
            # created and the throttle state is not touched; _deliver re-checks before sending
            if not notifications_enabled(getattr(self._state, "app_config", None)):
                return
            now = self._clock()
            last = self._last.get(ows.id)
            if last is not None and now - last < THROTTLE_S:
                return  # dropped, not queued: the inbox and the 12-hour reminder still announce it
            self._last[ows.id] = now
            self._submit(lambda: self._deliver(ows, qids))
        except Exception as exc:
            log.warning("question notification dispatch failed: %s", redact(str(exc))[:200])

    def _deliver(self, ows: Any, qids: list[str]) -> None:
        """Worker: re-read the setting, keep the still-open questions, send one notification."""
        try:
            if not notifications_enabled(getattr(self._state, "app_config", None)):
                return
            questions = []
            for qid in qids:
                try:
                    q = ows.questions.get(qid)
                except Exception:
                    continue  # unknown / gone meanwhile
                if q.status == QuestionStatus.OPEN:
                    questions.append(q)
            if not questions:
                return
            # headline the most urgent question: blocking ones first (stable)
            questions = sorted(questions, key=lambda q: not q.blocking)
            first = questions[0]
            try:
                locale = ows.workspace.config.locale.ui_locale
            except AttributeError:
                locale = None
            title = t("jobs.question_notice.title", locale)
            body = t(
                "jobs.question_notice.body",
                locale,
                id=first.id,
                summary=summarize(first.text),
                more=len(questions) - 1,
                blocking="blocking" if first.blocking else "non_blocking",
            )
            self._notify(title, body)
        except Exception as exc:
            log.warning("question notification failed: %s", redact(str(exc))[:200])
