"""``orange exp …`` and what imports and evidence say about a plan, against the real server app in process."""

from __future__ import annotations

import hashlib
import json
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import respx
import yaml
from fastapi.testclient import TestClient
from orange_cli import sdk, state
from orange_cli.commands import common, exp
from orange_cli.testing import BASE_URL, PORT, run_cli, write_server_json
from orange_core.clock import FrozenClock, frozen_clock, utcnow
from orange_core.plans.model import PlanValue
from orange_core.testing import FakeRuntime
from orange_server.app import create_app
from orange_server.settings import ServerSettings
from rich.console import Console

LOCK = datetime(2026, 12, 31, 17, 12, tzinfo=UTC)
HOUR = timedelta(hours=1)
PLAN: dict[str, Any] = {
    "hypothesis": "Sparse attention keeps the accuracy.",
    "metrics": [{"name": "peak memory", "better": "lower"}, {"name": "accuracy", "better": "higher"}],
    "baselines": [{"name": "Dense transformer"}],
    "datasets": [{"name": "CIFAR-100"}],
    "seeds": 3,
    "ablations": [{"name": "without the gate"}],
    "success": "At most 0.5 points below.",
    "stop": "After 40 GPU hours.",
}


@pytest.fixture(autouse=True)
def _alone(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(sdk, "spawn_server", lambda home: pytest.fail("the CLI must not spawn a server here"))
    for name in ("ORANGE_LOCALE", "ORANGE_RUNTIME", "VISUAL"):
        monkeypatch.delenv(name, raising=False)
    kept = tmp_path / "tmp"
    kept.mkdir()
    monkeypatch.setenv("TMPDIR", str(kept))
    monkeypatch.setattr(tempfile, "tempdir", str(kept))


@pytest.fixture
def clock() -> Iterator[FrozenClock]:
    with frozen_clock(LOCK) as clock:
        yield clock


@pytest.fixture
def server(orange_home: Path, tmp_path: Path, clock: FrozenClock) -> Iterator[TestClient]:
    settings = ServerSettings(port=PORT, home=orange_home, web_root=tmp_path / "web", dbos_enabled=False)
    app = create_app(settings, runtime_factory=FakeRuntime, enable_jobs=False)
    app.state.orange.extras["kb_watch"] = False
    with TestClient(app, base_url=BASE_URL) as client:
        client.headers.update({"Authorization": f"Bearer {app.state.orange.auth.token}", "X-Orange-Client": "cli"})

        def forward(request: httpx.Request) -> httpx.Response:
            kept = {k: v for k, v in request.headers.items() if k == "content-type"}
            answer = client.request(request.method, str(request.url), content=request.read(), headers=kept)
            kind = {"content-type": answer.headers.get("content-type", "")}
            return httpx.Response(answer.status_code, content=answer.content, headers=kind)

        write_server_json(orange_home)
        with respx.mock(assert_all_called=False) as router:
            router.route(url__startswith=BASE_URL).mock(side_effect=forward)
            yield client


@pytest.fixture
def ow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, server: TestClient) -> Any:
    """The open project, with the research point P0001; its folder is the current one."""
    root = tmp_path / "proj"
    made = server.post("/api/workspaces", json={"path": str(root), "init": True, "name": "Demo"})
    assert made.status_code == 201, made.text
    ow = server.app.state.orange.workspaces.get(made.json()["id"])  # type: ignore[attr-defined]
    assert ow.points.add_user_point("Does sparse attention keep accuracy?", hypothesis="H1").id == "P0001"
    monkeypatch.chdir(root)
    return ow


@pytest.fixture
def project(ow: Any) -> Path:
    return ow.workspace.root


