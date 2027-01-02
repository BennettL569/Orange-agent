"""The user's folder of official templates (docs/dev/WRITING.md §5a): what is taken from the files of a publisher,
adding, replacing and deleting, and what is left when Orange stops in the middle. TeX is replaced here; the trial
itself is tested in ``test_template_trial.py``."""

from __future__ import annotations

import json
import os
import re
import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import filelock
import pytest
from orange_core.i18n import error_message
from orange_core.papers import PaperService, templatestore
from orange_core.papers.errors import (
    TemplateBusy,
    TemplateChooseSample,
    TemplateClassMissing,
    TemplateExists,
    TemplateInvalid,
    TemplateNoSample,
    TemplateNotFound,
    TemplateSampleUnusable,
)
from orange_core.papers.model import PaperAuthor
from orange_core.papers.templatefiles import Source, read_files
from orange_core.papers.templates import SAMPLE_PDF, Template, get_template, list_templates
from orange_core.paths import home_paths
from orange_core.workspace import Workspace

CLASS = "\\ProvidesClass{conf}\n\\LoadClass{article}\n"
SAMPLE = (
    "\\documentclass{conf}\n\\begin{document}\n\\title{A Made Up Study}\n\\author{Janet Roebling \\and John Doe}\n\\maketitle\n"
    "\\begin{abstract}Words.\\end{abstract}\n\\section{One}\n\\bibliographystyle{plain}\n\\bibliography{refs}\n\\end{document}\n"
)


def source(files: dict[str, str | bytes | None], name: str = "conf-2027.zip") -> Source:
    return read_files([(n, d.encode() if isinstance(d, str) else d) for n, d in files.items()], name)


KIT: dict[str, str | bytes | None] = {"conf.cls": CLASS, "sample.tex": SAMPLE}


@pytest.fixture(autouse=True)
def no_tex(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """A computer with TeX Live where every sample builds (``ok``), without running it."""
    fake = SimpleNamespace(ok=True, installed={"article.cls", "IEEEtran.cls"}, during=lambda: None)

    def tried(template: Template, report: dict[str, Any], _paper: Path, into: Path) -> None:
        report["trial"] = {"ok": fake.ok, "template_sha256": template.sha256, "missing": [], "errors": []}
        (into / "import.json").write_text(json.dumps(report), encoding="utf-8")
        fake.during()

    engine = SimpleNamespace(has_tex_file=lambda n: n in fake.installed, find_tex_file=lambda n: None)
    monkeypatch.setattr(templatestore, "_try", tried)
    monkeypatch.setattr(templatestore, "discover_engine", lambda *_a, **_k: engine)
    return fake


@pytest.fixture
def root() -> Path:
    return home_paths(create=True).root / "templates"


def names(root: Path) -> list[str]:
    return sorted(p.name for p in root.iterdir() if p.name != ".lock")


# --- what is taken from the files ------------------------------------------------------------------


def test_only_what_a_build_needs_is_taken() -> None:
    inputs = SAMPLE.replace("\\maketitle", "\\input{parts/macros}\n\\includegraphics{img/logo}\n\\maketitle").replace(
        "\\begin{document}", "\\input{parts/macros}\n\\begin{document}"
    )
    kit: dict[str, str | bytes | None] = {
        **KIT, "sample.tex": inputs, "parts/macros.tex": "\\newcommand{\\x}{x}", "img/logo.pdf": b"%PDF", "img/holiday.jpg": b"jpg",
        "conf.bst": "bst", "dvipdfmx.cfg": "D \"rm -rf\"", "latexmkrc": "x", "sub/DVIPDFMX.CFG": "x", "library.bst": "x", "orange-x.sty": "x",
        "sections/own.sty": "x", "main.cls": "x", "guide.tex": "\\section{Guide}", "conf.dtx": None, "two words.sty": "x",
    }  # fmt: skip
    template = templatestore.add(source(kit))
    assert template.spec.files == ["conf.bst", "conf.cls", "own.sty", "parts/macros.tex"]
    unused = {g["why"]: g["files"] for g in template.report["unused"]}
    assert unused["reserved"] == ["dvipdfmx.cfg", "library.bst", "main.cls", "orange-x.sty", "sub/DVIPDFMX.CFG"]
    assert unused["name"] == ["two words.sty"] and unused["installer"] == ["conf.dtx"]


def test_a_class_above_the_folder_of_the_sample_and_two_files_of_one_name() -> None:
    template = templatestore.add(
        source({"kit/conf.cls": CLASS + "% near\n", "kit/old/v1/conf.cls": CLASS, "kit/samples/样稿 一.tex": SAMPLE}, "投稿模板.zip"), name="Conf 2027"
    )
    assert template.data["conf.cls"].endswith(b"% near\n") and template.report["sample"] == "kit/samples/样稿 一.tex"
    (differ,) = [n["items"] for n in template.report["notes"] if n["code"] == "files_differ"]
    assert differ == ["kit/conf.cls", "kit/old/v1/conf.cls"]
    other = templatestore.add(source(KIT, "模板.zip"))  # a name of which no id can be made
    assert re.fullmatch("[0-9a-f]{8}", other.id) and other.spec.name["en"] == "模板"


def test_names_in_chinese_give_ids_of_their_own() -> None:
    """Two journals with the same year were both ``2026``, and the offered replacement overwrote the other one."""
    first, second = (templatestore.add(source(KIT), name=name) for name in ("计算力学刊物 2026", "力学教学刊物 2026"))
    assert first.id != second.id and first.id.endswith("-2026") and second.id.endswith("-2026")
    assert sorted(templatestore.template_id(f"计算力学刊物 {year}") for year in (2027, 2026))[0] == first.id  # the later year comes last
    assert templatestore.template_id("ICLR 2027") == "iclr-2027" and templatestore.template_id("Műszaki Lap") == "muszaki-lap"
    assert templatestore.template_id("！？") == ""
    long = "Proceedings of the Made Up Conference on Things That Nobody Has Ever Studied Before, "
    a, b, c = (templatestore.template_id(long + end) for end in ("Volume 1, 2026", "Volume 1, 2027", "Volume 2, 2026"))
    assert a < b and len({a, b, c}) == 3 and all(len(tid) <= 64 and re.fullmatch("[a-z0-9]+(-[a-z0-9]+)*", tid) for tid in (a, b, c))


def test_files_that_are_not_utf8() -> None:
    western = templatestore.add(source({**KIT, "conf.cls": (CLASS + "% J\xf6rg M\xfcller\n").encode("latin-1")}))
    assert "Jörg Müller" in western.data["conf.cls"].decode()
    chinese = templatestore.add(
        source({"conf.cls": (CLASS + "\\RequirePackage{ctex}\n% 作者\n").encode("gb18030"), "sample.tex": SAMPLE}, "xb.zip"), name="XB"
    )
    assert "% 作者" in chinese.data["conf.cls"].decode() and chinese.spec.languages[0] == "zh-CN"
    assert [n["items"] for n in chinese.report["notes"] if n["code"] == "files_converted"] == [["conf.cls"]]


def test_a_template_with_a_command_that_runs_programs_leaves_nothing(root: Path) -> None:
    with pytest.raises(TemplateInvalid) as refused:
        templatestore.add(source({**KIT, "conf.cls": CLASS + "\\immediate\\write18{rm}\n"}))
    assert (refused.value.details["reason"], refused.value.details["file"]) == ("file", "conf.cls")
    assert names(root) == []


def test_a_forbidden_command_in_a_file_that_the_sample_does_not_use(root: Path) -> None:
    """Elsevier's kit has a style file with ``\\write18`` that only its manual loads."""
    runs = "\\ProvidesPackage{manual}\\immediate\\write18{rm}\n"
    template = templatestore.add(source({**KIT, "manual.sty": runs, "fine.sty": "x", "manual.tex": "\\documentclass{conf}\\usepackage{manual}"}))
    assert template.spec.files == ["conf.cls", "fine.sty"]
    assert {"why": "refused", "count": 1, "files": ["manual.sty"]} in template.report["unused"]
    for used in (
        {"conf.cls": CLASS + "\\RequirePackage{manual}\n"},
        {"sample.tex": SAMPLE.replace("\\maketitle", "\\input{manual.sty}\\maketitle")},
        {"sample.tex": SAMPLE.replace("\\maketitle", "\\input{macros}\\maketitle"), "macros.tex": "\\usepackage{manual}"},
    ):
        with pytest.raises(TemplateInvalid) as refused:
            templatestore.add(source({**KIT, "manual.sty": runs, **used}), name="Other")
        assert refused.value.details["file"] == "manual.sty"
    assert names(root) == ["conf-2027"]


def test_a_picture_of_the_publisher_called_sample_stays_as_it_is() -> None:
    template = templatestore.add(source({**KIT, "sample.pdf": b"%PDF of the publisher", "conf.cls": CLASS + "\\typeout{This is a sample class}\n"}))
    assert template.data["sample.pdf"] == b"%PDF of the publisher" and template.state == "ready"
    shows: dict[str, str | bytes | None] = {"conf.cls": CLASS + "\\includegraphics{orange-sample}\n", SAMPLE_PDF: b"x"}
    other = templatestore.add(source({**KIT, **shows}), name="Other")
    assert SAMPLE_PDF not in other.spec.files and other.report["unused"] == [{"why": "reserved", "count": 1, "files": [SAMPLE_PDF]}]


def test_the_class_must_be_in_the_files_or_in_tex_live(no_tex: SimpleNamespace) -> None:
    with pytest.raises(TemplateClassMissing) as missing:
        templatestore.add(source({"sample.tex": SAMPLE}))
    assert dict(missing.value.details) == {"class": "conf", "reason": "missing"}
    with pytest.raises(TemplateClassMissing) as installer:
        templatestore.add(source({"sample.tex": SAMPLE, "conf.ins": None, "conf.dtx": None}))
    assert installer.value.details["reason"] == "installer"
    no_tex.installed.add("conf.cls")
    template = templatestore.add(source({"sample.tex": SAMPLE}))
    assert {"code": "class_from_tex_live", "items": ["conf"]} in template.report["notes"] and template.spec.files == []


# --- which sample ----------------------------------------------------------------------------------


def test_several_samples_are_asked_about_and_found_by_their_name() -> None:
    lua = SAMPLE.replace("\\begin{document}", "\\usepackage{luatexja}\n\\begin{document}")
    files = {**KIT, "a/supplement.tex": SAMPLE, "b/sample.tex": SAMPLE, "lua.tex": lua}
    with pytest.raises(TemplateChooseSample) as asked:
        templatestore.add(source(files))
    candidates = asked.value.details["candidates"]
    assert [c["file"] for c in candidates] == ["sample.tex", "b/sample.tex", "a/supplement.tex", "lua.tex"]  # the best one first
    assert [(c["usable"], c["reason"]) for c in candidates][-1] == (False, "lualatex")
    assert [c["proposed"] for c in candidates] == [True, False, False, False]
    assert templatestore.add(source(files), sample="supplement.tex").report["sample"] == "a/supplement.tex"
    with pytest.raises(TemplateSampleUnusable) as unusable:
        templatestore.add(source(files), sample="lua.tex", name="Lua")
    assert (unusable.value.details["file"], unusable.value.details["reason"]) == ("lua.tex", "lualatex")
    with pytest.raises(TemplateNoSample):
        templatestore.add(source({"conf.cls": CLASS, "readme.tex": "\\section{x}"}))


def test_samples_of_one_kind_are_told_apart_by_their_reference_style_and_none_is_proposed() -> None:
    num = SAMPLE.replace("\\bibliographystyle{plain}\n", "%% \\bibliographystyle{conf-num}\n")
    files = {"conf.cls": CLASS, "harv.tex": SAMPLE.replace("{plain}", "{conf-harv}"), "num.tex": num, "about/sample.tex": SAMPLE}
    found = templatestore.samples(source(files))
    assert [(s["file"], s["bibliography"], s["proposed"]) for s in found] == [
        ("harv.tex", "conf-harv", False), ("num.tex", "conf-num", False), ("about/sample.tex", "plain", False),
    ]  # fmt: skip


def test_the_licence_is_told_to_the_end_of_its_paragraph() -> None:
    head = "%%\n%% conf.cls\n%%\n%% Copyright (c) 2026 by the first author,\n%%   the second author and others\n%%\n%% Other words.\n"
    assert templatestore.add(source({**KIT, "conf.cls": head + CLASS})).report["licence"] == "Copyright (c) 2026 by the first author, the second author and others"
    long = "% Copyright (c) 2026 " + "\n% ".join(["by many authors"] * 40) + "\n"
    kept = templatestore.add(source({**KIT, "conf.cls": long + CLASS}), name="Long").report["licence"]
    assert len(kept) < 310 and kept.endswith(" …")


# --- adding, replacing, deleting ---------------------------------------------------------------------


def test_the_suggested_name_carries_the_year() -> None:
    assert templatestore.add(source(KIT, "conf2027_style.zip")).id == "conf-2027"
    assert templatestore.add(source({**KIT, "iclr2026_conference.sty": "%", "sample.tex": SAMPLE.replace("\\begin{document}", "\\usepackage{iclr2026_conference}\n\\begin{document}")}, "x.zip")).id == "iclr-2026"  # fmt: skip
    assert templatestore.add(source(KIT, "My style.zip")).spec.name == {"en": "My style", "zh": "My style"}


def test_a_taken_name_is_refused_with_the_papers_that_use_it(workspace: Workspace) -> None:
    service = PaperService(workspace)
    service.add_template(source(KIT))
    paper = service.create(title="On limits", template="conf-2027")
    with pytest.raises(TemplateExists) as taken:
        service.add_template(source(KIT))
    assert dict(taken.value.details) == {"template": "conf-2027", "name": "CONF 2027", "layer": "user", "papers": paper.id}
    assert "CONF 2027" in error_message("papers.template_exists", "zh-CN", **taken.value.details)  # the id alone says nothing to the user
    with pytest.raises(TemplateExists) as orange:
        service.add_template(source(KIT), name="Article en", replace=True)
    assert orange.value.details["layer"] == "builtin" and "papers" in orange.value.details
    changed = source({**KIT, "conf.cls": CLASS + "% new\n"})
    assert service.add_template(changed, replace=True).data["conf.cls"].endswith(b"% new\n")
    assert service.remove_template("conf-2027") == [paper.id]
    assert service.detail(paper.id)["format"]["verdict"] == "template_missing"
    for tid in ("conf-2027", "article-en", "..", "../templates", ".incoming"):
        with pytest.raises(TemplateNotFound):
            service.remove_template(tid)


def test_a_replaced_template_stays_the_official_one_of_its_venues(workspace: Workspace) -> None:
    service = PaperService(workspace)
    service.add_template(source(KIT), venue="venue/iclr")
    assert service.add_template(source(KIT), replace=True).spec.venues == ["venue/iclr"]
    assert service.add_template(source(KIT), replace=True, venue="venue/neurips").spec.venues == ["venue/iclr", "venue/neurips"]


def test_a_trial_says_nothing_about_a_template_that_changed_meanwhile(no_tex: SimpleNamespace, root: Path) -> None:
    old = templatestore.add(source(KIT))
    fresh: list[Template] = []

    def replaced() -> None:
        no_tex.during = lambda: None
        fresh.append(templatestore.add(source({**KIT, "conf.cls": CLASS + "% new\n"}), replace=True))

    no_tex.during = replaced
    after = templatestore.try_again(old)
    assert after.sha256 == fresh[0].sha256 and after.report == fresh[0].report and after.state == "ready"

    def edited() -> None:
        (root / "conf-2027/conf.cls").write_text(CLASS + "% by hand\n", encoding="utf-8")

    no_tex.during = edited
    assert templatestore.try_again(after).state == "changed"

    def deleted() -> None:
        no_tex.during = lambda: None
        templatestore.remove("conf-2027")

    no_tex.during = deleted
    with pytest.raises(TemplateNotFound):
        templatestore.try_again(get_template(None, "conf-2027"))
    assert names(root) == []


def test_deleting_or_adding_the_same_template_at_once(root: Path) -> None:
    templatestore.add(source(KIT))

    def removed(_n: int) -> str:
        try:
            templatestore.remove("conf-2027")
        except TemplateNotFound:
            return "not found"
        return "removed"

    with ThreadPoolExecutor(4) as pool:
        assert sorted(pool.map(removed, range(4))) == ["not found"] * 3 + ["removed"]

    def added(_n: int) -> str:
        try:
            templatestore.add(source(KIT))
        except TemplateExists:
            return "taken"
        return "added"

    with ThreadPoolExecutor(4) as pool:
        assert sorted(pool.map(added, range(4))) == ["added"] + ["taken"] * 3
    assert names(root) == ["conf-2027"]
    with filelock.FileLock(str(root / ".lock")), pytest.MonkeyPatch.context() as patch, pytest.raises(TemplateBusy):
        patch.setattr(templatestore, "_LOCK_TIMEOUT_S", 0.1)
        templatestore.add(source(KIT), replace=True)


def test_a_template_that_cannot_be_changed_says_whose_it_is(workspace: Workspace) -> None:
    service = PaperService(workspace)
    shutil.copytree(get_template(None, "article-en").root, workspace.root / ".orange/templates/ours")
    (toml := workspace.root / ".orange/templates/ours/template.toml").write_text(toml.read_text().replace('"article-en"', '"ours"'))
    for tid, layer in (("article-en", "builtin"), ("ours", "project"), ("gone", "none")):
        for change in (service.remove_template, service.own_template, lambda tid: service.set_template_venues(tid, ["venue/iclr"])):
            with pytest.raises(TemplateNotFound) as refused:
                change(tid)
            assert dict(refused.value.details) == {"template": tid, "layer": layer}
            for locale in ("en", "zh-CN"):
                text = error_message("papers.template_not_found", locale, **refused.value.details)
                assert tid in text and "{" not in text


def test_a_stop_between_the_two_renames_brings_the_old_template_back(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    templatestore.add(source(KIT))
    rename, calls = os.rename, []

    def stops(a: Any, b: Any) -> None:
        calls.append(b)
        if len(calls) == 2:
            raise KeyboardInterrupt
        rename(a, b)

    monkeypatch.setattr(templatestore.os, "rename", stops)
    with pytest.raises(KeyboardInterrupt):
        templatestore.add(source({**KIT, "conf.cls": CLASS + "% new\n"}), replace=True)
    monkeypatch.setattr(templatestore.os, "rename", rename)
    assert not (root / "conf-2027").exists()
    assert get_template(None, "conf-2027").data["conf.cls"] == CLASS.encode()
    assert names(root) == ["conf-2027"]


def test_a_stop_after_the_second_rename_keeps_the_new_template(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    templatestore.add(source(KIT))
    delete = templatestore._delete
    monkeypatch.setattr(templatestore, "_delete", lambda _p: (_ for _ in ()).throw(KeyboardInterrupt))
    with pytest.raises(KeyboardInterrupt):
        templatestore.add(source({**KIT, "conf.cls": CLASS + "% new\n"}), replace=True)
    monkeypatch.setattr(templatestore, "_delete", delete)
    assert [p.suffix for p in (root / ".incoming").iterdir() if p.suffix] == [".old"]
    assert [t.data["conf.cls"] for t in list_templates(None) if t.layer == "user"] == [CLASS.encode() + b"% new\n"]


def test_a_rename_that_fails_puts_the_old_template_back_at_once(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    templatestore.add(source(KIT))
    rename = os.rename
    monkeypatch.setattr(
        templatestore.os, "rename", lambda a, b: rename(a, b) if Path(a).suffix == ".old" or ".incoming" in str(b) else (_ for _ in ()).throw(OSError("full"))
    )
    with pytest.raises(OSError, match="full"):
        templatestore.add(source({**KIT, "conf.cls": CLASS + "% new\n"}), replace=True)
    monkeypatch.setattr(templatestore.os, "rename", rename)
    assert (root / "conf-2027/conf.cls").read_text() == CLASS and names(root) == ["conf-2027"]


def test_an_import_of_another_process_is_left_alone(root: Path) -> None:
    other = root / ".incoming" / "0123456789abcdef"
    other.mkdir(parents=True)
    templatestore.recover(root)
    templatestore.add(source(KIT))
    assert other.is_dir()
    old = time.time() - 2 * 24 * 3600
    os.utime(other, (old, old))
    assert list_templates(None) and not other.exists()  # a day later it is the rest of a stop
    lock = filelock.FileLock(str(root / ".lock"))
    with lock, pytest.MonkeyPatch.context() as patch, pytest.raises(TemplateBusy):
        patch.setattr(templatestore, "_LOCK_TIMEOUT_S", 0.1)
        templatestore.remove("conf-2027")


def test_a_build_that_is_prepared_keeps_the_template_it_read(workspace: Workspace) -> None:
    from orange_core.papers.build import materialize

    service = PaperService(workspace)
    service.add_template(source(KIT))
    paper = service.create(title="On limits", template="conf-2027")
    (workspace.root / paper.dir / "sections/introduction.tex").write_text("\\section{One}\nPlain words.\n", encoding="utf-8")
    prepared = service._prepare(service.get(paper.id), service.read_toml(paper.id))
    service.add_template(source({**KIT, "conf.cls": CLASS + "% new\n"}), replace=True)
    assert (materialize(prepared) / "conf.cls").read_text() == CLASS
    assert prepared.template.sha256 != get_template(None, "conf-2027").sha256


def test_a_template_of_the_project_stands_before_the_users_own(workspace: Workspace) -> None:
    service = PaperService(workspace)
    own = service.add_template(source(KIT))
    shutil.copytree(own.root, workspace.root / ".orange/templates/conf-2027")
    listed = {t["id"]: t for t in service.templates()}
    assert (listed["conf-2027"]["layer"], listed["conf-2027"]["hides_user_template"]) == ("project", True)
    assert not listed["article-en"]["hides_user_template"]
    paper = service.create(title="On limits", template="conf-2027")
    assert {t["id"]: t["papers"] for t in service.templates()} == {"conf-2027": [paper.id], "article-en": [], "article-zh-cn": []}
    assert service.own_template("conf-2027").root == own.root
    service.remove_template("conf-2027")
    assert get_template(workspace, "conf-2027").layer == "project" and not own.root.exists()


def test_only_a_template_that_builds_is_the_choice_of_its_venue(workspace: Workspace, no_tex: SimpleNamespace) -> None:
    service = PaperService(workspace)
    service.add_template(source(KIT), name="Conf 2026", venue="venue/iclr")
    service.add_template(source(KIT), name="Conf 2027", venue="venue/iclr")
    assert [t.id for t in service.venue_templates("venue/iclr", "en")] == ["conf-2027", "conf-2026"]
    no_tex.ok = False
    assert service.try_template("conf-2027").state == "failed"
    assert [t.id for t in service.venue_templates("venue/iclr", "en")] == ["conf-2026"]
    assert service.create(title="On limits", venue="venue/iclr").template == "conf-2026"
    paper = service.create(title="On limits")
    service.set_format(paper.id, {"template": "conf-2026"})
    service.own_template("conf-2026").root.joinpath("conf.cls").write_text(CLASS + "% by hand\n")
    assert "template_not_ready" in [g["gate"] for g in service.gates(paper.id)]
    view = service.detail(paper.id)["format"]
    assert (view["verdict"], view["problem"]["reason"]) == ("template_not_ready", "changed")


def test_a_short_title_goes_where_the_class_prints_it(workspace: Workspace) -> None:
    service = PaperService(workspace)
    running = SAMPLE.replace("\\maketitle", "\\titlerunning{Made Up}\n\\authorrunning{Roebling}\n\\maketitle")
    template = service.add_template(source({**KIT, "sample.tex": running}))
    assert template.as_json()["short_title"] is True
    paper = service.create(title="On the limits of everything", template="conf-2027", authors=["Ada Lovelace", "Alan Turing", "Kurt Goedel"])
    section = workspace.root / paper.dir / "sections/introduction.tex"
    section.write_text("\\section{One}\nPlain words.\n", encoding="utf-8")

    def main() -> str:
        return service._prepare(service.get(paper.id), service.read_toml(paper.id)).generated["main.tex"]

    assert "\\titlerunning" not in main() and "\\authorrunning{A. Lovelace et al.}" in main()
    service.set_format(paper.id, {"names": "omit"})
    assert "\\authorrunning" not in main()
    service.set_format(paper.id, {"names": None})
    service.set_format(paper.id, {"short_title": "  On   limits & more "})
    assert service.read_toml(paper.id).format.short_title == "On limits & more"
    assert "\\titlerunning{On limits \\& more}" in main()
    assert service.detail(paper.id)["format"] is None or service.detail(paper.id)["format"]["short_title"] == "On limits & more"
    service.set_format(paper.id, {"short_title": None})
    assert "\\titlerunning" not in main() and "short_title" not in (workspace.root / paper.dir / "paper.toml").read_text()


def test_the_author_block_as_cas_icml_and_acl_want_it() -> None:
    from orange_core.papers.build import _authors_tex

    ada = PaperAuthor(name="Ada Lovelace", affiliation="Place & Co", email="ada@place.example")
    alan = PaperAuthor(name="Alan Turing", affiliation="Other Place", corresponding=True)
    kurt = PaperAuthor(name="Kurt Goedel")
    cas = _authors_tex([ada, alan], "en", "cas")
    assert "\\author[1]{Ada Lovelace}\n" in cas and "\\author[2]{Alan Turing}\\cormark[1]\n" in cas and "\\cortext[1]{" in cas
    assert "\\cormark" not in _authors_tex([ada, kurt], "en", "cas")
    icml = _authors_tex([ada, alan, kurt], "en", "icml").splitlines()
    assert icml == [
        "\\begin{icmlauthorlist}", "\\icmlauthor{Ada Lovelace}{place1}", "\\icmlauthor{Alan Turing}{place2}", "\\icmlauthor{Kurt Goedel}{}",
        "\\end{icmlauthorlist}", "\\icmlaffiliation{place1}{Place \\& Co}", "\\icmlaffiliation{place2}{Other Place}", "\\icmlcorrespondingauthor{Alan Turing}{}",
    ]  # fmt: skip
    # the style prints an error into the paper when one of the two is missing
    alone = _authors_tex([kurt], "en", "icml")
    assert "\\icmlauthor{Kurt Goedel}{place1}" in alone and "\\icmlaffiliation{place1}{}" in alone and "\\icmlcorrespondingauthor{Kurt Goedel}{}" in alone
    assert "\\icmlcorrespondingauthor{Ada Lovelace}{ada@place.example}" in _authors_tex([kurt, ada], "en", "icml")
    # a table breaks no line: its rows are short, and a number is needed only for a second place
    rows = _authors_tex([ada, *[alan] * 5], "en", "rows").splitlines()[1].removeprefix("\\author{").split("\\\\ ")
    assert rows[0].startswith("{\\bfseries Ada Lovelace$^{1}$") and "\\newauthor {\\bfseries " in rows[0]
    assert rows[-1] == "{\\small \\texttt{ada@place.example}}}" and max(map(len, rows[1:])) < 99
    assert "\n\\author[{A. Lovelace and A. Turing}]{Ada Lovelace$^{1}$, Alan" in _authors_tex([ada, alan], "en", "names", option=True)
    assert "$" not in _authors_tex([ada, ada], "en", "rows") and "@" not in _authors_tex([ada], "en", "names")


def test_every_style_that_can_marks_the_corresponding_author() -> None:
    from orange_core.papers.build import _authors_tex

    ada = PaperAuthor(name="Ada Lovelace", affiliation="Place & Co", email="ada@place.example", corresponding=True)
    alan = PaperAuthor(name="Alan Turing", affiliation="Other Place")
    # IEEE's journals print the sentence without a mark: it says who; the comma stands before the mark, not in it
    assert "Ada Lovelace$^{1}$,\\thanks{Corresponding author: Ada Lovelace (\\mbox{ada@}\\allowbreak \\mbox{place.}\\allowbreak \\mbox{example}).}\\enspace Alan Turing$^{2}$" in _authors_tex([ada, alan], "en", "names")
    assert "\\thanks{通讯作者：Alan Turing。}\\enspace\\\\ " in _authors_tex([alan.model_copy(update={"corresponding": True})], "zh-CN", "names")
    assert "Ada Lovelace$^{1}$,\\thanks{Corresponding author.}\\enspace Alan" in _authors_tex([ada, alan], "en", "rows")
    assert "\\author{Ada Lovelace}\n\\authornote{Corresponding author.}\n" in _authors_tex([ada, alan], "en", "acm")
    assert "Ada Lovelace\\inst{1}\\thanks{Corresponding author.} \\and Alan" in _authors_tex([ada, alan], "en", "llncs")
    assert "Ada Lovelace\\textsuperscript{1}\\thanks{Corresponding author.}, Alan" in _authors_tex([ada, alan], "en", "aaai")
    for style in ("elsarticle", "cas"):  # without “op” the class ends each affiliation with a comma
        assert "\\affiliation[1]{op={},organization={Place \\& Co}}" in _authors_tex([ada, alan], "en", style)


@pytest.mark.parametrize("style", ["article", "names", "rows", "ieee", "elsarticle", "cas", "acm", "llncs", "aaai", "icml"])
def test_no_author_style_is_given_a_name_that_is_left_out(style: str) -> None:
    from orange_core.papers.build import _anonymous, _authors_tex, _running_tex
    from orange_core.papers.model import FormatSettings, PaperToml
    from orange_core.papers.templates import Front

    block = _authors_tex(_anonymous("en"), "en", style)
    assert block.count("Anonymous Authors") == (2 if style == "icml" else 1)  # its corresponding author is one too
    assert not any(mark in block for mark in ("@", "\\thanks", "\\email", "\\ead", "orcid", "\\cortext", "\\cormark", ",,"))
    people = [PaperAuthor(name="Ada Lovelace", email="ada@place.example"), PaperAuthor(name="Kurt Goedel")]
    toml = PaperToml(id="W0001", title="On limits", authors=people, format=FormatSettings(names="omit"))
    front = Front(authors=style, short_authors="\\shortauthors{")  # type: ignore[arg-type]
    assert "Lovelace" in _running_tex(toml, front, people)
    assert _running_tex(toml, front, ()) == ("\\shortauthors{}" if style == "cas" else "")
