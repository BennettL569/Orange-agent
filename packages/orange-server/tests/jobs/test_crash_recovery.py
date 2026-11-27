"""M0 P0-2: durable explore jobs survive ``kill -9`` of the server (plan §6 M0, D5).

A real server subprocess (``python -m orange_server``, ``ORANGE_RUNTIME=demo``, temporary
``ORANGE_HOME``) runs an exploration; the test SIGKILLs it three times at different moments:

1. while the direction is being analysed / scanned (model calls in flight),
2. while the job waits for the blocking scope question (the answer is given *after* the restart and
   must reach the recovered workflow),
3. in the middle of the exploration rounds.

After every restart DBOS recovers the workflow by itself. Checks: the job completes; every event
``idem`` key appears once (nothing written twice); no duplicated candidate points; one scope
question; recovery (restart -> progress again) under 30 s.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

pytest.importorskip("orange_core.explore.demo")

pytestmark = [pytest.mark.slow, pytest.mark.timeout(600)]

RECOVERY_LIMIT_S = 30.0
DEMO_LATENCY_S = "0.04"


class ServerProcess:
    """One ``python -m orange_server`` subprocess on a fixed ORANGE_HOME."""

    def __init__(self, home: Path, log_dir: Path) -> None:
        self.home = home
        self.log_dir = log_dir
        self.proc: subprocess.Popen[bytes] | None = None
        self.client: httpx.Client | None = None
        self.started_at = 0.0
        self.count = 0

    def start(self, timeout: float = 60.0) -> None:
        self.count += 1
        env = dict(os.environ)
        env.update(
            {
                "ORANGE_HOME": str(self.home),
                "ORANGE_RUNTIME": "demo",
                "ORANGE_DEMO_LATENCY_S": DEMO_LATENCY_S,
                "ORANGE_SECRETS_BACKEND": "memory",
                "PYTHONUNBUFFERED": "1",
            }
        )
        log = (self.log_dir / f"server-{self.count}.log").open("wb")
        self.started_at = time.monotonic()
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "orange_server", "--port", "0", "--log-level", "warning"],
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        deadline = time.monotonic() + timeout
        info: dict[str, Any] | None = None
        while time.monotonic() < deadline:
            assert self.proc.poll() is None, (self.log_dir / f"server-{self.count}.log").read_text(
                errors="replace"
            )
            try:
                info = json.loads((self.home / "server.json").read_text())
            except (FileNotFoundError, ValueError):
                info = None
            if info and info.get("pid") == self.proc.pid:
                break
            time.sleep(0.05)
        assert info and info.get("pid") == self.proc.pid, "server did not start"
        self.client = httpx.Client(
            base_url=info["url"],
            headers={"Authorization": f"Bearer {info['token']}", "X-Orange-Client": "cli"},
            timeout=30.0,
        )

    def kill(self) -> None:
        assert self.proc is not None
        os.kill(self.proc.pid, signal.SIGKILL)
        self.proc.wait(timeout=30)
        if self.client is not None:
            self.client.close()
            self.client = None

    def stop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.send_signal(signal.SIGTERM)
            try:
                self.proc.wait(timeout=30)
            except subprocess.TimeoutExpired:  # pragma: no cover
                self.proc.kill()
        if self.client is not None:
            self.client.close()

    # --- API helpers ----------------------------------------------------------------------------
    @property
    def http(self) -> httpx.Client:
        assert self.client is not None
        return self.client

    def job(self, ws: str, jid: str) -> dict[str, Any]:
        r = self.http.get(f"/api/workspaces/{ws}/jobs/{jid}")
        assert r.status_code == 200, r.text
        return r.json()


def read_events(root: Path) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for path in sorted((root / ".orange" / "events").glob("*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    events.append(json.loads(line))
                except ValueError:  # a line being written right now
                    pass
    return events


def wait_for(predicate: Callable[[], bool], timeout: float, what: str, interval: float = 0.005) -> float:
    start = time.monotonic()
    while time.monotonic() - start < timeout:
        if predicate():
            return time.monotonic() - start
        time.sleep(interval)
    raise AssertionError(f"timeout ({timeout}s) waiting for {what}")


def test_explore_job_survives_three_sigkills(orange_home: Path, tmp_path: Path) -> None:
    server = ServerProcess(orange_home, tmp_path)
    ws_root = tmp_path / "project"
    recoveries: list[float] = []
    try:
        server.start()
        r = server.http.post("/api/workspaces", json={"path": str(ws_root), "init": True, "name": "crash"})
        assert r.status_code in (200, 201), r.text
        ws = r.json()["id"]
        r = server.http.get(f"/api/workspaces/{ws}/direction")
        r = server.http.put(
            f"/api/workspaces/{ws}/direction",
            json={
                "text": "Machine learning for structural engineering.",
                "revision": r.json().get("revision", 0),
            },
        )
        assert r.status_code == 200, r.text
        r = server.http.post(
            f"/api/workspaces/{ws}/jobs",
            json={
                "kind": "explore",
                "params": {
                    "max_rounds": 3,
                    "hours": 2,
                    "budget": 50,
                    "depth": "quick",
                    "prevent_sleep": False,
                },
            },
        )
        assert r.status_code == 202, r.text
        jid = r.json()["id"]

        def count(kind: str, **data: Any) -> int:
            return sum(
                1
                for e in read_events(ws_root)
                if e["type"] == kind and all(e.get("data", {}).get(k) == v for k, v in data.items())
            )

        # --- kill 1: during the direction analysis (model calls in flight) ------------------------
        wait_for(lambda: count("budget.charged") >= 1, 60, "the first model call")
        server.kill()
        before = len(read_events(ws_root))
        server.start()
        recoveries.append(
            wait_for(lambda: len(read_events(ws_root)) > before, 60, "progress after restart 1")
        )

        # --- kill 2: while the job waits for the scope answer ---------------------------------------
        wait_for(
            lambda: server.job(ws, jid)["state"] == "waiting_input", 60, "the scope question", interval=0.05
        )
        r = server.http.get(f"/api/workspaces/{ws}/questions", params={"status": "open"})
        scope = [q for q in r.json()["items"] if q["blocking"]]
        assert len(scope) == 1, r.json()
        server.kill()
        server.start()
        restart = time.monotonic()
        r = server.http.post(
            f"/api/workspaces/{ws}/questions/{scope[0]['id']}/answer",
            json={"answer": scope[0]["options"][0], "option_index": 0},
        )
        assert r.status_code == 200, r.text
        wait_for(
            lambda: server.job(ws, jid)["state"] != "waiting_input",
            60,
            "the recovered job to resume",
            interval=0.05,
        )
        recoveries.append(time.monotonic() - restart + (restart - server.started_at))

        # --- kill 3: in the middle of the rounds ----------------------------------------------------
        wait_for(
            lambda: any(
                (e.get("data", {}).get("progress") or {}).get("rounds_completed", 0) >= 1
                for e in read_events(ws_root)
                if e["type"] == "job.progress"
            ),
            120,
            "the first completed round",
        )
        assert server.job(ws, jid)["state"] == "running"
        server.kill()
        before = len(read_events(ws_root))
        server.start()
        recoveries.append(
            wait_for(lambda: len(read_events(ws_root)) > before, 60, "progress after restart 3")
        )

        # --- the job finishes ------------------------------------------------------------------------
        wait_for(
            lambda: server.job(ws, jid)["state"] in ("completed", "failed", "cancelled"),
            180,
            "the job to end",
            interval=0.1,
        )
        job = server.job(ws, jid)
        assert job["state"] == "completed", job
        assert job["rounds_completed"] == 3
        assert job["workflow_id"] == f"{ws}:{jid}:1"  # one run, recovered three times
        r = server.http.get(f"/api/workspaces/{ws}/jobs/{jid}/report")
        assert r.status_code == 200 and r.text.strip()

        events = read_events(ws_root)
        assert [e["seq"] for e in events] == list(range(1, len(events) + 1))
        idems = Counter(e["idem"] for e in events if e.get("idem"))
        dupes = [k for k, n in idems.items() if n > 1]
        assert not dupes, f"events written twice: {dupes[:5]}"

        points: dict[str, dict[str, Any]] = {}
        for archived in ("true", "false"):
            r = server.http.get(f"/api/workspaces/{ws}/points", params={"archived": archived})
            points.update({p["id"]: p for p in r.json()["items"]})
        assert points
        titles = Counter(p["title"] for p in points.values())
        assert not [t for t, n in titles.items() if n > 1], "duplicated candidate points"
        created = Counter(e["subject"] for e in events if e["type"] == "point.created")
        assert all(n == 1 for n in created.values())

        r = server.http.get(f"/api/workspaces/{ws}/questions", params={"status": "all"})
        scope_questions = [q for q in r.json()["items"] if q["category"] == "scope"]
        assert len(scope_questions) == 1

        assert all(t < RECOVERY_LIMIT_S for t in recoveries), recoveries
    finally:
        server.stop()
