"""Paper projects over the REST API: create / list / show, values, lint-numbers, cite-check, build,
gates and status marks (docs/dev/WRITING.md §8)."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest

HAS_TEX = shutil.which("latexmk") is not None and shutil.which("pdflatex") is not None


def _create(api: Any, ws_id: str, **fields: Any) -> dict[str, Any]:
    res = api.post(f"/api/workspaces/{ws_id}/papers", {"title": "Graph transfer", **fields})
    assert res.status_code == 201, res.text
    return res.json()


def test_create_list_show(api: Any, err: Any, ws_id: str, ow: Any) -> None:
    body = _create(
        api,
        ws_id,
        venue="venue/neurips",
        authors=[{"name": "Ada Lovelace", "corresponding": True}],
        keywords=["graphs"],
    )
    assert body["id"] == "W0001" and body["dir"] == "papers/W0001-neurips" and body["status"] == "draft"
    assert body["toml"]["authors"] == [{"name": "Ada Lovelace", "corresponding": True}]
    assert (
        body["files"]["paper.toml"]
        and body["files"]["orange-values.tex"]
        and not body["files"]["build/main.pdf"]
    )
    assert "confirm_outline" in body["actions"] and "mark_submittable" not in body["actions"]
    listed = api.get(f"/api/workspaces/{ws_id}/papers").json()["items"]
    assert [p["id"] for p in listed] == ["W0001"]
    assert api.get(f"/api/workspaces/{ws_id}/papers/w1").json()["id"] == "W0001"
    err(api.get(f"/api/workspaces/{ws_id}/papers/W0042"), 404, "papers.not_found")
    templates = api.get(f"/api/workspaces/{ws_id}/papers:templates").json()["items"]
    assert {"article-en", "article-zh-cn"} <= {t["id"] for t in templates}
    # refusals
    bad = err(
        api.post(f"/api/workspaces/{ws_id}/papers", {"title": "T", "authors": [{"name": "ChatGPT"}]}),
        422,
        "papers.ai_author_forbidden",
    )
    assert bad["details"]["name"] == "ChatGPT"
    err(
        api.post(f"/api/workspaces/{ws_id}/papers", {"title": "T", "paper_language": "fr"}),
        422,
        "papers.language_unsupported",
    )
    err(
        api.post(f"/api/workspaces/{ws_id}/papers", {"title": "T", "venue": "venue/nope"}),
        404,
        "venues.not_found",
    )
    err(
        api.post(f"/api/workspaces/{ws_id}/papers", {"title": "T", "points": ["P0099"]}),
        404,
        "point.not_found",
    )
    err(
        api.post(f"/api/workspaces/{ws_id}/papers", {"title": "T", "type": "novel"}), 422, "validation_failed"
    )
    # mutations need the client header (CSRF control)
    plain = api.client.post(f"/api/workspaces/{ws_id}/papers", json={"title": "T"}, headers=api.headers)
    assert plain.status_code == 403


def test_values_lint_cite(api: Any, ws_id: str, ow: Any) -> None:
    paper = _create(api, ws_id)
    folder = Path(ow.workspace.root) / paper["dir"]
    (folder / "sections" / "introduction.tex").write_text(
        "\\section{Introduction}\nWe reach 93.2\\% [@nobody2020x] and \\cite{raw}.\n", encoding="utf-8"
    )
    values = api.post(f"/api/workspaces/{ws_id}/papers/W0001/values", {}).json()
    assert values["file"] == f"{paper['dir']}/orange-values.tex" and values["values"] == []
    lint = api.post(f"/api/workspaces/{ws_id}/papers/W0001/lint-numbers", {}).json()
    assert not lint["ok"] and [(f["number"], f["line"], f["file"]) for f in lint["findings"]] == [
        ("93.2", 2, f"{paper['dir']}/sections/introduction.tex")
    ]
    cite = api.post(f"/api/workspaces/{ws_id}/papers/W0001/cite-check", {}).json()
    assert not cite["ok"] and cite["bib"] == f"{paper['dir']}/library.bib" and cite["todos"] == 5
    assert {f["code"] for f in cite["findings"] if f["severity"] == "error"} == {
        "unknown_citekey",
        "raw_cite_command",
    }
    gates = {g["gate"] for g in api.get(f"/api/workspaces/{ws_id}/papers/W0001/gates").json()["items"]}
    assert {"authors", "lint_numbers", "citations", "todos", "build"} <= gates


def test_marks(api: Any, err: Any, ws_id: str, ow: Any) -> None:
    paper = _create(api, ws_id)
    scaffold = err(
        api.post(f"/api/workspaces/{ws_id}/papers/W0001/mark", {"action": "confirm_outline"}),
        409,
        "papers.invalid_transition",
    )
    assert scaffold["details"]["reason"] == "no_outline"  # the untouched scaffold is no outline
    (Path(ow.workspace.root) / paper["dir"] / "outline.md").write_text("# Outline\n- one\n", encoding="utf-8")
    failing = err(
        api.post(f"/api/workspaces/{ws_id}/papers/W0001/mark", {"action": "mark_submittable"}),
        409,
        "papers.invalid_transition",
    )
    assert failing["details"]["reason"] == "gates_failed" and {
        g["gate"] for g in failing["details"]["failing"]
    } >= {"authors", "build"}
    done = api.post(f"/api/workspaces/{ws_id}/papers/W0001/mark", {"action": "confirm_outline"}).json()
    assert done["status"] == "outline_confirmed"
    stale = err(
        api.post(f"/api/workspaces/{ws_id}/papers/W0001/mark", {"action": "archive", "revision": 0}),
        409,
        "conflict",
    )
    assert stale["details"]["expected_revision"] == 0
    assert (
        api.post(
            f"/api/workspaces/{ws_id}/papers/W0001/mark", {"action": "cancel", "reason": "later"}
        ).json()["status"]
        == "cancelled"
    )
    err(api.post(f"/api/workspaces/{ws_id}/papers/W0001/build", {}), 409, "papers.invalid_transition")
    err(
        api.post(f"/api/workspaces/{ws_id}/papers/W0001/mark", {"action": "write_section"}),
        409,
        "papers.invalid_transition",
    )
    err(api.get(f"/api/workspaces/{ws_id}/papers/W0001/pdf"), 404, "papers.not_found")


def test_build_refused_before_tex(api: Any, ws_id: str, ow: Any) -> None:
    paper = _create(api, ws_id)
    folder = Path(ow.workspace.root) / paper["dir"]
    (folder / "sections" / "method.tex").write_text(
        "\\section{Method}\n\\input{/etc/passwd}\n", encoding="utf-8"
    )
    result = api.post(
        f"/api/workspaces/{ws_id}/papers/W0001/build", {"engine": "auto", "timeout_s": 60}
    ).json()
    assert not result["ok"] and result["stage"] == "sanitize"
    assert (
        result["errors"][0]["code"] == "unsafe_path"
        and result["errors"][0]["file"] == f"{paper['dir']}/sections/method.tex"
    )
    assert (
        api.post(f"/api/workspaces/{ws_id}/papers/W0001/build", {"timeout_s": 5}).status_code == 422
    )  # below 10 s


def test_no_tex_engine(api: Any, err: Any, ws_id: str, monkeypatch: pytest.MonkeyPatch) -> None:
    import orange_core.papers.engine as engine_mod
    import orange_core.papers.service as service_mod

    monkeypatch.setattr(engine_mod, "_EXTRA_BIN_DIRS", ())
    real = engine_mod.discover_engine
    monkeypatch.setattr(
        service_mod, "discover_engine", lambda *a, **k: real(*a, which=lambda name: None, **k)
    )
    _create(api, ws_id)
    body = err(api.post(f"/api/workspaces/{ws_id}/papers/W0001/build", {}), 424, "papers.tex_not_found")
    assert body["details"]["tried"] == "texlive, docker, tectonic"


@pytest.mark.skipif(not HAS_TEX, reason="TeX Live (latexmk + pdflatex) is not installed")
def test_build_and_download(api: Any, ws_id: str, ow: Any) -> None:
    paper = _create(api, ws_id, authors=[{"name": "Ada Lovelace"}])
    (Path(ow.workspace.root) / paper["dir"] / "outline.md").write_text("# Outline\n- one\n", encoding="utf-8")
    api.post(f"/api/workspaces/{ws_id}/papers/W0001/mark", {"action": "confirm_outline"})
    result = api.post(f"/api/workspaces/{ws_id}/papers/W0001/build", {"timeout_s": 120}).json()
    assert result["ok"], result["errors"]
    assert result["pdf"] == f"{paper['dir']}/build/main.pdf" and result["engine"]["kind"] == "texlive"
    shown = api.get(f"/api/workspaces/{ws_id}/papers/W0001").json()
    assert shown["status"] == "built" and shown["last_build"]["ok"] and shown["files"]["build/main.pdf"]
    pdf = api.get(f"/api/workspaces/{ws_id}/papers/W0001/pdf")
    assert (
        pdf.status_code == 200
        and pdf.headers["content-type"] == "application/pdf"
        and pdf.content.startswith(b"%PDF")
    )
