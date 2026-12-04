"""Component workers: the JSON-lines protocol of the real runner script (fake backends, the test
interpreter), timeouts, crashes, EOF, the idle reaper and shutdown."""

from __future__ import annotations

import sys
import textwrap
import time
from pathlib import Path

import pytest
from orange_core.components.errors import WorkerFailed, WorkerTimeout
from orange_core.components.worker import WorkerPool, WorkerProcess, runner_script


def _runner(tmp_path: Path, task: str, *extra: str) -> list[str]:
    return [
        sys.executable,
        "-I",
        "-X",
        "utf8",
        str(runner_script()),
        "serve",
        "--task",
        task,
        "--component-dir",
        str(tmp_path),
        "--backend",
        "fake",
        *extra,
    ]


def _script(tmp_path: Path, body: str) -> list[str]:
    path = tmp_path / "worker.py"
    path.write_text(textwrap.dedent(body), encoding="utf-8")
    return [sys.executable, "-I", str(path)]


def test_runner_script_ships_with_the_package() -> None:
    script = runner_script()
    assert script.is_file() and script.parent.name == "runners"
    assert not (script.parent / "__init__.py").exists()  # never imported as part of orange_core
    text = script.read_text(encoding="utf-8")
    assert "import orange_core" not in text and "from orange_core" not in text


def test_embed_protocol_survives_stdout_noise(tmp_path: Path) -> None:
    worker = WorkerProcess(
        "qwen3-embedding", _runner(tmp_path, "embed", "--dimensions", "16"), {}, tmp_path / "w.log"
    )
    try:
        answer = worker.request(
            "embed", {"texts": ["hello world", "你好世界"], "kind": "document"}, timeout=30
        )
        assert worker.info["type"] == "ready" and worker.info["protocol"] == 1
        assert worker.info["dimensions"] == 16 and worker.info["device"] == "cpu"
        vectors = answer["vectors"]
        assert len(vectors) == 2 and all(len(v) == 16 for v in vectors)
        query = worker.request("embed", {"texts": ["hello"], "kind": "query"}, timeout=30)["vectors"][0]
        assert (
            query
            != worker.request("embed", {"texts": ["hello"], "kind": "document"}, timeout=30)["vectors"][0]
        )
        log = (tmp_path / "w.log").read_text(encoding="utf-8")
        assert "fake embedding backend loading" in log  # printed to stdout by the backend → the log
        assert "fake embedding of 2 text(s)" in log
    finally:
        worker.stop()
    assert not worker.alive


def test_rerank_and_parse(tmp_path: Path) -> None:
    rerank = WorkerProcess("qwen3-reranker", _runner(tmp_path, "rerank"), {}, tmp_path / "r.log")
    parse = WorkerProcess("mineru", _runner(tmp_path, "parse"), {}, tmp_path / "p.log")
    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(b"%PDF-1.4\n")
    try:
        scores = rerank.request(
            "rerank", {"query": "orange agent", "documents": ["an orange agent", "bananas"]}, timeout=30
        )["scores"]
        assert scores[0] > scores[1]
        pages = parse.request("parse", {"path": str(pdf)}, timeout=30)["pages"]
        assert pages == ["[fake tier 1] paper.pdf"]
        with pytest.raises(WorkerFailed) as exc:
            parse.request("parse", {"path": str(tmp_path / "missing.pdf")}, timeout=30)
        assert exc.value.details["reason"] == "FileNotFoundError"
        assert parse.alive  # an error answer keeps the worker
    finally:
        rerank.stop()
        parse.stop()


def test_timeout_kills_and_the_next_request_restarts(tmp_path: Path) -> None:
    argv = _script(
        tmp_path,
        """
        import json, sys, time
        print(json.dumps({"type": "ready", "protocol": 1}), flush=True)
        for line in sys.stdin:
            msg = json.loads(line)
            if msg["op"] == "slow":
                time.sleep(30)
            print(json.dumps({"id": msg["id"], "ok": True, "pid": __import__("os").getpid()}), flush=True)
        """,
    )
    worker = WorkerProcess("x", argv, {}, tmp_path / "x.log")
    try:
        first = worker.request("fast", {}, timeout=10)["pid"]
        started = time.monotonic()
        with pytest.raises(WorkerTimeout) as exc:
            worker.request("slow", {}, timeout=0.5)
        assert time.monotonic() - started < 10
        assert exc.value.details["component"] == "x" and exc.value.details["log"].endswith("x.log")
        assert exc.value.details["phase"] == "request"  # a slow request, not a broken worker
        assert not worker.alive
        second = worker.request("fast", {}, timeout=10)["pid"]
        assert second != first
    finally:
        worker.stop()


