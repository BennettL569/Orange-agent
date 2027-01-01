"""``orange exp …`` and what imports and evidence say about a plan, against the real server app in process."""

from __future__ import annotations

import json
import shlex
import sys
import tempfile
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
import yaml
from fastapi.testclient import TestClient
from orange_cli import sdk
from orange_cli.commands import common
from orange_cli.testing import BASE_URL, PORT, run_cli, write_server_json
from orange_core.clock import FrozenClock, frozen_clock
from orange_core.testing import FakeRuntime
from orange_server.app import create_app
from orange_server.settings import ServerSettings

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
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, server: TestClient) -> Path:
    """A project with the research point P0001, which is the current folder."""
    root = tmp_path / "proj"
    made = server.post("/api/workspaces", json={"path": str(root), "init": True, "name": "Demo"})
    assert made.status_code == 201, made.text
    state = server.app.state.orange  # type: ignore[attr-defined]
    ow = state.workspaces.get(made.json()["id"])
    assert ow.points.add_user_point("Does sparse attention keep accuracy?", hypothesis="H1").id == "P0001"
    monkeypatch.chdir(root)
    return root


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


def results(tmp: Path, name: str, plan: str | None, seed: int, metrics: dict[str, Any], **record: Any) -> str:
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
    assert "Write this as fields" in text and "venue" not in text and kept(text) == "nothing"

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
    assert "4.02 ± 0.01 (3)" in text and "-4" in text
    assert "This is for peak memory, the first planned metric that can be compared." in text
    zh = out("--lang", "zh-CN", "exp", "check", "P0001")
    assert "需要你说明" in zh and "时间对得上" in zh and "每个研究点只保留一条证据，新的会替换旧的。" in zh

    wrong = out("exp", "metric", "P0001", "accuracy", "--is", "top1", code=1)
    assert "  top1: No result of this research point has this name." in wrong and "acc, peak_memory" in wrong
    text = out("exp", "metric", "P0001", "Accuracy", "--is", "acc")
    assert "accuracy in the results: acc." in text and "?" not in text
    text = out("exp", "check", "P0001")
    assert "Orange needs your answer" not in text and "0.932 ± 0.001 (3)" in text and "+0.03" in text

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
    assert "R0001: not yet matched to the plan" in text and "What are these runs in the plan: R0001, R0002?" in text
    text = out("exp", "check", "P0001")
    assert "orange exp assign R0001 R0002 --as NAME" in text
    assert "NAME is one of: method, Dense transformer, without the gate." in text

    text = out("exp", "assign", "R1", "R2", "--as", "dense", code=1)
    assert "The plan has no “dense”. It has: method, Dense transformer, without the gate." in text
    assert "R0001: Dense transformer\n" in out("exp", "assign", "R1", "R2", "--as", "dense-transformer")
    text = out("exp", "check", "P0001")
    assert "orange exp assign R0001 R0002 --data NAME" in text and "NAME is one of: CIFAR-100, SVHN." in text
    text = out("exp", "assign", "R1", "--data", "svhn")
    assert "R0001: Dense transformer (SVHN)" in text
    assert "R0001: Our method (SVHN)" in out("exp", "assign", "R1", "--as", "method")  # the dataset stays
    bad = out("exp", "assign", "R1", "--data", "mnist", code=1)
    assert "  mnist: The plan in force does not name this." in bad

    text = out("exp", "assign", "R2", "--not-in-plan", "--why", "a test of the script")
    assert "R0002: not part of the plan" in text
    assert "R0002 (set aside from the plan on 2027-01-02: a test of the script)" in out("exp", "check", "P0001")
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
    assert "expects evidence 4: at least 3 seeds and one ablation. This plan has 2 seeds. This plan has no ablation." in text
    zh = out("--lang", "zh-CN", "exp", "edit", "P0001", "--file", write_plan(tmp_path, seeds="none"))
    assert "至少 3 个种子和一个消融实验。这份计划没有随机种子。\n" in zh and "一次运行可以包含多个结果" in zh
    assert "expects evidence" not in out("exp", "edit", "P0001", "--file", write_plan(tmp_path))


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
