"""M0 P0-2: durable explore jobs survive ``kill -9`` of the server (plan §6 M0, D5).

A real server subprocess (``python -m orange_server``, ``ORANGE_RUNTIME=demo``, temporary
``ORANGE_HOME``) runs an exploration; the test SIGKILLs it three times at different moments:

1. while the domain is being scanned (the exploration's first model calls in flight; the direction
   itself was analysed by the background ``analyze`` job that ``PUT /direction`` started - the test
   waits for it, so both runs start from the same analysed direction),
2. while the job waits for the blocking scope question (the answer is given *after* the restart and
   must reach the recovered workflow),
3. in the middle of the exploration rounds.

After every restart DBOS recovers the workflow by itself. Checks:

* the job completes in its first run (recovered three times, never restarted as a new attempt);
* nothing was executed twice with new effects: the demo exploration is deterministic, so the crashed
  job's workspace must hold exactly the events a crash-free baseline exploration (same direction and
  settings, run afterwards in a second workspace) produces - the same number of model calls
  (``budget.charged`` per charge key; a call interrupted by a kill also has an ``interrupted`` entry),
  ``point.created``, ``question.created``, ``job.progress``... and the same candidate titles;
* the recorded DBOS steps of the crashed run are the baseline's (same names, same order; ``DBOS.*``
  bookkeeping aside), and no named step is recorded twice;
* every recovery (respawn of the process -> the job makes progress again) takes under 30 s.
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

#: Step names a run records more than once by design (one per call).
REPEATED_STEPS = frozenset({"clock:now", "control:check"})
EXPLORE_PARAMS = {"max_rounds": 3, "hours": 2, "budget": 50, "depth": "quick", "prevent_sleep": False}
DIRECTION = "Machine learning for structural engineering."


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


def start_exploration(server: ServerProcess, ws_root: Path, name: str) -> tuple[str, str]:
    r = server.http.post("/api/workspaces", json={"path": str(ws_root), "init": True, "name": name})
    assert r.status_code in (200, 201), r.text
    ws = r.json()["id"]
    r = server.http.get(f"/api/workspaces/{ws}/direction")
    r = server.http.put(
        f"/api/workspaces/{ws}/direction",
        json={"text": DIRECTION, "revision": r.json().get("revision", 0)},
    )
    assert r.status_code == 200, r.text
    analysis = r.json().get("analyze_job_id")
    if analysis:  # the checklist fills in first (an exploration started meanwhile would stop it)
        wait_for(lambda: server.job(ws, analysis)["state"] == "completed", 60, "the direction analysis", 0.05)
    r = server.http.post(f"/api/workspaces/{ws}/jobs", json={"kind": "explore", "params": EXPLORE_PARAMS})
    assert r.status_code == 202, r.text
    return ws, r.json()["id"]


def scope_question(server: ServerProcess, ws: str) -> dict[str, Any]:
    r = server.http.get(f"/api/workspaces/{ws}/questions", params={"status": "open"})
    scope = [q for q in r.json()["items"] if q["blocking"]]
    assert len(scope) == 1, r.json()
    return scope[0]


def answer_first_option(server: ServerProcess, ws: str, q: dict[str, Any]) -> None:
    r = server.http.post(
        f"/api/workspaces/{ws}/questions/{q['id']}/answer",
        json={"answer": q["options"][0], "option_index": 0},
    )
    assert r.status_code == 200, r.text


def wait_final(server: ServerProcess, ws: str, jid: str) -> dict[str, Any]:
    wait_for(
        lambda: server.job(ws, jid)["state"] in ("completed", "failed", "cancelled", "paused"),
        180,
        "the job to end",
        interval=0.1,
    )
    return server.job(ws, jid)


def job_effects(events: list[dict[str, Any]]) -> Counter[str]:
    """Event types written by the exploration (everything but the workspace's own setup).

    ``budget.charged`` counts model calls, one per charge key: a kill that lands during a call adds an
    ``interrupted`` entry ``<key>#attempt<n>`` for the request the provider billed but whose answer was
    lost (``orange_core.budget.metered``, "Executions"; checked by ``test_crash_drill.py``)."""
    counts = Counter(
        e["type"] for e in events if e["type"] not in ("workspace.initialized", "budget.charged")
    )
    calls = {
        str(e.get("idem") or e["id"]).split("#attempt", 1)[0] for e in events if e["type"] == "budget.charged"
    }
    if calls:
        counts["budget.charged"] = len(calls)
    return counts


def recorded_steps(home: Path, workflow_id: str) -> list[str]:
    """Names of the recorded steps of a workflow (read without launching DBOS)."""
    from dbos import DBOSClient

    client = DBOSClient(system_database_url=f"sqlite:///{home / 'durable.sqlite'}")
    try:
        return [s["function_name"] for s in client.list_workflow_steps(workflow_id)]
    finally:
        client.destroy()


def test_explore_job_survives_three_sigkills(orange_home: Path, tmp_path: Path) -> None:
    server = ServerProcess(orange_home, tmp_path)
    ws_root = tmp_path / "project"
    base_root = tmp_path / "baseline"
    recoveries: list[float] = []
    try:
        server.start()
        ws, jid = start_exploration(server, ws_root, "crash")

        def count(kind: str) -> int:
            return sum(
                1
                for e in read_events(ws_root)
                if e["type"] == kind and (e.get("data") or {}).get("job_id") == jid
            )

        # --- kill 1: during the domain scan (the exploration's model calls in flight) --------------
        wait_for(lambda: count("budget.charged") >= 1, 60, "the exploration's first model call")
        server.kill()
        before = len(read_events(ws_root))
        server.start()
        wait_for(lambda: len(read_events(ws_root)) > before, 60, "progress after restart 1")
        recoveries.append(time.monotonic() - server.started_at)  # from the respawn

        # --- kill 2: while the job waits for the scope answer ---------------------------------------
        wait_for(
            lambda: server.job(ws, jid)["state"] == "waiting_input", 60, "the scope question", interval=0.05
        )
        scope = scope_question(server, ws)
        server.kill()
        server.start()
        # the answer is given after the restart and must reach the recovered workflow
        answer_first_option(server, ws, scope)
        wait_for(
            lambda: server.job(ws, jid)["state"] != "waiting_input",
            60,
            "the recovered job to resume",
            interval=0.05,
        )
        recoveries.append(time.monotonic() - server.started_at)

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
        wait_for(lambda: len(read_events(ws_root)) > before, 60, "progress after restart 3")
        recoveries.append(time.monotonic() - server.started_at)

        # --- the job finishes ------------------------------------------------------------------------
        job = wait_final(server, ws, jid)
        assert job["state"] == "completed", job
        assert job["rounds_completed"] == 3
        assert job["resumes"] == 0
        assert job["workflow_id"] == f"{ws}:{jid}:1"  # one run, recovered three times
        r = server.http.get(f"/api/workspaces/{ws}/jobs/{jid}/report")
        assert r.status_code == 200 and r.text.strip()

        # --- a crash-free baseline: same direction and settings, second workspace -----------------
        base_ws, base_jid = start_exploration(server, base_root, "baseline")
        wait_for(
            lambda: server.job(base_ws, base_jid)["state"] == "waiting_input",
            60,
            "the baseline scope question",
            interval=0.05,
        )
        answer_first_option(server, base_ws, scope_question(server, base_ws))
        base_job = wait_final(server, base_ws, base_jid)
        assert base_job["state"] == "completed", base_job

        events = read_events(ws_root)
        base_events = read_events(base_root)
        assert [e["seq"] for e in events] == list(range(1, len(events) + 1))
        # nothing ran again with new effects (model calls, points, questions, progress, findings...)
        assert job_effects(events) == job_effects(base_events)
        effects = job_effects(events)
        assert effects["budget.charged"] > 0 and effects["point.created"] > 0
        assert effects["question.created"] == 1

        def titles(root_events: list[dict[str, Any]]) -> list[str]:
            return sorted(
                str((e["data"].get("point") or {}).get("title"))
                for e in root_events
                if e["type"] == "point.created"
            )

        assert titles(events) == titles(base_events)
        assert all(t != "None" for t in titles(events))
        assert len(set(titles(events))) == len(titles(events)), "duplicated candidate points"

        r = server.http.get(f"/api/workspaces/{ws}/questions", params={"status": "all"})
        assert len([q for q in r.json()["items"] if q["category"] == "scope"]) == 1

        assert all(t < RECOVERY_LIMIT_S for t in recoveries), recoveries
    finally:
        server.stop()

    # --- the recorded steps: the crashed run recorded exactly the baseline's steps -------------------
    steps = [n for n in recorded_steps(orange_home, f"{ws}:{jid}:1") if not n.startswith("DBOS.")]
    base_steps = [
        n for n in recorded_steps(orange_home, f"{base_ws}:{base_jid}:1") if not n.startswith("DBOS.")
    ]
    repeated = {n: c for n, c in Counter(steps).items() if c > 1 and n not in REPEATED_STEPS}
    assert not repeated, f"steps recorded twice: {repeated}"
    assert steps == base_steps
