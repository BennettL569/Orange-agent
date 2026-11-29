"""M0 P0-2 crash drill: ``kill -9`` a real Orange server at seeded-random moments and check recovery.

    uv run python scripts/m0_crash_drill.py                       # 10 kills, default seed
    uv run python scripts/m0_crash_drill.py --kills 3 --seed 7 --out /tmp/drill
    uv run python scripts/m0_crash_drill.py --no-baseline --keep  # faster; keep the work folder

Exit criteria (plan ``docs/Orange-规划-v0.3.md`` §6, M0 table, P0-2): ``kill -9`` at random moments
10 times and 10/10 recover; budget ledger vs provider bill error < 2 %; recovery time < 30 s; after a
restart a blocking question is still there and answering it continues the job.

What runs
---------
A real ``python -m orange_server`` subprocess in demo mode (``ORANGE_RUNTIME=demo``: the scripted
offline runtime and literature, no network, no API keys) on a temporary ``ORANGE_HOME``; the
workspace path contains Chinese characters and a space. The scenario:

1. set the research direction (a background ``analyze`` job, one model call);
2. start an exploration (3 rounds): domain scan (literature + model call), blocking scope question;
3. while the exploration waits for the answer: add a user point and verify it (a ``verify`` job);
4. answer the scope question; the exploration runs its rounds (explorers, novelty screening with
   literature, judges, quick verification of the selected candidates) and writes its report.

The demo runtime gets simulated latency (``ORANGE_DEMO_LATENCY_S``, ``ORANGE_DEMO_LITERATURE_LATENCY_S``)
and writes a trace (``ORANGE_DEMO_TRACE``, see ``orange_core.explore.demo.DemoTrace``): one line per
model request and response and per literature request and response, read live by this script to aim
the kills. The server is SIGKILLed at the planned moments (``KILL_SLOTS``; each one waits for its
phase, then for a seeded-random offset) and restarted at once; DBOS recovers the workflows by itself.

The provider bill
-----------------
There is no real provider in demo mode. The plan's "provider bill" is approximated by the demo
provider's own usage records: the model request lines of the trace, each with the token usage and
price (``usd_per_1k_tokens``) the runtime reports for the call. Billing is conservative: a request is
billed when the provider receives it, also when the server dies before the response arrives (a real
provider charges such requests too). The script also reports the usage of the responses that did
reach Orange ("delivered usage").

Checks
------
Every planned kill fired and hit its phase (the aimed request still in flight, the exploration
waiting / running, the report not yet written) with at least one live workflow to recover; all jobs
end ``completed``; recovery < 30 s each time, measured from the SIGKILL until DBOS has dispatched every
workflow that was live at the kill again (``recovery_attempts`` in the DBOS database went up) and the
job made progress (running) or is back waiting with its question (waiting); each workflow was
dispatched exactly 1 + (kills while it was live) times; event ``seq`` contiguous, idempotency keys
unique, no duplicated point; the same domain effects and the same recorded DBOS steps as a crash-free
baseline run of the same scenario (``--no-baseline`` skips it); ledger vs bill error < 2 %, and per
model call as many ledger entries as billed requests; the budget API agrees with the ledger; the scope
question asked before a kill is the only open blocking question (same id, its workflow live in DBOS)
after the restarts, and answering it lets the exploration finish.

Output: ``m0-crash-drill.json`` and ``m0-crash-drill.md`` in ``--out``. Exit code 0 when every check
passed, 1 otherwise, 2 on a usage error.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import random
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from orange_core.budget.metered import IDEM_PREFIX

REPO_ROOT = Path(__file__).resolve().parent.parent

RECOVERY_LIMIT_S = 30.0
BILL_ERROR_LIMIT = 0.02
DEFAULT_SEED = 20261128
DEFAULT_LATENCY_S = 0.08
DEFAULT_LITERATURE_LATENCY_S = 0.05

DIRECTION = "Machine learning for structural engineering."
EXPLORE_PARAMS = {"max_rounds": 3, "hours": 2, "budget": 50, "depth": "quick", "prevent_sleep": False}
USER_POINT = {
    "idea": "Graph neural networks for crack detection on a public bridge inspection benchmark",
    "title": "Crack detection with graph neural networks",
}
#: Step names a run records more than once by design (one per call).
REPEATED_STEPS = frozenset({"clock:now", "control:check"})
TERMINAL = frozenset({"completed", "failed", "cancelled"})
#: DBOS workflow statuses of a run that is not finished (``workflow_status.status``).
DBOS_LIVE = frozenset({"PENDING", "ENQUEUED"})


@dataclass(frozen=True)
class KillSlot:
    """One planned kill: the phase it aims at and how it is triggered."""

    key: str
    phase: str  # llm | literature | waiting | random | report
    stage: str
    description: str
    max_skip: int = 0
    """For ``llm`` / ``literature``: skip a seeded-random number (0..max_skip) of matching requests."""


#: In scenario order. ``--kills N`` uses the first N keys of :data:`PRIORITY`.
KILL_SLOTS: dict[str, KillSlot] = {
    s.key: s
    for s in (
        KillSlot("A", "llm", "analyze", "model call of the direction analysis (analyze job)"),
        KillSlot("B", "literature", "scan", "literature search of the domain scan"),
        KillSlot("C", "llm", "scan", "model call of the scan synthesis"),
        KillSlot("D", "waiting", "scope", "exploration waiting for the blocking scope answer"),
        KillSlot("E", "llm", "verify", "model call of the verify job (the exploration still waits)", 4),
        KillSlot("F", "literature", "round 1", "literature search for novelty screening, round 1", 6),
        KillSlot("G", "llm", "round 2", "model call in round 2 (explorers, screening, judges)", 8),
        KillSlot("H", "llm", "verifying", "model call of the quick verification of a candidate", 5),
        KillSlot("I", "random", "round 3", "seeded-random moment in round 3, whatever runs"),
        KillSlot("J", "report", "report", "report writing at the end of the exploration"),
    )
}
PRIORITY = ("D", "E", "B", "J", "H", "A", "G", "F", "C", "I")


# ================================================================================================
# readers
# ================================================================================================


class JsonlTail:
    """Incremental reader of one or more JSONL files (complete lines only)."""

    def __init__(self, paths: Callable[[], list[Path]]) -> None:
        self._paths = paths
        self._offsets: dict[Path, int] = {}
        self.records: list[dict[str, Any]] = []

    def poll(self) -> int:
        added = 0
        for path in self._paths():
            offset = self._offsets.get(path, 0)
            try:
                with path.open("rb") as fh:
                    fh.seek(offset)
                    data = fh.read()
            except FileNotFoundError:
                continue
            cut = data.rfind(b"\n")
            if cut < 0:
                continue
            chunk = data[: cut + 1]
            self._offsets[path] = offset + len(chunk)
            for line in chunk.decode("utf-8").splitlines():
                if line.strip():
                    self.records.append(json.loads(line))
                    added += 1
        return added


class Trace(JsonlTail):
    """The demo provider trace (``ORANGE_DEMO_TRACE``)."""

    def __init__(self, path: Path) -> None:
        super().__init__(lambda: [path])
        self.path = path
        self.finished: set[str] = set()
        self._indexed = 0

    def poll(self) -> int:
        added = super().poll()
        for rec in self.records[self._indexed :]:
            if rec.get("phase") in ("response", "error"):
                self.finished.add(rec["id"])
        self._indexed = len(self.records)
        return added

    def requests(self, kind: str, start: int = 0) -> list[tuple[int, dict[str, Any]]]:
        return [
            (i, r)
            for i, r in enumerate(self.records[start:], start)
            if r.get("kind") == kind and r.get("phase") == "request"
        ]

    def unfinished(self, pid: int) -> list[dict[str, Any]]:
        return [
            r
            for r in self.records
            if r.get("pid") == pid and r.get("phase") == "request" and r["id"] not in self.finished
        ]


class EventLog(JsonlTail):
    """The workspace's authoritative event log."""

    def __init__(self, root: Path) -> None:
        events = root / ".orange" / "events"
        super().__init__(lambda: sorted(events.glob("*.jsonl")) if events.is_dir() else [])

    def job_states(self) -> dict[str, str]:
        """Job id -> state, folded from ``job.created`` / ``job.state_changed`` (subject = job id)."""
        states: dict[str, str] = {}
        for e in self.records:
            if e["type"] == "job.created" and e.get("subject"):
                states[e["subject"]] = "pending"
            elif e["type"] == "job.state_changed" and e.get("subject"):
                states[e["subject"]] = str((e.get("data") or {}).get("to") or states.get(e["subject"], ""))
        return states

    def phases(self, job_id: str) -> list[dict[str, Any]]:
        return [
            (e.get("data") or {}).get("progress") or {}
            for e in self.records
            if e["type"] == "job.progress" and e.get("subject") == job_id
        ]


