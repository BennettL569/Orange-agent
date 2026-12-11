#!/usr/bin/env python3
"""Nightly real-model smoke test of plan §5.14 (测试分层 item 4): "初始化 → 输入方向 → 验证 1 个研究点".

Stdlib only. Drives the installed Orange CLI through one cheap end-to-end flow in a fresh temporary
workspace and records what happened. The caller sets ``ORANGE_HOME`` and ``ORANGE_SECRETS_BACKEND``
(memory); this driver sets ``ORANGE_LOCALE=en`` and, for ``--runtime demo``, ``ORANGE_RUNTIME=demo``.

    python3 .github/scripts/nightly_smoke.py run --out DIR [--runtime real|demo] [--orange CMD]
        [--step-timeout S] [--verify-timeout S]
    python3 .github/scripts/nightly_smoke.py --self-test

Steps (each timed and recorded): init; set a fixed well-specified direction and wait for its analysis
job (a clarifier question is recorded, not a failure); add one fixed point (``--no-draft``); verify it
at ``--depth quick`` and follow the job; read the point back (it must be in a terminal verified-family
status and carry scores); read the budget report. Finally it cancels jobs still waiting for input and
stops the server. It fails (exit 1) on a non-zero command, a wait timeout, a failed job, a non-terminal
point, or — under ``--runtime real`` — no recorded LLM usage or a demo model (a silent demo fallback).

Writes ``DIR/smoke.json`` and appends a Markdown table to ``$GITHUB_STEP_SUMMARY`` when set. It never
prints environment variables or the model configuration, and never writes the workspace into DIR.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

#: A fixed, well-specified direction: domain, problem, method, data, metric and compute are all stated,
#: so the clarifier need not ask (the demo handler's checklist needles are all present too).
DIRECTION = (
    "Retrieval-augmented generation for scientific question answering. "
    "Problem: a 7B open-weight model answers scientific questions with factual errors when it lacks "
    "domain context. Method: retrieve passages from a scientific corpus with a fine-tuned dense "
    "retriever and condition the 7B model on them. Data: the PubMedQA and SciQ benchmarks. "
    "Metric: answer accuracy (exact match). Compute: one 24GB GPU."
)
IDEA = (
    "Test whether retrieval-augmented generation with a fine-tuned dense retriever reduces factual "
    "errors of a 7B open model on scientific question answering (PubMedQA, SciQ), measured by "
    "exact-match accuracy over 3 seeds on one GPU."
)
POINT_TITLE = "Retrieval-augmented generation reduces factual errors in 7B scientific QA"
POINT_HYPOTHESIS = (
    "Conditioning a 7B open model on retrieved scientific passages raises PubMedQA exact-match "
    "accuracy by at least 5 points over the closed-book baseline; a smaller gain refutes it."
)
POINT_METHOD = (
    "Fine-tune a dense retriever on scientific abstracts, retrieve the top-5 passages per question, "
    "and fine-tune the 7B generator with the passages in context; compare against closed-book and "
    "BM25-retrieval baselines on PubMedQA and SciQ with 3 seeds."
)

#: Point statuses that carry a verification conclusion (orange_core.points.states.VERIFICATION_OUTCOMES
#: and the post-verification work statuses). Anything else is not a finished verification.
TERMINAL_POINT_STATUSES = frozenset(
    {"verified", "inconclusive", "below_bar", "rejected", "selected", "in_progress", "completed"}
)
ACTIVE_JOB_STATES = frozenset({"pending", "running"})
DEFAULT_STEP_TIMEOUT = 300.0
DEFAULT_VERIFY_TIMEOUT = 1500.0
POLL_SECONDS = 2.0

#: The repository root, resolved from this script's own location (.github/scripts/nightly_smoke.py).
REPO_ROOT = Path(__file__).resolve().parents[2]
#: The default CLI command. Each step runs with cwd set to a fresh temp workspace OUTSIDE the checkout,
#: so `uv run` must be pointed at the project explicitly (--project) or it finds no project and tries to
#: spawn `orange` from PATH (which fails). --orange overrides this.
DEFAULT_ORANGE_CMD = ["uv", "run", "--frozen", "--project", str(REPO_ROOT), "orange"]


@dataclass
class CmdResult:
    returncode: int
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False


#: A command runner: (full argv, timeout, cwd, env) -> CmdResult. Injected by --self-test.
Runner = Callable[..., CmdResult]


def subprocess_runner(args: list[str], *, timeout: float, cwd: Path, env: Mapping[str, str]) -> CmdResult:
    try:
        proc = subprocess.run(
            args, cwd=str(cwd), env=dict(env), capture_output=True, text=True, timeout=timeout
        )
    except subprocess.TimeoutExpired:
        return CmdResult(returncode=124, stderr="timed out", timed_out=True)
    except OSError as exc:
        return CmdResult(returncode=127, stderr=str(exc))
    return CmdResult(proc.returncode, proc.stdout, proc.stderr)


def _json_or_none(text: str) -> Any | None:
    try:
        return json.loads(text)
    except (ValueError, TypeError):
        return None


@dataclass
class Step:
    name: str
    ok: bool
    seconds: float
    detail: str = ""

    def to_json(self) -> dict[str, Any]:
        return {"name": self.name, "ok": self.ok, "seconds": self.seconds, "detail": self.detail}


@dataclass
class Smoke:
    runtime: str
    started: str
    finished: str = ""
    ok: bool = True
    steps: list[Step] = field(default_factory=list)
    point: dict[str, Any] = field(default_factory=dict)
    cost_usd: float | None = None
    llm_calls: int = 0

    def to_json(self) -> dict[str, Any]:
        return {
            "runtime": self.runtime,
            "started": self.started,
            "finished": self.finished,
            "ok": self.ok,
            "steps": [s.to_json() for s in self.steps],
            "point": self.point,
            "cost_usd": self.cost_usd,
            "llm_calls": self.llm_calls,
        }


class _Driver:
    def __init__(
        self,
        runner: Runner,
        prefix: list[str],
        env: dict[str, str],
        workspace: Path,
        *,
        runtime: str,
        step_timeout: float,
        verify_timeout: float,
    ) -> None:
        self.runner = runner
        self.prefix = prefix
        self.env = env
        self.workspace = workspace
        self.runtime = runtime
        self.step_timeout = step_timeout
        self.verify_timeout = verify_timeout
        self.smoke = Smoke(runtime=runtime, started=datetime.now(UTC).replace(microsecond=0).isoformat())
        self.jobs: list[str] = []
        self._init_ok = False
        self._budget_done = False

    def _run(self, args: list[str], *, timeout: float) -> CmdResult:
        return self.runner(self.prefix + args, timeout=timeout, cwd=self.workspace, env=self.env)

    def _record(self, name: str, ok: bool, start: float, detail: str = "") -> bool:
        self.smoke.steps.append(Step(name, ok, round(time.monotonic() - start, 2), detail))
        if not ok:
            self.smoke.ok = False
        return ok

    # --- steps ---------------------------------------------------------------------------------
    def step_init(self) -> bool:
        start = time.monotonic()
        res = self._run(["init", "--name", "smoke"], timeout=self.step_timeout)
        ok = res.returncode == 0 and not res.timed_out
        self._init_ok = ok
        return self._record("init", ok, start, "workspace initialized" if ok else _fail_detail(res))

    def step_direction(self) -> bool:
        start = time.monotonic()
        res = self._run(["--json", "direction", "set", DIRECTION], timeout=self.step_timeout)
        if res.returncode != 0 or res.timed_out:
            return self._record("direction set", False, start, _fail_detail(res))
        data = _json_or_none(res.stdout)
        if not isinstance(data, dict):
            return self._record("direction set", False, start, "malformed JSON from direction set")
        job_id = data.get("analyze_job_id")
        if not isinstance(job_id, str) or not job_id:
            return self._record("direction set", True, start, "direction set; no analysis job started")
        self.jobs.append(job_id)
        return self._wait_analysis(job_id, start)

    def _wait_analysis(self, job_id: str, start: float) -> bool:
        deadline = start + self.step_timeout
        while True:
            res = self._run(
                ["--json", "explore", "status", "--job", job_id], timeout=min(self.step_timeout, 60.0)
            )
            if res.timed_out:
                return self._record("direction analysis", False, start, "status poll timed out")
            if res.returncode != 0:
                return self._record("direction analysis", False, start, _fail_detail(res))
            job = _json_or_none(res.stdout)
            if not isinstance(job, dict):
                return self._record("direction analysis", False, start, "malformed JSON from explore status")
            state = str(job.get("state") or "")
            if state in ACTIVE_JOB_STATES:
                if time.monotonic() >= deadline:
                    return self._record("direction analysis", False, start, f"timed out (state {state})")
                time.sleep(POLL_SECONDS)
                continue
            if state == "waiting_input":
                # Point add / verify are per point and do not need the direction analysis to finish
                # (orange_core.points.service.add_user_point / request_verification check only the
                # point's status), so the smoke keeps going; the waiting job is cancelled at cleanup.
                n = (job.get("progress") or {}).get("open_questions")
                return self._record(
                    "direction analysis",
                    True,
                    start,
                    f"asked {n} questions; analysis left waiting (cancelled at cleanup)",
                )
            if state == "completed":
                return self._record("direction analysis", True, start, "analysis completed")
            return self._record("direction analysis", False, start, f"analysis job {state}")

    def step_point_add(self) -> str | None:
        start = time.monotonic()
        res = self._run(
            [
                "--json",
                "point",
                "add",
                "--no-draft",
                IDEA,
                "--title",
                POINT_TITLE,
                "--hypothesis",
                POINT_HYPOTHESIS,
                "--method",
                POINT_METHOD,
            ],
            timeout=self.step_timeout,
        )
        if res.returncode != 0 or res.timed_out:
            self._record("point add", False, start, _fail_detail(res))
            return None
        data = _json_or_none(res.stdout)
        pid = data.get("id") if isinstance(data, dict) else None
        if not isinstance(pid, str) or not pid:
            self._record("point add", False, start, "malformed JSON or no point id")
            return None
        self._record("point add", True, start, f"point {pid}")
        return pid

    def step_verify(self, pid: str) -> bool:
        start = time.monotonic()
        res = self._run(["--json", "point", "verify", pid, "--depth", "quick"], timeout=self.step_timeout)
        if res.returncode != 0 or res.timed_out:
            return self._record("point verify", False, start, _fail_detail(res))
        data = _json_or_none(res.stdout)
        job_id = data.get("job_id") if isinstance(data, dict) else None
        if not isinstance(job_id, str) or not job_id:
            return self._record("point verify", False, start, "no verification job started")
        self.jobs.append(job_id)
        follow = self._run(
            ["--json", "explore", "status", "--job", job_id, "--follow"], timeout=self.verify_timeout
        )
        if follow.timed_out:
            return self._record("point verify", False, start, "verification follow timed out")
        if follow.returncode != 0:
            return self._record(
                "point verify", False, start, f"verification job ended badly ({_fail_detail(follow)})"
            )
        return self._record("point verify", True, start, f"job {job_id} finished")

    def step_point_show(self, pid: str) -> bool:
        start = time.monotonic()
        res = self._run(["--json", "point", "show", pid], timeout=self.step_timeout)
        if res.returncode != 0 or res.timed_out:
            return self._record("point show", False, start, _fail_detail(res))
        data = _json_or_none(res.stdout)
        if not isinstance(data, dict):
            return self._record("point show", False, start, "malformed JSON from point show")
        status = str(data.get("status") or "")
        scores = data.get("scores") or {}
        self.smoke.point = {"status": status, "scores": _score_values(scores)}
        terminal = status in TERMINAL_POINT_STATUSES
        has_scores = isinstance(scores, dict) and bool(scores)
        ok = terminal and has_scores
        detail = f"status {status}" + ("" if has_scores else "; no scores")
        return self._record("point show", ok, start, detail)

    def step_budget(self) -> bool:
        start = time.monotonic()
        self._budget_done = True
        res = self._run(["--json", "budget", "report"], timeout=self.step_timeout)
        if res.returncode != 0 or res.timed_out:
            return self._record("budget report", False, start, _fail_detail(res))
        data = _json_or_none(res.stdout)
        if not isinstance(data, dict):
            return self._record("budget report", False, start, "malformed JSON from budget report")
        totals = data.get("totals") or {}
        self.smoke.cost_usd = _num(totals.get("cost_usd"))
        self.smoke.llm_calls = int(_num(totals.get("calls")) or 0)
        tokens = int(_num(totals.get("input_tokens")) or 0) + int(_num(totals.get("output_tokens")) or 0)
        # the demo-model guard reads the per-model breakdown (a real run must not fall back to demo)
        demo_models: list[str] = []
        show = self._run(["--json", "budget"], timeout=self.step_timeout)
        show_data = _json_or_none(show.stdout) if show.returncode == 0 else None
        if isinstance(show_data, dict):
            by_model = show_data.get("by_model") or {}
            demo_models = [m for m in by_model if str(m).startswith("demo:")]
        detail = f"cost_usd={self.smoke.cost_usd} calls={self.smoke.llm_calls} tokens={tokens}"
        if self.runtime == "real":
            if self.smoke.llm_calls <= 0:
                return self._record("budget report", False, start, detail + "; no LLM usage recorded")
            if demo_models:
                return self._record(
                    "budget report", False, start, detail + f"; demo model used: {demo_models}"
                )
        return self._record("budget report", True, start, detail)

    # --- cleanup -------------------------------------------------------------------------------
    def _record_cost_if_missing(self) -> None:
        """If init succeeded but the normal budget step never ran (an earlier step failed), still read
        the real spend so the ledger charges it instead of the full estimate. Non-judging: it records
        cost_usd / llm_calls, never changes ok, and adds no step entry."""
        if not self._init_ok or self._budget_done:
            return
        res = self._run(["--json", "budget", "report"], timeout=self.step_timeout)
        if res.returncode != 0 or res.timed_out:
            return
        data = _json_or_none(res.stdout)
        if not isinstance(data, dict):
            return
        totals = data.get("totals") or {}
        self.smoke.cost_usd = _num(totals.get("cost_usd"))
        self.smoke.llm_calls = int(_num(totals.get("calls")) or 0)

    def cleanup(self) -> None:
        for job_id in self.jobs:
            res = self._run(["--json", "explore", "status", "--job", job_id], timeout=30.0)
            job = _json_or_none(res.stdout) if res.returncode == 0 else None
            if isinstance(job, dict) and job.get("state") == "waiting_input":
                self._run(["explore", "cancel", "--job", job_id, "--yes"], timeout=30.0)
        stop = self._run(["server", "stop"], timeout=30.0)
        if stop.returncode != 0 or stop.timed_out:
            self._run(["server", "stop", "--force"], timeout=30.0)

    def drive(self) -> Smoke:
        try:
            if not self.step_init():
                return self.smoke
            if not self.step_direction():
                return self.smoke
            pid = self.step_point_add()
            if pid is None:
                return self.smoke
            if not self.step_verify(pid):
                return self.smoke
            if not self.step_point_show(pid):
                return self.smoke
            self.step_budget()
        finally:
            self._record_cost_if_missing()
            self.cleanup()
            self.smoke.finished = datetime.now(UTC).replace(microsecond=0).isoformat()
        return self.smoke


def _fail_detail(res: CmdResult) -> str:
    if res.timed_out:
        return "timed out"
    text = (res.stderr or res.stdout or "").strip().splitlines()
    return f"exit {res.returncode}" + (f": {text[-1][:200]}" if text else "")


def _num(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    return None


def _score_values(scores: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if isinstance(scores, dict):
        for dim, sc in scores.items():
            if isinstance(sc, dict) and "value" in sc:
                out[str(dim)] = sc["value"]
            elif isinstance(sc, int | float):
                out[str(dim)] = sc
    return out


def render_table(smoke: Smoke) -> str:
    lines = [
        f"## Nightly real-model smoke (plan §5.14): {'PASS' if smoke.ok else 'FAIL'}",
        "",
        f"- runtime `{smoke.runtime}`; started {smoke.started}; finished {smoke.finished}",
        f"- point: status `{smoke.point.get('status', '–')}`, scores `{json.dumps(smoke.point.get('scores', {}))}`",
        f"- cost: {smoke.cost_usd} USD; LLM calls: {smoke.llm_calls}",
        "",
        "| step | ok | seconds | detail |",
        "|---|---|---|---|",
    ]
    for s in smoke.steps:
        lines.append(f"| {s.name} | {'yes' if s.ok else '**no**'} | {s.seconds} | {s.detail} |")
    lines.append("")
    return "\n".join(lines)


def run_smoke(
    out: Path,
    *,
    runtime: str = "real",
    orange: str | None = None,
    step_timeout: float = DEFAULT_STEP_TIMEOUT,
    verify_timeout: float = DEFAULT_VERIFY_TIMEOUT,
    runner: Runner | None = None,
) -> Smoke:
    prefix = shlex.split(orange) if orange else list(DEFAULT_ORANGE_CMD)
    env = dict(os.environ)
    env["ORANGE_LOCALE"] = "en"
    if runtime == "demo":
        env["ORANGE_RUNTIME"] = "demo"
    else:
        env.pop("ORANGE_RUNTIME", None)
    workspace = Path(tempfile.mkdtemp(prefix="orange-smoke-ws-"))
    try:
        driver = _Driver(
            runner or subprocess_runner,
            prefix,
            env,
            workspace,
            runtime=runtime,
            step_timeout=step_timeout,
            verify_timeout=verify_timeout,
        )
        smoke = driver.drive()
    finally:
        shutil.rmtree(workspace, ignore_errors=True)
    out.mkdir(parents=True, exist_ok=True)
    (out / "smoke.json").write_text(json.dumps(smoke.to_json(), indent=2) + "\n", encoding="utf-8")
    table = render_table(smoke)
    print(table)
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as fh:
            fh.write(table if table.endswith("\n") else table + "\n")
    return smoke


def cmd_run(ns: argparse.Namespace) -> int:
    smoke = run_smoke(
        Path(ns.out),
        runtime=ns.runtime,
        orange=ns.orange,
        step_timeout=ns.step_timeout,
        verify_timeout=ns.verify_timeout,
    )
    return 0 if smoke.ok else 1


# --------------------------------------------------------------------------------------------
# self-test (injected fake command runner; no subprocess, no network)
# --------------------------------------------------------------------------------------------


def _fake_runner(overrides: dict[str, CmdResult] | None = None, *, zero_usage: bool = False) -> Runner:
    """A fake CLI: matches on the subcommand tokens and returns canned JSON results. ``overrides`` is
    keyed by the subcommand path (e.g. ``"point add"``, ``"budget"``, ``"explore status"``)."""
    overrides = overrides or {}
    tokens = {
        "init",
        "direction",
        "set",
        "point",
        "add",
        "verify",
        "show",
        "budget",
        "report",
        "explore",
        "status",
        "server",
        "stop",
        "cancel",
        "--follow",
    }

    def key_of(args: list[str]) -> str:
        return " ".join(a for a in args if a in tokens)

    def runner(args: list[str], *, timeout: float, cwd: Path, env: Mapping[str, str]) -> CmdResult:
        key = key_of(args)
        if key in overrides:
            return overrides[key]
        if key == "init":
            return CmdResult(0, json.dumps({"workspace_id": "ws_smoke", "name": "smoke"}))
        if key == "direction set":
            return CmdResult(0, json.dumps({"revision": 1, "analyze_job_id": "J0001"}))
        if key == "explore status --follow":
            return CmdResult(0, json.dumps({"type": "job.snapshot", "data": {"state": "completed"}}))
        if key == "explore status":
            return CmdResult(0, json.dumps({"id": "J0001", "state": "completed", "progress": {}}))
        if key == "point add":
            return CmdResult(0, json.dumps({"id": "P0001", "status": "unverified"}))
        if key == "point verify":
            return CmdResult(0, json.dumps({"items": [{"id": "P0001"}], "job_id": "J0002"}))
        if key == "point show":
            return CmdResult(
                0,
                json.dumps(
                    {"id": "P0001", "status": "verified", "scores": {"N": {"value": 3}, "S": {"value": 4}}}
                ),
            )
        if key == "budget report":
            calls = 0 if zero_usage else 12
            return CmdResult(
                0,
                json.dumps(
                    {
                        "totals": {
                            "cost_usd": 0.0 if zero_usage else 0.05,
                            "calls": calls,
                            "input_tokens": 100,
                            "output_tokens": 50,
                        }
                    }
                ),
            )
        if key == "budget":
            by_model = {} if zero_usage else {"deepseek:deepseek-v4-flash": 0.05}
            return CmdResult(0, json.dumps({"by_model": by_model, "spent_usd": 0.05, "calls": 12}))
        if key == "server stop":
            return CmdResult(0, json.dumps({"result": "stopped"}))
        if key == "explore cancel":
            return CmdResult(0, json.dumps({"state": "cancelled"}))
        return CmdResult(0, "{}")

    return runner


def _drive_fake(runner: Runner, runtime: str = "demo") -> Smoke:
    driver = _Driver(
        runner,
        ["orange"],
        {"ORANGE_LOCALE": "en"},
        Path("."),
        runtime=runtime,
        step_timeout=5.0,
        verify_timeout=5.0,
    )
    return driver.drive()


def self_test() -> int:
    checks: list[tuple[str, bool]] = []

    def check(name: str, ok: bool) -> None:
        checks.append((name, bool(ok)))

    # success path (demo)
    smoke = _drive_fake(_fake_runner(), "demo")
    check("success: ok", smoke.ok)
    check("success: all steps ok", all(s.ok for s in smoke.steps))
    check(
        "success: point terminal with scores",
        smoke.point.get("status") == "verified" and smoke.point.get("scores"),
    )
    check("success: cost and calls recorded", smoke.cost_usd == 0.05 and smoke.llm_calls == 12)

    # failing command (point add exits non-zero)
    smoke = _drive_fake(_fake_runner({"point add": CmdResult(1, "", "boom")}), "demo")
    check("failing command: not ok", not smoke.ok)
    check("failing command: stops before verify", not any(s.name == "point verify" for s in smoke.steps))

    # timeout (direction status poll times out)
    smoke = _drive_fake(
        _fake_runner({"explore status": CmdResult(124, "", "timed out", timed_out=True)}), "demo"
    )
    check("timeout: not ok", not smoke.ok)

    # non-terminal point
    non_terminal = CmdResult(0, json.dumps({"id": "P0001", "status": "verifying", "scores": {}}))
    smoke = _drive_fake(_fake_runner({"point show": non_terminal}), "demo")
    check("non-terminal point: not ok", not smoke.ok)

    # real run with zero usage
    smoke = _drive_fake(_fake_runner(zero_usage=True), "real")
    check("real zero usage: not ok", not smoke.ok)
    check(
        "real zero usage: budget step fails", any(s.name == "budget report" and not s.ok for s in smoke.steps)
    )

    # real run with a demo model
    demo_model = CmdResult(0, json.dumps({"by_model": {"demo:qwen-demo-1": 0.0}, "calls": 12}))
    smoke = _drive_fake(_fake_runner({"budget": demo_model}), "real")
    check("real demo model: not ok", not smoke.ok)

    # malformed JSON output (point add)
    smoke = _drive_fake(_fake_runner({"point add": CmdResult(0, "not json")}), "demo")
    check("malformed JSON: not ok", not smoke.ok)

    # a clarifier question is recorded, not a failure
    waiting = CmdResult(
        0, json.dumps({"id": "J0001", "state": "waiting_input", "progress": {"open_questions": 2}})
    )
    smoke = _drive_fake(_fake_runner({"explore status": waiting}), "demo")
    check("waiting_input: not a failure", smoke.ok)
    check("waiting_input: recorded as asked", any("asked 2 questions" in s.detail for s in smoke.steps))

    # A1: with no --orange, the argv prefix is `uv run --frozen --project <repo root> orange` and the
    # cwd is the fresh temp workspace (outside the checkout).
    with tempfile.TemporaryDirectory() as td:
        seen: dict[str, Any] = {}
        base = _fake_runner()

        def capture(args: list[str], *, timeout: float, cwd: Path, env: Mapping[str, str]) -> CmdResult:
            seen["args"] = args
            seen["cwd"] = cwd
            return base(args, timeout=timeout, cwd=cwd, env=env)

        run_smoke(Path(td) / "out", runtime="demo", runner=capture)
        argv = seen["args"]
        check(
            "default cmd: --project points at the repo root",
            "--project" in argv and argv[argv.index("--project") + 1] == str(REPO_ROOT),
        )
        check("default cmd: cwd is the temp workspace", "orange-smoke-ws-" in str(seen["cwd"]))

    # A2: an earlier step fails, but the real cost is still recorded (no second budget step entry).
    smoke = _drive_fake(_fake_runner({"point verify": CmdResult(1, "", "verify failed")}), "demo")
    check("failed step: not ok", not smoke.ok)
    check("failed step: cost still recorded", smoke.cost_usd == 0.05 and smoke.llm_calls == 12)
    check("failed step: no budget step entry", not any(s.name == "budget report" for s in smoke.steps))

    # A3: analysis ends waiting_input, verification still succeeds, overall ok, cleanup cancels the
    # waiting job (point add / verify are per point and do not need the analysis to finish).
    cancelled: list[str] = []

    def a3_runner(args: list[str], *, timeout: float, cwd: Path, env: Mapping[str, str]) -> CmdResult:
        jid = args[args.index("--job") + 1] if "--job" in args else None

        def has(*xs: str) -> bool:
            return all(x in args for x in xs)

        if has("direction", "set"):
            return CmdResult(0, json.dumps({"revision": 1, "analyze_job_id": "J0001"}))
        if has("explore", "status", "--follow"):
            return CmdResult(0, json.dumps({"type": "job.snapshot", "data": {"state": "completed"}}))
        if has("explore", "status"):
            state = "waiting_input" if jid == "J0001" else "completed"
            return CmdResult(0, json.dumps({"id": jid, "state": state, "progress": {"open_questions": 2}}))
        if has("explore", "cancel"):
            cancelled.append(str(jid))
            return CmdResult(0, json.dumps({"state": "cancelled"}))
        if has("point", "add"):
            return CmdResult(0, json.dumps({"id": "P0001", "status": "unverified"}))
        if has("point", "verify"):
            return CmdResult(0, json.dumps({"items": [{"id": "P0001"}], "job_id": "J0002"}))
        if has("point", "show"):
            return CmdResult(
                0, json.dumps({"id": "P0001", "status": "verified", "scores": {"N": {"value": 3}}})
            )
        if has("budget", "report"):
            return CmdResult(
                0,
                json.dumps(
                    {"totals": {"cost_usd": 0.05, "calls": 12, "input_tokens": 100, "output_tokens": 50}}
                ),
            )
        if has("budget"):
            return CmdResult(0, json.dumps({"by_model": {"deepseek:x": 0.05}, "calls": 12}))
        if has("server", "stop"):
            return CmdResult(0, json.dumps({"result": "stopped"}))
        if has("init"):
            return CmdResult(0, json.dumps({"workspace_id": "ws", "name": "smoke"}))
        return CmdResult(0, "{}")

    smoke = _drive_fake(a3_runner, "demo")
    check("waiting analysis: overall ok", smoke.ok)
    check(
        "waiting analysis: verification succeeded",
        any(s.name == "point verify" and s.ok for s in smoke.steps),
    )
    check(
        "waiting analysis: detail notes cancelled at cleanup",
        any("cancelled at cleanup" in s.detail for s in smoke.steps),
    )
    check("waiting analysis: cleanup cancelled the waiting job", "J0001" in cancelled)

    failed = [name for name, ok in checks if not ok]
    for name in failed:
        print(f"FAIL {name}")
    print(f"nightly_smoke self-test: {len(checks) - len(failed)}/{len(checks)} passed")
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--self-test", action="store_true")
    sub = ap.add_subparsers(dest="cmd")
    run = sub.add_parser("run", help="drive the smoke flow")
    run.add_argument("--out", required=True, help="where smoke.json is written")
    run.add_argument("--runtime", choices=["real", "demo"], default="real")
    run.add_argument(
        "--orange",
        default=None,
        help="override the CLI command (shlex-split); default: uv run --frozen --project <repo root> orange",
    )
    run.add_argument("--step-timeout", type=float, default=DEFAULT_STEP_TIMEOUT)
    run.add_argument("--verify-timeout", type=float, default=DEFAULT_VERIFY_TIMEOUT)
    ns = ap.parse_args(argv)
    if ns.self_test:
        return self_test()
    if ns.cmd != "run":
        ap.print_usage(sys.stderr)
        return 2
    return cmd_run(ns)


if __name__ == "__main__":
    sys.exit(main())
