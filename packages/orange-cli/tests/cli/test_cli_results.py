"""``orange data …``, ``orange figure …``, ``orange table …`` and ``orange repro export`` against a mocked server."""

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

DATASET = {
    "id": "D0001",
    "name": "MNIST",
    "slug": "mnist",
    "kind": "raw",
    "path": "data/raw/mnist",
    "source": "https://example.org/mnist",
    "license": None,
    "license_known": False,
    "version": "1998",
    "description": "",
    "citation": None,
    "files": 2,
    "bytes": 2048,
    "sha256": "c" * 64,
    "status": "ok",
    "revision": 0,
}
MANIFEST = {"exists": True, "sha256": "d" * 64, "files": 2, "stale": True, "counts": {"added": 1, "changed": 0,
            "removed": 0}, "links": ["raw/link"]}  # fmt: skip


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


def body(route: Any, index: int = -1) -> Any:
    return json.loads(route.calls[index].request.content)


@pytest.mark.parametrize("lang", LOCALES)
def test_data_list_and_show(server: FakeServer, lang: str) -> None:
    server.json("GET", server.wpath("/datasets"), {"items": [DATASET], "manifest": MANIFEST,
                                                   "runs_data_differs": ["R0003"]})  # fmt: skip
    result = run_cli(["data", "list", "--lang", lang])
    assert result.exit_code == 0, result.output
    out = result.output
    assert "D0001" in out and "MNIST" in out and t("cli.data.license_unknown", lang) in out
    assert t("cli.data.manifest_stale", lang, added=1, changed=0, removed=0)[:20] in out
    assert t("cli.data.runs_differ", lang, runs="R0003") in out
    assert "raw/link" in out
    server.json("GET", server.wpath("/datasets/D1"), DATASET)
    result = run_cli(["data", "show", "D1", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert t("cli.data.title", lang, id="D0001") in result.output and "data/raw/mnist" in result.output


def test_data_list_empty_json(server: FakeServer) -> None:
    payload = {"items": [], "manifest": {"exists": False}, "runs_data_differs": []}
    server.json("GET", server.wpath("/datasets"), payload)
    result = run_cli(["data", "list"])
    assert result.exit_code == 0 and t("cli.data.none", "en") in result.output
    result = run_cli(["data", "list", "--json"])
    assert json.loads(result.stdout) == payload


@pytest.mark.parametrize("lang", LOCALES)
def test_data_import_register_edit(server: FakeServer, tmp_path: Path, lang: str) -> None:
    src = tmp_path / "mnist"
    src.mkdir()
    route = server.json("POST", server.wpath("/datasets:import"),
                        {"dataset": DATASET, "warnings": ["symlink_skipped:a/b"]}, status=201)  # fmt: skip
    result = run_cli(["data", "import", str(src), "--name", "MNIST", "--version", "1998", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert body(route) == {"path": str(src.resolve()), "name": "MNIST", "version": "1998", "kind": "raw"}
    assert route.calls[-1].request.extensions["timeout"]["read"] is None
    out = result.output
    assert t("cli.data.imported", lang, id="D0001", path="data/raw/mnist") in out
    assert t("cli.data.license_hint", lang, id="D0001")[:10] in out
    assert t("data.warning.symlink_skipped", lang, path="a/b") in out
    reg = server.json("POST", server.wpath("/datasets"),
                      {"dataset": {**DATASET, "license_known": True, "license": "MIT"}, "warnings": []}, status=201)  # fmt: skip
    result = run_cli(
        ["data", "register", "data/processed/x", "--name", "X", "--license", "MIT", "--lang", lang]
    )
    assert result.exit_code == 0, result.output
    assert body(reg) == {"path": "data/processed/x", "name": "X", "license": "MIT"}
    patch = server.json("PATCH", server.wpath("/datasets/D0001"), {**DATASET, "revision": 1})
    result = run_cli(["data", "edit", "D0001", "--license", "CC-BY-4.0", "--lang", lang])
    assert result.exit_code == 0 and body(patch) == {"license": "CC-BY-4.0"}
    result = run_cli(["data", "edit", "D0001", "--lang", lang])
    assert result.exit_code == 1 and t("errors.cli.data.nothing_to_change", lang)[:10] in result.output


def test_data_import_missing_path(server: FakeServer, tmp_path: Path) -> None:
    result = run_cli(["data", "import", str(tmp_path / "nope"), "--name", "x"])
    assert result.exit_code == 1


def test_data_rehash_remove_manifest(server: FakeServer) -> None:
    server.json("POST", server.wpath("/datasets/D0001/rehash"), {"dataset": DATASET, "changed": True})
    result = run_cli(["data", "rehash", "D0001"])
    assert result.exit_code == 0 and t("cli.data.rehashed_changed", "en", id="D0001") in result.output
    server.json("DELETE", server.wpath("/datasets/D0001"), None, status=204)
    result = run_cli(["data", "remove", "D0001"])
    assert result.exit_code == 0 and t("cli.data.removed", "en", id="D0001") in result.output
    post = server.json("POST", server.wpath("/data/manifest"), {**MANIFEST, "stale": False, "links": []})
    result = run_cli(["data", "manifest", "--refresh"])
    assert result.exit_code == 0 and len(post.calls) == 1
    assert t("cli.data.manifest_written", "en") in result.output
    server.json("GET", server.wpath("/data/manifest"), {"exists": False})
    result = run_cli(["data", "manifest"])
    assert t("cli.data.manifest_missing", "en") in result.output


@pytest.mark.parametrize("lang", LOCALES)
def test_data_files_never_checked_here_and_the_check(server: FakeServer, lang: str) -> None:
    unchecked = {**MANIFEST, "stale": False, "links": [], "unchecked": ["raw/mnist/a.bin"],
                 "counts": {"added": 0, "changed": 0, "removed": 0, "unchecked": 2}}  # fmt: skip
    server.json("GET", server.wpath("/datasets"), {"items": [{**DATASET, "status": "unchecked"}],
                                                   "manifest": unchecked, "runs_data_differs": []})  # fmt: skip
    result = run_cli(["--lang", lang, "data", "list"])
    assert result.exit_code == 0, result.output
    assert t("data.status.unchecked", lang) in result.output
    assert t("cli.data.manifest_unchecked", lang, count=2)[:12] in result.output
    checked = {**unchecked, "unchecked": [], "counts": {**unchecked["counts"], "unchecked": 0}}
    post = server.json("POST", server.wpath("/data/manifest:check"), checked)
    result = run_cli(["--lang", lang, "data", "manifest", "--check"])
    assert result.exit_code == 0 and len(post.calls) == 1
    assert t("cli.data.files_checked", lang) in result.output
    assert t("cli.data.manifest_unchecked", lang, count=2)[:12] not in result.output
    result = run_cli(["--lang", lang, "data", "manifest", "--check", "--refresh"])
    assert result.exit_code != 0 and len(post.calls) == 1
    assert t("errors.cli.data.refresh_or_check", lang)[:12] in result.output


@pytest.mark.parametrize("lang", LOCALES)
def test_figure_chart_list_show_register(server: FakeServer, lang: str) -> None:
    fig = {"name": "acc.pdf", "path": "results/figures/acc.pdf", "status": "ok", "sha256": "e" * 64,
           "provenance": {"generator": "code", "tool": "orange-chart", "script": "orange:chart@2",
                          "ledger_entries": ["L1"]},
           "runs": [{"id": "R0001", "mark": "for_paper"}], "warnings": ["runs_capped:40"]}  # fmt: skip
    chart = server.json("POST", server.wpath("/charts"), fig, status=201)
    result = run_cli(["figure", "chart", "--name", "acc", "--metric", "acc", "--metric", "f1", "--run", "R0001",
                      "--split", "test", "--lang", lang])  # fmt: skip
    assert result.exit_code == 0, result.output
    assert body(chart) == {"name": "acc", "kind": "bar", "metrics": ["acc", "f1"], "runs": ["R0001"],
                           "split": "test"}  # fmt: skip
    assert t("cli.figure.charted", lang, path="results/figures/acc.pdf") in result.output
    assert t("cli.figure.warning.runs_capped", lang, detail="40") in result.output
    assert "\\includegraphics[width=\\linewidth]{figures/acc.pdf}" in result.output
    server.error("POST", server.wpath("/charts"), "results.figure_exists", 409, "a figure acc.pdf exists", name="acc.pdf", reason="exists")
    result = run_cli(["figure", "chart", "--name", "acc", "--metric", "acc", "--lang", lang])
    assert result.exit_code == 1 and "--overwrite" in result.output and ": exists" not in result.output and "：exists" not in result.output
    chart = server.json("POST", server.wpath("/charts"), fig, status=201)
    args = ["figure", "chart", "--name", "acc", "--metric", "acc", "--width", "88", "--lang", lang]
    assert run_cli(args).exit_code == 0 and body(chart)["width_mm"] == 88
    redraw = server.json("POST", server.wpath("/figures/acc.pdf/redraw"), fig)
    result = run_cli(["figure", "redraw", "acc.pdf", "--width", "88", "--lang", lang])
    assert result.exit_code == 0 and body(redraw) == {"width_mm": 88}
    assert t("cli.figure.charted", lang, path="results/figures/acc.pdf") in result.output
    assert run_cli(["figure", "redraw", "acc.pdf", "--lang", lang]).exit_code == 0 and body(redraw) == {}
    server.error("POST", server.wpath("/figures/acc.pdf/redraw"), "results.chart_not_redrawn", 409, "no", name="acc.pdf")
    result = run_cli(["figure", "redraw", "acc.pdf", "--lang", lang])
    assert result.exit_code == 1 and t("errors.results.chart_not_redrawn", lang, name="acc.pdf")[:28] in result.output
    server.error("POST", server.wpath("/figures/acc.pdf/redraw"), "results.invalid", 422, "no", field="width_mm", reason="width")
    refused = run_cli(["figure", "redraw", "acc.pdf", "--width", "30", "--lang", lang])
    assert refused.exit_code == 1 and "width_mm" not in refused.output and t("errors.results.invalid", lang, field="width_mm", reason="width")[:20] in refused.output
    server.json("GET", server.wpath("/figures"), {"items": [fig, {"name": "x.png", "status": "missing"}]})
    result = run_cli(["figure", "list", "--lang", lang])
    assert result.exit_code == 0 and "orange-chart" in result.output
    assert t("cli.figure.status.missing", lang) in result.output
    server.json("GET", server.wpath("/figures/acc.pdf"), {**fig, "script_changed": True})
    result = run_cli(["figure", "show", "acc.pdf", "--lang", lang])
    assert result.exit_code == 0 and "R0001 (for_paper)" in result.output
    assert t("cli.figure.script_changed", lang) in result.output
    reg = server.json("POST", server.wpath("/figures/x.png/provenance"), {"name": "x.png", "status": "ok"})
    result = run_cli(["figure", "register", "x.png", "--author", "--note", "sketch", "--lang", lang])
    assert result.exit_code == 0 and body(reg) == {
        "generator": "author",
        "runs": [],
        "entries": [],
        "note": "sketch",
    }
    result = run_cli(["figure", "register", "x.png", "--lang", lang])
    assert result.exit_code == 1 and t("errors.cli.figure.script_or_author", lang)[:10] in result.output


def test_table_generate_list_show(server: FakeServer) -> None:
    gen = server.json("POST", server.wpath("/tables"), {"name": "main", "path": "results/tables/main.tex",
                      "paper_path": "papers/W0001/tables/main.tex", "input": "\\input{tables/main}"}, status=201)  # fmt: skip
    result = run_cli(["table", "generate", "--name", "main", "--metric", "acc", "--paper", "W1"])
    assert result.exit_code == 0, result.output
    assert body(gen) == {"name": "main", "metrics": ["acc"], "runs": [], "paper": "W1"}
    assert "papers/W0001/tables/main.tex" in result.output and "\\input{tables/main}" in result.output
    server.json(
        "GET",
        server.wpath("/tables"),
        {"items": [{"name": "main", "status": "ok", "runs": [{"id": "R0001"}]}]},
    )
    assert "R0001" in run_cli(["table", "list"]).output
    server.json("GET", server.wpath("/tables/main"), {"name": "main", "tex": "\\ov{R0001.acc.s1}"})
    assert "\\ov{R0001.acc.s1}" in run_cli(["table", "show", "main"]).output


@pytest.mark.parametrize("lang", LOCALES)
def test_repro_export(server: FakeServer, tmp_path: Path, lang: str) -> None:
    res = {"name": "repro-W0001.zip", "path": "/x/repro-W0001.zip", "zip": True, "files": 12, "bytes": 4096,
           "in_workspace": True, "manifest": {"runs": ["R0001", "R0002"]},
           "warnings": [{"code": "code_no_repo", "run": "R0001"}, {"code": "provenance_partial", "run": "R0002",
                                                                    "detail": "commit"},
                      {"code": "env_lock_differs", "run": "R0001", "detail": "env/abc123/uv.lock"},
                      {"code": "env_lock_missing", "run": "R0002"}]}  # fmt: skip
    route = server.json("POST", server.wpath("/repro"), res, status=201)
    result = run_cli(["repro", "export", "--paper", "W1", "--zip", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert body(route) == {"paper": "W1", "runs": [], "zip": True, "include_code": True, "include_plan": True}
    assert route.calls[-1].request.extensions["timeout"]["read"] is None
    out = result.output
    assert t("cli.repro.written", lang, path="/x/repro-W0001.zip") in out
    assert t("cli.repro.warning.code_no_repo", lang, run="R0001") in out
    assert t("cli.repro.warning.provenance_partial", lang, run="R0002", detail="commit") in out
    assert t("cli.repro.warning.env_lock_differs", lang, run="R0001", detail="env/abc123/uv.lock") in out
    assert t("cli.repro.warning.env_lock_missing", lang, run="R0002") in out
    out_dir = tmp_path / "pkg"
    result = run_cli(
        ["repro", "export", "--run", "R0001", "--run", "R0002", "--out", str(out_dir), "--no-code", "--no-plan"]
    )
    assert result.exit_code == 0
    assert body(route) == {"runs": ["R0001", "R0002"], "out": str(out_dir.resolve()), "zip": False,
                           "include_code": False, "include_plan": False}  # fmt: skip
    result = run_cli(["repro", "export", "--lang", lang])
    assert result.exit_code == 1 and t("errors.cli.repro.paper_or_runs", lang) in result.output


@pytest.mark.parametrize("lang", LOCALES)
@pytest.mark.parametrize(
    "code", ["time_without_zone", "start_without_time", "start_after_import", "start_too_early"]
)
def test_run_import_says_what_is_wrong_with_the_start_time(
    server: FakeServer, tmp_path: Path, lang: str, code: str
) -> None:
    run = {"id": "R0001", "experiment_id": "E0001", "status": "succeeded", "provenance": "complete", "files": []}
    answer = {"run": run, "experiment": {"id": "E0001", "title": "T"}, "experiment_created": False}
    server.json("POST", server.wpath("/runs:import"), {**answer, "ledger_entries": 0, "warnings": [code]}, status=201)
    result = run_cli(["run", "import", str(tmp_path), "--lang", lang])
    assert result.exit_code == 0, result.output
    assert t(f"cli.run.{code}", lang) in " ".join(result.output.split("\n")).replace("  ", " ")


def test_run_show_and_import_mention_the_data_manifest(server: FakeServer, tmp_path: Path) -> None:
    run = {"id": "R0001", "experiment_id": "E0001", "status": "succeeded", "provenance": "complete", "mark": "for_paper",
           "files": [], "data_manifest": {"recorded": "a" * 64, "current": "b" * 64, "status": "differs"}}  # fmt: skip
    server.json("GET", server.wpath("/runs/R0001"), run)
    result = run_cli(["run", "show", "R0001"])
    assert result.exit_code == 0, result.output
    assert t("data.manifest_status.differs", "en") in result.output
    src = tmp_path / "out"
    src.mkdir()
    server.json("POST", server.wpath("/runs:import"), {"run": run, "experiment": {"id": "E0001", "title": "T"},
                "experiment_created": False, "ledger_entries": 0, "warnings": ["data_manifest_differs"]}, status=201)  # fmt: skip
    result = run_cli(["run", "import", str(src)])
    assert result.exit_code == 0, result.output
    assert t("cli.run.data_manifest_differs", "en")[:30] in result.output