# ================================================================================================
# server process
# ================================================================================================


class Server:
    """One ``python -m orange_server`` subprocess on a fixed ORANGE_HOME (restartable)."""

    def __init__(self, home: Path, log_dir: Path, env: dict[str, str]) -> None:
        self.home = home
        self.log_dir = log_dir
        self.env = env
        self.proc: subprocess.Popen[bytes] | None = None
        self.client: httpx.Client | None = None
        self.count = 0

    @property
    def pid(self) -> int:
        assert self.proc is not None
        return self.proc.pid

    def start(self, timeout: float = 60.0) -> float:
        """Spawn and wait until ``server.json`` names the new process; returns the seconds it took."""
        self.count += 1
        env = dict(os.environ)
        env.update(self.env)
        log_path = self.log_dir / f"server-{self.count:02d}.log"
        started = time.monotonic()
        with log_path.open("wb") as log:
            self.proc = subprocess.Popen(
                [sys.executable, "-m", "orange_server", "--port", "0", "--log-level", "warning"],
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
            )
        deadline = started + timeout
        info: dict[str, Any] | None = None
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(f"server exited: {log_path.read_text(errors='replace')[-2000:]}")
            try:
                info = json.loads((self.home / "server.json").read_text())
            except (FileNotFoundError, ValueError):
                info = None
            if info and info.get("pid") == self.proc.pid:
                break
            time.sleep(0.01)
        else:
            raise RuntimeError("the server did not start in time")
        assert info is not None
        self.client = httpx.Client(
            base_url=info["url"],
            headers={"Authorization": f"Bearer {info['token']}", "X-Orange-Client": "cli"},
            timeout=30.0,
        )
        return time.monotonic() - started

    def kill(self) -> float:
        """SIGKILL; returns the wall-clock time of the signal."""
        assert self.proc is not None
        at = time.time()
        os.kill(self.proc.pid, signal.SIGKILL)
        self.proc.wait(timeout=30)
        self._close_client()
        return at

    def stop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.send_signal(signal.SIGTERM)
            try:
                self.proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=30)
        self._close_client()

    def _close_client(self) -> None:
        if self.client is not None:
            self.client.close()
            self.client = None

    # --- API ----------------------------------------------------------------------------------------
    def call(self, method: str, path: str, *, ok: tuple[int, ...] = (200,), **kw: Any) -> Any:
        assert self.client is not None, "server not running"
        r = self.client.request(method, f"/api{path}", **kw)
        if r.status_code not in ok:
            raise RuntimeError(f"{method} {path} -> {r.status_code}: {r.text[:500]}")
        return r.json() if r.headers.get("content-type", "").startswith("application/json") else r.text


# ================================================================================================
# drill
# ================================================================================================


class DrillError(RuntimeError):
    pass


@dataclass
class RunResult:
    name: str
    home: Path
    workspace: Path
    ws_id: str = ""
    jobs: dict[str, str] = field(default_factory=dict)  # role -> job id
    job_views: dict[str, dict[str, Any]] = field(default_factory=dict)
    question: dict[str, Any] = field(default_factory=dict)
    question_checks: list[dict[str, Any]] = field(default_factory=list)
    answer_resume_s: float | None = None
    kills: list[dict[str, Any]] = field(default_factory=list)
    missed: list[dict[str, Any]] = field(default_factory=list)
    budget_api: dict[str, Any] = field(default_factory=dict)
    events: list[dict[str, Any]] = field(default_factory=list)
    trace: list[dict[str, Any]] = field(default_factory=list)
    steps: dict[str, list[str]] = field(default_factory=dict)
    dbos: dict[str, dict[str, Any]] = field(default_factory=dict)  # short workflow id -> final status
    report_chars: int = 0
    duration_s: float = 0.0
    git: dict[str, Any] = field(default_factory=dict)


