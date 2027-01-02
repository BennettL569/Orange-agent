"""Paper projects over the REST API: create / list / show, values, lint-numbers, cite-check, build,
gates and status marks (docs/dev/WRITING.md §8)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest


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


def test_format_settings(api: Any, err: Any, ws_id: str, ow: Any) -> None:
    import shutil

    from orange_core.paths import home_paths
    from orange_core.resources import content_root

    base = f"/api/workspaces/{ws_id}"
    folder = home_paths(create=True).root / "templates" / "my-conf"
    shutil.copytree(content_root() / "templates" / "article-en", folder)
    spec = (folder / "template.toml").read_text("utf-8").replace('id = "article-en"', 'id = "my-conf"')
    (folder / "template.toml").write_text(spec, encoding="utf-8")

    paper = _create(api, ws_id)
    assert paper["page_limit"] == {"pages": None, "counts": None, "own": False} and paper["format"] is None
    url = f"{base}/papers/W0001/format"
    sent = {"venue": "venue/iclr", "page_limit": 10, "toml_sha256": paper["toml_file_sha256"]}
    body = api.put(url, sent).json()
    assert (body["venue"], body["template"]) == ("venue/iclr", "article-en")  # a missing key stays
    assert body["page_limit"] == {"pages": 10, "counts": "main_text", "own": True}
    assert body["toml"]["format"] == {"page_limit": 10, "page_limit_counts": "main_text"}
    err(api.put(url, sent), 409, "conflict")
    err(api.put(url, {"template": "gone"}), 404, "papers.template_not_found")
    err(api.put(url, {"venue": "venue/nope"}), 404, "venues.not_found")
    for bad in ({"page_limit": 0}, {"page_limit": 1001}, {"page_limit_counts": "words"}):
        err(api.put(url, bad), 422, "validation_failed")
    err(api.put(f"{base}/papers/W0042/format", {"page_limit": 3}), 404, "papers.not_found")
    body = api.put(url, {"page_limit": None}).json()  # null removes it: the profile's limit applies
    assert body["page_limit"] == {"pages": 9, "counts": "main_text", "own": False} and "format" not in {
        k for k, v in body["toml"].items() if v
    }

    # the author names: as the venue asks, then printed all the same, which the user has to accept
    assert (body["author_names"]["setting"], body["author_names"]["case"]) == ("auto", "omitted_venue")
    err(api.put(url, {"names": "hide"}), 422, "validation_failed")
    body = api.put(url, {"names": "print"}).json()
    assert body["toml"]["format"] == {"names": "print"} and body["author_names"]["case"] == "printed_blind"
    gates = [g["gate"] for g in api.get(f"{base}/papers/W0001/gates").json()["items"]]
    assert "names_printed" in gates
    accept = {"gate": "names_printed", "reason": "the final version"}
    err(api.post(f"{url}/accept", accept | {"revision": body["revision"] - 1}), 409, "conflict")
    for bad in ({"gate": "authors"}, {"reason": ""}):
        err(api.post(f"{url}/accept", accept | bad), 422, "validation_failed")
    accepted = api.post(f"{url}/accept", accept | {"revision": body["revision"]}).json()
    assert accepted["author_names"]["accepted"] and accepted["format_accepted"]["names_printed"]["reason"] == "the final version"
    assert err(api.post(f"{url}/accept", accept), 409, "papers.format_nothing_to_accept")["details"]["reason"] == "not_open"
    body = api.put(url, {"names": None}).json()
    assert body["author_names"]["case"] == "omitted_venue" and not body["toml"].get("format")

    # whose official template it is
    plain = api.get(f"{base}/papers:templates").json()["items"]
    assert all("official" not in t and t["venues"] == [] for t in plain)
    err(api.patch(f"{base}/papers:templates/article-en", {"venues": ["venue/iclr"]}), 404, "papers.template_not_found")
    assert api.patch(f"{base}/papers:templates/my-conf", {"venues": ["venue/iclr"]}).json()["venues"] == ["venue/iclr"]
    listed = api.get(f"{base}/papers:templates?venue=venue/iclr&language=en").json()["items"]
    assert (listed[0]["id"], [t["official"] for t in listed].count(True)) == ("my-conf", 1) and listed[0]["official"]
    chinese = api.get(f"{base}/papers:templates?venue=venue/iclr&language=zh-CN").json()["items"]
    assert not any(t["official"] for t in chinese)
    # a venue that nobody knows is refused and the file stays; one that lost its profile may stay
    path = folder / "template.toml"
    before = path.read_bytes()
    for unknown in ("no id", "venue/not-there"):
        err(api.patch(f"{base}/papers:templates/my-conf", {"venues": ["venue/iclr", unknown]}), 404, "venues.not_found")
    assert path.read_bytes() == before
    path.write_bytes(before.replace(b'"venue/iclr"', b'"venue/gone"'))
    assert api.patch(f"{base}/papers:templates/my-conf", {"venues": ["venue/gone", "venue/iclr"]}).json()["venues"] == ["venue/gone", "venue/iclr"]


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
    # a build that stopped says nothing about the page; before it there was nothing to say at all
    nothing = result["format"]
    assert (nothing["verdict"], nothing["state"], nothing["venue"]) == ("outdated", "not_compared", None)
    assert paper.get("format") is None and "pages" not in nothing and "issues" not in nothing
    assert api.get(f"/api/workspaces/{ws_id}/papers/W0001").json()["format"] == nothing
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


@pytest.mark.needs_tex
def test_build_and_download(api: Any, ws_id: str, ow: Any) -> None:
    paper = _create(api, ws_id, authors=[{"name": "Ada Lovelace"}])
    (Path(ow.workspace.root) / paper["dir"] / "outline.md").write_text("# Outline\n- one\n", encoding="utf-8")
    api.post(f"/api/workspaces/{ws_id}/papers/W0001/mark", {"action": "confirm_outline"})
    result = api.post(f"/api/workspaces/{ws_id}/papers/W0001/build", {"timeout_s": 120}).json()
    assert result["ok"], result["errors"]
    assert result["pdf"] == f"{paper['dir']}/build/main.pdf" and result["engine"]["kind"] == "texlive"
    shown = api.get(f"/api/workspaces/{ws_id}/papers/W0001").json()
    assert shown["status"] == "built" and shown["last_build"]["ok"] and shown["files"]["build/main.pdf"]
    view = shown["format"]
    assert view == result["format"] and view["verdict"] == "no_venue" and view["venue"] is None
    assert view["pages"]["main"] == view["pages"]["text_end"] == 1 and view["pages"]["total"] == result["pages"]
    assert view["issues"] == [] and view["unchecked"] == []
    pdf = api.get(f"/api/workspaces/{ws_id}/papers/W0001/pdf")
    assert (
        pdf.status_code == 200
        and pdf.headers["content-type"] == "application/pdf"
        and pdf.content.startswith(b"%PDF")
    )


def _fake_built_pdf(api: Any, ws_id: str, ow: Any) -> tuple[dict[str, Any], bytes]:
    """A paper with a built PDF without TeX: write ``build/main.pdf`` and record the build event with
    its SHA-256 (as the recorder does), so ``pdf_bytes`` serves exactly these bytes."""
    import hashlib

    from orange_core.events import Actor, NewEvent

    paper = _create(api, ws_id)
    data = b"%PDF-1.4\n% fake built bytes for the preview test\n%%EOF\n"
    build = Path(ow.workspace.root) / paper["dir"] / "build"
    build.mkdir(exist_ok=True)
    (build / "main.pdf").write_bytes(data)
    ow.workspace.commit(
        NewEvent(
            type="paper.built",
            actor=Actor.user(),
            subject=paper["id"],
            data={"ok": True, "stage": "compile", "pdf_sha256": hashlib.sha256(data).hexdigest(), "pages": 1},
        )
    )
    return paper, data


def test_pdf_attachment_and_inline(api: Any, ws_id: str, ow: Any, client: Any) -> None:
    from orange_server.security import CONTENT_SECURITY_POLICY

    paper, data = _fake_built_pdf(api, ws_id, ow)
    url = f"/api/workspaces/{ws_id}/papers/{paper['id']}/pdf"
    # default: a download, framed by nobody (the middleware's DENY)
    attach = api.get(url)
    assert attach.status_code == 200 and attach.content == data
    assert attach.headers["content-type"] == "application/pdf"
    assert attach.headers["content-disposition"] == f'attachment; filename="{paper["id"]}.pdf"'
    assert attach.headers["x-frame-options"] == "DENY"
    assert "content-security-policy" not in attach.headers
    # inline: the browser's own viewer in a same-origin iframe; other query params (v) are ignored
    inline = api.get(url, params={"inline": "true", "v": "abc123"})
    assert inline.status_code == 200 and inline.content == data
    assert inline.headers["content-type"] == "application/pdf"
    assert inline.headers["content-disposition"] == f'inline; filename="{paper["id"]}.pdf"'
    assert inline.headers["x-content-type-options"] == "nosniff"
    assert inline.headers["x-frame-options"] == "SAMEORIGIN"
    assert inline.headers["content-security-policy"] == "frame-ancestors 'self'"
    assert inline.headers["cache-control"] == "no-store"
    csp = inline.headers["content-security-policy"]
    assert (
        "sandbox" not in csp
        and "default-src" not in csp
        and "object-src" not in csp
        and "plugin-types" not in csp
    )
    # inline=false is the download again
    assert api.get(url, params={"inline": "false"}).headers["content-disposition"].startswith("attachment")
    # the app's HTML CSP is byte-identical (the preview did not weaken it)
    page = client.get("/")
    assert page.headers["content-security-policy"] == CONTENT_SECURITY_POLICY
    assert (
        "frame-ancestors 'none'" in CONTENT_SECURITY_POLICY and "object-src 'none'" in CONTENT_SECURITY_POLICY
    )


def test_read_only_paper_operations_are_refused(
    api: Any, err: Any, ws_id: str, ow: Any
) -> None:
    paper = _create(api, ws_id)
    pid = paper["id"]
    point_id = ow.points.add_user_point("Test point").id
    ow.workspace.read_only = True
    ow.workspace.events.read_only = True
    err(api.post(f"/api/workspaces/{ws_id}/papers/{pid}/values"), 423, "workspace.read_only")
    err(api.post(f"/api/workspaces/{ws_id}/papers/{pid}/build"), 423, "workspace.read_only")
    err(api.post(f"/api/workspaces/{ws_id}/papers:pack", {"points": [point_id]}), 423, "workspace.read_only")
    cc = api.post(f"/api/workspaces/{ws_id}/papers/{pid}/cite-check")
    assert cc.status_code == 200, cc.text
    assert cc.json()["bib_written"] is False


def test_get_and_list_papers_reflect_hand_edited_paper_toml(api: Any, ws_id: str, ow: Any) -> None:
    """GET /papers/{id} and GET /papers return current paper.toml settings without recording an
    event; one broken paper.toml does not fail the list."""
    p1 = _create(api, ws_id, title="Original", venue="venue/neurips", authors=[{"name": "Ada Lovelace"}])
    p2 = _create(api, ws_id, title="Broken later", venue="venue/iclr", authors=[{"name": "Grace Hopper"}])
    events_before = len(ow.workspace.events.read_all())

    toml1 = Path(ow.workspace.root) / p1["dir"] / "paper.toml"
    toml1.write_text(
        toml1.read_text(encoding="utf-8")
        .replace('venue = "venue/neurips"', 'venue = "venue/iclr"')
        .replace('title = "Original"', 'title = "Edited"'),
        encoding="utf-8",
    )
    (Path(ow.workspace.root) / p2["dir"] / "paper.toml").write_text("bad = [toml", encoding="utf-8")

    detail = api.get(f"/api/workspaces/{ws_id}/papers/{p1['id']}").json()
    assert detail["venue"] == "venue/iclr" and detail["toml"]["venue"] == "venue/iclr"
    assert detail["title"] == "Edited"
    assert detail["revision"] == p1["revision"]

    listed = {p["id"]: p for p in api.get(f"/api/workspaces/{ws_id}/papers").json()["items"]}
    assert listed[p1["id"]]["venue"] == "venue/iclr" and listed[p1["id"]]["title"] == "Edited"
    assert listed[p2["id"]]["venue"] == "venue/iclr" and listed[p2["id"]]["title"] == "Broken later"
    assert len(ow.workspace.events.read_all()) == events_before
