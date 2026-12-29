"""CLI tests for ``orange ref import`` and ``orange ref verify`` in en and zh-CN."""

from __future__ import annotations

import base64
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from orange_cli import sdk
from orange_cli.testing import FakeServer, make_workspace, run_cli
from orange_core.i18n import t
from orange_core.references.import_parse import MAX_IMPORT_BYTES

LOCALES = ["en", "zh-CN"]


def _preview(items: list[dict[str, Any]], **extra: Any) -> dict[str, Any]:
    counts = {
        "total": len(items),
        "new": sum(1 for i in items if i["status"] == "new"),
        "duplicate": sum(1 for i in items if i["status"] == "duplicate"),
        "invalid": sum(1 for i in items if i["status"] == "invalid"),
    }
    return {
        "sha256": "a" * 64,
        "format": "ris",
        "encoding": "utf-8",
        "counts": counts,
        "ignored": {"attachments": 1, "notes": 2},
        "problems": [{"code": "text_outside_record", "line": 1, "params": {"count": 1}}],
        "items": items,
        **extra,
    }


def _item(index: int, status: str = "new", **extra: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "index": index,
        "line": index * 5,
        "status": status,
        "type": "article-journal",
        "title": f"Constructed sample #{index}",
        "authors": ["张三", "李四"],
        "author_count": 2,
        "authors_incomplete": False,
        "year": 2024,
        "venue": "Constructed Journal",
        "volume": "1",
        "issue": "2",
        "pages": "1-10",
        "language": "zh",
        "doi": f"10.5555/cli-{index}",
        "arxiv": None,
        "pmid": None,
        "duplicate": None,
        "problems": [],
    }
    base.update(extra)
    return base


@pytest.fixture(autouse=True)
def _no_spawn(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sdk, "spawn_server", lambda home: pytest.fail("CLI must not spawn a server"))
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


def _body(route: Any, idx: int = -1) -> Any:
    return json.loads(route.calls[idx].request.content)


@pytest.mark.parametrize("lang", LOCALES)
def test_import_dry_run_and_confirm_and_json(server: FakeServer, tmp_path: Path, lang: str) -> None:
    sample_file = tmp_path / "export.ris"
    sample_file.write_text("TY  - JOUR\nTI  - Constructed sample #1\nER  -\n", encoding="utf-8")

    items = [
        _item(1, "new", problems=[{"code": "bad_year", "line": 4, "params": {"value": "n.d."}}]),
        _item(
            2,
            "duplicate",
            duplicate={"in": "library", "citekey": "existing2024", "index": None, "by": "doi", "title": "Old"},
        ),
        _item(3, "invalid", title="", problems=[{"code": "missing_title", "line": 12, "params": {}}]),
    ]
    prev_route = server.json("POST", server.wpath("/references:import-preview"), _preview(items))
    imp_route = server.json(
        "POST",
        server.wpath("/references:import"),
        {
            "format": "ris",
            "sha256": "a" * 64,
            "added": 1,
            "items": [
                {"index": 1, "outcome": "added", "citekey": "sample2024"},
                {"index": 2, "outcome": "already", "citekey": "existing2024"},
                {"index": 3, "outcome": "invalid"},
            ],
        },
    )

    # --dry-run stops after preview, sends content_base64 only (never path)
    dry = run_cli(["ref", "import", str(sample_file), "--dry-run", "--lang", lang])
    assert dry.exit_code == 0, dry.output
    assert imp_route.call_count == 0
    sent = _body(prev_route)
    assert list(sent.keys()) == ["content_base64"]
    assert base64.b64decode(sent["content_base64"]).startswith(b"TY  - JOUR")
    assert t("references.import.format.ris", lang) in dry.output
    assert "utf-8" in dry.output
    assert "n.d." in dry.output
    assert t("cli.ref_import.ignored", lang, notes=2, attachments=1) in dry.output.replace("\n", " ")

    # --json without --yes or --dry-run refused
    need_yes = run_cli(["ref", "import", str(sample_file), "--json"])
    assert need_yes.exit_code == 1
    assert json.loads(need_yes.output)["error"]["code"] == "cli.confirmation_required"

    # Declining confirmation aborts without calling :import
    declined = run_cli(["ref", "import", str(sample_file), "--lang", lang], input="n\n")
    assert declined.exit_code == 1
    assert imp_route.call_count == 0

    # Confirming with --yes imports and prints unverified hint
    done = run_cli(["ref", "import", str(sample_file), "--yes", "--lang", lang])
    assert done.exit_code == 0, done.output
    assert imp_route.call_count == 1
    assert "orange ref verify --unverified" in done.output.replace("\n", " ")

    # --entries 1-1 sends entries=[1]
    res_sel = run_cli(["ref", "import", str(sample_file), "--entries", "1", "--yes", "--json"])
    assert res_sel.exit_code == 0
    assert _body(imp_route)["entries"] == [1]