class Drill:
    def __init__(
        self,
        name: str,
        root: Path,
        *,
        plan: list[str],
        seed: int,
        latency_s: float,
        literature_latency_s: float,
        log: Callable[[str], None],
    ) -> None:
        self.name = name
        self.rng = random.Random(f"{seed}:{name}")
        self.plan = set(plan)
        self.latency_s = latency_s
        self.literature_latency_s = literature_latency_s
        self.log = log
        home = root / "home"
        workspace = root / "工作区 drill" / "项目 一"
        home.mkdir(parents=True, exist_ok=True)
        workspace.parent.mkdir(parents=True, exist_ok=True)
        trace_path = root / "provider-trace.jsonl"
        self.result = RunResult(name=name, home=home, workspace=workspace)
        self.server = Server(
            home,
            root,
            {
                "ORANGE_HOME": str(home),
                "ORANGE_RUNTIME": "demo",
                "ORANGE_DEMO_LATENCY_S": str(latency_s),
                "ORANGE_DEMO_LITERATURE_LATENCY_S": str(literature_latency_s),
                "ORANGE_DEMO_TRACE": str(trace_path),
                "ORANGE_SECRETS_BACKEND": "memory",
                "PYTHONUNBUFFERED": "1",
            },
        )
        self.trace = Trace(trace_path)
        self.events = EventLog(workspace)

    # --- helpers ------------------------------------------------------------------------------------
    def poll(self) -> None:
        self.trace.poll()
        self.events.poll()

    def wait(
        self, predicate: Callable[[], bool], timeout: float, what: str, interval: float = 0.002
    ) -> float:
        start = time.monotonic()
        while time.monotonic() - start < timeout:
            self.poll()
            if predicate():
                return time.monotonic() - start
            time.sleep(interval)
        raise DrillError(f"[{self.name}] timeout ({timeout:.0f} s) waiting for {what}")

    def job(self, role: str) -> dict[str, Any]:
        return self.server.call("GET", f"/workspaces/{self.result.ws_id}/jobs/{self.result.jobs[role]}")

    def wait_job(self, role: str, states: set[str], timeout: float = 180.0) -> dict[str, Any]:
        last: dict[str, Any] = {}

        def done() -> bool:
            nonlocal last
            last = self.job(role)
            return last["state"] in states

        self.wait(done, timeout, f"the {role} job to reach {sorted(states)}", interval=0.05)
        return last

    def open_scope_questions(self) -> list[dict[str, Any]]:
        r = self.server.call("GET", f"/workspaces/{self.result.ws_id}/questions", params={"status": "open"})
        return [q for q in r["items"] if q.get("blocking")]

    # --- kills --------------------------------------------------------------------------------------
    def slot(self, key: str) -> None:
        """Run kill slot ``key`` if it is planned (no-op in the baseline)."""
        if key not in self.plan:
            return
        spec = KILL_SLOTS[key]
        handler = getattr(self, f"_arm_{spec.phase}")
        armed = handler(spec)
        if armed is None:
            self.result.missed.append({"slot": key, "phase": spec.phase, "description": spec.description})
            self.log(f"  slot {key}: phase not caught (trigger not seen, or its phase was over), no kill")
            return
        self._kill_and_recover(spec, armed)

    def _matches(self, spec: KillSlot, rec: dict[str, Any]) -> bool:
        jobs = self.result.jobs
        job = rec.get("job_id")
        idem = str(rec.get("idem") or "")
        rnd = re.search(r":r(\d+):", idem)
        prompt = str(rec.get("prompt") or "")
        if spec.key == "A":
            return job == jobs.get("analyze")
        if spec.key == "C":
            return job == jobs.get("explore") and prompt == "direction_clarifier.scan_synthesis"
        if spec.key == "E":
            return job == jobs.get("verify")
        if spec.key == "G":
            return job == jobs.get("explore") and rnd is not None and rnd.group(1) == "2"
        if spec.key == "H":
            return (
                job == jobs.get("explore")
                and prompt in ("judge.reasoning_verify", "novelty_critic.screen")
                and (rnd is not None and rnd.group(1) in ("2", "3") and ":v" in idem)
            )
        return True  # literature requests carry no job id: the stage decides

    def _phase_over(self, spec: KillSlot) -> bool:
        """The phase a slot aims at has passed (its trigger can no longer come)."""
        jobs = self.result.jobs
        states = self.events.job_states()

        def over(role: str, also: frozenset[str] = frozenset()) -> bool:
            return states.get(jobs.get(role, ""), "") in TERMINAL | also

        def round_seen(n: int) -> bool:
            return any(
                r.get("job_id") == jobs.get("explore") and f":r{n}:" in str(r.get("idem") or "")
                for _, r in self.trace.requests("llm")
            )

        if spec.key == "A":
            return over("analyze")
        if spec.key in ("B", "C"):
            return over("explore", frozenset({"waiting_input"}))
        if spec.key == "E":
            return over("verify")
        if spec.key == "F":
            return over("explore") or round_seen(2)
        if spec.key == "G":
            return over("explore") or round_seen(3)
        return over("explore") or any(
            p.get("phase") == "reporting" for p in self.events.phases(jobs["explore"])
        )

    def _arm_request(self, spec: KillSlot, kind: str, latency: float) -> dict[str, Any] | None:
        """Wait for a matching request of the running server that is still in flight (after skipping a
        seeded-random number of them), then for a seeded-random part of its latency."""
        skip = self.rng.randint(0, spec.max_skip)
        frac = round(self.rng.uniform(0.15, 0.85), 3)
        pid = self.server.pid
        seen = 0
        deadline = time.monotonic() + 180.0
        considered: set[str] = set()
        while time.monotonic() < deadline:
            self.poll()
            for _, rec in self.trace.requests(kind):
                if rec["id"] in considered or rec.get("pid") != pid or not self._matches(spec, rec):
                    continue
                considered.add(rec["id"])
                if rec["id"] in self.trace.finished:
                    continue  # done before we saw it
                seen += 1
                if seen <= skip:
                    continue
                target = rec["t"] + frac * latency
                while time.time() < target:
                    time.sleep(0.0005)
                self.trace.poll()
                if rec["id"] in self.trace.finished:
                    continue  # answered before we got there: aim at the next one
                return {"request": rec, "skip": skip, "offset_s": round(frac * latency, 4)}
            if self._phase_over(spec):
                return None
            time.sleep(0.001)
        return None

    def _arm_llm(self, spec: KillSlot) -> dict[str, Any] | None:
        return self._arm_request(spec, "llm", self.latency_s)

    def _arm_literature(self, spec: KillSlot) -> dict[str, Any] | None:
        return self._arm_request(spec, "literature", self.literature_latency_s)

    def _arm_waiting(self, spec: KillSlot) -> dict[str, Any] | None:
        delay = round(self.rng.uniform(0.2, 2.0), 3)
        time.sleep(delay)
        return {"offset_s": delay}

    def _explore_ended(self) -> bool:
        return self.events.job_states().get(self.result.jobs["explore"]) in TERMINAL

    def _report_written(self) -> bool:
        explore = self.result.jobs["explore"]
        return any(
            e["type"] == "report.generated" and e.get("subject") == explore for e in self.events.records
        )

    def _wait_for_trigger(self, trigger: Callable[[], bool], timeout: float = 180.0) -> bool:
        """Poll until ``trigger`` (True) or until the exploration ended without it (False). A trigger
        seen only after the exploration ended is too late: nothing would be left to recover."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.poll()
            if self._explore_ended():
                return False
            if trigger():
                return True
            time.sleep(0.001)
        return False

    def _arm_random(self, spec: KillSlot) -> dict[str, Any] | None:
        explore = self.result.jobs["explore"]
        if not self._wait_for_trigger(
            lambda: any(
                r.get("job_id") == explore and ":r3:" in str(r.get("idem") or "")
                for _, r in self.trace.requests("llm")
            )
        ):
            return None
        delay = round(self.rng.uniform(0.0, 1.5), 3)
        time.sleep(delay)
        self.poll()
        if self._explore_ended():
            return None  # the exploration finished during the delay
        return {"offset_s": delay}

    def _arm_report(self, spec: KillSlot) -> dict[str, Any] | None:
        """The report step (no model call) takes about 20 ms in demo mode: kill a few ms after the
        ``reporting`` progress event, and only while ``report.generated`` is not written yet."""
        explore = self.result.jobs["explore"]
        if not self._wait_for_trigger(
            lambda: any(p.get("phase") == "reporting" for p in self.events.phases(explore))
        ):
            return None
        delay = round(self.rng.uniform(0.0, 0.006), 4)
        time.sleep(delay)
        self.events.poll()
        if self._report_written():
            return None  # too late: the report was written before the kill
        return {"offset_s": delay}

    def _landed(
        self, spec: KillSlot, armed: dict[str, Any], in_flight: list[dict[str, Any]], states: dict[str, str]
    ) -> tuple[bool, str]:
        """Did the kill hit the phase its slot aims at? Judged from what the dead process left behind."""
        explore = self.result.jobs.get("explore", "")
        if spec.phase in ("llm", "literature"):
            rid = (armed.get("request") or {}).get("id")
            hit = rid is not None and any(r["id"] == rid for r in in_flight)
            return hit, f"the aimed request was {'in flight' if hit else 'already answered'}"
        if spec.phase == "report":
            reporting = any(p.get("phase") == "reporting" for p in self.events.phases(explore))
            written = self._report_written()
            return reporting and not written, f"reporting started: {reporting}, report written: {written}"
        state = states.get(explore)
        wanted = "waiting_input" if spec.phase == "waiting" else "running"
        return state == wanted, f"exploration {state}"

    def _kill_and_recover(self, spec: KillSlot, armed: dict[str, Any]) -> None:
        """SIGKILL, restart at once, and wait until the server has recovered: DBOS dispatched every
        workflow that was live at the kill again (its ``recovery_attempts`` went up), a job that was
        running made progress (a model / literature request of the new process or a new event), and
        a job that waited for an answer is ``waiting_input`` again with its question open. All times
        are measured from the SIGKILL."""
        pid = self.server.pid
        t_kill = time.monotonic()
        killed_at = self.server.kill()
        self.poll()  # the process is dead: the trace and the event log are final for it
        in_flight = self.trace.unfinished(pid)
        states = self.events.job_states()
        n_events = len(self.events.records)
        workflows = dbos_workflows(self.result.home)
        if workflows is None:
            raise DrillError(
                f"[{self.name}] cannot read the DBOS database after kill {len(self.result.kills) + 1}"
            )
        live = {wid: w["dispatches"] for wid, w in workflows.items() if w["status"] in DBOS_LIVE}
        landed, landed_detail = self._landed(spec, armed, in_flight, states)
        record: dict[str, Any] = {
            "n": len(self.result.kills) + 1,
            "slot": spec.key,
            "phase": spec.phase,
            "stage": spec.stage,
            "description": spec.description,
            "seeded": {k: v for k, v in armed.items() if k != "request"},
            "killed_at": round(killed_at, 4),
            "landed": {"in_phase": landed, "detail": landed_detail, "live_workflows": len(live)},
            "in_flight": {
                "llm": [
                    {"prompt": r.get("prompt"), "job_id": r.get("job_id"), "id": r["id"]}
                    for r in in_flight
                    if r["kind"] == "llm"
                ],
                "literature": sum(1 for r in in_flight if r["kind"] == "literature"),
            },
            "jobs_at_kill": {jid: st for jid, st in states.items()},
            "phase_at_kill": {
                jid: (self.events.phases(jid) or [{}])[-1].get("phase")
                for jid, st in states.items()
                if st not in TERMINAL
            },
            "workflows_at_kill": {short_wf(w): v for w, v in workflows.items()},
            "events_at_kill": n_events,
        }
        if armed.get("request"):
            record["aimed_at"] = {
                "kind": armed["request"].get("kind"),
                "prompt": armed["request"].get("prompt"),
                "job_id": armed["request"].get("job_id"),
            }
        # --- restart and measure ---------------------------------------------------------------------
        self.server.start()
        up = time.monotonic()
        new_pid = self.server.pid
        running = [jid for jid, st in states.items() if st in ("pending", "running")]
        waiting = [jid for jid, st in states.items() if st == "waiting_input"]
        marks: dict[str, float] = {}
        after: dict[str, int] = {}
        progress_signal = None

        def recovered() -> bool:
            nonlocal progress_signal
            if "dispatched" not in marks:
                now = dbos_workflows(self.result.home)
                if now is not None and all(
                    wid in now and now[wid]["dispatches"] > n for wid, n in live.items()
                ):
                    marks["dispatched"] = time.monotonic()
                    after.update({wid: now[wid]["dispatches"] for wid in live})
            if running and "progress" not in marks:
                if any(r.get("pid") == new_pid for r in self.trace.records[-50:]):
                    progress_signal = "provider_or_literature_request"
                elif len(self.events.records) > n_events:
                    progress_signal = "new_event"
                if progress_signal:
                    marks["progress"] = time.monotonic()
            if waiting and "question" not in marks and "dispatched" in marks:
                if all(
                    self.server.call("GET", f"/workspaces/{self.result.ws_id}/jobs/{j}")["state"]
                    == "waiting_input"
                    for j in waiting
                ) and bool(self.open_scope_questions()):
                    marks["question"] = time.monotonic()
            return (
                "dispatched" in marks
                and (not running or "progress" in marks)
                and (not waiting or "question" in marks)
            )

        self.wait(recovered, 120, f"recovery after kill {record['n']}", interval=0.01)

        def since_kill(t: float | None) -> float | None:
            return None if t is None else round(t - t_kill, 3)

        record["recovery"] = {
            "server_up_s": since_kill(up),
            "dispatched_s": since_kill(marks.get("dispatched")),
            "progress_s": since_kill(marks.get("progress")),
            "question_s": since_kill(marks.get("question")),
            "recovered_s": since_kill(max(marks.values())),
            "signal": progress_signal
            or ("waiting_job_and_open_question" if waiting else "nothing_to_resume"),
            "dispatches": {short_wf(w): [live[w], after.get(w)] for w in live},
        }
        self.result.kills.append(record)
        flight = ", ".join(
            [f"llm {x['prompt']}" for x in record["in_flight"]["llm"]]
            + (
                [f"{record['in_flight']['literature']} literature"]
                if record["in_flight"]["literature"]
                else []
            )
        )
        self.log(
            f"  kill {record['n']:2d} [{spec.key} {spec.phase:10s}] in flight: {flight or 'nothing'}; "
            f"recovered in {record['recovery']['recovered_s']:.2f} s ({record['recovery']['signal']})"
            + ("" if landed else f"; NOT in its phase: {landed_detail}")
        )

    # --- scenario -----------------------------------------------------------------------------------
    def run(self) -> RunResult:
        res = self.result
        started = time.monotonic()
        srv = self.server
        srv.start()
        try:
            r = srv.call(
                "POST",
                "/workspaces",
                ok=(200, 201),
                json={"path": str(res.workspace), "init": True, "name": f"drill {self.name}"},
            )
            res.ws_id = ws = r["id"]
            self.log(f"[{self.name}] workspace {res.workspace}")

            # 1. direction -> analyze job
            d = srv.call("GET", f"/workspaces/{ws}/direction")
            d = srv.call(
                "PUT",
                f"/workspaces/{ws}/direction",
                json={"text": DIRECTION, "revision": d.get("revision", 0)},
            )
            res.jobs["analyze"] = d["analyze_job_id"]
            self.slot("A")
            self.wait_job("analyze", {"completed"} | TERMINAL, 60)

            # 2. exploration: scan, then the blocking scope question
            r = srv.call(
                "POST",
                f"/workspaces/{ws}/jobs",
                ok=(202,),
                json={"kind": "explore", "params": EXPLORE_PARAMS},
            )
            res.jobs["explore"] = r["id"]
            self.slot("B")
            self.slot("C")
            self.wait_job("explore", {"waiting_input"} | TERMINAL, 120)
            scope = self.open_scope_questions()
            if len(scope) != 1:
                raise DrillError(f"expected one blocking question, got {scope}")
            res.question = {
                "id": scope[0]["id"],
                "category": scope[0].get("category"),
                "options": scope[0]["options"],
            }
            self.slot("D")
            self._check_question(
                "after the waiting-phase kill" if "D" in self.plan else "before the verify job"
            )

            # 3. a verify job while the exploration waits
            p = srv.call("POST", f"/workspaces/{ws}/points", ok=(201,), json=USER_POINT)
            r = srv.call("POST", f"/workspaces/{ws}/points:verify", ok=(202,), json={"ids": [p["id"]]})
            res.jobs["verify"] = r["id"]
            self.slot("E")
            self.wait_job("verify", TERMINAL, 120)
            self._check_question("after the verify job" + (" and its kill" if "E" in self.plan else ""))

            # 4. answer; the exploration continues
            answered_at = time.monotonic()
            n_events = len(self.events.records)
            srv.call(
                "POST",
                f"/workspaces/{ws}/questions/{res.question['id']}/answer",
                json={"answer": res.question["options"][0], "option_index": 0},
            )
            explore = res.jobs["explore"]
            self.wait(
                lambda: any(
                    e["type"] == "job.state_changed"
                    and (e.get("data") or {}).get("to") == "running"
                    and e.get("subject") == explore
                    for e in self.events.records[n_events:]
                ),
                60,
                "the exploration to resume after the answer",
            )
            res.answer_resume_s = round(time.monotonic() - answered_at, 3)
            for key in ("F", "G", "H", "I", "J"):
                self.slot(key)
            for role in ("analyze", "explore", "verify"):
                res.job_views[role] = self.wait_job(role, TERMINAL, 240)
            res.report_chars = len(srv.call("GET", f"/workspaces/{ws}/jobs/{explore}/report"))
            res.question_checks.append(
                {
                    "when": "at the end",
                    "question": srv.call("GET", f"/workspaces/{ws}/questions/{res.question['id']}")["status"],
                    "blocking_questions": len(
                        [
                            q
                            for q in srv.call("GET", f"/workspaces/{ws}/questions", params={"status": "all"})[
                                "items"
                            ]
                            if q.get("blocking")
                        ]
                    ),
                }
            )
            res.budget_api = srv.call("GET", f"/workspaces/{ws}/budget")
        finally:
            srv.stop()
        time.sleep(0.5)  # let a snapshot commit started at the end finish
        self.poll()
        res.events = list(self.events.records)
        res.trace = list(self.trace.records)
        for k in res.kills:  # what the recovered server wrote first
            k["resumed_with"] = [e["type"] for e in res.events[k["events_at_kill"] : k["events_at_kill"] + 3]]
        res.steps = {
            role: recorded_steps(res.home, view.get("workflow_id") or "")
            for role, view in res.job_views.items()
        }
        res.dbos = {short_wf(w): v for w, v in (dbos_workflows(res.home) or {}).items()}
        res.git = git_health(res.workspace)
        res.duration_s = round(time.monotonic() - started, 2)
        return res

    def _check_question(self, when: str) -> None:
        """The scope question is the only open blocking question (same id, none asked again) and the
        exploration's DBOS workflow is live (waiting in it, not only ``waiting_input`` in the log)."""
        res = self.result
        q = self.server.call("GET", f"/workspaces/{res.ws_id}/questions/{res.question['id']}")
        open_ids = [x["id"] for x in self.open_scope_questions()]
        explore = self.job("explore")
        workflow = (dbos_workflows(res.home) or {}).get(str(explore.get("workflow_id") or ""), {})
        res.question_checks.append(
            {
                "when": when,
                "question": q["status"],
                "open_blocking": open_ids,
                "same_id": open_ids == [res.question["id"]],
                "blocking": bool(q.get("blocking")),
                "explore_state": explore["state"],
                "explore_workflow": workflow.get("status"),
            }
        )