@pytest.fixture
def shanghai(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    with monkeypatch.context() as patch:
        patch.setenv("TZ", "Asia/Shanghai")
        time.tzset()
        yield
    time.tzset()


def out(*args: str, code: int = 0, **kw: Any) -> str:
    result = run_cli(list(args), **kw)
    assert result.exit_code == code, result.output
    return result.output


def as_json(*args: str, code: int = 0) -> Any:
    result = run_cli(["--json", *args])
    assert result.exit_code == code, result.output
    return json.loads(result.stdout)


def write_plan(folder: Path, **changes: Any) -> str:
    path = folder / "plan.yaml"
    path.write_text(yaml.safe_dump({**PLAN, **changes}, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return str(path)


def locked(tmp_path: Path, **changes: Any) -> dict[str, Any]:
    out("exp", "edit", "P1", "--file", write_plan(tmp_path, **changes))
    return as_json("exp", "lock", "P0001", "--yes")


def results(tmp: Path, name: str, plan: str | None, seed: Any, metrics: dict[str, Any], **record: Any) -> str:
    """A folder with the results of a run that started a day after the lock."""
    folder = tmp / name
    folder.mkdir()
    labels = {"plan": plan, "dataset": "cifar100"} if plan else {}
    record = {"seed": seed, "started_at": (LOCK + 24 * HOUR).timestamp(), "exit_code": 0, "labels": labels, **record}
    (folder / "run.json").write_text(json.dumps(record), encoding="utf-8")
    (folder / "metrics.json").write_text(json.dumps(metrics), encoding="utf-8")
    (folder / "stdout.log").write_text(name, encoding="utf-8")
    return str(folder)


def seven(tmp: Path) -> list[str]:
    """Everything the plan asks for; the script calls the accuracy ``acc``."""

    def values(seed: int, ours: bool) -> dict[str, float]:
        return {"acc": (0.93 if ours else 0.90) + seed / 1000, "peak_memory": (4 if ours else 8) + seed / 100}

    ours = [results(tmp, f"ours-{s}", "method", s, values(s, True)) for s in (1, 2, 3)]
    theirs = [results(tmp, f"dense-{s}", "Dense-Transformer", s, values(s, False)) for s in (1, 2, 3)]
    return [*ours, *theirs, results(tmp, "no-gate", "without the gate", 1, values(0, True))]


def editor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: str) -> None:
    """An editor that runs ``code`` on the text ``t``; ``n`` counts how often it was opened."""
    script, count = tmp_path / "editor.py", tmp_path / "opened"
    script.write_text(
        "import sys, pathlib\n"
        f"p, c = pathlib.Path(sys.argv[1]), pathlib.Path({str(count)!r})\n"
        "n = int(c.read_text()) if c.exists() else 0\nc.write_text(str(n + 1))\n"
        f"t = p.read_text(encoding='utf-8')\n{code}\np.write_text(t, encoding='utf-8')\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("EDITOR", f"{sys.executable} {script}")


# --- the draft ----------------------------------------------------------------------------------


def test_the_page_of_a_point_without_a_plan(project: Path) -> None:
    text = out("exp", "plan", "P0001")
    assert "No experiment plan yet" in text and "DRAFT" in text and "H1" in text
    assert "Still needed before you can lock the plan: Metrics, Baselines, Dataset or test case" in text
    assert "orange exp edit P0001" in text
    zh = out("--lang", "zh-CN", "exp", "plan", "P0001")
    assert "还没有实验计划书" in zh and "定稿前还需要填写：指标、基线、数据集或算例" in zh
    error = as_json("exp", "check", "P0001", code=1)["error"]
    assert error["code"] == "plan.not_locked"


def test_the_editor_shows_every_field_and_keeps_what_was_typed(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    editor(tmp_path, monkeypatch, "pathlib.Path(p.parent / 'seen').write_text(t, encoding='utf-8')")
    assert "No changes" in out("exp", "edit", "P0001")
    assert as_json("exp", "plan", "P0001")["draft"] is None
    seen = (tmp_path / "tmp" / "seen").read_text(encoding="utf-8")
    assert seen.startswith("# Experiment plan of P0001, draft.")
    assert "Still needed before you can lock the plan: Metrics" in seen
    assert "# Metrics (needed) better: higher or lower." in seen and "# Budget (optional)" in seen
    doc = yaml.safe_load(seen)
    assert doc["hypothesis"] == "H1" and doc["seeds"] == 3 and doc["budget"] is None
    assert doc["metrics"] == [{"name": None, "better": None, "note": None}]

    # a field of several lines stays readable, and blank entries are not entries
    editor(tmp_path, monkeypatch, "t = t.replace('steps:', 'steps: |-\\n  one: 1\\n\\n  two #2')")
    text = out("exp", "edit", "P0001")
    assert "Draft saved." in text and "Still needed" in text
    draft = as_json("exp", "plan", "P0001")["draft"]
    assert draft["steps"] == "one: 1\n\ntwo #2" and draft["metrics"] == []
    editor(tmp_path, monkeypatch, "assert 'steps: |-\\n  one: 1\\n\\n  two #2\\n' in t; t = t.replace('H1', '假设')")
    assert "草稿已保存" in out("--lang", "zh-CN", "exp", "edit", "P0001")
    assert as_json("exp", "plan", "P0001")["draft"] == {**draft, "hypothesis": "假设"}


def test_a_pasted_control_character_keeps_the_file_readable(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The name also stands in the comment about what is still needed, where YAML allows no such character."""
    metrics = [{"name": "top\x07one", "better": None}]
    assert "Draft saved." in out("exp", "edit", "P0001", "--file", write_plan(tmp_path, metrics=metrics))
    editor(tmp_path, monkeypatch, "assert 'top one' in t; t = t.replace('better:\\n', 'better: higher\\n')")
    assert "Draft saved." in out("exp", "edit", "P0001")
    [metric] = as_json("exp", "plan", "P0001")["draft"]["metrics"]
    assert (metric["name"], metric["better"]) == ("top\x07one", "higher")


def test_a_mistake_can_be_corrected_in_the_editor(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(common, "is_interactive", lambda: True)
    wrong = "t = t.replace('- name:\\n  better:', '- name: yes\\n  better: up', 1)"
    right = "assert 'better: up' in t; t = t.replace('yes', 'accuracy').replace('better: up', 'better: higher')"
    editor(tmp_path, monkeypatch, f"if n == 0: {wrong}\nelse: {right}")
    text = out("exp", "edit", "P0001", input="y\n")
    assert "Metrics, entry 1: Name: Put quotation marks around it." in text
    assert "Metrics, entry 1: Better when higher or lower: Write higher or lower." in text
    assert "Draft saved." in text
    assert as_json("exp", "plan", "P0001")["draft"]["metrics"] == [{"name": "accuracy", "better": "higher", "note": ""}]


def test_the_text_is_never_lost(project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def kept(text: str) -> str:
        path = text.split("Your text is kept in ")[1].splitlines()[0]
        return Path(path).read_text(encoding="utf-8")

    editor(tmp_path, monkeypatch, "t = 'seeds: [1'")
    text = out("exp", "edit", "P0001", code=1)
    assert "(file): is not valid YAML" in text and kept(text) == "seeds: [1"
    editor(tmp_path, monkeypatch, "t = 'nothing'")
    text = out("exp", "edit", "P0001", code=1)
    said = text.split("Your text is kept in ")[0]  # the path of the file may hold any word
    assert "Write this as fields" in said and "venue" not in said and kept(text) == "nothing"

    # somebody else saves the draft while the editor is open
    save = [sys.executable, "-c", "pass"]
    monkeypatch.setenv("EDITOR", shlex.join(save))
    edit = common.edit_text

    def meanwhile(text: str, **kw: Any) -> str:
        monkeypatch.setattr(common, "edit_text", edit)
        out("exp", "edit", "P0001", "--file", write_plan(tmp_path))
        return text.replace("H1", "H2")

    monkeypatch.setattr(common, "edit_text", meanwhile)
    text = out("exp", "edit", "P0001", code=1)
    assert "changed elsewhere" in text and "hypothesis: H2" in kept(text)
    assert as_json("exp", "plan", "P0001")["draft"]["hypothesis"] == PLAN["hypothesis"]

    text = out("exp", "edit", "P0001", "--discard")
    assert "Draft discarded." in text and yaml.safe_load(kept(text))["success"] == PLAN["success"]
    assert "There is no draft." in out("exp", "edit", "P0001", "--discard")
    assert run_cli(["exp", "edit", "P0001", "--discard", "--file", "x"]).exit_code == 2


def test_a_plan_from_a_file(project: Path, tmp_path: Path) -> None:
    text = out("exp", "edit", "P0001", "--file", write_plan(tmp_path))
    assert "This plan asks for 7 results: 2 methods x 1 dataset x 3 seeds, plus 1 ablation." in text
    assert "orange exp lock P0001" in text
    bad = write_plan(tmp_path, seeds=0, baselines=[{"name": "a b"}, {"name": "A-B", "size": 1}])
    text = out("exp", "edit", "P0001", "--file", bad, code=1)
    assert "Random seeds: Write a whole number from 1 to 100" in text and "Nothing was saved" in text
    assert "Baselines, A-B: size: The plan has no such field." in text
    errors = as_json("exp", "edit", "P0001", "--file", bad, code=1)["error"]["details"]["errors"]
    assert {e["field"] for e in errors} == {"seeds", "baselines.1.size"}
    assert "cannot be read" in out("exp", "edit", "P0001", "--file", str(tmp_path / "none.yaml"), code=1)

    # contract.yaml of another point is a draft as well
    view = as_json("exp", "lock", "P0001", "--yes")
    contract = project / view["current"]["path"]
    assert "says already" in out("exp", "edit", "P0001", "--file", str(contract))


# --- the lock -----------------------------------------------------------------------------------


def test_lock_and_change(project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    text = out("exp", "lock", "P0001", "--yes", code=1)
    assert "Still needed before you can lock the plan: Metrics" in text and "orange exp edit P0001" in text
    out("exp", "edit", "P0001", "--file", write_plan(tmp_path))
    assert as_json("exp", "lock", "P0001", code=1)["error"]["code"] == "cli.confirmation_required"
    text = out("exp", "lock", "P0001", input="n\n", code=1)
    assert "Lock version 1?" in text and "that makes version 2" in text and "Nothing was locked." in text
    assert "without the gate" in text and "DRAFT" in text  # the complete sheet
    text = out("--lang", "zh-CN", "exp", "lock", "P0001", input="y\n")
    assert "将第 1 版定稿？" in text and "第 1 版已定稿" in text and "contract.yaml" in text

    assert "Nothing" not in (text := out("exp", "lock", "P0001", "--yes", code=1)) and "nothing to lock" in text
    out("exp", "edit", "P0001", "--file", write_plan(tmp_path, seeds=5))
    text = out("exp", "lock", "P0001", "--yes", code=1)
    assert "Say why the plan changes." in text and "--reason" in text
    text = out("exp", "lock", "P0001", input="three seeds scatter too much\ny\n")
    assert "Changed since version 1: Random seeds." in text and "Version 2 of the plan of P0001 is locked" in text
    shown = out("exp", "plan", "P0001")
    assert "changed: Random seeds; reason: three seeds scatter too much" in shown
    assert "Version: 2" in shown and "Version: 1" in out("exp", "plan", "P0001", "--version", "1")
    assert as_json("exp", "plan", "P0001", "--version", "9", code=1)["error"]["code"] == "plan.version_not_found"


@pytest.mark.parametrize(("answer", "counted"), [(["--yes"], False), ("\ny\n", False), ("2\ny\n", True)])
def test_runs_from_before_the_plan(
    project: Path, tmp_path: Path, clock: FrozenClock, answer: Any, counted: bool
) -> None:
    clock.set(LOCK + 48 * HOUR)
    out("run", "import", results(tmp_path, "old", "method", 1, {"accuracy": 0.9}), "--point", "P0001", "--title", "Old")
    out("exp", "edit", "P0001", "--file", write_plan(tmp_path))
    flags = answer if isinstance(answer, list) else []
    text = out("exp", "lock", "P0001", *flags, input=None if flags else answer)
    assert "P0001 already has 1 run: R0001." in text and "Leave this run out of the plan." in text
    assert ("Count them." in text) is (not flags)
    found = as_json("exp", "check", "P0001")["comparison"]
    assert found["got"] == int(counted) and bool(found["set_aside"]) is not counted
    shown = out("exp", "check", "P0001")
    expected = "older than the plan" if counted else "R0001 (left out when the plan was first locked)"
    assert expected in shown


# --- results beside the plan --------------------------------------------------------------------


def test_from_seven_folders_to_evidence(project: Path, tmp_path: Path, clock: FrozenClock) -> None:
    locked(tmp_path)
    folders = seven(tmp_path)
    clock.set(LOCK + 48 * HOUR)
    text = out("run", "import", *folders, "--point", "P0001")
    assert "7 of 7 folders imported." in text and "All planned results are in." in text
    assert "R0001: Our method (CIFAR-100)" in text and "R0007: Ablation: without the gate (CIFAR-100)" in text
    assert "Which value in the results is the planned metric accuracy (on CIFAR-100)?" in text
    assert "orange exp check P0001" in text

    text = out("exp", "check", "P0001")
    assert "All planned results are in." in text and "Times fit. Version 1 was locked" in text
    assert "it cannot prove the order" in text and "Different from the plan" not in text
    assert "In the results: acc" in text and "orange exp metric P0001 accuracy --is NAME" in text
    assert "4.020 ± 0.010 (3)" in text and "-4" in text
    assert "orange point evidence P0001 --metric peak_memory --better lower" in text
    assert "take the command for the one on which your method should be better" in text
    zh = out("--lang", "zh-CN", "exp", "check", "P0001")
    assert "需要你说明" in zh and "时间对得上" in zh and "每个研究点只保留一条证据，新的会替换旧的。" in zh

    wrong = out("exp", "metric", "P0001", "accuracy", "--is", "top1", code=1)
    assert "  top1: No result of this research point has this name." in wrong and "acc, peak_memory" in wrong
    text = out("exp", "metric", "P0001", "Accuracy", "--is", "acc")
    assert "accuracy in the results: acc." in text and "?" not in text
    text = out("exp", "check", "P0001")
    assert "Orange needs your answer" not in text and "0.9320 ± 0.0010 (3)" in text and "+0.03" in text
    commands = [line.split(" --method")[0].strip() for line in text.splitlines() if "orange point evidence" in line]
    assert commands == [  # one for each planned metric: only the user knows where the method should be better
        "orange point evidence P0001 --metric peak_memory --better lower",
        "orange point evidence P0001 --metric acc --better higher",
    ]

    assert "Your verdict: not given yet" in text
    out("exp", "verdict", "P0001", "not-reached", "--note", "memory only")
    assert "Your verdict: Not reached (version 1)\n  memory only" in out("exp", "check", "P0001")
    assert "taken back" in out("exp", "verdict", "P0001", "reset")

    # the printed command runs as printed
    printed = next(line for line in text.splitlines() if "orange point evidence" in line).strip()
    command = shlex.split(printed)[1:]
    assert command[:4] == ["point", "evidence", "P0001", "--metric"] and "--ablation" in command
    text = out(*command, "--rigor", "all=yes", "--yes")
    assert "Metric pre-registered: passed (from the experiment plan)" in text
    assert "Version 1 was locked before the runs used here." in text and "Fair baseline: passed (your statement)" in text
    assert "From the experiment plan" in text and "Compared with 1 of 1 planned baseline" in text
    assert "Recorded the experiment evidence of P0001." in text
    shown = out("--lang", "zh-CN", "point", "evidence", "P0001")
    assert "通过（依据实验计划书）" in shown and "标有“你的声明”的项目" in shown


def guide_block(lang: str, language: str, start: str) -> str:
    """The one block of the user guide that is in ``language`` and begins with ``start``."""
    guide = Path(__file__).parents[4] / "docs" / "user-guide" / f"{lang}.md"
    (block,) = re.findall(rf"```{language}\n({start}.*?)```", guide.read_text(encoding="utf-8"), re.DOTALL)
    return block


def guide_function(lang: str) -> Any:
    """``write_run_json`` as the user guide prints it, on the clock of the test."""
    names: dict[str, Any] = {}
    exec(guide_block(lang, "python", "import"), names)
    names["time"] = SimpleNamespace(time=lambda: utcnow().timestamp())
    return names["write_run_json"]


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")
@pytest.mark.parametrize("lang", ["en", "zh-CN"])
def test_from_the_sheet_to_the_package(
    project: Path, tmp_path: Path, clock: FrozenClock, monkeypatch: pytest.MonkeyPatch, lang: str
) -> None:
    """What the guide tells a user to do: the calls as the sheet prints them, with the function of the guide."""
    first = locked(tmp_path, baselines=[{"name": 'Dense | "official"', "note": "100 epochs"}])["versions"][0]
    sheet = out("--lang", lang, "exp", "export", "P0001", "-o", "-")
    calls = re.findall(r"`write_run_json\(\.\.\., (.*?)\)`", sheet.replace("\\|", "|"))
    assert len(calls) == 3

    code = tmp_path / "code"
    (code / "data").mkdir(parents=True)
    for name in ("uv.lock", "config.yaml", "data/MANIFEST.sha256"):
        (code / name).write_text(name, encoding="utf-8")
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "x"]):
        git = ["git", "-c", "user.name=T", "-c", "user.email=t@x", *args]
        subprocess.run(git, cwd=code, check=True, capture_output=True)
    write_run_json, folders = guide_function(lang), []
    with monkeypatch.context() as there:
        there.chdir(code)
        clock.set(LOCK + 25 * HOUR)
        for row, (call, seeds) in enumerate(zip(calls, [(1, 2, 3), (1, 2, 3), (1,)], strict=True)):
            for seed in seeds:
                folder = tmp_path / f"run-{row}-{seed}"
                started = (LOCK + 24 * HOUR).timestamp()
                write_run_json(str(folder), seed=seed, started=started, config="config.yaml", **eval(f"dict({call})"))
                values = {"accuracy": [0.93, 0.90, 0.91][row] + seed / 1000, "peak memory": [4, 8, 4][row] + seed / 100}
                (folder / "metrics.json").write_text(json.dumps(values), encoding="utf-8")
                folders.append(str(folder))

    clock.set(LOCK + 48 * HOUR)
    text = out("run", "import", *folders, "--point", "P0001")
    assert "All planned results are in." in text and "needs your answer" not in text
    assert {run["provenance"] for run in as_json("run", "list")["items"]} == {"complete"}
    text = out("exp", "check", "P0001")
    assert "Different from the plan" not in text and "needs your answer" not in text
    printed = next(line for line in text.splitlines() if "orange point evidence" in line)
    text = out(*shlex.split(printed)[1:], "--rigor", "all=yes", "--yes")
    assert "Metric pre-registered: passed (from the experiment plan)" in text and "Evidence strength 4/5" in text

    out("exp", "edit", "P1", "--file", write_plan(tmp_path, seeds=5, budget="PRIVATE BUDGET"))
    out("exp", "lock", "P1", "--reason", "more seeds", "--yes")
    now = as_json("exp", "plan", "P0001")["current"]
    assert now["version"] == 2 and now["file"] == "ok"
    for option, plans in (([], {first["sha256"], now["sha256"]}), (["--no-plan"], set())):
        package = tmp_path / f"package{len(option)}"
        out("repro", "export", "--run", "R0001", "--run", "R0004", "--out", str(package), *option)
        found = package.glob("**/contract*.yaml")
        assert {hashlib.sha256(path.read_bytes()).hexdigest() for path in found} == plans
        everything = b"".join(path.read_bytes() for path in package.rglob("*") if path.is_file())
        assert (b"PRIVATE BUDGET" in everything) == bool(plans)
        readme = (package / "README.md").read_text(encoding="utf-8")
        assert readme.count("version 1, by the start time in run.json") == (2 if plans else 0)


@pytest.mark.parametrize("lang", ["en", "zh-CN"])
def test_the_plan_printed_in_the_guide_can_be_locked(project: Path, tmp_path: Path, lang: str) -> None:
    (tmp_path / "plan.yaml").write_text(guide_block(lang, "yaml", "hypothesis:"), encoding="utf-8")
    text = out("exp", "edit", "P0001", "--file", str(tmp_path / "plan.yaml"))
    assert "This plan asks for 7 results" in text and "Ready to lock" in text
    plan = as_json("exp", "lock", "P0001", "--yes")["current"]["plan"]
    assert [m["better"] for m in plan["metrics"]] == ["lower", "higher"] and plan["seeds"] == 3


def test_a_folder_that_cannot_be_imported_does_not_stop_the_others(
    project: Path, tmp_path: Path, clock: FrozenClock
) -> None:
    clock.set(LOCK + 48 * HOUR)
    one, two = (results(tmp_path, name, None, seed, {"acc": 0.9}) for seed, name in enumerate(("one", "two")))
    broken = tmp_path / "broken"
    broken.mkdir()
    folders = [one, str(broken), str(tmp_path / "gone"), two]
    text = out("run", "import", *folders, "--title", "Both", code=1)
    assert "2 of 4 folders imported." in text
    after = text.split("Not imported:")[1]
    assert f"{broken}: " in after and "gone does not exist" in after and one not in after
    runs = as_json("run", "list")["items"]
    assert len(runs) == 2 and len({run["experiment_id"] for run in runs}) == 1
    body = as_json("run", "import", *folders, code=1)
    assert body["items"] == [] and len(body["errors"]) == 4
    assert body["errors"][0]["code"] == "run.already_imported"
    assert as_json("run", "import", str(tmp_path / "gone"), code=1)["error"]["code"] == "cli.path_missing"


def test_say_what_runs_are(project: Path, tmp_path: Path, clock: FrozenClock) -> None:
    clock.set(LOCK)
    locked(tmp_path, datasets=[{"name": "CIFAR-100"}, {"name": "SVHN"}])
    clock.set(LOCK + 48 * HOUR)
    folders = [results(tmp_path, f"r{s}", None, s, {"accuracy": 0.9}) for s in (1, 2)]
    text = out("run", "import", *folders, "--point", "P0001")
    assert "R0001: not yet matched to the plan" in text and "(folder r1)" in text
    assert "What are these runs in the plan: R0001 (folder r1), R0002 (folder r2)?" in text
    text = out("exp", "check", "P0001")
    assert "orange exp assign R0001 R0002 --as NAME" in text
    assert "NAME is one of: method, Dense transformer, without the gate." in text

    text = out("exp", "assign", "R1", "R2", "--as", "dense", code=1)
    assert "The plan has no “dense”. It has: method, Dense transformer, without the gate." in text
    text = out("exp", "assign", "R1", "R2", "--as", "dense-transformer")
    assert "R0001: Dense transformer\n" in text
    asked = "Which dataset did these runs use: R0001 (folder r1), R0002 (folder r2)?"
    assert f"\n{asked}\n" in text  # not only how to answer it
    assert text.endswith("\nHow to answer: orange exp check P0001\n")
    text = out("exp", "check", "P0001")
    assert "orange exp assign R0001 R0002 --data NAME" in text and "NAME is one of: CIFAR-100, SVHN." in text
    text = out("exp", "assign", "R1", "--data", "svhn")
    assert "R0001: Dense transformer (SVHN)" in text
    assert "R0001: Our method (SVHN)" in out("exp", "assign", "R1", "--as", "method")  # the dataset stays
    bad = out("exp", "assign", "R1", "--data", "mnist", code=1)
    assert "  mnist: The plan in force does not name this." in bad

    text = out("exp", "assign", "R2", "--not-in-plan", "--why", "a test of the script")
    assert "R0002: not part of the plan" in text
    day = f"{utcnow().astimezone():%Y-%m-%d}"  # the user's own day
    assert f"R0002 (set aside from the plan on {day}: a test of the script)" in out("exp", "check", "P0001")
    assert "--as" in out("exp", "assign", "R2", "--data", "SVHN", code=1)
    assert "R0002: not yet matched" in out("exp", "assign", "R2", "--reset")
    for args in (["--as", "method", "--reset"], [], ["--as", "method", "--why", "x"]):
        assert run_cli(["exp", "assign", "R1", *args]).exit_code == 2
    out("run", "import", results(tmp_path, "alone", None, 9, {"accuracy": 1}), "--title", "No point")
    assert "belong to no research point: R0003" in out("exp", "assign", "R1", "R3", "--as", "method", code=1)


def test_answers_for_one_dataset_keep_those_for_the_others(project: Path, tmp_path: Path, clock: FrozenClock) -> None:
    clock.set(LOCK)
    locked(tmp_path, datasets=[{"name": "CIFAR-100"}, {"name": "SVHN"}])
    clock.set(LOCK + 48 * HOUR)
    folders = [results(tmp_path, "a", "method", 1, {"acc": 0.9})]
    folders.append(results(tmp_path, "b", "method", 1, {}, labels={"plan": "method", "dataset": "svhn"}))
    splits = [{"name": "top1", "value": value, "split": split} for split, value in (("test", 0.8), ("val", 0.7))]
    (tmp_path / "b" / "metrics.jsonl").write_text("\n".join(map(json.dumps, splits)), encoding="utf-8")
    out("run", "import", *folders, "--point", "P0001")
    text = out("exp", "metric", "P0001", "accuracy", "--is", "acc", "--data", "cifar100")
    assert "accuracy in the results: acc (CIFAR-100)." in text
    assert "orange exp metric P0001 accuracy --is NAME --data SVHN" in text  # only what is open
    text = out("exp", "metric", "P0001", "accuracy", "--is", "top1", "--data", "SVHN")
    assert "acc (CIFAR-100), top1 (SVHN)" in text
    assert "orange exp metric P0001 accuracy --is top1 --split SPLIT --data SVHN" in text
    text = out("exp", "metric", "P0001", "accuracy", "--is", "top1", "--split", "test", "--data", "SVHN")
    assert "acc (CIFAR-100), top1 (test, SVHN)" in text and "?" not in text
    assert as_json("exp", "check", "P0001")["comparison"]["questions"][0]["metric"] == "peak memory"

    text = out("exp", "metric", "P0001", "accuracy", "--is", "acc")
    assert "accuracy in the results: acc." in text
    text = out("exp", "metric", "P0001", "accuracy", "--is", "top1", "--split", "test", "--data", "SVHN")
    assert "acc, top1 (test, SVHN)" in text and "start again with --reset" in text
    assert "not measured" in out("exp", "metric", "P0001", "accuracy", "--none")
    assert "was not measured, as you said" in out("exp", "check", "P0001")
    assert "Nothing is said about accuracy" in out("exp", "metric", "P0001", "accuracy", "--reset")
    for args in (["--none", "--data", "SVHN"], [], ["--is", "acc", "--none"]):
        assert run_cli(["exp", "metric", "P0001", "accuracy", *args]).exit_code == 2


def test_what_differs_from_the_plan(project: Path, tmp_path: Path, clock: FrozenClock) -> None:
    locked(tmp_path)
    clock.set(LOCK + 48 * HOUR)
    folders = [
        results(tmp_path, "early", "method", 1, {"accuracy": 1, "peak_memory": 4}, started_at="2026-12-01T10:00:00Z"),
        results(tmp_path, "other", "method", 2, {"accuracy": 1}, labels={"plan": "method", "dataset": "ImageNet"}),
        results(tmp_path, "lacks", "method", 3, {"accuracy": 1}, started_at=None),
        results(tmp_path, "failed", "method", 3, {"accuracy": 1}, exit_code=1),
    ]
    out("run", "import", *folders, "--point", "P0001")
    text = out("exp", "check", "P0001")
    assert "Times do not fit. Version 1 was locked" in text and "By the times in run.json, the first run (R0001)" in text
    assert "R0001: older than the plan." in text and "or started before that by the times in run.json." in text
    assert "R0002: dataset not in the plan, ImageNet. Not counted." in text
    assert "R0003: no value for peak memory." in text and "orange exp metric P0001 'peak memory' --is NAME" in text
    assert "Before or after the lock is open for R0003 (no start time)." in text
    assert "Not counted: R0004 (did not finish successfully" in text
    out("exp", "edit", "P0001", "--file", write_plan(tmp_path, seeds=2))
    out("exp", "lock", "P0001", "--yes", "--reason", "out of hours")
    text = out("exp", "check", "P0001")
    assert "when version 2 was locked" in text and "It changed: Random seeds. Reason: out of hours" in text
    assert "a note" not in text
    (project / as_json("exp", "plan", "P0001")["current"]["path"]).write_text("mine", encoding="utf-8")
    assert "was changed by hand; the plan in Orange is unchanged." in out("exp", "check", "P0001")


def test_the_plan_of_the_target(project: Path, tmp_path: Path) -> None:
    out("venue", "target", "add", "venue/iclr", "--priority", "primary")
    text = out("exp", "edit", "P0001", "--file", write_plan(tmp_path, seeds=2, ablations=[]))
    expected = "expects an evidence strength of 4: at least 3 seeds and one ablation. This plan has 2 seeds. This plan has"
    assert f"{expected} no ablation." in text
    zh = out("--lang", "zh-CN", "exp", "edit", "P0001", "--file", write_plan(tmp_path, seeds="none"))
    assert "至少 3 个种子和一个消融实验。这份计划没有随机种子。\n" in zh and "一次运行可以包含多个结果" in zh
    assert "expects an evidence" not in out("exp", "edit", "P0001", "--file", write_plan(tmp_path))


def test_the_sheet_as_a_file(project: Path, tmp_path: Path) -> None:
    out("exp", "export", "P0001")
    assert "DRAFT" in (project / "P0001-plan-draft.md").read_text(encoding="utf-8")
    locked(tmp_path)
    assert "P0001-plan-v1.md" in out("exp", "export", "P0001")
    sheet = (project / "P0001-plan-v1.md").read_text(encoding="utf-8")
    assert "already exists" in out("exp", "export", "P0001", code=1)
    assert out("exp", "export", "P0001", "-o", "-") == sheet
    out("--lang", "zh-CN", "exp", "export", "P0001", "-o", str(tmp_path / "zh.md"), "--version", "1")
    assert "要做的运行" in (tmp_path / "zh.md").read_text(encoding="utf-8")
    assert "cannot be written" in out("exp", "export", "P0001", "-o", str(tmp_path / "no" / "x.md"), code=1)


def test_results_that_cannot_be_read(project: Path, tmp_path: Path) -> None:
    locked(tmp_path)
    ledger = project / "results" / "ledger.jsonl"
    ledger.unlink(missing_ok=True)
    ledger.mkdir(parents=True)
    assert "Orange cannot read the results" in out("exp", "check", "P0001", code=1)
    assert "Version: 1" in out("exp", "plan", "P0001")


def test_a_start_is_shown_as_it_stands_in_run_json(
    ow: Any, tmp_path: Path, clock: FrozenClock, shanghai: None
) -> None:
    """``datetime.now().isoformat()`` names no zone: read as UTC, and shown as local time, it was eight hours later."""
    locked(tmp_path)  # 01:12 in Shanghai
    clock.set(LOCK + HOUR)
    out("run", "import", results(tmp_path, "a", "method", 1, {"acc": 1}, started_at="2027-01-01T01:20:15"), "--point", "P1")
    text = out("exp", "check", "P1")
    assert "Version 1 was locked 2027-01-01 01:12." in text
    assert "the first run (R0001) started 2027-01-01 01:20, read as UTC because run.json names no time zone." in text
    zh = out("--lang", "zh-CN", "exp", "check", "P1")
    assert "最早的运行（R0001）在 2027-01-01 01:20 开始（run.json 没有写时区，按 UTC 读取）。" in zh
    assert "09:20" not in text + zh

    clock.set(LOCK + 48 * HOUR)
    runs = ow.workspace.state.experiments.runs
    runs["R0001"] = runs["R0001"].model_copy(update={"start_check": None})  # imported by an older Orange
    text = out("exp", "check", "P1")
    assert "started 2027-01-01 01:20 (UTC); an older version of Orange imported it" in text
    assert "without a time zone" not in text and "R0001 (imported by an older version of Orange" in text
    day = results(tmp_path, "b", "method", 2, {"acc": 1}, started_at="2027-01-01")
    out("run", "import", day, "--point", "P1")
    assert "(R0002) started 2027-01-01 00:00 (UTC); run.json names no minutes." in out("exp", "check", "P1")


def test_a_start_with_a_zone_is_shown_in_local_time(
    project: Path, tmp_path: Path, clock: FrozenClock, shanghai: None
) -> None:
    locked(tmp_path)
    clock.set(LOCK + 48 * HOUR)
    out("run", "import", results(tmp_path, "a", "method", 1, {"acc": 1}), "--point", "P1")
    assert "(R0001) started 2027-01-02 01:12.\n" in out("exp", "check", "P1")


def test_a_terminal_shows_the_texts_as_they_were_written(
    ow: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def terminal(*, stderr: bool = False) -> Console:
        stream = sys.stderr if stderr else sys.stdout
        return Console(file=stream, force_terminal=True, color_system=None, width=300, markup=False, highlight=False)

    written = ["[DEMO] when latency<baseline and accuracy>0.9", "a*b*c, _all_, `k`, [x](y) &lt; 1", "- 0.5 points", "2. x"]
    text, name = "\n".join(written), "acc<top1> *b*"
    ow.points.update_fields("P0001", {"method": text})
    plan = {"success": text, "stop": f"{text}\x1b[2J", "metrics": [{"name": name, "better": "higher", "note": "<b>"}]}
    out("exp", "edit", "P1", "--file", write_plan(tmp_path, **plan))
    monkeypatch.setattr(state, "_make_console", terminal)
    for args, options in ((["exp", "plan", "P1"], {}), (["exp", "lock", "P1"], {"input": "y\n"})):
        shown = out(*args, **options)
        lines = [" ".join(line.split()) for line in shown.splitlines()]
        for line in written[:-1]:
            assert lines.count(line) == 3, line
        assert lines.count("2. x") == 2 and "2. x\ufffd[2J" in lines
        assert any(f"{name}: higher is better; <b>" in line for line in lines)
        assert "\x1b[2J" not in shown


def test_the_lock_of_a_later_version_names_the_runs_that_it_does_not_change(
    project: Path, tmp_path: Path, clock: FrozenClock
) -> None:
    clock.set(LOCK - HOUR)
    early = {"started_at": (LOCK - 2 * HOUR).timestamp()}
    old = results(tmp_path, "old", "method", 1, {"acc": 1}, **early)
    out("run", "import", old, "--point", "P0001", "--title", "Old")
    clock.set(LOCK)
    out("exp", "edit", "P1", "--file", write_plan(tmp_path))
    text = out("exp", "lock", "P1", "--yes", "--count-earlier-runs")
    assert "1  " not in text and "2  " not in text and "Count them." in text
    assert as_json("exp", "check", "P1")["comparison"]["got"] == 1  # counted, as asked for

    change = ["exp", "edit", "P1", "--file", write_plan(tmp_path, metrics=[{"name": "f1", "better": "higher"}])]
    out(*change)
    assert "already" not in out("exp", "lock", "P1", input="f1 is what matters\nn\n", code=1)  # R0001 is older than all
    clock.set(LOCK + 48 * HOUR)
    folders = [results(tmp_path, "new", "method", 2, {"acc": 1}), results(tmp_path, "unsaid", None, 3, {"acc": 1})]
    out("run", "import", *folders, "--point", "P0001")
    text = out("exp", "lock", "P1", input="f1 is what matters\nn\n", code=1)
    assert "2 runs are there already: R0002, R0003." in text and "the version in force when it started" in text
    zh = out("--lang", "zh-CN", "exp", "lock", "P1", "--yes", "--reason", "f1")
    assert "已有 2 次运行：R0002、R0003。" in zh


def test_a_new_version_shows_what_changed_on_the_card(ow: Any, tmp_path: Path) -> None:
    ow.points.update_fields("P0001", {"method": "Each token keeps its k strongest keys."})
    locked(tmp_path)
    ow.points.update_fields("P0001", {"method": "Keys are learned per layer."})
    assert "The card has another hypothesis or method" in out("exp", "plan", "P1")
    assert "The card has another hypothesis or method" in out("exp", "check", "P1")
    text = out("exp", "lock", "P1", input="the method is another one\ny\n")
    assert "Changed since version 1: Method." in text and "Keys are learned per layer." in text
    assert text.index("Keys are learned") < text.index("Lock version 2?")


def test_texts_that_are_too_long_are_named(project: Path, tmp_path: Path, clock: FrozenClock) -> None:
    locked(tmp_path)
    assert "Note: Too long: at most 2,000 characters." in out(
        "exp", "verdict", "P1", "reached", "--note", "x" * 2001, code=1
    )
    out("exp", "edit", "P1", "--file", write_plan(tmp_path, seeds=5))
    text = out("exp", "lock", "P1", "--yes", "--reason", "x" * 1001, code=1)
    assert "Why the plan changes: Too long: at most 1,000 characters." in text and "reason: too_long" not in text
    zh = out("--lang", "zh-CN", "exp", "lock", "P1", "--yes", "--reason", "原" * 1001, code=1)
    assert "为什么修改计划：太长：最多 1,000 个字符。" in zh.replace(": ", "：")
    clock.set(LOCK + 48 * HOUR)
    out("run", "import", results(tmp_path, "a", "method", 1, {"acc": 1}), "--point", "P1")
    text = out("exp", "assign", "R1", "--not-in-plan", "--why", "x" * 501, code=1)
    assert "Too long: at most 500 characters." in text and "xxx" not in text


def test_a_run_that_does_not_count_says_why(project: Path, tmp_path: Path, clock: FrozenClock) -> None:
    locked(tmp_path)
    clock.set(LOCK + 48 * HOUR)
    data = {"labels": {"plan": "method", "dataset": "ImageNet"}}
    folders = [
        results(tmp_path, "open", "method", 1, {"accuracy": 1}, exit_code=None),
        results(tmp_path, "other", None, 2, {"accuracy": 1}, **data),
        results(tmp_path, "good", "method", 3, {"accuracy": 1}),
    ]
    text = out("run", "import", *folders, "--point", "P1")
    assert "R0001: Our method (CIFAR-100). Not counted (did not finish successfully" in text
    assert "R0002: Our method. Not counted (dataset not in the plan)." in text
    assert "R0003: Our method (CIFAR-100)\n" in text and "1 of 7 results in" in text
    assert "R0001: Dense transformer (CIFAR-100). Not counted (" in out("exp", "assign", "R1", "--as", "dense transformer")
    out("run", "mark", "R3", "void", "--reason", "wrong data")
    zh = out("--lang", "zh-CN", "exp", "assign", "R3", "--as", "method")
    assert "R0003：本文方法（CIFAR-100）。不计入（已作废）。" in zh


def test_an_archived_point_gets_no_commands_that_are_refused(
    ow: Any, tmp_path: Path, clock: FrozenClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    locked(tmp_path)
    clock.set(LOCK + 48 * HOUR)
    out("run", "import", *seven(tmp_path), results(tmp_path, "unsaid", None, 9, {"x": 1}), "--point", "P1")
    out("exp", "edit", "P1", "--file", write_plan(tmp_path, seeds=5))
    empty = ow.points.add_user_point("Another idea").id
    for pid in ("P0001", empty):
        ow.points.archive(pid)
    editor(tmp_path, monkeypatch, "")
    for args in (["plan", "P1"], ["check", "P1"], ["plan", empty]):
        text = out("exp", *args)
        assert "The research point is archived. Its plan can be read" in text
        assert "orange exp " not in text and "orange point evidence" not in text and "orange run import" not in text
    text = out("exp", "check", "P1")
    assert "What are these runs in the plan: R0008 (folder unsaid)?" in text and "4.020 ± 0.010 (3)" in text
    for args in (["edit", "P1"], ["edit", "P1", "--discard"], ["lock", "P1"]):
        text = out("exp", *args, code=1)
        assert "Restore it before you change its experiment plan." in text and "Lock version" not in text
    assert not (tmp_path / "opened").exists()  # nothing is typed in vain


def test_a_rename_needs_one_answer_for_all_its_runs(project: Path, tmp_path: Path, clock: FrozenClock) -> None:
    """The name that the plan no longer has is not sent again by a command in which the user did not type it."""
    two = [{"name": "toy"}, {"name": "SVHN"}]
    locked(tmp_path, datasets=two)
    clock.set(LOCK + 48 * HOUR)
    folders = [results(tmp_path, f"r{s}", None, s, {"accuracy": 0.9}) for s in (1, 2, 3)]
    out("run", "import", *folders, "--point", "P0001")
    out("exp", "assign", "R1", "R2", "--as", "dense transformer", "--data", "SVHN")
    out("exp", "assign", "R3", "--as", "dense transformer", "--data", "toy")
    changed = {"baselines": [{"name": "Dense (official)"}], "datasets": [{"name": "toy"}, {"name": "SVHN cropped"}]}
    out("exp", "edit", "P1", "--file", write_plan(tmp_path, **changed))
    out("exp", "lock", "P1", "--yes", "--reason", "clearer names")
    assert "orange exp assign R0001 R0002 R0003 --as NAME" in out("exp", "check", "P1")
    text = out("exp", "assign", "R1", "R2", "R3", "--as", "Dense (official)")
    assert "R0001: Dense (official)\n" in text and "R0003: Dense (official) (toy)" in text
    assert "orange exp assign R0001 R0002 --data NAME" in out("exp", "check", "P1")
    assert "R0002: Dense (official) (SVHN cropped)" in out("exp", "assign", "R1", "R2", "r0001", "--data", "svhn cropped")


def test_an_answer_about_a_void_run_does_not_stop_the_next_one(
    project: Path, tmp_path: Path, clock: FrozenClock
) -> None:
    locked(tmp_path, datasets=[{"name": "toy"}, {"name": "SVHN"}])
    clock.set(LOCK + 48 * HOUR)
    labels = [{"labels": {"plan": "method", "dataset": name}} for name in ("toy", "SVHN")]
    folders = [results(tmp_path, n, None, 1, {n: 0.9}, **label) for n, label in zip(("acc", "top1"), labels, strict=True)]
    out("run", "import", *folders, "--point", "P0001")
    out("exp", "metric", "P1", "accuracy", "--is", "acc", "--data", "toy")
    out("run", "mark", "R1", "void", "--reason", "wrong data")
    assert "acc (toy), top1 (SVHN)" in out("exp", "metric", "P1", "accuracy", "--is", "top1", "--data", "SVHN")


def test_a_name_that_begins_with_a_minus(project: Path, tmp_path: Path, clock: FrozenClock) -> None:
    locked(tmp_path, metrics=[{"name": "-ELBO", "better": "lower"}])
    clock.set(LOCK + 48 * HOUR)
    out("run", "import", *seven(tmp_path), "--point", "P0001")
    text = out("exp", "check", "P1")
    command = printed(text, "orange exp metric")
    assert "-ELBO in the results: acc." in out(*["acc" if part == "NAME" else part for part in command])
    assert "orange exp metric" not in out("exp", "check", "P1")


def printed(text: str, start: str) -> list[str]:
    """The arguments of the one command in ``text`` that begins with ``start``."""
    [line] = [line for line in text.splitlines() if start in line]
    return shlex.split(line[line.index(start) :])[1:]


def test_a_firm_no_names_the_command_that_repairs_it(project: Path, tmp_path: Path, clock: FrozenClock) -> None:
    """The files hold two metrics, and the planned name stands for the wrong one."""
    locked(tmp_path, metrics=[{"name": "acc", "better": "higher"}])
    clock.set(LOCK + 48 * HOUR)
    folders = [
        results(tmp_path, f"{plan}-{s}", plan, s, {"acc": 0.5, "f1": value + s / 1000})
        for plan, value in (("method", 0.9), ("dense transformer", 0.8))
        for s in (1, 2, 3)
    ]
    out("run", "import", *folders, "--point", "P0001")
    command = printed(out("exp", "check", "P1"), "orange point evidence")
    command[command.index("acc")] = "f1"
    text = out(*command, "--rigor", "all=yes", "--dry-run")
    assert "Metric pre-registered: failed" in text and "--note" not in text  # a note would not change it
    repair = printed(text, "orange exp metric")
    assert repair == ["exp", "metric", "P0001", "acc", "--is", "f1"]
    out(*repair)
    text = out(*command, "--rigor", "all=yes", "--dry-run")
    assert "Metric pre-registered: passed (from the experiment plan)" in text and "orange exp metric" not in text

    out("exp", "metric", "P1", "acc", "--is", "f1", "--is", "acc")
    text = out(*command, "--rigor", "all=yes", "--dry-run")  # now two values may be meant
    assert "What is open, and how to answer it: orange exp check P0001" in text and "orange exp metric" not in text

    # with several planned metrics the user says which one it is
    metrics = [{"name": "acc", "better": "higher"}, {"name": "recall", "better": "higher"}]
    out("exp", "metric", "P1", "acc", "--reset")
    out("exp", "edit", "P1", "--file", write_plan(tmp_path, metrics=metrics))
    out("exp", "lock", "P1", "--yes", "--reason", "recall too")
    zh = out("--lang", "zh-CN", *command, "--dry-run")
    assert "只是名称不同（只针对一个数据集时加上 --data）：orange exp metric P0001 acc --is f1" in zh


@pytest.mark.parametrize("version", [0, 1])
def test_a_no_that_a_note_can_correct_names_the_options(
    project: Path, tmp_path: Path, clock: FrozenClock, version: int
) -> None:
    """The runs started before the plan (0), or while an earlier version was in force (1)."""
    metrics = [{"name": "acc", "better": "higher"}]
    locked(tmp_path, metrics=metrics if version == 0 else [{"name": "loss", "better": "lower"}])
    if version:
        clock.set(LOCK + 2 * HOUR)
        out("exp", "edit", "P1", "--file", write_plan(tmp_path, metrics=metrics))
        out("exp", "lock", "P1", "--yes", "--reason", "loss says little")
    clock.set(LOCK + 48 * HOUR)
    start = {"started_at": (LOCK + (1 if version else -1) * HOUR).timestamp()}
    folders = [
        results(tmp_path, f"{plan}-{s}", plan, s, {"acc": value + s / 1000, "loss": 1}, **start)
        for plan, value in (("method", 0.9), ("dense transformer", 0.8))
        for s in (1, 2, 3)
    ]
    out("run", "import", *folders, "--point", "P0001")
    command = [*printed(out("exp", "check", "P1"), "orange point evidence"), "--rigor", "all=yes", "--dry-run"]
    text = out(*command)
    assert "Metric pre-registered: failed" in text and "orange exp metric" not in text
    options = printed(text.replace("TEXT: --rigor", "TEXT: x --rigor"), "x --rigor")
    assert options.count("--note") == 1 + version
    text = out(*command, *(part.replace("TEXT", "proposal of 2026-11-02") for part in options))
    assert "Metric pre-registered: passed (your statement) — proposal of 2026-11-02" in text and "TEXT" not in text


def test_the_evidence_command_names_the_split(project: Path, tmp_path: Path, clock: FrozenClock) -> None:
    locked(tmp_path, metrics=[{"name": "acc", "better": "higher"}])
    clock.set(LOCK + 48 * HOUR)
    for plan, value in (("method", 0.9), ("dense transformer", 0.8)):
        folder = Path(results(tmp_path, plan, plan, 1, {}))
        rows = [{"name": "acc", "value": value + d, "split": split} for split, d in (("test", 0), ("val", 0.1))]
        (folder / "metrics.jsonl").write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
        out("run", "import", str(folder), "--point", "P0001")
    out("exp", "metric", "P1", "acc", "--is", "acc", "--split", "test")
    command = printed(out("exp", "check", "P1"), "orange point evidence")
    assert command[command.index("--split") + 1] == "test"
    assert "0.8" in out(*command, "--dry-run")


def test_a_value_without_a_split_can_be_named(project: Path, tmp_path: Path, clock: FrozenClock) -> None:
    locked(tmp_path, metrics=[{"name": "acc", "better": "higher"}], ablations=[])
    clock.set(LOCK + 48 * HOUR)
    both = [{"name": "acc", "value": 0.91, "split": "test"}, {"name": "acc", "value": 0.97, "split": "val"}]
    folder = Path(results(tmp_path, "ours", "method", 1, {}))
    (folder / "metrics.jsonl").write_text("\n".join(map(json.dumps, both)), encoding="utf-8")
    out("run", "import", str(folder), "--point", "P0001")
    how = 'For the value without a data split write: --split ""'
    text = out("exp", "check", "P1")
    assert "SPLIT is one of the splits above." in text and how not in text  # every value has one
    out("run", "import", results(tmp_path, "dense", "dense transformer", 1, {"acc": 0.89}), "--point", "P0001")
    text = out("exp", "check", "P1")
    command = printed(text, "orange exp metric")
    assert how in text and command[-1] == "SPLIT"
    assert "acc in the results: acc." in out(*command[:-1], "")
    assert _means(as_json("exp", "check", "P1")) == [None, 0.89]


def _means(view: dict[str, Any]) -> list[float | None]:
    return [row["mean"] for table in view["comparison"]["numbers"] for row in table["rows"]]


def test_an_answer_is_taken_back_after_the_metric_was_respelled(
    project: Path, tmp_path: Path, clock: FrozenClock
) -> None:
    locked(tmp_path, metrics=[{"name": "peak memory", "better": "lower"}], ablations=[])
    clock.set(LOCK + 48 * HOUR)
    out("run", "import", results(tmp_path, "ours", "method", 1, {"mem_gb": 4.02}), "--point", "P0001")
    out("exp", "metric", "P1", "peak memory", "--is", "mem_gb")
    out("exp", "edit", "P1", "--file", write_plan(tmp_path, metrics=[{"name": "Peak memory", "better": "lower"}], ablations=[]))
    out("exp", "lock", "P1", "--yes", "--reason", "a capital letter")
    assert _means(as_json("exp", "check", "P1"))[0] == 4.02
    assert "Nothing is said about Peak memory now." in out("exp", "metric", "P1", "Peak memory", "--reset")
    assert _means(as_json("exp", "check", "P1"))[0] is None


def test_the_printed_evidence_command_says_what_it_compares(project: Path, tmp_path: Path, clock: FrozenClock) -> None:
    metrics = [{"name": "acc", "better": "higher"}]
    locked(tmp_path, metrics=metrics, ablations=[])
    clock.set(LOCK + 48 * HOUR)
    values = {"method": {"acc": 0.93, "mem": 4}, "Dense transformer": {"acc": 0.9}, "CNN": {"acc": 0.8, "mem": 8}}
    folders = [results(tmp_path, name, name, 1, found) for name, found in values.items()]
    out("run", "import", *folders, "--point", "P0001")
    assert "its own command" not in out("exp", "check", "P1")  # there is only this one
    two = [{"name": "Dense transformer"}, {"name": "CNN"}]
    out("exp", "edit", "P1", "--file", write_plan(tmp_path, metrics=metrics, baselines=two, ablations=[]))
    out("exp", "lock", "P1", "--yes", "--reason", "one more baseline")
    text = out("exp", "check", "P1")
    assert printed(text, "orange point evidence")[-2:] == ["--baseline", "R0002"]
    line = "What this command compares your method with: Dense transformer (CIFAR-100). Each other planned comparison needs"
    assert line in text
    metrics.append({"name": "mem", "better": "lower"})  # the first baseline has no value for it
    out("exp", "edit", "P1", "--file", write_plan(tmp_path, metrics=metrics, baselines=two, ablations=[]))
    out("exp", "lock", "P1", "--yes", "--reason", "memory too")
    line = "What these commands compare your method with: acc: Dense transformer (CIFAR-100); mem: CNN (CIFAR-100)."
    assert line in out("exp", "check", "P1")


def test_the_command_for_a_missing_value_keeps_the_answers(project: Path, tmp_path: Path, clock: FrozenClock) -> None:
    locked(tmp_path, metrics=[{"name": "accuracy", "better": "higher"}])
    clock.set(LOCK + 48 * HOUR)
    folders = [results(tmp_path, n, "method", s, {n: 0.9}) for s, n in enumerate(("acc", "top1"), 1)]
    out("run", "import", *folders, "--point", "P0001")
    out("exp", "metric", "P1", "accuracy", "--is", "acc")
    text = out("exp", "check", "P1")
    assert "R0002: no value for accuracy." in text
    command = printed(text, "orange exp metric")
    assert command == ["exp", "metric", "P0001", "accuracy", "--is", "acc", "--is", "NAME"]
    out("exp", "metric", "P1", "accuracy", "--is", "acc", "--data", "CIFAR-100")
    text = out("exp", "check", "P1")
    assert "R0002: no value for accuracy." in text and "replaces" not in text
    assert printed(text, "orange exp metric") == [*command, "--data", "CIFAR-100"]


def test_the_command_for_a_missing_value_keeps_the_answers_of_every_dataset(
    project: Path, tmp_path: Path, clock: FrozenClock
) -> None:
    """One file with both datasets; then a run with another name. What the plain command would forget is named."""
    sets = ["CIFAR-100", "SVHN"]
    locked(tmp_path, metrics=[{"name": "accuracy", "better": "higher"}], datasets=[{"name": n} for n in sets])
    clock.set(LOCK + 48 * HOUR)
    labels = {"plan": "method", "dataset": "; ".join(sets)}
    folders = [results(tmp_path, "a", None, 1, {f"{n}/acc": 0.9 for n in sets}, labels=labels)]
    folders.append(results(tmp_path, "b", None, 2, {"top1": 0.8}, labels={"plan": "method", "dataset": "SVHN"}))
    out("run", "import", *folders, "--point", "P0001")
    for name in sets:
        assert "no longer counts" not in out("exp", "metric", "P1", "accuracy", "--is", f"{name}/acc", "--data", name)
    command = printed(out("exp", "check", "P1"), "orange exp metric")
    assert command == ["exp", "metric", "P0001", "accuracy", "--is", "SVHN/acc", "--is", "NAME", "--data", "SVHN"]
    text = out(*(part.replace("NAME", "top1") for part in command))
    assert "CIFAR-100/acc (CIFAR-100), SVHN/acc (SVHN), top1 (SVHN)" in text and "no longer counts" not in text
    assert "no value for accuracy" not in out("exp", "check", "P1")
    text = out("exp", "metric", "P1", "accuracy", "--is", "top1")
    assert "What you said before no longer counts: CIFAR-100/acc (CIFAR-100), SVHN/acc (SVHN), top1 (SVHN)." in text
    text = out("exp", "metric", "P1", "accuracy", "--none")
    assert "What you said before no longer counts: top1." in text
    assert "no longer counts" not in out("exp", "metric", "P1", "accuracy", "--reset")


def test_a_command_that_replaces_an_answer_says_so(project: Path, tmp_path: Path, clock: FrozenClock) -> None:
    locked(tmp_path, metrics=[{"name": "accuracy", "better": "higher"}])
    clock.set(LOCK + 48 * HOUR)
    folders = [results(tmp_path, n, "method", s, {n: 0.9, "x": 1}) for s, n in enumerate(("acc", "top1"), 1)]
    folders.append(results(tmp_path, "both", "method", 3, {"acc": 0.9, "top1": 0.7}))
    out("run", "import", *folders, "--point", "P0001")
    assert "This replaces" not in out("exp", "check", "P1")  # nothing was said yet
    out("exp", "metric", "P1", "accuracy", "--is", "acc", "--is", "top1")
    text = out("exp", "check", "P1")  # R0003 holds both
    assert "This replaces what you said before: acc, top1." in text


def test_a_command_that_cannot_keep_two_splits_says_what_it_replaces() -> None:
    """The browser can name several splits of one dataset; one command names one."""
    said = [PlanValue(name="acc", split=split, dataset="SVHN") for split in ("test", "val")]
    view: Any = SimpleNamespace(point_id="P0001", values={"accuracy": SimpleNamespace(values=said)})
    command, replaces = exp._how_to_add(view, "Accuracy", ["SVHN"])
    assert printed(command, "orange exp metric") == ["exp", "metric", "P0001", "Accuracy", "--is", "acc", "--is", "NAME", "--data", "SVHN"]
    assert replaces == "This replaces what you said before: acc (test, SVHN), acc (val, SVHN)."


def test_a_column_without_numbers_says_why(project: Path, tmp_path: Path, clock: FrozenClock) -> None:
    locked(tmp_path, metrics=[{"name": n, "better": "higher"} for n in ("accuracy", "f1")], ablations=[])
    clock.set(LOCK + 48 * HOUR)
    folders = [results(tmp_path, str(s), "method", s, {"accuracy": 0.9, "f1": 0.8}) for s in (1, 2)]
    out("run", "import", *folders, "--point", "P0001")
    assert "no number, because" not in out("exp", "check", "P1")
    out("run", "import", results(tmp_path, "3", "method", 3, {"CIFAR-100/accuracy": 0.9, "f1": 0.8}), "--point", "P0001")
    text = out("exp", "check", "P1")
    assert "accuracy (CIFAR-100): no number, because it is not clear which value of the results it is." in text
    rows = text[text.index("\nNumbers") :]
    assert "accuracy (higher is better)" in " ".join(rows.split()) and "0.8 ± 0 (3)" in rows


def test_a_value_of_a_run_on_two_datasets_gets_its_command(project: Path, tmp_path: Path, clock: FrozenClock) -> None:
    locked(tmp_path, metrics=[{"name": "accuracy", "better": "higher"}], ablations=[])
    clock.set(LOCK + 48 * HOUR)
    labels = {"plan": "method", "dataset": "CIFAR-100; ImageNet"}
    out("run", "import", results(tmp_path, "a", None, 1, {"Accuracy": 0.9}, labels=labels), "--point", "P0001")
    text = out("exp", "check", "P1")
    assert "accuracy (CIFAR-100): it is not clear which dataset the value of R0001 is from, so it is left out here." in text
    command = printed(text, "orange exp metric")
    assert command == ["exp", "metric", "P0001", "accuracy", "--is", "Accuracy", "--data", "CIFAR-100"]
    out(*command)
    text = out("exp", "check", "P1")
    assert "it is not clear which dataset" not in text and "0.9 (1)" in text


def test_later_runs_on_another_dataset_are_asked_about(project: Path, tmp_path: Path, clock: FrozenClock) -> None:
    """The results name no dataset, and the metric is called alike in both batches. The commands are those printed."""
    datasets = [{"name": "CIFAR-100"}, {"name": "SVHN"}]
    locked(tmp_path, metrics=[{"name": "accuracy", "better": "higher"}], datasets=datasets, ablations=[])
    sides = (("method", 0.93), ("dense transformer", 0.9))

    def batch(name: str, minus: float) -> list[str]:
        made = [(p, s, {"acc": v - minus + s / 1000}) for p, v in sides for s in (1, 2, 3)]
        return [results(tmp_path, f"{name}-{p[0]}-{s}", p, s, v, labels={"plan": p}) for p, s, v in made]

    clock.set(LOCK + 48 * HOUR)
    out("run", "import", *batch("first", 0), "--point", "P0001")
    first = [f"R000{n}" for n in range(1, 7)]
    out("exp", "assign", *first, "--data", "CIFAR-100")
    command = [part.replace("NAME", "acc") for part in printed(out("exp", "check", "P1"), "orange exp metric")]
    assert command == ["exp", "metric", "P0001", "accuracy", "--is", "acc", "--data", "CIFAR-100"]
    out(*command)
    before = as_json("exp", "check", "P1")["comparison"]
    assert before["got"] == 6 and before["questions"] == []
    clock.set(LOCK + 168 * HOUR)
    text = out("run", "import", *batch("later", 0.3), "--point", "P0001")
    assert "Which dataset did these runs use: R0007" in text
    after = as_json("exp", "check", "P1")["comparison"]
    assert after["got"] == 6 and after["numbers"][0]["rows"] == before["numbers"][0]["rows"]
    assert [q["runs"] for q in after["questions"] if q["kind"] == "dataset_not_said"] == [[f"R{n:04d}" for n in range(7, 13)]]


def test_a_run_of_the_record_that_was_set_aside_later_is_named(
    project: Path, tmp_path: Path, clock: FrozenClock
) -> None:
    locked(tmp_path, metrics=[{"name": "accuracy", "better": "higher"}], ablations=[])
    clock.set(LOCK + 48 * HOUR)
    sides = (("method", 0.93), ("dense transformer", 0.9))
    folders = [results(tmp_path, f"{p[0]}-{s}", p, s, {"accuracy": v + s / 1000}) for p, v in sides for s in (1, 2, 3)]
    out("run", "import", *folders, "--point", "P0001")
    out(*printed(out("exp", "check", "P1"), "orange point evidence"), "--rigor", "all=yes", "--yes")
    said, enough = "Since the recording you have said something else about runs that it uses: R0002", "This is enough for"
    for command in (["exp", "check", "P1"], ["point", "show", "P1"], ["point", "evidence", "P1"]):
        assert said not in out(*command)
    assert enough in out("point", "show", "P1") and enough in out("point", "evidence", "P1")
    clock.set(LOCK + 72 * HOUR)
    text = " ".join(out("exp", "assign", "R0002", "--not-in-plan", "--why", "wrong learning rate").split())
    assert said in text and "wrong learning rate). The record has not changed. Record the evidence again" in text
    for command in (["exp", "check", "P1"], ["point", "show", "P1"], ["point", "evidence", "P1"]):
        text = " ".join(out(*command).split())
        assert said in text and enough not in text


def test_the_answers_about_a_value_also_say_what_they_do_to_the_record(
    project: Path, tmp_path: Path, clock: FrozenClock
) -> None:
    locked(tmp_path, metrics=[{"name": "accuracy", "better": "higher"}], ablations=[])
    clock.set(LOCK + 48 * HOUR)
    sides = (("method", 0.93), ("dense transformer", 0.9))
    values = [(p, s, {"acc": v + s / 1000, "top1": 0.5}) for p, v in sides for s in (1, 2, 3)]
    out("run", "import", *(results(tmp_path, f"{p[0]}-{s}", p, s, v) for p, s, v in values), "--point", "P0001")
    out("exp", "metric", "P1", "accuracy", "--is", "acc")
    out(*printed(out("exp", "check", "P1"), "orange point evidence"), "--yes")
    clock.set(LOCK + 72 * HOUR)
    text = " ".join(out("exp", "metric", "P1", "accuracy", "--is", "top1").split())
    assert "R0001, R0002, R0003, R0004, R0005, R0006 (you have named another value as the planned metric)" in text


@pytest.mark.parametrize(("other", "named"), [("val", "val"), (None, "no data split named")])
def test_evidence_names_the_split_of_runs_that_have_another_one(
    ow: Any, tmp_path: Path, clock: FrozenClock, other: str | None, named: str
) -> None:
    locked(tmp_path, metrics=[{"name": "accuracy", "better": "higher"}], ablations=[])
    clock.set(LOCK + 48 * HOUR)
    sides = (("method", 0.93, {"split": "test"}), ("dense transformer", 0.9, {"split": other} if other else {}))
    values = [(p, s, {"accuracy": {"value": v + s / 1000, **split}}) for p, v, split in sides for s in (1, 2, 3)]
    out("run", "import", *(results(tmp_path, f"{p[0]}-{s}", p, s, v) for p, s, v in values), "--point", "P0001")
    said = [{"name": "accuracy", "split": split} for split in ("test", other or "")]
    ow.plans.match("P0001", plan_seq=ow.plans.get("P0001").plan_seq, values={"accuracy": said})
    text = " ".join(out(*printed(out("exp", "check", "P1"), "orange point evidence"), "--dry-run").split())
    assert "accuracy · higher is better · test (not in every run)" in text and text.count(f"as accuracy ({named})") == 3
    assert "Not all values are from the same data split" in text


def test_void_runs_are_named_in_a_way_that_fits_several(project: Path, tmp_path: Path, clock: FrozenClock) -> None:
    locked(tmp_path)
    clock.set(LOCK + 48 * HOUR)
    out("run", "import", *(results(tmp_path, f"{s}", "method", s, {"accuracy": 0.9}) for s in (1, 2)), "--point", "P1")
    for run in ("R0001", "R0002"):
        out("run", "mark", run, "void", "--reason", "x")
    assert "Not counted: R0001, R0002 (void)." in out("exp", "check", "P1")


def test_a_fraction_beside_a_percentage_is_named(project: Path, tmp_path: Path, clock: FrozenClock) -> None:
    locked(tmp_path, metrics=[{"name": "accuracy", "better": "higher"}], ablations=[])
    clock.set(LOCK + 48 * HOUR)
    sides = (("method", 0.9), ("dense transformer", 90))
    folders = [results(tmp_path, f"{p[0]}-{s}", p, s, {"accuracy": v}) for p, v in sides for s in (1, 2, 3)]
    out("run", "import", *folders, "--point", "P0001")
    text = out("exp", "check", "P1")
    assert "accuracy (CIFAR-100): our method and Dense transformer are about a hundred times apart." in text
    text = " ".join(out(*printed(text, "orange point evidence"), "--dry-run").split())
    assert "The means of the two sides are about a hundred times apart." in text


@pytest.mark.parametrize("lang", ["en", "zh-CN"])
def test_a_metric_that_is_not_planned_is_refused_with_those_that_are(
    project: Path, tmp_path: Path, clock: FrozenClock, lang: str
) -> None:
    locked(tmp_path)
    text = out("--lang", lang, "exp", "metric", "P1", "推理時間", "--none", code=1)
    assert "推理時間" in text and "accuracy" in text and "peak memory" in text and "not in the plan" not in text


def test_values_with_the_planned_name_still_count_after_an_answer(
    project: Path, tmp_path: Path, clock: FrozenClock
) -> None:
    locked(tmp_path, metrics=[{"name": "accuracy", "better": "higher"}])
    clock.set(LOCK + 48 * HOUR)
    folders = [results(tmp_path, n, "method", s, {n: 0.9}) for s, n in enumerate(("accuracy", "acc"), 1)]
    out("run", "import", *folders, "--point", "P0001")
    text = out("exp", "metric", "P1", "accuracy", "--is", "acc")
    assert "accuracy in the results: acc, and values with the same name." in text


def test_runs_with_another_name_for_the_metric_reach_the_evidence(
    project: Path, tmp_path: Path, clock: FrozenClock
) -> None:
    locked(tmp_path, metrics=[{"name": "accuracy", "better": "higher"}], ablations=[])
    clock.set(LOCK + 48 * HOUR)
    runs = [("method", s, {"accuracy": 0.93 + s / 1000}) for s in (1, 2, 3)]
    runs += [("dense transformer", s, {"accuracy" if s == 1 else "acc": 0.9 + s / 1000}) for s in (1, 2, 3)]
    out("run", "import", *(results(tmp_path, f"{p[0]}-{s}", p, s, v) for p, s, v in runs), "--point", "P0001")
    text = out("exp", "check", "P1")
    assert "R0005, R0006: no value for accuracy." in text and "--baseline R0004\n" in text
    command = [part.replace("NAME", "acc") for part in printed(text, "orange exp metric")]
    out(*command[:-2], "--is", "accuracy", *command[-2:])
    command = printed(out("exp", "check", "P1"), "orange point evidence")
    assert command[command.index("--baseline") + 1] == "R0004,R0005,R0006"
    text = " ".join(out(*command, "--rigor", "all=yes", "--dry-run").split())
    assert "Metric pre-registered: passed (from the experiment plan)" in text and text.count("as acc") == 2


def test_an_answer_that_no_result_fits_is_refused_with_what_is_there(
    project: Path, tmp_path: Path, clock: FrozenClock
) -> None:
    locked(tmp_path, metrics=[{"name": "accuracy", "better": "higher"}])
    clock.set(LOCK + 48 * HOUR)
    folder = Path(results(tmp_path, "a", "method", 1, {"accuracy": 0.9}))
    rows = [{"name": "top5", "value": 0.99, "split": "val"}, {"name": "top5", "value": 0.98}]
    (folder / "metrics.jsonl").write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
    out("run", "import", str(folder), "--point", "P0001")
    text = out("exp", "metric", "P1", "accuracy", "--is", "top5", "--split", "test", code=1)
    assert "No result of this research point has this name with this data split." in text
    assert "In the results of P0001: accuracy, top5, top5 (val)" in text
    assert "values" not in text.split("In the results")[0]  # no internal path of the field
    assert as_json("exp", "plan", "P1")["values"] == {}


def test_values_of_another_metric_are_not_called_no_values(project: Path, tmp_path: Path, clock: FrozenClock) -> None:
    locked(tmp_path, metrics=[{"name": n, "better": "higher"} for n in ("accuracy", "f1")])
    clock.set(LOCK + 48 * HOUR)
    out("run", "import", results(tmp_path, "a", "method", 1, {"f1": 0.9}), "--point", "P0001")
    text = out("exp", "check", "P1")
    assert "Every value in these runs already belongs to another planned metric or dataset." in text
    assert "no values" not in text and "NAME" not in text
    out(*printed(text, "orange exp metric"))
    text = out("exp", "check", "P1")
    assert "accuracy was not measured, as you said." in text and "needs your answer" not in text


def test_an_unknown_label_is_named_with_the_question(project: Path, tmp_path: Path, clock: FrozenClock) -> None:
    locked(tmp_path)
    clock.set(LOCK + 48 * HOUR)
    text = out("run", "import", results(tmp_path, "seed 7", "dense", 7, {"acc": 0.9}), "--point", "P0001")
    assert "Imported run R0001 (folder seed 7)" in text
    assert "R0001 (folder seed 7, its label “dense” is not in the plan)?" in text
    assert "seed 7" in out("run", "list") and "seed 7" in out("run", "show", "R1")


def test_an_unreadable_run_json_is_named(project: Path, tmp_path: Path, clock: FrozenClock) -> None:
    clock.set(LOCK + 48 * HOUR)
    folder = Path(results(tmp_path, "a", "method", 1, {"acc": 0.9}))
    good = (folder / "run.json").read_text(encoding="utf-8")
    (folder / "run.json").write_text("{" + good, encoding="utf-8")
    assert "run.json could not be read: it is not valid JSON." in out("run", "import", str(folder), "--point", "P0001")
    (folder / "run.json").write_text("[]", encoding="utf-8")
    assert "run.json holds no JSON object" in out("run", "import", str(folder), "--point", "P0001")
    (folder / "run.json").write_text(good, encoding="utf-8")  # as the message says: repaired, it can be imported again
    assert "run.json" not in out("run", "import", str(folder), "--point", "P0001").split("Provenance")[0]


def test_what_the_page_adds_when_something_is_odd(project: Path, tmp_path: Path, clock: FrozenClock) -> None:
    ablations = [{"name": f"without part {n}"} for n in range(1, 12)]
    locked(tmp_path, ablations=ablations)
    assert "without part 8: 1 (0 of 1 in); and 3 more." in out("exp", "check", "P1")
    clock.set(LOCK + 48 * HOUR)
    out("run", "import", results(tmp_path, "a", "method", {"data": 1, "model": 2}, {"acc": 1}), "--point", "P1")
    text = out("exp", "check", "P1")
    assert "Our method (CIFAR-100): 1 run has no single known seed." in text
    assert "1 of 17 results in. Still missing: Our method, CIFAR-100: 2 (1 of 3 in);" in text
    assert "还差：本文方法，CIFAR-100，2 个（已有 1/3）" in out("--lang", "zh-CN", "exp", "check", "P1")
    clock.set(LOCK - 48 * HOUR)
    out("exp", "edit", "P1", "--file", write_plan(tmp_path, seeds=5))
    out("exp", "lock", "P1", "--yes", "--reason", "more")
    assert "the clock of this computer was changed in between" in out("exp", "plan", "P1")


def test_a_card_that_says_more_than_fits(ow: Any) -> None:
    ow.points.update_fields("P0001", {"hypothesis": "x" * 4001})
    assert "The card says more than fits here: Hypothesis." in out("exp", "plan", "P1")


def test_answers_while_the_results_cannot_be_read(project: Path, tmp_path: Path, clock: FrozenClock) -> None:
    locked(tmp_path)
    clock.set(LOCK + 48 * HOUR)
    out("run", "import", results(tmp_path, "a", None, 1, {"acc": 1}), "--point", "P1")
    ledger = project / "results" / "ledger.jsonl"
    ledger.rename(tmp_path / "kept.jsonl")
    ledger.mkdir()
    for args in (["assign", "R1", "--as", "method"], ["metric", "P1", "accuracy", "--is", "acc"]):
        text = out("exp", *args, code=1)
        assert "Orange cannot read the results (results/ledger.jsonl)." in text and "internal" not in text
    text = out("exp", "metric", "P1", "accuracy", "--none")
    assert "accuracy: not measured." in text and "cannot compare them with the plan" in text
    assert "Nothing is said about accuracy" in out("exp", "metric", "P1", "accuracy", "--reset")