def test_import_50_row_cap_entries_errors_file_checks_and_all_invalid(
    server: FakeServer, tmp_path: Path
) -> None:
    f = tmp_path / "many.ris"
    f.write_text("TY  - JOUR\nTI  - Constructed sample\nER  -\n", encoding="utf-8")

    # Missing file and directory refused before hitting server
    assert run_cli(["ref", "import", str(tmp_path / "missing.ris")]).exit_code == 1
    assert run_cli(["ref", "import", str(tmp_path)]).exit_code == 1

    # Oversized file refused before reading
    big = tmp_path / "huge.ris"
    with big.open("wb") as fh:
        fh.seek(MAX_IMPORT_BYTES)
        fh.write(b"x")
    big_res = run_cli(["ref", "import", str(big), "--json"])
    assert big_res.exit_code == 1
    assert json.loads(big_res.output)["error"]["code"] == "references.import_too_large"

    # Malformed --entries
    bad_spec = run_cli(["ref", "import", str(f), "--entries", "5-2", "--json"])
    assert bad_spec.exit_code == 1
    assert json.loads(bad_spec.output)["error"]["code"] == "cli.ref.import.bad_entries"

    # > 50 rows: prints 50 + says how many more; --json has all 60
    sixty = [_item(i) for i in range(1, 61)]
    server.json("POST", server.wpath("/references:import-preview"), _preview(sixty))
    res_text = run_cli(["ref", "import", str(f), "--dry-run", "--lang", "en"])
    assert res_text.exit_code == 0, res_text.output
    assert "10 more entries" in res_text.output.replace("\n", " ")
    res_json = run_cli(["ref", "import", str(f), "--dry-run", "--json"])
    assert res_json.exit_code == 0 and len(json.loads(res_json.output)["items"]) == 60

    # Out-of-range --entries
    oor = run_cli(["ref", "import", str(f), "--entries", "99", "--dry-run", "--json"])
    assert oor.exit_code == 1
    assert json.loads(oor.output)["error"]["code"] == "cli.ref.import.entries_out_of_range"

    # All invalid -> exit 1 when importing (no record readable)
    invalid_only = [_item(1, "invalid", title="", problems=[{"code": "missing_title", "line": 1, "params": {}}])]
    server.json("POST", server.wpath("/references:import-preview"), _preview(invalid_only))
    inv_res = run_cli(["ref", "import", str(f), "--yes", "--lang", "en"])
    assert inv_res.exit_code == 1


@pytest.mark.parametrize("lang", LOCALES)
def test_verify_batches_privacy_issues_and_exit_codes(server: FakeServer, lang: str) -> None:
    # Mutually exclusive citekeys / --unverified
    assert run_cli(["ref", "verify", "--lang", lang]).exit_code == 1
    assert run_cli(["ref", "verify", "a2024", "--unverified", "--lang", lang]).exit_code == 1

    # 25 unverified entries -> 2 batches (20 + 5)
    unv_entries = [{"citekey": f"k{i:02d}"} for i in range(1, 26)]
    server.json("GET", server.wpath("/references"), {"items": unv_entries, "counts": {"total": 25}})

    batch_calls: list[list[str]] = []

    def handle_verify(req: Any) -> Any:
        import httpx

        cks = json.loads(req.content)["citekeys"]
        batch_calls.append(cks)
        items = [{"citekey": c, "outcome": "verified"} for c in cks]
        return httpx.Response(200, json={"items": items, "offline": False})

    server.route("POST", server.wpath("/references:verify")).mock(side_effect=handle_verify)

    ok = run_cli(["ref", "verify", "--unverified", "--lang", lang])
    assert ok.exit_code == 0, ok.output
    assert [len(b) for b in batch_calls] == [20, 5]
    assert t("cli.ref_import.verify_privacy", lang) in ok.output.replace("\n", " ")

    # Failure when a work is not_verified -> exit 1 with issue words
    server.json(
        "POST",
        server.wpath("/references:verify"),
        {
            "items": [
                {"citekey": "k01", "outcome": "verified"},
                {"citekey": "k02", "outcome": "not_verified", "issues": ["not_found"]},
            ],
            "offline": False,
        },
    )
    bad = run_cli(["ref", "verify", "k01", "k02", "--lang", lang])
    assert bad.exit_code == 1
    assert t("web.references.issue_short.not_found", lang) in bad.output


@pytest.mark.parametrize("lang", LOCALES)
def test_history_reason_localization_for_import_and_verify(lang: str) -> None:
    assert "3" in t("cli.history.reason.references_imported", lang, value="3")
    assert "1" in t("cli.history.reason.references_verified", lang, value="1")
    for action in ("added", "confirmed", "removed"):
        rendered = t("cli.history.reason.reference", lang, subject="k01", value=action)
        assert "k01" in rendered
        if lang == "zh-CN":
            assert action not in rendered and "reference" not in rendered.lower()
    retr = t("cli.history.reason.reference_retractions", lang)
    assert retr != "cli.history.reason.reference_retractions"
    for action in ("created", "updated", "rehashed", "removed"):
        ds = t("cli.history.reason.dataset", lang, subject="D0001", value=action)
        assert "D0001" in ds
        if lang == "zh-CN":
            assert action not in ds and "dataset" not in ds.lower()


