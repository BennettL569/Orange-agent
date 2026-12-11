"""QuestionNotifier: a desktop notification when a question is created (plan §5.6)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from orange_core.clock import utcnow
from orange_core.config import AppConfig
from orange_core.events import Actor, Event
from orange_core.questions import QuestionService
from orange_core.questions.events import QUESTION_CREATED
from orange_server.jobs.question_notify import QuestionNotifier


class _Open:
    def __init__(self, workspace: Any) -> None:
        self.workspace = workspace
        self.id = workspace.id
        self.questions = QuestionService(workspace)


class _State:
    def __init__(self, app_config: AppConfig) -> None:
        self.app_config = app_config


def _enabled() -> AppConfig:
    return AppConfig.model_validate({"notifications": {"os": True}})


def _ask(ows: _Open, text: str = "Which dataset should be used?\nDetails stay private.") -> Any:
    return ows.questions.ask(text, "It changes the hypothesis test.", category="dataset", asked_by="verifier")


def test_creation_notifies_once_with_id_and_first_line(workspace: Any) -> None:
    sent: list[tuple[str, str]] = []
    ows = _Open(workspace)
    notifier = QuestionNotifier(
        _State(_enabled()), notify=lambda t, b: sent.append((t, b)) or True, submit=lambda fn: fn()
    )
    notifier.watch(ows)
    q = _ask(ows)
    assert len(sent) == 1
    title, body = sent[0]
    assert "question" in title.lower()
    assert q.id in body and "Which dataset should be used?" in body
    assert "private" not in body  # only the first line
    assert "blocking" in body  # a dataset question blocks work
    notifier.stop()


def test_two_questions_in_one_batch_send_one_call_with_the_count(workspace: Any) -> None:
    from orange_core.events import NewEvent

    sent: list[tuple[str, str]] = []
    ows = _Open(workspace)
    notifier = QuestionNotifier(
        _State(_enabled()), notify=lambda t, b: sent.append((t, b)) or True, submit=lambda fn: fn()
    )
    notifier.watch(ows)
    with workspace.transaction():
        qid1 = workspace.allocate_display_id("Q")
        qid2 = workspace.allocate_display_id("Q")
    # one commit projects both question.created events into a single batch
    workspace.commit(
        [
            NewEvent(
                type=QUESTION_CREATED,
                actor=Actor.user(),
                subject=qid1,
                data={
                    "display_id": qid1,
                    "text": "First question?",
                    "why": "",
                    "options": [],
                    "category": "dataset",
                    "blocking": False,
                    "asked_by": "user",
                    "ask_policy": "balanced",
                },
            ),
            NewEvent(
                type=QUESTION_CREATED,
                actor=Actor.user(),
                subject=qid2,
                data={
                    "display_id": qid2,
                    "text": "Second question?",
                    "why": "",
                    "options": [],
                    "category": "dataset",
                    "blocking": False,
                    "asked_by": "user",
                    "ask_policy": "balanced",
                },
            ),
        ]
    )
    assert len(sent) == 1
    _title, body = sent[0]
    assert qid1 in body and "and 1 more" in body
    notifier.stop()


def test_notifications_off_means_no_call(workspace: Any) -> None:
    sent: list[tuple[str, str]] = []
    ows = _Open(workspace)
    notifier = QuestionNotifier(
        _State(AppConfig()), notify=lambda t, b: sent.append((t, b)) or True, submit=lambda fn: fn()
    )
    notifier.watch(ows)
    _ask(ows)
    assert sent == []
    notifier.stop()


def test_throttle_one_per_workspace_per_60s(workspace: Any) -> None:
    sent: list[tuple[str, str]] = []
    now = [0.0]
    ows = _Open(workspace)
    notifier = QuestionNotifier(
        _State(_enabled()),
        notify=lambda t, b: sent.append((t, b)) or True,
        clock=lambda: now[0],
        submit=lambda fn: fn(),
    )
    notifier.watch(ows)
    _ask(ows, "First?")
    assert len(sent) == 1
    now[0] = 30.0
    _ask(ows, "Second?")  # throttled: dropped, not queued
    assert len(sent) == 1
    now[0] = 61.0
    _ask(ows, "Third?")
    assert len(sent) == 2
    notifier.stop()


def test_answered_before_delivery_means_no_call(workspace: Any) -> None:
    sent: list[tuple[str, str]] = []
    work: list[Any] = []
    ows = _Open(workspace)
    notifier = QuestionNotifier(
        _State(_enabled()), notify=lambda t, b: sent.append((t, b)) or True, submit=work.append
    )
    notifier.watch(ows)
    q = _ask(ows)
    ows.questions.answer(q.id, "Use A.", actor=Actor.user())
    for fn in work:
        fn()
    assert sent == []  # the question is no longer open
    notifier.stop()


def test_old_event_is_skipped(workspace: Any) -> None:
    submitted: list[Any] = []
    ows = _Open(workspace)
    notifier = QuestionNotifier(_State(_enabled()), notify=lambda t, b: True, submit=submitted.append)
    notifier.watch(ows)
    old = Event(
        seq=1,
        id="e1",
        ts=utcnow() - timedelta(minutes=11),
        type=QUESTION_CREATED,
        actor=Actor.user(),
        subject="Q0001",
        data={"display_id": "Q0001", "text": "Old question?"},
    )
    notifier._on_events(ows, [old])
    assert submitted == []  # a catch-up refresh must not replay old questions
    notifier.stop()


def test_unwatch_stops_notifications(workspace: Any) -> None:
    sent: list[tuple[str, str]] = []
    ows = _Open(workspace)
    notifier = QuestionNotifier(
        _State(_enabled()), notify=lambda t, b: sent.append((t, b)) or True, submit=lambda fn: fn()
    )
    notifier.watch(ows)
    notifier.unwatch(ows)
    _ask(ows)
    assert sent == []
    notifier.stop()


def test_read_only_workspace_is_not_watched() -> None:
    class _ReadOnlyWS:
        read_only = True

        def subscribe(self, cb: Any) -> Any:
            raise AssertionError("a read-only workspace must not be subscribed")

    class _ROOpen:
        id = "ro"
        workspace = _ReadOnlyWS()

    notifier = QuestionNotifier(_State(_enabled()), notify=lambda t, b: True, submit=lambda fn: fn())
    notifier.watch(_ROOpen())
    assert notifier._unsubscribe == {}
    notifier.stop()


def _commit_questions(workspace: Any, specs: list[tuple[str, bool]]) -> list[str]:
    """Commit one batch of ``question.created`` events; ``specs`` is ``(text, blocking)`` per question."""
    from orange_core.events import NewEvent

    with workspace.transaction():
        qids = [workspace.allocate_display_id("Q") for _ in specs]
    workspace.commit(
        [
            NewEvent(
                type=QUESTION_CREATED,
                actor=Actor.user(),
                subject=qid,
                data={
                    "display_id": qid,
                    "text": text,
                    "why": "",
                    "options": [],
                    "category": "dataset",
                    "blocking": blocking,
                    "asked_by": "user",
                    "ask_policy": "balanced",
                },
            )
            for qid, (text, blocking) in zip(qids, specs, strict=True)
        ]
    )
    return qids


def test_long_first_line_keeps_count_and_blocking_label(workspace: Any, monkeypatch: Any) -> None:
    # the body is truncated to MAX_BODY_CHARS (not MAX_SUMMARY_CHARS), so the count and label survive
    from orange_server.jobs import notify

    commands: list[list[str]] = []
    monkeypatch.setattr(notify.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(notify.subprocess, "run", lambda c, **kw: commands.append(c))
    monkeypatch.setattr(notify.sys, "platform", "linux")
    ows = _Open(workspace)
    notifier = QuestionNotifier(_State(_enabled()), notify=notify.send_notification, submit=lambda fn: fn())
    notifier.watch(ows)
    _commit_questions(workspace, [("Which dataset? " + "x" * 200, True), ("Second question?", True)])
    assert len(commands) == 1
    body = commands[0][-1]
    assert "and 1 more" in body and "blocking" in body
    notifier.stop()


def test_linux_body_is_escaped_darwin_is_not(monkeypatch: Any) -> None:
    from orange_server.jobs import notify

    monkeypatch.setattr(notify.shutil, "which", lambda name: f"/usr/bin/{name}")
    linux = notify._command("t", "<b>x</b> & y", "linux")
    assert linux is not None and linux[-1] == "&lt;b&gt;x&lt;/b&gt; &amp; y"
    darwin = notify._command("t", "<b>x</b> & y", "darwin")
    assert darwin is not None and darwin[-1] == "<b>x</b> & y"


def test_notifications_off_never_submits(workspace: Any) -> None:
    submitted: list[Any] = []
    ows = _Open(workspace)
    notifier = QuestionNotifier(_State(AppConfig()), notify=lambda t, b: True, submit=submitted.append)
    notifier.watch(ows)
    _ask(ows)
    assert submitted == []  # no worker is ever created
    assert notifier._last == {}  # the throttle state is not touched
    notifier.stop()


def test_blocking_question_headlines_the_batch(workspace: Any) -> None:
    sent: list[tuple[str, str]] = []
    ows = _Open(workspace)
    notifier = QuestionNotifier(
        _State(_enabled()), notify=lambda t, b: sent.append((t, b)) or True, submit=lambda fn: fn()
    )
    notifier.watch(ows)
    qids = _commit_questions(workspace, [("Non-blocking question?", False), ("Blocking question?", True)])
    assert len(sent) == 1
    body = sent[0][1]
    assert qids[1] in body and "Blocking question?" in body  # the blocking one is the headline
    assert "blocking" in body and "and 1 more" in body
    notifier.stop()


def test_submit_after_stop_neither_runs_nor_creates_executor(workspace: Any) -> None:
    ran: list[int] = []
    notifier = QuestionNotifier(_State(_enabled()), notify=lambda t, b: True)
    notifier.stop()
    notifier._submit_default(lambda: ran.append(1))
    assert ran == []
    assert notifier._executor is None