# ================================================================================================
# evidence
# ================================================================================================


def short_wf(workflow_id: str) -> str:
    """``<workspace id>:J0002:1`` -> ``J0002:1``."""
    return workflow_id.split(":", 1)[-1]


def dbos_workflows(home: Path) -> dict[str, dict[str, Any]] | None:
    """Workflow id -> ``{"status", "dispatches"}`` from the DBOS system database (read-only, safe while
    the server runs; ``None`` when it cannot be read right now). ``dispatches`` is DBOS's
    ``recovery_attempts``: 1 at the start, +1 every time a recovered workflow is dispatched again."""
    path = home / "durable.sqlite"
    if not path.exists():
        return {}
    try:
        con = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=2.0)
        try:
            rows = con.execute(
                "SELECT workflow_uuid, status, recovery_attempts FROM workflow_status"
            ).fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        return None
    return {str(wid): {"status": str(st), "dispatches": int(n or 0)} for wid, st, n in rows}


def recorded_steps(home: Path, workflow_id: str) -> list[str]:
    """Names of the recorded DBOS steps of a workflow (read without launching DBOS)."""
    if not workflow_id:
        return []
    from dbos import DBOSClient

    client = DBOSClient(system_database_url=f"sqlite:///{home / 'durable.sqlite'}")
    try:
        return [s["function_name"] for s in client.list_workflow_steps(workflow_id)]
    finally:
        client.destroy()


