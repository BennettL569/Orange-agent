"""Official templates over the REST API (docs/dev/WRITING.md §5a): add a zip or the files of a folder, look at the
report and the sample, try again, delete. TeX is replaced; ``orange-core`` tests the trial."""

from __future__ import annotations

import base64
import io
import json
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from orange_core.papers import templatestore
from orange_core.papers.templates import SAMPLE_PDF

CLASS = "\\ProvidesClass{conf}\n\\LoadClass{article}\n"
SAMPLE = (
    "\\documentclass{conf}\n\\begin{document}\n\\title{A Made Up Study}\n\\author{Janet Roebling \\and John Doe}\n\\maketitle\n"
    "\\begin{abstract}Words.\\end{abstract}\n\\section{One}\n\\bibliographystyle{plain}\n\\bibliography{refs}\n\\end{document}\n"
)


def b64(data: str | bytes) -> str:
    return base64.b64encode(data.encode() if isinstance(data, str) else data).decode("ascii")


def packed(files: dict[str, str]) -> str:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as zf:
        for name, text in files.items():
            zf.writestr(name, text)
    return b64(out.getvalue())


@pytest.fixture(autouse=True)
def no_tex(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    fake = SimpleNamespace(ok=True)

    def tried(template: Any, report: dict[str, Any], _paper: Path, into: Path) -> None:
        report["trial"] = {"ok": fake.ok, "template_sha256": template.sha256, "missing": [], "errors": []}
        (into / "import.json").write_text(json.dumps(report), encoding="utf-8")
        if fake.ok:
            (into / SAMPLE_PDF).write_bytes(b"%PDF-1.5 sample")

    monkeypatch.setattr(templatestore, "_try", tried)
    monkeypatch.setattr(templatestore, "discover_engine", lambda *_a, **_k: SimpleNamespace(has_tex_file=lambda _n: False))
    return fake


@pytest.fixture
def url(ws_id: str) -> str:
    return f"/api/workspaces/{ws_id}/papers:templates"


def test_add_look_at_and_delete(api: Any, err: Any, url: str, ws_id: str, no_tex: SimpleNamespace) -> None:
    body = {"name": "conf-2027.zip", "content_base64": packed({"kit/conf.cls": CLASS, "kit/sample.tex": SAMPLE, "kit/conf.dtx": "x"})}
    added = api.post(url, {**body, "venue": "venue/iclr", "title": "Conf 2027"})
    assert added.status_code == 201, added.text
    template, report = added.json()["template"], added.json()["report"]
    assert (template["id"], template["state"], template["imported"], template["venues"]) == ("conf-2027", "ready", True, ["venue/iclr"])
    assert report["sample"] == "kit/sample.tex" and report["pdf"] and report["main"].endswith("conf-2027/main.tex")
    assert report["unused"] == [{"why": "installer", "count": 1, "files": ["kit/conf.dtx"]}]
    assert api.get(f"{url}/conf-2027").json() == added.json()
    assert api.get(f"{url}/article-en").json()["report"] is None
    listed = api.get(f"{url}?venue=venue/iclr").json()["items"]
    assert listed[0]["id"] == "conf-2027" and listed[0]["official"]
    pdf = api.get(f"{url}/conf-2027/sample")
    assert pdf.content == b"%PDF-1.5 sample" and pdf.headers["content-type"] == "application/pdf"
    assert pdf.headers["content-disposition"].startswith("inline") and pdf.headers["x-content-type-options"] == "nosniff"
    err(api.get(f"{url}/article-en/sample"), 404, "papers.template_not_found")

    paper = api.post(f"/api/workspaces/{ws_id}/papers", {"title": "T", "venue": "venue/iclr"}).json()
    assert paper["template"] == "conf-2027"
    taken = err(api.post(url, {**body, "title": "Conf 2027"}), 409, "papers.template_exists")
    assert taken["details"] == {"template": "conf-2027", "name": "Conf 2027", "layer": "user", "papers": paper["id"]}
    no_tex.ok = False
    again = api.post(f"{url}/conf-2027/trial", {}).json()
    assert again["template"]["state"] == "failed" and not again["report"]["pdf"]
    fmt = api.get(f"/api/workspaces/{ws_id}/papers/{paper['id']}").json()["format"]
    assert fmt["verdict"] == "template_not_ready" and fmt["problem"] == {"reason": "failed"}
    err(api.put(f"/api/workspaces/{ws_id}/papers/{paper['id']}/format", {"template": "conf-2027"}), 422, "papers.template_not_ready")
    err(api.post(f"{url}/article-en/trial", {}), 404, "papers.template_not_found")

    assert api.delete(f"{url}/conf-2027").json() == {"papers": [paper["id"]]}
    err(api.get(f"{url}/conf-2027"), 404, "papers.template_not_found")
    err(api.delete(f"{url}/article-en"), 404, "papers.template_not_found")


def test_a_folder_and_a_choice_of_samples(api: Any, err: Any, url: str) -> None:
    files = [
        {"path": "conf.cls", "content_base64": b64(CLASS)},
        {"path": "a.tex", "content_base64": b64(SAMPLE)},
        {"path": "b.tex", "content_base64": b64(SAMPLE)},
        {"path": "own.otf", "content_base64": None},
    ]
    body = {"name": "conf 2027", "files": files}
    asked = err(api.post(url, body), 409, "papers.template_choose_sample")
    assert [c["file"] for c in asked["details"]["candidates"]] == ["a.tex", "b.tex"]
    added = api.post(url, {**body, "sample": "b.tex"}).json()
    assert added["report"]["sample"] == "b.tex" and added["report"]["unused"][0]["why"] == "font"


def test_what_is_refused(api: Any, err: Any, url: str) -> None:
    good = {"name": "c.zip", "content_base64": packed({"conf.cls": CLASS, "sample.tex": SAMPLE})}
    for bad in ({"name": "c.zip"}, {**good, "files": []}, {**good, "name": ""}):
        err(api.post(url, bad), 422, "validation_failed")
    for fields, code in (
        ({"content_base64": b64("no zip"), "name": "s.docx"}, "papers.template_file_type"),
        ({"content_base64": "%%%"}, "papers.template_file_type"),
        ({"content_base64": packed({"../x.cls": "x"})}, "papers.template_unsafe"),
        ({"content_base64": packed({"x.cls": "x"})}, "papers.template_no_sample"),
        ({"content_base64": packed({"s.tex": SAMPLE})}, "papers.template_class_missing"),
    ):
        err(api.post(url, {**good, **fields}), 422, code)
    err(api.post(url, {**good, "venue": "venue/nope"}), 404, "venues.not_found")
    # nothing of a refused template is kept
    assert all(t["layer"] == "builtin" for t in api.get(url).json()["items"])
