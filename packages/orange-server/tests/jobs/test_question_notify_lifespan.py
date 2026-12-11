"""Integration: the QuestionNotifier is wired into jobs_lifespan (reminders on) and stopped on exit."""

from __future__ import annotations

import asyncio
import threading
import time
from typing import Any

from orange_core.config import load_app_config, patch_config, save_app_config


async def test_notifier_announces_a_question_and_stops_on_exit(server_factory: Any, monkeypatch: Any) -> None:
    from orange_server.jobs import question_notify

    sent: list[tuple[str, str]] = []
    # bound at notifier construction: patch before the server (and its lifespan) starts
    monkeypatch.setattr(question_notify, "send_notification", lambda t, b: sent.append((t, b)) or True)
    save_app_config(patch_config(load_app_config(), {"notifications": {"os": True}}))

    async with server_factory.serve() as server:
        ws_id = await server.new_workspace()
        ows = server.ows(ws_id)
        q = ows.questions.ask(
            "Which dataset should be used?", "It changes the test.", category="dataset", asked_by="verifier"
        )
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and not sent:  # noqa: ASYNC110 - polling a recorder filled from the worker thread
            await asyncio.sleep(0.05)
        assert len(sent) == 1, sent
        assert q.id in sent[0][1]

    # after the lifespan exits the notifier's worker is gone (allow a short join/poll)
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline and any(t.name.startswith("orange-notify") for t in threading.enumerate()):  # noqa: ASYNC110
        await asyncio.sleep(0.05)
    assert not any(t.name.startswith("orange-notify") for t in threading.enumerate())
