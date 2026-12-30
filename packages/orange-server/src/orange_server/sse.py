"""Domain-event stream: ``GET /api/workspaces/{ws}/events`` (ARCHITECTURE.md §7, plan §3).

Frames are ``id: <seq>\\nevent: <type>\\ndata: <event JSON incl. "type">\\n\\n``; a ``: ping`` comment
is sent every 15 s of silence. Resuming: the ``Last-Event-ID`` header (sent by the browser's own
reconnect) wins over ``?since=<seq>``; without either the stream starts at the current end of the log.

Events are always read **from the event log** in ``seq`` order, so the stream is contiguous by
construction (any gap would make the web UI refetch everything): the workspace subscription only
wakes the stream up, and a 1 s poll also picks up events appended by other processes (the workspace
is refreshed so its projection follows). The stream ends when the client disconnects or when the
server begins to shut down (:meth:`~orange_server.state.AppState.begin_shutdown`), so a stop never
waits for open browser tabs.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
import time
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Header, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from orange_core.events import Event
from orange_core.workspace import Workspace

from orange_server.routes import WorkspaceDep

__all__ = ["PING_INTERVAL_S", "POLL_INTERVAL_S", "event_stream", "format_frame", "router"]

log = logging.getLogger(__name__)
router = APIRouter(tags=["events"])

PING_INTERVAL_S = 15.0
POLL_INTERVAL_S = 1.0
REPLAY_BATCH = 500
RETRY_MS = 3000


def format_frame(event: Event) -> str:
    """One SSE frame for ``event`` (the JSON payload always contains ``type`` and ``seq``)."""
    payload = json.dumps(
        event.model_dump(mode="json", exclude_none=True), ensure_ascii=False, separators=(",", ":")
    )
    return f"id: {event.seq}\nevent: {event.type}\ndata: {payload}\n\n"


def _parse_seq(value: str | None) -> int | None:
    if value is None:
        return None
    value = value.strip()
    if not value.isdigit():
        return None
    return int(value)


def _read_since(ws: Workspace, since: int) -> tuple[list[str], int]:
    """Frames of up to :data:`REPLAY_BATCH` events after ``since`` and the last seq they cover."""
    if not ws.folder_present():
        return [], since
    if ws.events.last_seq > ws.state.last_seq:
        try:  # events from another process: project them (also notifies in-process subscribers)
            ws.refresh()
        except Exception:
            log.debug("refreshing workspace %s from the SSE stream failed", ws.id, exc_info=True)
    frames: list[str] = []
    last = since
    for event in itertools.islice(ws.events.iter_events(since), REPLAY_BATCH):
        if event.seq != last + 1:
            log.warning("event log of %s skips from seq %s to %s", ws.id, last, event.seq)
        frames.append(format_frame(event))
        last = event.seq
    return frames, last


async def event_stream(request: Request, ws: Workspace, start: int) -> AsyncIterator[str]:
    """Async iterator of SSE text: replay after ``start``, then live events, pings, until the client
    disconnects, the server shuts down or the workspace is closed for maintenance."""
    loop = asyncio.get_running_loop()
    wake: asyncio.Queue[int] = asyncio.Queue()

    def notify(seq: int) -> None:  # from any thread
        try:
            loop.call_soon_threadsafe(wake.put_nowait, seq)
        except RuntimeError:  # loop closed: the stream is gone
            pass

    def on_events(events: list[Event]) -> None:  # called in the committing thread
        notify(events[-1].seq if events else 0)

    state = getattr(request.app.state, "orange", None)
    shutting_down = getattr(state, "shutting_down", None)
    unsubscribe = ws.subscribe(on_events)
    stop_watching = state.on_shutdown(lambda: notify(-1)) if hasattr(state, "on_shutdown") else None
    last_sent = start
    last_write = time.monotonic()
    try:
        yield f"retry: {RETRY_MS}\n: connected\n\n"
        while not ws.closed and (shutting_down is None or not shutting_down.is_set()):
            while True:
                frames, last_sent = await run_in_threadpool(_read_since, ws, last_sent)
                if frames:
                    yield "".join(frames)
                    last_write = time.monotonic()
                if len(frames) < REPLAY_BATCH:
                    break
            try:
                await asyncio.wait_for(wake.get(), timeout=POLL_INTERVAL_S)
                while not wake.empty():
                    wake.get_nowait()
            except TimeoutError:
                pass
            if shutting_down is not None and shutting_down.is_set():
                break
            if getattr(ws, "closed", False):
                # closed for maintenance (rollback, cache move): end the stream; the client reconnects
                # with Last-Event-ID and gets the reopened workspace
                break
            if await request.is_disconnected():
                break
            if time.monotonic() - last_write >= PING_INTERVAL_S:
                yield ": ping\n\n"
                last_write = time.monotonic()
    finally:
        unsubscribe()
        if stop_watching is not None:
            stop_watching()


@router.get(
    "/workspaces/{ws}/events",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {}}, "description": "Server-sent events"}},
)
async def stream_events(
    request: Request,
    ow: WorkspaceDep,
    since: Annotated[int | None, Query(ge=0, description="Resume after this seq")] = None,
    last_event_id: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
) -> StreamingResponse:
    ws = ow.workspace
    resume = _parse_seq(last_event_id)
    start = resume if resume is not None else since
    if start is None:
        start = await run_in_threadpool(lambda: ws.events.last_seq)
    return StreamingResponse(
        event_stream(request, ws, start),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )
