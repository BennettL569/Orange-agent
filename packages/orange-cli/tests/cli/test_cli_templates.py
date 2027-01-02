"""``orange template add|list|update|remove`` against a respx-mocked server, in both interface languages
(docs/dev/WRITING.md §5a)."""

from __future__ import annotations

import base64
import io
import json
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from orange_cli.testing import FakeServer, make_workspace, run_cli
from orange_core.i18n import t
from orange_core.papers import templatefiles

LOCALES = ["en", "zh-CN"]
WIDE = {"COLUMNS": "400"}

TEMPLATE = {
    "id": "conf-2027", "name": "Conf 2027", "layer": "user", "languages": ["en"], "venues": ["venue/iclr"], "imported": True,
    "state": "ready", "short_title": False,
}  # fmt: skip
REPORT = {
    "sample": "sample.tex", "licence": "LPPL", "supported": True, "main": "/home/ada/.orange/templates/conf-2027/main.tex", "pdf": True,
    "notes": [{"code": "switches", "items": ["4: %\\conffinal"], "main": "/home/ada/.orange/templates/conf-2027/main.tex"}], "unused": [{"why": "font", "count": 7, "files": [f"f{n}.otf" for n in range(7)]}],
    "trial": {"ok": True, "pages": 3, "columns": 2, "found": ["title", "abstract"], "missing": ["keywords"]},
}  # fmt: skip


@pytest.fixture
def server(orange_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeServer]:
    monkeypatch.chdir(make_workspace(tmp_path / "ws"))
    with FakeServer(orange_home) as fake:
        yield fake


def kit(path: Path, size: int = 10) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("conf.cls", "%" * size)
        zf.writestr("sample.tex", "\\includegraphics{logo}")
        zf.writestr("logo.pdf", "pdf")
        zf.writestr("holiday.jpg", "jpg")
        zf.writestr("conf.dtx", "dtx")
    return path


def sent(route: Any) -> dict[str, Any]:
    return json.loads(route.calls[-1].request.content)


@pytest.mark.parametrize("lang", LOCALES)
def test_add_sends_the_zip_and_shows_the_report(server: FakeServer, tmp_path: Path, lang: str) -> None:
    path = kit(tmp_path / "conf.zip")
    route = server.json("POST", server.wpath("/papers:templates"), {"template": TEMPLATE, "report": REPORT}, 201)
    result = run_cli(["template", "add", str(path), "--venue", "venue/iclr", "--name", "Conf 2027", "--lang", lang], env=WIDE)
    assert result.exit_code == 0, result.output
    body = sent(route)
    assert base64.b64decode(body.pop("content_base64")) == path.read_bytes()
    assert body == {"name": "conf.zip", "venue": "venue/iclr", "title": "Conf 2027", "replace": False}
    for key, values in {
        "papers.template.ok": {"pages": 3, "columns": "2"},
        "papers.template.compare": {},
        "papers.template.missing": {"items": t("papers.template.part.keywords", lang)},
        "papers.template.note.switches": {"items": "4: %\\conffinal", "main": REPORT["main"]},  # the file to change
        "cli.template.use_hint": {"id": "conf-2027"},
        "papers.template.owner": {},
        "papers.template.licence": {"text": "LPPL"},
    }.items():
        assert t(key, lang, **values) in result.output
    assert ("f4.otf and 2 more" if lang == "en" else "f4.otf") in result.output and "f5.otf" not in result.output
    assert "papers.template." not in result.output and "cli." not in result.output
    data = json.loads(run_cli(["template", "add", str(path), "--json"]).stdout)
    assert data == {"template": TEMPLATE, "report": REPORT}


def test_a_folder_and_a_zip_over_10_mb_send_only_the_files_a_build_needs(
    server: FakeServer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = kit(tmp_path / "conf.zip")
    with zipfile.ZipFile(path) as zf:
        zf.extractall(tmp_path / "kit")
    route = server.json("POST", server.wpath("/papers:templates"), {"template": TEMPLATE, "report": REPORT}, 201)
    expected = {"conf.cls": b"%" * 10, "sample.tex": b"\\includegraphics{logo}", "logo.pdf": b"pdf", "conf.dtx": None}
    for given, limit in ((tmp_path / "kit", templatefiles.MAX_UPLOAD_BYTES), (path, 100)):
        monkeypatch.setattr(templatefiles, "MAX_UPLOAD_BYTES", limit)
        assert run_cli(["template", "add", str(given), "--replace", "--sample", "sample.tex"]).exit_code == 0
        body = sent(route)
        files = {f["path"]: f["content_base64"] and base64.b64decode(f["content_base64"]) for f in body.pop("files")}
        assert files == expected
        assert body == {"name": given.name, "sample": "sample.tex", "replace": True}


@pytest.mark.parametrize("lang", LOCALES)
def test_what_is_no_template_is_named_before_anything_is_sent(server: FakeServer, tmp_path: Path, lang: str) -> None:
    for name in ("style.docx", "style.caj", "style.tar.gz"):
        (tmp_path / name).write_bytes(b"x")
        result = run_cli(["template", "add", str(tmp_path / name), "--lang", lang], env=WIDE)
        kind = {"docx": "word", "caj": "caj", "gz": "archive"}[name.rpartition(".")[2]]
        assert result.exit_code == 1 and t("errors.papers.template_file_type", lang, file=name, kind=kind) in result.output
    unsafe = io.BytesIO()
    with zipfile.ZipFile(unsafe, "w") as zf:
        zf.writestr("../conf.cls", "x")
    (tmp_path / "unsafe.zip").write_bytes(unsafe.getvalue())
    assert "../conf.cls" in run_cli(["template", "add", str(tmp_path / "unsafe.zip"), "--lang", lang], env=WIDE).output
    assert not [c for c in server.router.calls if c.request.method == "POST"]


@pytest.mark.parametrize("lang", LOCALES)
def test_several_samples_are_listed_and_a_taken_name_is_explained(server: FakeServer, tmp_path: Path, lang: str) -> None:
    path = kit(tmp_path / "conf.zip")
    candidates = [
        {"file": "a.tex", "class": "conf", "options": "review", "bibliography": "plain", "anonymous": True, "usable": True, "reason": ""},
        {"file": "b.tex", "class": "conf", "options": "", "bibliography": "", "anonymous": False, "usable": False, "reason": "biblatex"},
    ]
    server.error("POST", server.wpath("/papers:templates"), "papers.template_choose_sample", 409, candidates=candidates)
    result = run_cli(["template", "add", str(path), "--lang", lang], env=WIDE)
    assert result.exit_code == 1
    for text in ("a.tex", "conf[review]", "plain", t("papers.template.anonymous", lang), t("papers.template.unusable", lang, reason="biblatex"), "--sample"):
        assert text in result.output
    failed = run_cli(["template", "add", str(path), "--json"])
    assert failed.exit_code == 1 and "template_choose_sample" in failed.output
    server.error("POST", server.wpath("/papers:templates"), "papers.template_exists", 409, template="conf", name="会议 2027", layer="user", papers="W0001")
    result = run_cli(["template", "add", str(path), "--lang", lang], env=WIDE)
    assert result.exit_code == 1 and t("errors.papers.template_exists", lang, name="会议 2027", layer="user", papers="W0001") in result.output
    assert "会议 2027" in result.output


def test_a_template_is_found_by_the_name_it_was_added_with(server: FakeServer) -> None:
    named = {**TEMPLATE, "id": "09ea4957-2027", "name": "计算工程学报 2027"}
    found = server.json("GET", server.wpath("/papers:templates"), {"items": [TEMPLATE, named]})
    server.json("GET", server.wpath("/papers:templates/09ea4957-2027"), {"template": named, "report": REPORT})
    for command in (["list", named["name"]], ["list", named["id"]]):
        assert json.loads(run_cli(["template", *command, "--json"]).stdout)["template"] == named
    assert len(found.calls) == 1  # an id needs no list
    server.json("DELETE", server.wpath("/papers:templates/09ea4957-2027"), {"papers": []})
    assert run_cli(["template", "remove", named["name"], "--yes"]).exit_code == 0
    server.json("PATCH", server.wpath("/papers:templates/09ea4957-2027"), named)
    assert run_cli(["template", "update", named["name"], "--no-venue"]).exit_code == 0
    created = server.json("POST", server.wpath("/papers"), {"id": "W0001", "dir": "papers/W0001", "authors": ["A"]}, 201)
    assert run_cli(["paper", "new", "On limits", "--template", named["name"]]).exit_code == 0 and sent(created)["template"] == named["id"]
    # a name that several have, or none, goes to the server as it is: it says that there is no such template
    server.json("GET", server.wpath("/papers:templates"), {"items": [named, {**named, "id": "other"}]})
    assert run_cli(["paper", "new", "On limits", "--template", named["name"]]).exit_code == 0 and sent(created)["template"] == named["name"]


@pytest.mark.parametrize("lang", LOCALES)
def test_a_sample_that_does_not_build_ends_with_1_and_names_the_file_to_correct(server: FakeServer, tmp_path: Path, lang: str) -> None:
    error = {"stage": "compile", "code": "undefined_command", "file": "main.tex", "line": 12, "token": "\\keywords", "text": "\\keywords{a}"}
    trial = {"ok": False, "errors": [error], "sample_text": ["Made Up Study"], "undefined_citations": 2, "no_end": True}
    report = {**REPORT, "pdf": False, "trial": trial}
    failed = {"template": {**TEMPLATE, "state": "failed"}, "report": report}
    server.json("POST", server.wpath("/papers:templates"), failed, 201)
    result = run_cli(["template", "add", str(kit(tmp_path / "c.zip")), "--lang", lang], env=WIDE)
    assert result.exit_code == 1
    for text in (
        "main.tex:12: ", "\\keywords{a}", t("papers.template.state.failed", lang), t("papers.template.repair", lang, path=REPORT["main"]),
        t("papers.template.sample_text", lang, items="Made Up Study"), t("papers.template.citations", lang, count=2), t("papers.template.no_end", lang),
    ):  # fmt: skip
        assert text in result.output
    assert t("cli.template.use_hint", lang, id="conf-2027") not in result.output
    route = server.json("POST", server.wpath("/papers:templates/conf-2027/trial"), {**failed, "report": {**report, "supported": False}})
    result = run_cli(["template", "update", "conf-2027", "--try", "--lang", lang], env=WIDE)
    assert result.exit_code == 1 and route.calls and t("papers.template.unsupported", lang) in result.output
    assert t("papers.template.repair", lang, path=REPORT["main"]) not in result.output


@pytest.mark.parametrize("lang", LOCALES)
def test_list_update_and_remove(server: FakeServer, lang: str) -> None:
    general = {**TEMPLATE, "id": "article-en", "name": "General", "layer": "builtin", "venues": [], "imported": False}
    hides = {**TEMPLATE, "id": "ours", "layer": "project", "state": "changed", "hides_user_template": True}
    server.json("GET", server.wpath("/papers:templates"), {"items": [general, TEMPLATE, hides]})
    text = run_cli(["template", "list", "--lang", lang], env=WIDE).output
    assert t("papers.template.state.ready", lang) in text and t("papers.template.state.changed", lang) in text
    assert t("papers.template.hides", lang).strip() in text and "venue/iclr" in text
    assert [x["id"] for x in json.loads(run_cli(["template", "list", "--json"]).stdout)["items"]] == ["article-en", "conf-2027", "ours"]
    server.json("GET", server.wpath("/papers:templates/article-en"), {"template": general, "report": None})
    assert t("papers.template.by_hand", lang) in run_cli(["template", "list", "article-en", "--lang", lang], env=WIDE).output

    server.json("GET", server.wpath("/papers:templates/conf-2027"), {"template": TEMPLATE, "report": REPORT})
    patch = server.json("PATCH", server.wpath("/papers:templates/conf-2027"), TEMPLATE)
    assert run_cli(["template", "update", "conf-2027", "--venue", "venue/iclr", "--venue", "venue/icml"]).exit_code == 0
    assert sent(patch) == {"venues": ["venue/iclr", "venue/icml"]}
    assert run_cli(["template", "update", "conf-2027", "--no-venue"]).exit_code == 0 and sent(patch) == {"venues": []}
    for wrong in ([], ["--venue", "venue/iclr", "--no-venue"]):
        result = run_cli(["template", "update", "conf-2027", *wrong, "--lang", lang], env=WIDE)
        assert result.exit_code == 2 and t("errors.cli.template.nothing_to_update", lang) in result.output

    delete = server.json("DELETE", server.wpath("/papers:templates/conf-2027"), {"papers": ["W0001"]})
    for papers, named in (([], "none"), (["W0001", "W0003"], "W0001, W0003")):  # the question says which papers use it
        server.json("GET", server.wpath("/papers:templates"), {"items": [general, {**TEMPLATE, "papers": papers}, {**hides, "papers": ["W0002"]}]})
        asked = run_cli(["template", "remove", "conf-2027", "--lang", lang], input="n\n", env=WIDE)
        assert asked.exit_code != 0 and not delete.calls and t("papers.template.confirm_remove", lang, id="Conf 2027 (conf-2027)", papers=named) in asked.output
    # the project's own one of the same id is not the one that goes
    other = run_cli(["template", "remove", "ours", "--lang", lang], input="n\n", env=WIDE)
    assert t("papers.template.confirm_remove", lang, id="Conf 2027 (ours)", papers="none") in other.output
    # one of Orange: no question, the server says why not
    server.error("DELETE", server.wpath("/papers:templates/article-en"), "papers.template_not_found", 404, template="article-en", layer="builtin")
    refused = run_cli(["template", "remove", "article-en", "--lang", lang], env=WIDE)
    assert refused.exit_code == 1 and t("errors.papers.template_not_found", lang, template="article-en", layer="builtin") in refused.output
    result = run_cli(["template", "remove", "conf-2027", "--yes", "--lang", lang], env=WIDE)
    assert result.exit_code == 0 and t("papers.template.was_used", lang, papers="W0001") in result.output
