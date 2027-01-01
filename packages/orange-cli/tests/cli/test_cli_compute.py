"""``orange compute …`` / ``orange run …`` and self-hosted providers against a respx-mocked server."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from orange_cli import sdk
from orange_cli.testing import FakeServer, make_workspace, run_cli
from orange_core.i18n import t

LOCALES = ["en", "zh-CN"]

LOCAL = {"id": "local", "kind": "local", "builtin": True, "configured": False, "is_default": False}
GPU = {
    "id": "gpu",
    "kind": "ssh",
    "label": "Lab H100",
    "host": "gpu-box",
    "user": "alice",
    "port": 2222,
    "configured": True,
    "builtin": False,
    "is_default": True,
}
RUN = {
    "id": "R0001",
    "experiment_id": "E0001",
    "point_id": "P0007",
    "dir": "experiments/E0001-sweep/runs/R0001",
    "status": "succeeded",
    "exit_code": 0,
    "folder": "sweep 1",
    "provenance": "partial",
    "missing_provenance": ["git_commit", "git_dirty"],
    "mark": "for_paper",
    "metrics": {"acc": 0.75, "loss": 0.2},
    "seeds": {"seed": 1},
    "backend_id": "gpu",
    "backend_host": "gpu-box",
    "citable": True,
}


@pytest.fixture(autouse=True)
def _no_spawn(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sdk, "spawn_server", lambda home: pytest.fail("the CLI must not spawn a server here"))
    monkeypatch.delenv("ORANGE_LOCALE", raising=False)


@pytest.fixture
def ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = make_workspace(tmp_path / "ws")
    monkeypatch.chdir(root)
    return root


@pytest.fixture
def server(orange_home: Path, ws: Path) -> Iterator[FakeServer]:
    with FakeServer(orange_home) as fake:
        fake.json("POST", "/workspaces", {"id": fake.ws, "name": "Demo project", "path": str(ws)})
        yield fake


@pytest.fixture
def bare_server(orange_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeServer]:
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    monkeypatch.chdir(outside)
    with FakeServer(orange_home) as fake:
        yield fake


def body(route: Any, index: int = -1) -> Any:
    return json.loads(route.calls[index].request.content)


@pytest.mark.parametrize("lang", LOCALES)
def test_compute_list(server: FakeServer, lang: str) -> None:
    route = server.json("GET", "/compute/backends", {"items": [LOCAL, GPU], "kinds": [], "default": "gpu"})
    result = run_cli(["compute", "list", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert route.calls[0].request.url.params["workspace"] == server.ws
    out = result.output
    assert "alice@gpu-box:2222" in out and "Lab H100" in out
    assert t("cli.compute.this_computer", lang) in out and t("compute.kind.ssh", lang) in out
    assert t("cli.compute.execution_planned", lang)[:12] in out


def test_compute_add_test_remove_default(server: FakeServer) -> None:
    put = server.json("PUT", "/compute/backends/gpu", GPU)
    result = run_cli(
        [
            "compute",
            "add",
            "gpu",
            "--host",
            "gpu-box",
            "--user",
            "alice",
            "--port",
            "2222",
            "--jump",
            "me@bastion",
        ]
    )
    assert result.exit_code == 0, result.output
    sent = body(put)
    assert sent == {
        "kind": "ssh",
        "host": "gpu-box",
        "user": "alice",
        "port": 2222,
        "jump_host": "me@bastion",
        "replace": False,
    }
    assert t("cli.compute.added", "en", id="gpu", target="alice@gpu-box:2222") in result.output
    result = run_cli(["compute", "add", "gpu", "--host", "gpu-box", "--replace"])
    assert body(put)["replace"] is True

    report = {
        "backend_id": "gpu",
        "kind": "ssh",
        "ok": True,
        "reachable": True,
        "latency_ms": 412,
        "os": "Linux",
        "arch": "x86_64",
        "python": "3.12.7",
        "cpus": 64,
        "memory_gb": 503.5,
        "gpus": [{"name": "NVIDIA A100-SXM4-80GB", "vendor": "nvidia", "memory_mb": 81920}] * 2,
        "warnings": ["no_remote_workdir"],
        "details": {},
    }
    server.json("POST", "/compute/backends/gpu/test", report)
    result = run_cli(["compute", "test", "gpu"])
    assert result.exit_code == 0, result.output
    assert "2 × NVIDIA A100-SXM4-80GB (80 GB)" in result.output and "503.5 GB" in result.output
    assert t("compute.warning.no_remote_workdir", "en")[:20] in result.output

    server.json("PUT", server.wpath("/compute/default"), {"default": "gpu"})
    result = run_cli(["compute", "default", "gpu"])
    assert result.exit_code == 0 and t("cli.compute.default_set", "en", id="gpu") in result.output

    server.json("DELETE", "/compute/backends/gpu", None, status=204)
    result = run_cli(["compute", "remove", "gpu"])
    assert result.exit_code == 0 and t("cli.compute.removed", "en", id="gpu") in result.output


@pytest.mark.parametrize("lang", LOCALES)
def test_compute_test_failure_shows_the_hint(bare_server: FakeServer, lang: str) -> None:
    details = {
        "backend": "gpu",
        "host": "gpu-box",
        "target": "gpu-box",
        "ssh_command": "ssh gpu-box",
        "stderr": "Host key verification failed.",
    }
    bare_server.json(
        "POST",
        "/compute/backends/gpu/test",
        {
            "backend_id": "gpu",
            "kind": "ssh",
            "ok": False,
            "reachable": False,
            "code": "compute.ssh_host_key_unknown",
            "details": details,
        },
    )
    result = run_cli(["compute", "test", "gpu", "--lang", lang])
    assert result.exit_code == 1
    hint = t("errors.compute.ssh_host_key_unknown", lang, **details)
    assert "ssh gpu-box" in result.output and hint[:10] in result.output
    assert "Host key verification failed." in result.output


def test_compute_test_json(bare_server: FakeServer) -> None:
    bare_server.json(
        "POST", "/compute/backends/local/test", {"backend_id": "local", "ok": True, "reachable": True}
    )
    result = run_cli(["compute", "test", "--json"])
    assert result.exit_code == 0 and json.loads(result.output)["backend_id"] == "local"


def test_compute_errors_are_localized(bare_server: FakeServer) -> None:
    bare_server.error("PUT", "/compute/backends/gpu", "compute.backend_exists", 409, backend="gpu")
    result = run_cli(["compute", "add", "gpu", "--host", "x", "--lang", "zh-CN"])
    assert result.exit_code == 1
    assert t("errors.compute.backend_exists", "zh-CN", backend="gpu") in result.output


# --- runs ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("lang", LOCALES)
def test_run_import(server: FakeServer, tmp_path: Path, lang: str) -> None:
    src = tmp_path / "results" / "run-7"
    src.mkdir(parents=True)
    (src / "metrics.jsonl").write_text('{"acc": 0.7}\n', "utf-8")
    route = server.json(
        "POST",
        server.wpath("/runs:import"),
        {
            "run": RUN,
            "experiment": {"id": "E0001", "title": "Rank sweep"},
            "experiment_created": True,
            "ledger_entries": 2,
            "warnings": ["provenance_partial", "env_lock_detected:artifacts/uv.lock"],
        },
        status=201,
    )
    result = run_cli(
        ["run", "import", str(src), "--title", "Rank sweep", "-p", "P0007", "--backend", "gpu",
         "--label", "rank=8", "--for-paper", "--lang", lang]
    )  # fmt: skip
    assert result.exit_code == 0, result.output
    sent = body(route)
    assert sent == {
        "path": str(src.resolve()),
        "title": "Rank sweep",
        "point": "P0007",
        "backend": "gpu",
        "labels": {"rank": "8"},
        "mark": "for_paper",
    }
    out = result.output
    named = {"run": "R0001", "folder": "sweep 1", "experiment": "E0001", "title": "Rank sweep"}
    assert t("cli.run.imported_new", lang, **named) in out
    assert t("cli.run.ledger_count", lang, count=2) in out
    assert t("compute.provenance.field.git_commit", lang) in out
    assert t("compute.provenance.field.git_dirty", lang) in out
    assert t("cli.run.env_lock_detected", lang, path="artifacts/uv.lock") in out
    # copying a big folder takes as long as it takes: no read timeout (connecting still times out)
    timeout = route.calls[-1].request.extensions["timeout"]
    assert timeout["read"] is None and timeout["connect"] == 5.0


def test_run_import_duplicates(server: FakeServer, tmp_path: Path) -> None:
    src = tmp_path / "run-8"
    src.mkdir()
    (src / "stdout.log").write_text("done\n", "utf-8")
    server.error("POST", server.wpath("/runs:import"), "run.already_imported", 409, run="R0001", experiment="E0001")
    result = run_cli(["run", "import", str(src), "--lang", "zh-CN"])
    assert result.exit_code == 1
    assert t("errors.run.already_imported", "zh-CN", run="R0001", experiment="E0001") in result.output
    route = server.json(
        "POST",
        server.wpath("/runs:import"),
        {
            "run": {**RUN, "id": "R0002"},
            "experiment": {"id": "E0001", "title": "Rank sweep"},
            "experiment_created": False,
            "ledger_entries": 0,
            "warnings": ["duplicate_of:R0001", "renamed:artifacts/_renamed/x.txt"],
        },
        status=201,
    )
    result = run_cli(["run", "import", str(src), "--allow-duplicate"])
    assert result.exit_code == 0, result.output
    assert body(route)["allow_duplicate"] is True
    assert t("cli.run.duplicate_of", "en", run="R0001") in result.output
    assert t("cli.run.renamed", "en", path="artifacts/_renamed/x.txt") in result.output


def test_compute_test_waits_longer_than_the_server_can_take(bare_server: FakeServer) -> None:
    from orange_core.compute.ssh import MAX_CHECK_SECONDS

    assert sdk.COMPUTE_TEST_TIMEOUT > MAX_CHECK_SECONDS
    route = bare_server.json(
        "POST", "/compute/backends/gpu/test", {"backend_id": "gpu", "ok": True, "reachable": True}
    )
    assert run_cli(["compute", "test", "gpu", "--json"]).exit_code == 0
    assert route.calls[-1].request.extensions["timeout"]["read"] == sdk.COMPUTE_TEST_TIMEOUT


def test_run_import_checks_the_folder_and_labels(server: FakeServer, tmp_path: Path) -> None:
    result = run_cli(["run", "import", str(tmp_path / "missing")])
    assert result.exit_code == 1
    (tmp_path / "x").mkdir()
    result = run_cli(["run", "import", str(tmp_path / "x"), "--label", "nolabel"])
    assert result.exit_code == 1 and t("errors.cli.run.bad_label", "en", label="nolabel") in result.output


@pytest.mark.parametrize("lang", LOCALES)
def test_run_list_show_mark(server: FakeServer, lang: str) -> None:
    lst = server.json("GET", server.wpath("/runs"), {"items": [RUN], "total": 1})
    result = run_cli(["run", "list", "--mark", "for_paper", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert lst.calls[0].request.url.params["mark"] == "for_paper"
    assert "R0001" in result.output and "acc=0.75" in result.output
    assert (
        t("compute.mark.for_paper", lang) in result.output
        and t("compute.provenance.partial", lang) in result.output
    )

    detail = {
        **RUN,
        "record": {"files": [{"path": "metrics.jsonl"}]},
        "ledger": [{"name": "acc", "value": 0.75}],
    }
    server.json("GET", server.wpath("/runs/R0001"), detail)
    result = run_cli(["run", "show", "R0001", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert "gpu (gpu-box)" in result.output and "seed=1" in result.output
    assert t("cli.run.title", lang, id="R0001") in result.output

    mark = server.json("POST", server.wpath("/runs/R0001/mark"), {**RUN, "mark": "void", "citable": False})
    result = run_cli(["run", "mark", "R0001", "void", "--reason", "eval bug", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert body(mark) == {"mark": "void", "reason": "eval bug"}
    assert t("cli.run.marked", lang, id="R0001", mark=t("compute.mark.void", lang)) in result.output


def test_run_mark_void_final_error(server: FakeServer) -> None:
    server.error("POST", server.wpath("/runs/R0001/mark"), "run.void_final", 409, run="R0001")
    result = run_cli(["run", "mark", "R0001", "for_paper", "--lang", "zh-CN"])
    assert result.exit_code == 1 and t("errors.run.void_final", "zh-CN", run="R0001") in result.output


def test_run_list_empty(server: FakeServer) -> None:
    server.json("GET", server.wpath("/runs"), {"items": []})
    result = run_cli(["run", "list"])
    assert result.exit_code == 0 and t("cli.run.none", "en") in result.output


# --- self-hosted model servers ------------------------------------------------------------------


@pytest.mark.parametrize("lang", LOCALES)
def test_provider_add_self_hosted_and_list(bare_server: FakeServer, lang: str) -> None:
    info = {
        "id": "lab",
        "kind": "local",
        "base_url": "http://gpu-box:8000/v1",
        "locality": "own_server",
        "server_host": "gpu-box",
        "key_present": False,
        "enabled": True,
    }
    add = bare_server.json("POST", "/providers", info, status=201)
    result = run_cli(
        [
            "provider",
            "add",
            "lab",
            "--kind",
            "local",
            "--base-url",
            "http://gpu-box:8000/v1",
            "--self-hosted",
            "--lang",
            lang,
        ],
        input="\n",
    )
    assert result.exit_code == 0, result.output
    assert body(add)["self_hosted"] is True
    assert t("cli.provider.own_server", lang, host="gpu-box") in result.output

    shared = {**info, "id": "shared", "locality": "remote", "server_host": None}
    local = {**info, "id": "ollama", "locality": "this_machine", "base_url": None}
    moved = {
        **info,
        "id": "moved",
        "kind": "openai-compatible",
        "base_url": "https://api.example-cloud.com/v1",
        "locality": "remote",
        "server_host": None,
        "self_hosted": True,
        "self_hosted_issue": "stale",
        "can_self_host": True,
    }
    bare_server.json("GET", "/providers", {"items": [info, shared, local, moved]})
    result = run_cli(["provider", "list", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert t("models.locality.own_server", lang, host="gpu-box") in result.output
    assert t("models.locality.network_unflagged", lang) in result.output
    assert t("models.locality.this_machine", lang) in result.output
    flat = " ".join(result.output.split())
    assert f"moved: {t('models.self_hosted_issue.stale', lang)}"[:30] in flat

    flag = bare_server.json("PUT", "/providers/shared/self_hosted", {**shared, "locality": "remote"})
    result = run_cli(["provider", "self-hosted", "shared", "--off", "--lang", lang])
    assert result.exit_code == 0 and body(flag) == {"self_hosted": False}
    assert t("cli.provider.self_hosted_off", lang, id="shared") in result.output
