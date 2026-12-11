"""scripts/check_ui_strings.py: hard-coded user-facing strings (plan §5.13, docs/dev/CI.md §1)."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

REPO = Path(__file__).resolve().parents[4]

CLI = "packages/orange-cli/src/orange_cli/demo.py"
SERVER = "packages/orange-server/src/orange_server/demo.py"
CORE = "packages/orange-core/src/orange_core/demo.py"
CORE_HEADER = "from orange_core.i18n import t\n"
RICH_HEADER = (
    "from rich.text import Text\n"
    "from rich.table import Table\n"
    "from rich.panel import Panel\n"
    "from rich.rule import Rule\n"
    "from rich.prompt import Prompt, Confirm\n"
)


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_ui_strings", REPO / "scripts" / "check_ui_strings.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


check_ui_strings = _load()


def _repo(tmp_path: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return tmp_path


def _violations(tmp_path: Path, files: dict[str, str]):
    return check_ui_strings.run(_repo(tmp_path, files))


def _sinks(violations) -> list[str]:
    return [v.sink for v in violations]


# --- CLI / server sinks: one positive and one negative each --------------------------------------


def test_state_text_and_note(tmp_path):
    v = _violations(
        tmp_path,
        {
            CLI: (
                'state.text("Save changes")\n'
                'state.note("Processing your request")\n'
                'state.text(msg("cli.saved"))\n'
                'state.note(t("cli.working"))\n'
                'state.text("123")\n'
            )
        },
    )
    assert _sinks(v) == ["state.text", "state.note"]
    assert v[0].text == "Save changes"
    assert v[0].line == 1


def test_print_sinks(tmp_path):
    v = _violations(
        tmp_path,
        {
            CLI: (
                'state.print("Done")\n'
                'console.print("Done")\n'
                'err.print("Done")\n'
                'self.state.err.print("Done")\n'
                'print("Done")\n'
                "print(value)\n"
                'log.info("Done")\n'
            )
        },
    )
    assert _sinks(v) == ["state.print", "console.print", "err.print", "err.print", "print"]


def test_typer_and_click(tmp_path):
    v = _violations(
        tmp_path,
        {
            CLI: (
                'typer.echo("Save")\n'
                'typer.secho("Save")\n'
                'typer.confirm("Save")\n'
                'typer.prompt("Save")\n'
                'typer.BadParameter("Save")\n'
                'click.echo("Save")\n'
                'typer.echo(msg("cli.saved"))\n'
                'raise CliError("cli.bad", "Save")\n'
            )
        },
    )
    assert _sinks(v) == [
        "typer.echo",
        "typer.secho",
        "typer.confirm",
        "typer.prompt",
        "typer.BadParameter",
        "click.echo",
    ]


def test_rich_text_and_assemble(tmp_path):
    v = _violations(
        tmp_path,
        {
            CLI: RICH_HEADER
            + (
                'Text("Save")\n'
                'Text("BibTeX")\n'
                'Text(f"{value}")\n'
                'Text.assemble(("Save", "bold"), ("123",))\n'
                'Text.assemble((t("cli.x"), "bold"))\n'
            )
        },
    )
    assert _sinks(v) == ["Text", "Text.assemble"]
    assert v[1].text == "Save"


def test_text_append_tracked_and_heuristic(tmp_path):
    v = _violations(
        tmp_path,
        {
            CLI: RICH_HEADER
            + (
                "def render():\n"
                '    text = Text("")\n'
                '    text.append("Save")\n'
                '    text.append(t("cli.saved"))\n'
                '    line.append("Save")\n'
                '    items.append("Save")\n'
            )
        },
    )
    assert _sinks(v) == ["Text.append", "Text.append"]
    assert v[0].line == 8 and v[1].line == 10


def test_table_sinks(tmp_path):
    v = _violations(
        tmp_path,
        {
            CLI: RICH_HEADER
            + (
                "def render():\n"
                '    table = Table(title="Results", caption="End")\n'
                '    table.add_column("Name")\n'
                '    table.add_row("alpha", "beta")\n'
                '    table.add_row(t("cli.a"), "123")\n'
                '    other.add_column("Name")\n'
            )
        },
    )
    assert _sinks(v) == ["Table(title=)", "Table(caption=)", "Table.add_column", "Table.add_row", "Table.add_row"]


def test_panel_rule_prompt(tmp_path):
    v = _violations(
        tmp_path,
        {
            CLI: RICH_HEADER
            + (
                'Panel("Body", title="Title", subtitle="Subtitle")\n'
                'Panel(t("cli.body"))\n'
                'Rule("Section")\n'
                'console.rule("Section")\n'
                'Prompt.ask("Name?")\n'
                'Confirm.ask("Sure?")\n'
            )
        },
    )
    assert _sinks(v) == [
        "Panel",
        "Panel(title=)",
        "Panel(subtitle=)",
        "Rule",
        "console.rule",
        "Prompt.ask",
        "Confirm.ask",
    ]


def test_literal_forms(tmp_path):
    v = _violations(
        tmp_path,
        {
            CLI: (
                'state.text("Save " + name)\n'
                'state.text("Save %s" % name)\n'
                'state.text("Save {}".format(name))\n'
                'state.text(f"Save {name}")\n'
                'state.text("Save" if flag else "Cancel")\n'
                "state.text(value)\n"
            )
        },
    )
    assert len(v) == 5
    assert v[4].text == "Save Cancel"


# --- server dicts ---------------------------------------------------------------------------------


def test_server_dict_with_and_without_code(tmp_path):
    v = _violations(
        tmp_path,
        {
            SERVER: (
                'payload = {"message": "Something failed"}\n'
                'ok = {"code": "x.y", "message": "Something failed"}\n'
                'hint = {"hint": "Try again"}\n'
                'detail = {"detail": "Not found"}\n'
                'title = {"title": "Results"}\n'
                'summary = {"summary": "All done"}\n'
                'dynamic = {"message": text}\n'
            )
        },
    )
    assert _sinks(v) == ["dict.message", "dict.hint", "dict.detail", "dict.title", "dict.summary"]


def test_server_dict_sink_is_server_only(tmp_path):
    assert _violations(tmp_path, {CLI: 'payload = {"message": "Something failed"}\n'}) == []


# --- core report builders -------------------------------------------------------------------------


def test_core_report_sinks(tmp_path):
    v = _violations(
        tmp_path,
        {
            CORE: CORE_HEADER
            + (
                'lines.append("Save")\n'
                'out.extend(["Save", t("cli.x")])\n'
                'fh.write("Save")\n'
                'lines.append(t("cli.saved"))\n'
                'md.append("% a TeX comment")\n'
            )
        },
    )
    assert _sinks(v) == ["lines.append", "out.extend", "fh.write"]


def test_core_scope_requires_i18n_import(tmp_path):
    assert _violations(tmp_path, {CORE: 'lines.append("Save")\n'}) == []
    v = _violations(
        tmp_path, {CORE: "from orange_core.i18n import error_message\n" + 'lines.append("Save")\n'}
    )
    assert _sinks(v) == ["lines.append"]


# --- allow-list -----------------------------------------------------------------------------------


def test_allow_list(tmp_path):
    allowed = [
        'Text("[bold]123[/]")',
        'Text("[dim cyan]v1.2[/]")',
        'Text("rank=8")',
        'Text("~/.ssh/id_ed25519")',
        'Text("cli.json")',
        'Text("provider:model")',
        'Text("Orange")',
        'Text("BibTeX")',
        'Text("— … 123")',
        'Text(f"{a} {b}")',
        'Text("%s %d" % x)',
        'Text("{x}")',
        'Text("JSON / CSV")',
    ]
    v = _violations(tmp_path, {CLI: RICH_HEADER + "\n".join(allowed) + "\n"})
    assert v == []
    bad = _violations(tmp_path, {CLI: RICH_HEADER + 'Text("Save changes")\n'})
    assert _sinks(bad) == ["Text"]


def test_an_allowed_name_next_to_a_word_is_still_a_violation(tmp_path):
    # "BibTeX" is allowed, but "report" is not: the whole text is a violation
    v = _violations(tmp_path, {CLI: RICH_HEADER + 'Text("BibTeX report")\n'})
    assert _sinks(v) == ["Text"]
    assert v[0].text == "BibTeX report"


def test_tex_comments_allowed_in_core_only(tmp_path):
    assert _violations(tmp_path, {CORE: CORE_HEADER + 'lines.append("% a TeX comment")\n'}) == []
    v = _violations(tmp_path, {CLI: 'state.text("% a TeX comment")\n'})
    assert _sinks(v) == ["state.text"]


# --- pragmas --------------------------------------------------------------------------------------


def test_pragma_with_and_without_reason(tmp_path):
    v = _violations(
        tmp_path,
        {
            CLI: (
                'state.text("Save")  # i18n: allow — fixture label\n'
                'state.text("Save")  # i18n: allow\n'
                'state.text("Save")\n'
            )
        },
    )
    assert _sinks(v) == ["pragma", "state.text"]
    assert v[0].line == 2 and v[1].line == 3


def test_def_line_pragma_exempts_function(tmp_path):
    v = _violations(
        tmp_path,
        {
            CORE: CORE_HEADER
            + (
                "def _block(st):  # i18n: allow — prompt input (English by design)\n"
                '    lines.append("Save")\n'
                '    return "\\n".join(lines)\n'
                "def report():\n"
                '    lines.append("Save")\n'
            )
        },
    )
    assert _sinks(v) == ["lines.append"]
    assert v[0].line == 6


# --- scope exclusions and CLI ---------------------------------------------------------------------


def test_tests_and_helpers_are_never_scanned(tmp_path):
    files = {
        "packages/orange-cli/tests/test_x.py": 'state.text("Save")\n',
        "packages/orange-cli/src/orange_cli/testing.py": 'state.text("Save")\n',
        "packages/orange-cli/src/orange_cli/test_x.py": 'state.text("Save")\n',
        "packages/orange-cli/src/orange_cli/conftest.py": 'state.text("Save")\n',
    }
    assert _violations(tmp_path, files) == []


def test_main_exit_codes_and_json(tmp_path, capsys):
    root = _repo(tmp_path, {CLI: 'state.text("Save")\n'})
    report = tmp_path / "report.json"
    assert check_ui_strings.main(["--root", str(root), "--json", str(report)]) == 1
    data = json.loads(report.read_text(encoding="utf-8"))
    assert data[0]["sink"] == "state.text" and data[0]["text"] == "Save"
    assert "Save" in capsys.readouterr().err
    clean = _repo(tmp_path / "clean", {CLI: 'state.text(t("cli.x"))\n'})
    assert check_ui_strings.main(["--root", str(clean)]) == 0
    assert check_ui_strings.main(["--root", str(tmp_path / "elsewhere")]) == 2


def test_repository_has_no_hardcoded_ui_strings():
    assert check_ui_strings.run(REPO) == []
