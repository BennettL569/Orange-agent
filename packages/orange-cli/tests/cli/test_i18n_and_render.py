"""Catalog coverage of the CLI and the pure renderers (job panel, point card)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
import typer.main
from orange_cli.main import app
from orange_cli.progress import JobView, activity_label, render_job_line, render_job_panel
from orange_cli.render import bar, point_detail, role_label
from orange_core.i18n import t, use_locale
from rich.console import Console

SRC = Path(__file__).resolve().parents[2] / "src" / "orange_cli"
LOCALES_ROOT = Path(__file__).resolve().parents[4] / "content" / "locales"
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def _catalog(locale: str) -> dict[str, str]:
    out: dict[str, str] = {}
    folder = LOCALES_ROOT / locale
    for path in sorted([*folder.glob("cli*.json"), *folder.glob("errors.cli*.json")]):
        out.update(json.loads(path.read_text(encoding="utf-8")))
    return out


def _static_keys() -> set[str]:
    keys: set[str] = set()
    for path in SRC.rglob("*.py"):
        keys.update(re.findall(r'"(cli\.[a-z0-9_.]+[a-z0-9_])"', path.read_text(encoding="utf-8")))
    return keys


def _error_codes() -> set[str]:
    codes: set[str] = set()
    pattern = re.compile(r'(?:CliError|ServerUnavailable|ServerIncompatible)\(\s*"(cli\.[a-z0-9_.]+)"')
    for path in SRC.rglob("*.py"):
        codes.update(pattern.findall(path.read_text(encoding="utf-8")))
    codes.update({"cli.server_unavailable", "cli.server_incompatible"})
    return codes


@pytest.mark.parametrize("locale", ["en", "zh-CN"])
def test_every_cli_message_and_error_code_has_a_translation(locale: str) -> None:
    catalog = _catalog(locale)
    codes = _error_codes()
    missing_errors = sorted(c for c in codes if f"errors.{c}" not in catalog)
    assert not missing_errors
    messages = _static_keys() - codes - {"cli.help", "cli.opt"}
    missing = sorted(k for k in messages if k not in catalog)
    assert not missing


@pytest.mark.parametrize("locale", ["en", "zh-CN"])
def test_every_command_and_option_has_help(locale: str) -> None:
    catalog = _catalog(locale)
    missing: list[str] = []

    def walk(cmd: Any, path: tuple[str, ...]) -> None:
        dotted = ".".join(path) if path else "orange"
        if f"cli.help.{dotted}" not in catalog:
            missing.append(f"cli.help.{dotted}")
        for param in cmd.params:
            if param.name in ("help",):
                continue
            if f"cli.opt.{dotted}.{param.name}" not in catalog:
                missing.append(f"cli.opt.{dotted}.{param.name}")
        for name, sub in (getattr(cmd, "commands", None) or {}).items():
            walk(sub, (*path, name))

    walk(typer.main.get_command(app), ())
    assert not missing


def test_dynamic_label_families_are_complete() -> None:
    catalog = _catalog("zh-CN")
    catalog.update(json.loads((LOCALES_ROOT / "zh-CN" / "explore.json").read_text(encoding="utf-8")))
    families = {
        "cli.job.state": [
            "pending",
            "running",
            "waiting_input",
            "paused",
            "completed",
            "failed",
            "cancelled",
            "orphaned",
        ],
        "cli.job.kind": ["explore", "verify", "scan", "analyze"],
        "cli.venue.discipline": ["cs", "engineering", "science", "general"],
        "cli.venue.target": ["added", "updated", "unchanged", "removed"],
        "cli.doctor.scope": ["home", "project"],
        "cli.budget.stage": ["direction", "scan", "explore", "screen", "score", "verify", "venue_assess"],
        "explore.phase": [
            "exploring",
            "deduplicating",
            "screening",
            "scoring",
            "verifying",
            "assessing",
            "reporting",
        ],
        "cli.server.stop": ["stopped", "not_running", "timeout", "unresponsive"],
        "cli.migrate.status": ["current", "newer", "older"],
        "cli.direction.item": ["domain", "problem", "method", "data", "metric", "compute"],
        "cli.point": ["verify_done", "archive_done", "restore_done", "pin_done", "unpin_done"],
        "cli.explore": ["pause_done", "resume_done", "cancel_done"],
    }
    missing = [
        f"{prefix}.{name}"
        for prefix, names in families.items()
        for name in names
        if f"{prefix}.{name}" not in catalog
    ]
    assert not missing


def _render(renderable: Any, width: int = 120) -> str:
    console = Console(width=width, record=True, force_terminal=False, color_system=None)
    console.print(renderable)
    return console.export_text()


def test_job_view_folds_canned_events() -> None:
    from orange_cli.sdk import parse_sse

    view = JobView.from_job({"id": "J0001", "kind": "explore", "state": "pending", "progress": None}, "CNY")
    lines = (FIXTURES / "explore_follow.sse").read_text(encoding="utf-8").splitlines()
    changes = [view.apply(m.json()) for m in parse_sse(lines)]
    assert changes == [False, True, False, True, False, True, True]
    assert view.state == "completed" and view.terminal and view.last_seq == 47
    assert view.progress["round"] == 3 and view.progress["points_added"] == 4


@pytest.mark.parametrize("lang", ["en", "zh-CN"])
def test_job_panel_rendering(lang: str) -> None:
    view = JobView(
        id="J0001",
        state="waiting_input",
        currency="CNY",
        progress={
            "round": 2,
            "max_rounds": 5,
            "phase": "verifying",
            "points_added": 3,
            "points_dropped": 1,
            "spent": 25,
            "budget": 50,
            "open_questions": 2,
            "agents": [
                {
                    "role": "explorer.transfer",
                    "activity": "Checking 4 cards",
                    "activity_key": "screening",
                    "args": {"cards": 4},
                },
                {"role": "judge", "activity": "x"},
            ],
        },
    )
    with use_locale(lang):
        text = _render(render_job_panel(view))
        line = render_job_line(view)
    assert t("cli.job.state.waiting_input", lang) in text
    assert "2/5" in text and t("explore.phase.verifying", lang) in text
    assert t("cli.perspective.transfer", lang) in text
    assert t("explore.activity.screening", lang, cards=4) in text and "Checking 4 cards" not in text
    assert t("models.role.judge.name", lang) in text and " — x" in text
    assert "50%" in text and "¥25" in text
    assert t("cli.explore.answer_hint", lang) in text
    assert line.startswith("J0001 · ") and t("cli.explore.questions_short", lang, count=2) in line


def test_activity_is_localized_in_the_interface_language() -> None:
    """Contract: `progress.agents[]` = `{role, activity, activity_key, args}`; the activity is
    `explore.activity.<activity_key>` with `args` in the interface language, the free-text
    `activity` (agent language) is the fallback."""
    with use_locale("zh-CN"):
        assert activity_label({"activity_key": "reporting", "activity": "Writing"}) == t(
            "explore.activity.reporting", "zh-CN"
        )
        args = {"point_id": "P0004", "targets": 2}
        assert activity_label({"activity_key": "assessing", "args": args, "activity": "Assessing fit"}) == t(
            "explore.activity.assessing", "zh-CN", **args
        )
        assert "P0004" in activity_label({"activity_key": "assessing", "args": args})
        # a key whose message needs arguments the event did not carry → the free text
        assert activity_label({"activity_key": "assessing", "activity": "Assessing fit"}) == "Assessing fit"
        # unknown key → the free text, else the key itself
        assert activity_label({"activity_key": "brand_new", "activity": "Doing X"}) == "Doing X"
        assert activity_label({"activity_key": "brand_new"}) == "brand_new"
        # older engines: `activity` may be a key (localized when it needs no arguments)
        assert activity_label({"activity": "reporting"}) == t("explore.activity.reporting", "zh-CN")
        # already-translated text (not a key) is shown as given; malformed args are ignored
        sentence = t("explore.activity.reporting", "en")
        assert activity_label({"activity": sentence}) == sentence
        assert activity_label({"activity_key": "reporting", "args": ["x"]}) == t(
            "explore.activity.reporting", "zh-CN"
        )
        assert activity_label({"role": "judge"}) == ""


@pytest.mark.parametrize("lang", ["en", "zh-CN"])
def test_phase_is_localized_from_the_explore_catalog(lang: str) -> None:
    from orange_cli.progress import phase_label

    with use_locale(lang):
        assert phase_label("screening") == t("explore.phase.screening", lang)
        assert phase_label("round_completed") == t("explore.phase.round_completed", lang)
        assert phase_label("idle") == t("cli.phase.idle", lang)  # not in the explore catalog
        assert phase_label("brand_new_phase") == "brand_new_phase"
        assert phase_label(None) == "—"


def test_finished_job_panel_hides_stale_phase_and_agents() -> None:
    """The last progress event of an exploration may still say "writing the report" with a busy
    agent; once the job is completed neither is current."""
    progress = {
        "round": 2,
        "max_rounds": 2,
        "phase": "reporting",
        "agents": [{"role": "reporter", "activity_key": "reporting"}],
        "points_added": 11,
    }
    with use_locale("en"):
        running = _render(render_job_panel(JobView(id="J0002", state="running", progress=dict(progress))))
        done = _render(render_job_panel(JobView(id="J0002", state="completed", progress=dict(progress))))
        done_line = render_job_line(JobView(id="J0002", state="completed", progress=dict(progress)))
    assert t("explore.phase.reporting", "en") in running and t("explore.activity.reporting", "en") in running
    assert t("explore.phase.reporting", "en") not in done
    assert t("explore.activity.reporting", "en") not in done
    assert "2/2" in done and t("cli.job.state.completed", "en") in done
    assert t("explore.phase.reporting", "en") not in done_line


@pytest.mark.parametrize("kind", ["scan", "verify"])
def test_scan_and_verify_panels_have_no_rounds(kind: str) -> None:
    progress = {"round": 0, "max_rounds": 1, "phase": "verifying", "points_added": 0, "points_dropped": 0}
    view = JobView(id="J0003", kind=kind, state="running", progress=progress)
    with use_locale("en"):
        text = _render(render_job_panel(view))
        line = render_job_line(view)
    assert "0/1" not in text and t("cli.explore.round", "en") not in text
    assert t("cli.explore.points", "en") not in text
    assert "0/1" not in line and t("explore.phase.verifying", "en") in text


@pytest.mark.parametrize("lang", ["en", "zh-CN"])
def test_orphaned_job_is_not_terminal(lang: str) -> None:
    from orange_cli.sdk import ACTIVE_JOB_STATES, TERMINAL_JOB_STATES

    assert "orphaned" in ACTIVE_JOB_STATES and "orphaned" not in TERMINAL_JOB_STATES
    view = JobView(id="J0007", state="running", progress={"agents": [{"role": "judge", "activity": "x"}]})
    assert view.apply(
        {"type": "job.state_changed", "subject": "J0007", "data": {"from": "running", "to": "orphaned"}}
    )
    assert not view.terminal and view.needs_decision and view.settled
    with use_locale(lang):
        text = _render(render_job_panel(view), width=400)
    assert t("cli.job.state.orphaned", lang) in text
    assert " — x" not in text  # nothing runs while it waits for the decision


@pytest.mark.parametrize("lang", ["en", "zh-CN"])
def test_help_option_text_is_localized_everywhere(lang: str) -> None:
    """Regression: click creates `--help` lazily, so its text stayed English with --lang zh-CN."""
    from click import Context
    from orange_cli.state import LocalizedCommand, LocalizedGroup
    from orange_core.i18n import set_locale

    root = typer.main.get_command(app)
    unlocalized: list[str] = []

    def walk(cmd: Any, path: tuple[str, ...], parent: Any) -> None:
        if not isinstance(cmd, (LocalizedCommand, LocalizedGroup)):
            unlocalized.append(" ".join(path) or "orange")
        ctx = Context(cmd, info_name=path[-1] if path else "orange", parent=parent)
        option = cmd.get_help_option(ctx)
        assert option is not None and option.help == t("cli.help_ui.help", lang), path
        for name, sub in (getattr(cmd, "commands", None) or {}).items():
            walk(sub, (*path, name), ctx)

    set_locale(lang)
    try:
        walk(root, (), Context(root, info_name="orange", help_option_names=["-h", "--help"]))
    finally:
        set_locale("en")
    assert not unlocalized
    from orange_cli.testing import run_cli

    for args in (["--help"], ["explore", "start", "--help"], ["point", "--help"]):
        out = run_cli(["--lang", lang, *args]).output
        assert t("cli.help_ui.help", lang) in out, args
        if lang == "zh-CN":
            assert "Show this message and exit." not in out, args


def test_cli_consoles_never_parse_markup(capsys: pytest.CaptureFixture[str]) -> None:
    from orange_cli.state import AppState

    state = AppState()
    state.print("[bold]x[/bold] [/INST]")
    assert "[bold]x[/bold] [/INST]" in capsys.readouterr().out


def test_job_state_changed_and_failure() -> None:
    view = JobView(id="J0002")
    assert view.apply({"type": "job.state_changed", "subject": "J0002", "data": {"state": "paused"}})
    assert view.state == "paused"
    assert view.apply({"type": "job.failed", "subject": "J0002", "data": {"error": "LLM quota"}})
    assert view.state == "failed" and view.error == "LLM quota"
    assert not view.apply({"type": "job.progress", "subject": "J0003", "data": {"round": 1}})
    assert "LLM quota" in _render(render_job_panel(view))


def test_bar_and_role_label() -> None:
    assert bar(5).plain == "█" * 10 and bar(0).plain == "░" * 10 and bar(None).plain == "░" * 10
    assert bar(2.5).plain == "█" * 5 + "░" * 5
    with use_locale("en"):
        assert (
            role_label("explorer.gap")
            == f"{t('models.role.explorer.name', 'en')} ({t('cli.perspective.gap', 'en')})"
        )
        assert role_label("custom_role") == "custom_role"


def test_point_detail_tolerates_sparse_payload() -> None:
    text = _render(point_detail({"id": "P0001", "title": "Bare", "status": "candidate"}))
    assert "P0001" in text and "Bare" in text
    text = _render(
        point_detail(
            {
                "id": "P0002",
                "title": "Odd",
                "status": "weird",
                "scores": "nope",
                "venue_fit": [None, {"target_id": "x"}],
                "conclusion": {"value": "recommend"},
            }
        )
    )
    assert "weird" in text


def test_failed_job_panel_shows_reason_and_server_text() -> None:
    view = JobView.from_job(
        {
            "id": "J0001",
            "state": "failed",
            "reason": "job.cancelled",
            "error": "set one with: orange model set",
            "progress": {"currency": "USD", "spent": 1.5, "budget": 3, "phase": "clarifying"},
        }
    )
    assert view.currency == "USD"
    with use_locale("zh-CN"):
        text = _render(render_job_panel(view))
    assert t("errors.job.cancelled", "zh-CN") in text
    assert "set one with: orange model set" in text
    assert t("explore.phase.clarifying", "zh-CN") in text
    assert t("common.money.usd", "zh-CN", amount=1.5) in text
    # a reason whose message needs details is not shown half-filled
    view.reason = "models.role_unset"
    with use_locale("en"):
        assert "{" not in _render(render_job_panel(view))


@pytest.mark.parametrize("lang", ["en", "zh-CN"])
@pytest.mark.parametrize("code", ["papers.ai_text_prohibited", "papers.venue_profile_missing"])
def test_failed_writing_job_policy_reasons_are_localized(lang: str, code: str) -> None:
    from orange_cli.progress import reason_text

    view = JobView.from_job(
        {
            "id": "J0004",
            "kind": "write",
            "state": "failed",
            "reason": code,
            "error": "raw fallback",
            "progress": {"phase": "drafting"},
        }
    )
    with use_locale(lang):
        sentence = reason_text(view)
        rendered = _render(render_job_panel(view), width=200)
    assert sentence == t(f"jobs.reason.{code}", lang)
    assert "{venue}" not in sentence and "{" not in sentence
    assert "{venue}" not in rendered and sentence.splitlines()[0] in " ".join(rendered.split())