def git_health(root: Path) -> dict[str, Any]:
    if not (root / ".git").is_dir() or shutil.which("git") is None:
        return {"repo": False}
    out = subprocess.run(
        ["git", "-C", str(root), "rev-list", "--count", "HEAD"], capture_output=True, text=True, check=False
    )
    status = subprocess.run(
        ["git", "-C", str(root), "status", "--porcelain"], capture_output=True, text=True, check=False
    )
    return {
        "repo": True,
        "commits": int(out.stdout.strip() or 0) if out.returncode == 0 else None,
        "index_lock": (root / ".git" / "index.lock").exists(),
        "status_ok": status.returncode == 0,
    }


def charges(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [e for e in events if e["type"] == "budget.charged"]


def call_key(e: dict[str, Any]) -> str:
    """The model call a ledger entry belongs to: its idem without the ``#attempt<n>`` suffix that
    ``MeteredRuntime`` gives the extra executions of one call."""
    return str(e.get("idem") or e["id"]).split("#attempt", 1)[0]


def crash_entries(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Ledger entries for extra provider requests caused by crashes: per call, every entry but the
    last execution (interrupted executions and executions whose step was not recorded)."""
    by_call: dict[str, list[dict[str, Any]]] = {}
    for e in charges(events):
        by_call.setdefault(call_key(e), []).append(e)
    extra: list[dict[str, Any]] = []
    for entries in by_call.values():
        entries.sort(key=lambda e: int((e.get("data") or {}).get("attempt") or 0))
        extra.extend(entries[:-1])
    return extra


def effects(events: list[dict[str, Any]]) -> Counter[str]:
    """Event types written by the scenario; ``budget.charged`` counts model calls (one per call key),
    so a crash-free run and a crashed run compare equal."""
    counts = Counter(
        e["type"] for e in events if e["type"] not in ("workspace.initialized", "budget.charged")
    )
    calls = {call_key(e) for e in charges(events)}
    if calls:
        counts["budget.charged"] = len(calls)
    return counts


def point_titles(events: list[dict[str, Any]]) -> list[str]:
    return sorted(
        str(((e.get("data") or {}).get("point") or {}).get("title"))
        for e in events
        if e["type"] == "point.created"
    )


def budget_numbers(res: RunResult) -> dict[str, Any]:
    ledger = charges(res.events)
    ledger_usd = sum(float((e["data"] or {}).get("cost_usd") or 0.0) for e in ledger)
    requests = [r for r in res.trace if r.get("kind") == "llm" and r.get("phase") == "request"]
    finished = {r["id"] for r in res.trace if r.get("phase") == "response"}
    bill_usd = sum(float(r.get("cost_usd") or 0.0) for r in requests)
    delivered = [r for r in requests if r["id"] in finished]
    delivered_usd = sum(float(r.get("cost_usd") or 0.0) for r in delivered)
    traced = {str((e["data"] or {}).get("trace_id")) for e in ledger}
    unbilled = [r for r in requests if r["id"] not in traced]
    extra = crash_entries(res.events)
    interrupted = [e for e in ledger if (e.get("data") or {}).get("interrupted")]
    # per model call (charge key): executions the provider billed vs ledger entries
    billed_calls = Counter(f"{IDEM_PREFIX}{r.get('idem')}:{r.get('role')}:{r.get('model')}" for r in requests)
    charged_calls = Counter(call_key(e) for e in ledger)
    per_call = {
        k: (billed_calls.get(k, 0), charged_calls.get(k, 0))
        for k in sorted(set(billed_calls) | set(charged_calls))
        if billed_calls.get(k, 0) != charged_calls.get(k, 0)
    }
    # per request: a returned execution's entry names its bill line (trace id), at most once
    own = Counter(
        str((e["data"] or {}).get("trace_id")) for e in ledger if not (e.get("data") or {}).get("interrupted")
    )
    bill_ids = {r["id"] for r in requests}
    return {
        "currency": "USD",
        "ledger_calls": len(ledger),
        "ledger_usd": round(ledger_usd, 6),
        "ledger_crash_entries": len(extra),
        "ledger_crash_usd": round(sum(float((e["data"] or {}).get("cost_usd") or 0.0) for e in extra), 6),
        "ledger_interrupted_entries": len(interrupted),
        "ledger_reexecuted_entries": len(extra) - len(interrupted),
        "bill_requests": len(requests),
        "bill_usd": round(bill_usd, 6),
        "delivered_requests": len(delivered),
        "delivered_usd": round(delivered_usd, 6),
        "requests_without_own_ledger_entry": {
            "response_lost": sum(1 for r in unbilled if r["id"] not in finished),
            "response_delivered": sum(1 for r in unbilled if r["id"] in finished),
        },
        "calls": len(billed_calls),
        "calls_with_different_counts": per_call,
        "entries_not_in_bill": sum(c for t, c in own.items() if t not in bill_ids),
        "bill_lines_charged_twice": sum(c - 1 for c in own.values() if c > 1),
        "error_vs_bill": round(abs(bill_usd - ledger_usd) / bill_usd, 6) if bill_usd else 0.0,
        "error_vs_delivered_usage": round(abs(delivered_usd - ledger_usd) / delivered_usd, 6)
        if delivered_usd
        else 0.0,
        "budget_api_spent_usd": res.budget_api.get("spent_usd"),
    }


@dataclass
class Check:
    name: str
    passed: bool
    detail: str


def evaluate(
    drill: RunResult, baseline: RunResult | None, kills_planned: int
) -> tuple[list[Check], dict[str, Any]]:
    checks: list[Check] = []

    def add(name: str, passed: bool, detail: str) -> None:
        checks.append(Check(name, bool(passed), detail))

    kills = drill.kills
    add(
        "kills",
        len(kills) == kills_planned and not drill.missed,
        f"{len(kills)} of {kills_planned} planned kills executed; slots whose phase was not caught: "
        f"{[m['slot'] for m in drill.missed] or 'none'}",
    )
    states = {role: v.get("state") for role, v in drill.job_views.items()}
    add("jobs_completed", all(s == "completed" for s in states.values()) and len(states) == 3, f"{states}")
    explore = drill.job_views.get("explore", {})
    add(
        "explore_recovered_in_place",
        explore.get("resumes") == 0
        and str(explore.get("workflow_id", "")).endswith(":1")
        and explore.get("rounds_completed") == EXPLORE_PARAMS["max_rounds"],
        f"resumes={explore.get('resumes')}, workflow={explore.get('workflow_id')}, "
        f"rounds={explore.get('rounds_completed')}",
    )
    off = [
        f"{k['n']} ({k['slot']}): {k['landed']['detail']}, {k['landed']['live_workflows']} live workflow(s)"
        for k in kills
        if not (k["landed"]["in_phase"] and k["landed"]["live_workflows"] > 0)
    ]
    add(
        "kills_landed",
        bool(kills) and not off,
        "every kill hit its phase with a workflow to recover" if not off else f"off target: {off}",
    )
    times = [k["recovery"]["recovered_s"] for k in kills]
    add(
        "recovery_time",
        bool(times) and max(times) < RECOVERY_LIMIT_S,
        f"max {max(times) if times else 0:.2f} s from the SIGKILL (re-dispatch by DBOS + progress), "
        f"limit {RECOVERY_LIMIT_S:.0f} s",
    )
    # every kill of a live workflow made DBOS dispatch it exactly once more: no recovery was skipped,
    # none ran twice
    live_kills: Counter[str] = Counter(w for k in kills for w in k["recovery"]["dispatches"])
    wrong = {
        w: (v["dispatches"], 1 + live_kills.get(w, 0))
        for w, v in drill.dbos.items()
        if v["dispatches"] != 1 + live_kills.get(w, 0)
    }
    add(
        "dbos_dispatches",
        bool(drill.dbos) and not wrong,
        f"{ {w: v['dispatches'] for w, v in drill.dbos.items()} } = 1 + kills while live"
        if not wrong
        else f"(dispatches, expected): {wrong}",
    )
    events = drill.events
    seqs = [e["seq"] for e in events]
    add("events_contiguous", seqs == list(range(1, len(events) + 1)), f"{len(events)} events")
    idems = Counter(e["idem"] for e in events if e.get("idem"))
    dup = {k: v for k, v in idems.items() if v > 1}
    add("idem_unique", not dup, f"{len(idems)} keys, duplicates: {dup or 'none'}")
    titles = point_titles(events)
    add("points_unique", len(set(titles)) == len(titles) and titles, f"{len(titles)} points")
    qc = drill.question_checks
    survived = [c for c in qc if "same_id" in c]
    add(
        "question_survives_restart",
        bool(survived)
        and all(
            c["question"] == "open"
            and c["same_id"]
            and c["blocking"]
            and c["explore_state"] == "waiting_input"
            and c["explore_workflow"] == "PENDING"
            for c in survived
        )
        and qc[-1]["question"] == "answered"
        and qc[-1]["blocking_questions"] == 1
        and states.get("explore") == "completed",
        "; ".join(
            f"{c['when']}: {c['question']}"
            + (
                f" (open blocking: {c['open_blocking']}), exploration {c['explore_state']}, "
                f"workflow {c['explore_workflow']}"
                if "explore_state" in c
                else ""
            )
            for c in qc
        ),
    )
    money = budget_numbers(drill)
    add(
        "ledger_vs_provider_bill",
        money["bill_usd"] > 0 and money["error_vs_bill"] < BILL_ERROR_LIMIT,
        f"ledger {money['ledger_usd']:.6f} USD vs bill {money['bill_usd']:.6f} USD: "
        f"error {money['error_vs_bill'] * 100:.3f} % (limit {BILL_ERROR_LIMIT * 100:.0f} %)",
    )
    add(
        "ledger_matches_bill_per_call",
        money["bill_requests"] > 0
        and not money["calls_with_different_counts"]
        and money["entries_not_in_bill"] == 0
        and money["bill_lines_charged_twice"] == 0
        and sum(money["requests_without_own_ledger_entry"].values()) == money["ledger_interrupted_entries"],
        f"{money['calls']} calls; executions billed != charged: {money['calls_with_different_counts'] or 'none'}; "
        f"entries without a bill line: {money['entries_not_in_bill']}; bill lines charged twice: "
        f"{money['bill_lines_charged_twice']}; requests without an entry of their own "
        f"{sum(money['requests_without_own_ledger_entry'].values())} = interrupted entries "
        f"{money['ledger_interrupted_entries']}",
    )
    api = money["budget_api_spent_usd"]
    add(
        "budget_api_matches_ledger",
        api is not None and abs(float(api) - money["ledger_usd"]) < 1e-5,
        f"API spent_usd {api} vs ledger {money['ledger_usd']}",
    )
    add(
        "git_snapshots_healthy",
        not drill.git.get("repo") or (not drill.git.get("index_lock") and drill.git.get("status_ok")),
        f"{drill.git}",
    )
    comparison: dict[str, Any] = {}
    if baseline is not None:
        base_money = budget_numbers(baseline)
        eff, base_eff = effects(events), effects(baseline.events)
        diff = {
            k: (eff.get(k, 0), base_eff.get(k, 0))
            for k in sorted(set(eff) | set(base_eff))
            if eff.get(k, 0) != base_eff.get(k, 0)
        }
        add("effects_match_baseline", not diff, f"differences (drill, baseline): {diff or 'none'}")
        add(
            "points_match_baseline",
            titles == point_titles(baseline.events),
            f"{len(titles)} vs {len(point_titles(baseline.events))}",
        )
        step_problems: list[str] = []
        for role, steps in drill.steps.items():
            named = [n for n in steps if not n.startswith("DBOS.")]
            base_named = [n for n in baseline.steps.get(role, []) if not n.startswith("DBOS.")]
            repeated = {n: c for n, c in Counter(named).items() if c > 1 and n not in REPEATED_STEPS}
            if repeated:
                step_problems.append(f"{role}: recorded twice {repeated}")
            if named != base_named:
                step_problems.append(f"{role}: {len(named)} steps vs baseline {len(base_named)}")
        add(
            "steps_match_baseline",
            not step_problems,
            "; ".join(step_problems) or "same steps, none recorded twice",
        )
        add(
            "baseline_ledger_equals_bill",
            base_money["error_vs_bill"] == 0.0 and base_money["ledger_calls"] == base_money["bill_requests"],
            f"baseline: {base_money['ledger_calls']} charges / {base_money['bill_requests']} requests, "
            f"{base_money['ledger_usd']:.6f} vs {base_money['bill_usd']:.6f} USD",
        )
        comparison = {"baseline_budget": base_money, "baseline_duration_s": baseline.duration_s}
    return checks, {"budget": money, **comparison}


# ================================================================================================
# report
# ================================================================================================


def versions() -> dict[str, Any]:
    out: dict[str, Any] = {"python": platform.python_version(), "platform": platform.platform()}
    try:
        from importlib.metadata import version

        out["orange_server"] = version("orange-server")
        out["dbos"] = version("dbos")
    except Exception:  # pragma: no cover - metadata missing in odd installs
        pass
    git = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "rev-parse", "--short", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    if git.returncode == 0:
        out["commit"] = git.stdout.strip()
    return out


def render_markdown(report: dict[str, Any]) -> str:
    cfg = report["config"]
    money = report["evidence"]["budget"]
    lines = [
        "# M0 P0-2 crash drill",
        "",
        f"* Result: **{'PASSED' if report['passed'] else 'FAILED'}** "
        f"({sum(c['passed'] for c in report['checks'])}/{len(report['checks'])} checks)",
        f"* Seed {cfg['seed']}, {cfg['kills']} planned kills (slots {', '.join(cfg['slots'])}), "
        f"model latency {cfg['latency_s']} s, literature latency {cfg['literature_latency_s']} s",
        f"* Drill run {report['drill']['duration_s']} s"
        + (f", crash-free baseline {report['baseline']['duration_s']} s" if report.get("baseline") else ""),
        f"* Workspace path: `{report['drill']['workspace']}`",
        f"* Versions: {', '.join(f'{k} {v}' for k, v in report['versions'].items())}",
        "",
        "## Kills",
        "",
        "Times in seconds from the SIGKILL: server up (`server.json` names the new process), DBOS dispatched",
        "every workflow live at the kill again, first request / event of the new process (running jobs),",
        "waiting job and its question back (waiting jobs); recovered = the latest of these.",
        "",
        "| # | slot | phase | aimed at | in its phase | in flight at the kill | jobs at the kill | up | dispatched | "
        "progress | recovered | signal |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for k in report["drill"]["kills"]:
        flight = [f"llm `{x['prompt']}`" for x in k["in_flight"]["llm"]]
        if k["in_flight"]["literature"]:
            flight.append(f"{k['in_flight']['literature']} literature search(es)")
        aimed = k.get("aimed_at") or {}
        jobs = (
            ", ".join(
                f"{j} {s}" + (f" ({k['phase_at_kill'].get(j)})" if k["phase_at_kill"].get(j) else "")
                for j, s in k["jobs_at_kill"].items()
                if s not in TERMINAL
            )
            or "none active"
        )
        rec = k["recovery"]

        def sec(v: float | None) -> str:
            return "-" if v is None else f"{v:.2f}"

        lines.append(
            f"| {k['n']} | {k['slot']} | {k['phase']} | {aimed.get('prompt') or aimed.get('kind') or k['stage']} | "
            f"{'yes' if k['landed']['in_phase'] else '**no**'} | {'; '.join(flight) or 'nothing'} | {jobs} | "
            f"{sec(rec['server_up_s'])} | {sec(rec['dispatched_s'])} | {sec(rec['progress_s'])} | "
            f"{sec(rec['recovered_s'])} | {rec['signal']} |"
        )
    times = [k["recovery"]["recovered_s"] for k in report["drill"]["kills"]]
    if times:
        lines += [
            "",
            f"Recovery (SIGKILL -> recovered): max {max(times):.2f} s, mean {sum(times) / len(times):.2f} s.",
        ]
    if report["drill"]["answer_resume_s"] is not None:
        lines.append(f"Answer -> exploration running again: {report['drill']['answer_resume_s']:.2f} s.")
    lines += ["", "## Checks", "", "| check | result | detail |", "|---|---|---|"]
    for c in report["checks"]:
        lines.append(
            f"| {c['name']} | {'pass' if c['passed'] else '**FAIL**'} | {c['detail'].replace('|', '/')} |"
        )
    lines += [
        "",
        "## Budget ledger vs provider bill",
        "",
        "The provider bill is the demo provider's own usage records (one line per model request, billed on",
        "receipt with the usage and price the runtime reports), not a real invoice.",
        "",
        "| | requests / entries | USD |",
        "|---|---|---|",
        f"| provider bill (every request received) | {money['bill_requests']} | {money['bill_usd']:.6f} |",
        f"| delivered usage (responses that reached Orange) | {money['delivered_requests']} | {money['delivered_usd']:.6f} |",
        f"| ledger (`budget.charged`) | {money['ledger_calls']} | {money['ledger_usd']:.6f} |",
        f"| of which crash entries ({money['ledger_interrupted_entries']} interrupted, "
        f"{money['ledger_reexecuted_entries']} re-executed) | {money['ledger_crash_entries']} | "
        f"{money['ledger_crash_usd']:.6f} |",
        f"| budget API `spent_usd` | | {money['budget_api_spent_usd']} |",
        "",
        f"Error vs bill: {money['error_vs_bill'] * 100:.3f} %; vs delivered usage: "
        f"{money['error_vs_delivered_usage'] * 100:.3f} %. Requests without a ledger entry of their own: "
        f"{money['requests_without_own_ledger_entry']}.",
        f"Per model call ({money['calls']} calls): calls whose billed executions differ from their ledger "
        f"entries: {len(money['calls_with_different_counts'])}; ledger entries naming no bill line: "
        f"{money['entries_not_in_bill']}; bill lines charged twice: {money['bill_lines_charged_twice']}.",
    ]
    base = report["evidence"].get("baseline_budget")
    if base:
        lines.append(
            f"Crash-free baseline: {base['ledger_calls']} charges, {base['ledger_usd']:.6f} USD; bill "
            f"{base['bill_requests']} requests, {base['bill_usd']:.6f} USD."
        )
    if report["drill"]["missed"]:
        lines += ["", "## Slots without a kill", ""] + [
            f"* {m['slot']}: {m['description']}" for m in report["drill"]["missed"]
        ]
    return "\n".join(lines) + "\n"


def run_dict(res: RunResult) -> dict[str, Any]:
    return {
        "workspace": str(res.workspace),
        "duration_s": res.duration_s,
        "jobs": {
            role: {k: v.get(k) for k in ("id", "state", "resumes", "workflow_id", "rounds_completed")}
            for role, v in res.job_views.items()
        },
        "kills": res.kills,
        "missed": res.missed,
        "question": res.question,
        "question_checks": res.question_checks,
        "answer_resume_s": res.answer_resume_s,
        "events": len(res.events),
        "dbos_workflows": res.dbos,
        "report_chars": res.report_chars,
        "git": res.git,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--kills", type=int, default=10, help="number of kills (1..10, default 10)")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--latency", type=float, default=DEFAULT_LATENCY_S, help="demo model latency (s)")
    parser.add_argument("--literature-latency", type=float, default=DEFAULT_LITERATURE_LATENCY_S)
    parser.add_argument("--work-dir", type=Path, default=None, help="default: a new temporary folder")
    parser.add_argument("--out", type=Path, default=None, help="report folder (default: <work-dir>/report)")
    parser.add_argument("--no-baseline", action="store_true", help="skip the crash-free comparison run")
    parser.add_argument("--keep", action="store_true", help="keep the work folder (homes, workspaces, logs)")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)
    if not 1 <= args.kills <= len(KILL_SLOTS):
        parser.error(f"--kills must be 1..{len(KILL_SLOTS)}")
    if not hasattr(signal, "SIGKILL"):
        parser.error("this drill needs POSIX signals (macOS / Linux / WSL2)")

    def log(msg: str) -> None:
        if not args.quiet:
            print(msg, flush=True)

    work = args.work_dir or Path(tempfile.mkdtemp(prefix="orange-crash-drill-"))
    work.mkdir(parents=True, exist_ok=True)
    out = args.out or (work / "report")
    out.mkdir(parents=True, exist_ok=True)
    slots = [k for k in KILL_SLOTS if k in PRIORITY[: args.kills]]
    common = {
        "seed": args.seed,
        "latency_s": args.latency,
        "literature_latency_s": args.literature_latency,
        "log": log,
    }
    log(f"M0 crash drill: {args.kills} kills (slots {', '.join(slots)}), seed {args.seed}, work dir {work}")
    try:
        drill = Drill("drill", work / "drill", plan=slots, **common).run()
        baseline = None
        if not args.no_baseline:
            log("crash-free baseline run")
            baseline = Drill("baseline", work / "baseline", plan=[], **common).run()
    except (DrillError, RuntimeError) as exc:
        log(f"drill aborted: {exc}")
        (out / "m0-crash-drill.json").write_text(
            json.dumps({"passed": False, "aborted": str(exc), "work_dir": str(work)}, indent=2),
            encoding="utf-8",
        )
        return 1
    checks, evidence = evaluate(drill, baseline, len(slots))
    report = {
        "passed": all(c.passed for c in checks),
        "config": {
            "seed": args.seed,
            "kills": len(slots),
            "slots": slots,
            "latency_s": args.latency,
            "literature_latency_s": args.literature_latency,
            "recovery_limit_s": RECOVERY_LIMIT_S,
            "bill_error_limit": BILL_ERROR_LIMIT,
            "explore_params": EXPLORE_PARAMS,
        },
        "versions": versions(),
        "checks": [c.__dict__ for c in checks],
        "evidence": evidence,
        "drill": run_dict(drill),
        "baseline": run_dict(baseline) if baseline is not None else None,
    }
    (out / "m0-crash-drill.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    (out / "m0-crash-drill.md").write_text(render_markdown(report), encoding="utf-8")
    for c in checks:
        log(f"  {'PASS' if c.passed else 'FAIL'}  {c.name}: {c.detail}")
    log(f"{'PASSED' if report['passed'] else 'FAILED'}; report: {out / 'm0-crash-drill.md'}")
    if not args.keep and args.work_dir is None:
        for sub in ("drill", "baseline"):
            shutil.rmtree(work / sub, ignore_errors=True)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