def test_crash_and_malformed_lines_raise_worker_failed(tmp_path: Path) -> None:
    crash = WorkerProcess(
        "x",
        _script(
            tmp_path,
            """
            import json, os, sys
            print(json.dumps({"type": "ready", "protocol": 1}), flush=True)
            sys.stdin.readline()
            os._exit(3)
            """,
        ),
        {},
        tmp_path / "c.log",
    )
    with pytest.raises(WorkerFailed) as exc:
        crash.request("anything", {}, timeout=10)
    assert exc.value.details["reason"] == "exited" and exc.value.details["phase"] == "request"
    assert not crash.alive

    (tmp_path / "bad").mkdir()
    bad = WorkerProcess(
        "x",
        _script(
            tmp_path / "bad",
            """
            import json, sys
            print(json.dumps({"type": "ready", "protocol": 1}), flush=True)
            sys.stdin.readline()
            print("this is not json", flush=True)
            sys.stdin.readline()
            """,
        ),
        {},
        tmp_path / "b.log",
    )
    with pytest.raises(WorkerFailed) as exc2:
        bad.request("anything", {}, timeout=10)
    assert exc2.value.details["reason"] == "protocol" and exc2.value.details["phase"] == "request"
    assert not bad.alive


def test_wrong_greeting_and_failed_load(tmp_path: Path) -> None:
    old = WorkerProcess(
        "x",
        _script(tmp_path, 'print(\'{"type": "ready", "protocol": 99}\', flush=True)\n'),
        {},
        tmp_path / "o.log",
    )
    with pytest.raises(WorkerFailed) as exc:
        old.request("x", {}, timeout=10)
    assert exc.value.details["reason"] == "protocol" and exc.value.details["phase"] == "start"
    # a real backend that cannot load (no sentence-transformers in the test interpreter)
    real = WorkerProcess(
        "qwen3-embedding",
        [
            sys.executable,
            "-I",
            str(runner_script()),
            "serve",
            "--task",
            "embed",
            "--component-dir",
            str(tmp_path),
            "--model",
            "Missing",
        ],
        {},
        tmp_path / "real.log",
    )
    with pytest.raises(WorkerFailed) as exc2:
        real.request("embed", {"texts": ["x"]}, timeout=30)
    assert exc2.value.details["reason"] in {"ModuleNotFoundError", "ImportError", "OSError"}
    assert exc2.value.details["phase"] == "start"
    # exits while loading, or cannot be started at all: phase "start" too
    dies = WorkerProcess("x", _script(tmp_path, "import sys\nsys.exit(1)\n"), {}, tmp_path / "d.log")
    with pytest.raises(WorkerFailed) as exc3:
        dies.request("x", {}, timeout=10)
    assert exc3.value.details["reason"] == "exited" and exc3.value.details["phase"] == "start"
    missing = WorkerProcess("x", [str(tmp_path / "no-such-python")], {}, tmp_path / "m.log")
    with pytest.raises(WorkerFailed) as exc4:
        missing.request("x", {}, timeout=10)
    assert exc4.value.details["reason"] == "start" and exc4.value.details["phase"] == "start"
    hangs = WorkerProcess(
        "x", _script(tmp_path, "import time\ntime.sleep(30)\n"), {}, tmp_path / "h.log", start_timeout=0.5
    )
    with pytest.raises(WorkerTimeout) as exc5:
        hangs.request("x", {}, timeout=10)
    assert exc5.value.details["phase"] == "start"


def test_worker_exits_on_stdin_eof(tmp_path: Path) -> None:
    worker = WorkerProcess("qwen3-reranker", _runner(tmp_path, "rerank"), {}, tmp_path / "r.log")
    worker.request("ping", {}, timeout=30)
    proc = worker._proc
    assert proc is not None and proc.stdin is not None
    proc.stdin.close()
    assert proc.wait(timeout=10) == 0
    worker._proc = None


def test_pool_reaps_idle_workers_and_shuts_down(tmp_path: Path) -> None:
    pool = WorkerPool(idle_s=60)
    made: list[WorkerProcess] = []

    def factory(name: str) -> WorkerProcess:
        worker = WorkerProcess(name, _runner(tmp_path, "rerank"), {}, tmp_path / f"{name}.log")
        made.append(worker)
        return worker

    a = pool.get("a", lambda: factory("a"))
    b = pool.get("b", lambda: factory("b"))
    assert pool.get("a", lambda: factory("again")) is a
    a.request("ping", {}, timeout=30)
    b.request("ping", {}, timeout=30)
    b.last_used = time.monotonic() - 120
    assert pool.reap_idle() == ["b"]
    assert not b.alive and a.alive
    assert pool.peek("b") is None
    pool.shutdown_all()
    assert not a.alive and pool.peek("a") is None


def test_worker_log_is_truncated_when_too_big(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from orange_core.components import worker as worker_module

    log = tmp_path / "big.log"
    log.write_bytes(b"x" * 2048)
    monkeypatch.setattr(worker_module, "LOG_LIMIT_BYTES", 1024)
    worker = WorkerProcess("qwen3-reranker", _runner(tmp_path, "rerank"), {}, log)
    try:
        worker.request("ping", {}, timeout=30)
    finally:
        worker.stop()
    assert b"x" * 2048 not in log.read_bytes()