@pytest.mark.parametrize("lang", LOCALES)
def test_import_asks_before_adding_a_repeat_inside_the_file(
    server: FakeServer, tmp_path: Path, lang: str
) -> None:
    sample = tmp_path / "twice.ris"
    sample.write_text("TY  - JOUR\nTI  - Constructed sample\nER  -\n", encoding="utf-8")
    repeat = {"in": "file", "citekey": None, "index": 1, "by": "title", "title": "Constructed sample #1"}
    items = [_item(1), _item(2, "duplicate", duplicate=repeat)]
    server.json("POST", server.wpath("/references:import-preview"), _preview(items))
    imp = server.json(
        "POST",
        server.wpath("/references:import"),
        {"format": "ris", "sha256": "a" * 64, "added": 1, "items": [{"index": 2, "outcome": "added"}]},
    )
    args = ["ref", "import", str(sample), "--lang", lang]

    declined = run_cli([*args, "--entries", "2"], input="n\n")
    assert declined.exit_code == 1, declined.output
    assert imp.call_count == 0

    both = run_cli([*args, "--entries", "1,2"], input="n\n")
    assert t("cli.ref_import.confirm", lang, count=1) in both.output.replace("\n", " ")
    assert imp.call_count == 0

    done = run_cli([*args, "--entries", "2", "--yes"])
    assert done.exit_code == 0, done.output
    assert imp.call_count == 1 and _body(imp)["entries"] == [2]


@pytest.mark.parametrize("lang", LOCALES)
def test_superscript_digits_are_a_localized_bad_entries_error(
    server: FakeServer, tmp_path: Path, lang: str
) -> None:
    sample = tmp_path / "s.ris"
    sample.write_text("TY  - JOUR\nTI  - Constructed sample\nER  -\n", encoding="utf-8")
    for spec in ("²", "1-²", "²-3", "9" * 5000, "1-" + "9" * 5000):
        res = run_cli(["ref", "import", str(sample), "--entries", spec, "--lang", lang])
        assert res.exit_code == 1, res.output
        assert t("errors.cli.ref.import.bad_entries", lang, value=spec) in res.output.replace("\n", " ")


@pytest.mark.parametrize("lang", LOCALES)
def test_truncated_author_list_has_a_single_marker(server: FakeServer, tmp_path: Path, lang: str) -> None:
    sample = tmp_path / "a.ris"
    sample.write_text("TY  - JOUR\nTI  - Constructed sample\nER  -\n", encoding="utf-8")
    item = _item(1, authors=["欧阳修"], author_count=2, authors_incomplete=True)
    server.json("POST", server.wpath("/references:import-preview"), _preview([item]))
    res = run_cli(["ref", "import", str(sample), "--dry-run", "--lang", lang])
    assert res.exit_code == 0, res.output
    assert t("cli.ref_import.author_et_al", lang, author="欧阳修") in res.output
    assert "+1" not in res.output
    assert t("cli.ref_import.author_more", lang, first="欧阳修", extra=1) not in res.output


@pytest.mark.parametrize("lang", LOCALES)
@pytest.mark.parametrize(
    ("reason", "key"),
    [
        ("external_search_off", "cli.ref_import.verify_privacy_off"),
        ("demo", "cli.ref_import.verify_privacy_demo"),
    ],
)
def test_verify_privacy_matches_offline_and_demo_modes(
    server: FakeServer, lang: str, reason: str, key: str
) -> None:
    server.json(
        "GET",
        server.wpath("/references"),
        {"items": [{"citekey": "k01"}], "counts": {"total": 1}, "offline_reason": reason},
    )
    server.json(
        "POST",
        server.wpath("/references:verify"),
        {"items": [{"citekey": "k01", "outcome": "verified"}], "offline": True},
    )
    res = run_cli(["ref", "verify", "--unverified", "--lang", lang])
    assert res.exit_code == 0, res.output
    flat = res.output.replace("\n", " ")
    assert t(key, lang) in flat
    assert t("cli.ref_import.verify_privacy", lang) not in flat


@pytest.mark.parametrize("lang", LOCALES)
def test_verify_explicit_citekey_reads_external_search_off_from_config(
    server: FakeServer, lang: str
) -> None:
    toml_path = Path.cwd() / "orange.toml"
    text = toml_path.read_text(encoding="utf-8")
    if 'external_search = "' in text:
        text = text.replace('external_search = "keywords_only"', 'external_search = "off"', 1)
    elif "[literature]" in text:
        text = text.replace("[literature]", '[literature]\nexternal_search = "off"', 1)
    else:
        text += '\n[literature]\nexternal_search = "off"\n'
    toml_path.write_text(text, encoding="utf-8")
    server.json(
        "POST",
        server.wpath("/references:verify"),
        {"items": [{"citekey": "k01", "outcome": "verified"}], "offline": True},
    )
    res = run_cli(["ref", "verify", "k01", "--lang", lang])
    assert res.exit_code == 0, res.output
    flat = res.output.replace("\n", " ")
    assert t("cli.ref_import.verify_privacy_off", lang) in flat
    assert t("cli.ref_import.verify_privacy", lang) not in flat
