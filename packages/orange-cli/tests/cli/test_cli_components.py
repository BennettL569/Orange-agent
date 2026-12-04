"""``orange component list|status|install|cancel|remove`` and ``orange model list``'s local models against
a respx-mocked server (en and zh-CN)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from orange_cli import sdk
from orange_cli.commands import components as components_cmd
from orange_cli.testing import FakeServer, run_cli
from orange_core.i18n import t

LOCALES = ["en", "zh-CN"]


def view(cid: str, state: str = "not_installed", **extra: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": cid,
        "kind": "docker" if cid in ("grobid", "texlive") else "uv",
        "provides": {
            "qwen3-embedding": ["embedder"],
            "qwen3-reranker": ["reranker"],
            "mineru": ["pdf_parser"],
            "grobid": ["pdf_metadata"],
            "texlive": ["tex"],
        }[cid],
        "version": {"mineru": "4.2.3", "grobid": "0.9.1", "texlive": "TL2025"}.get(cid, "0.6B"),
        "state": state,
        "license": "LicenseRef-MinerU-Open-Source-License" if cid == "mineru" else "Apache-2.0",
        "license_url": "https://example.org/licence",
        "license_review": cid == "mineru",
        "homepage": "https://example.org",
        "approx_download_mb": {"mineru": 2100, "grobid": 500}.get(cid, 2300),
        "model_ids": ["local:qwen3-embedding-0.6b"] if cid == "qwen3-embedding" else [],
        "requirements": ["torch==2.15.0"] if cid.startswith("qwen3") else [],
        "image": None,
        "download_sources": {"packages": "https://pypi.org/simple", "models": "https://huggingface.co"},
        "path": f"/home/u/.orange/runtime/components/{cid}",
        "installed_at": None,
        "installed_version": None,
        "disk_bytes": None,
        "isolation": "sandbox" if cid not in ("grobid", "texlive") else None,
        "unavailable_reason": None,
        "progress": None,
        "error": None,
        "log_path": None,
        "log_tail": [],
        "record": None,
    }
    base.update(extra)
    return base


ALL = ["qwen3-embedding", "qwen3-reranker", "mineru", "grobid", "texlive"]


@pytest.fixture(autouse=True)
def _no_spawn(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sdk, "spawn_server", lambda home: pytest.fail("the CLI must not spawn a server here"))
    monkeypatch.delenv("ORANGE_LOCALE", raising=False)
    monkeypatch.setattr(components_cmd, "POLL_SECONDS", 0.0)


@pytest.fixture
def server(orange_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeServer]:
    monkeypatch.chdir(tmp_path)
    with FakeServer(orange_home) as fake:
        yield fake


def body(route: Any, index: int = -1) -> Any:
    return json.loads(route.calls[index].request.content)


@pytest.mark.parametrize("lang", LOCALES)
def test_list(server: FakeServer, lang: str) -> None:
    items = [view(c) for c in ALL]
    items[0] = view("qwen3-embedding", "installed", installed_version="0.6B")
    items[3] = view("grobid", "unavailable", unavailable_reason="docker")
    server.json("GET", "/components", {"items": items})
    result = run_cli(["component", "list", "--lang", lang], env={"COLUMNS": "240"})
    assert result.exit_code == 0, result.output
    out = result.output
    for cid in ALL:
        assert cid in out
    assert t("components.state.installed", lang) in out
    assert t("components.unavailable.docker", lang) in out
    assert t("components.provides.pdf_parser", lang) in out
    assert "LicenseRef-MinerU-Open-Source-License *" in out  # needs an explicit acceptance
    assert t("cli.component.license_note", lang) in out
    json_out = run_cli(["component", "list", "--json"])
    assert json.loads(json_out.output)["items"][0]["id"] == "qwen3-embedding"


@pytest.mark.parametrize("lang", LOCALES)
def test_status_detail_with_failure(server: FakeServer, lang: str) -> None:
    error = {
        "code": "components.install_failed",
        "message": "step packages failed with exit code 2",
        "details": {"component": "mineru", "step": "packages", "exit_code": 2, "log": "/x/install.log"},
    }
    server.json(
        "GET",
        "/components/mineru",
        view(
            "mineru",
            "failed",
            error=error,
            log_tail=["Resolved 120 packages", "error: hash mismatch"],
            log_path="/x/install.log",
        ),
    )
    result = run_cli(["component", "status", "mineru", "--lang", lang])
    assert result.exit_code == 0, result.output
    out = result.output
    assert t("components.mineru.title", lang) in out
    assert t("components.state.failed", lang) in out
    assert t("components.step.packages", lang) in out  # the step in the error message is localized
    assert "error: hash mismatch" in out and "/x/install.log" in out


def test_status_check(server: FakeServer) -> None:
    server.json("GET", "/components/qwen3-reranker", view("qwen3-reranker", "installed"))
    check = server.json(
        "POST",
        "/components/qwen3-reranker/check",
        {"ok": True, "component": "qwen3-reranker", "details": {"ok": True}},
    )
    result = run_cli(["component", "status", "qwen3-reranker", "--check"])
    assert result.exit_code == 0, result.output
    assert check.called and t("cli.component.check_ok", "en", id="qwen3-reranker") in result.output
    server.json(
        "POST",
        "/components/qwen3-reranker/check",
        {"ok": False, "component": "qwen3-reranker", "details": {"ok": False, "error": {"message": "boom"}}},
    )
    failed = run_cli(["component", "status", "qwen3-reranker", "--check"])
    assert failed.exit_code == 1 and "boom" in failed.output


@pytest.mark.parametrize("lang", LOCALES)
def test_install_follows_progress_until_installed(server: FakeServer, lang: str) -> None:
    progress = {"step": "packages", "index": 2, "total": 6, "started_at": "2026-12-04T08:00:00Z"}
    server.route("GET", "/components/qwen3-embedding").mock(
        side_effect=[
            httpx.Response(200, json=view("qwen3-embedding")),
            httpx.Response(200, json=view("qwen3-embedding", "installing", progress=progress)),
            httpx.Response(
                200,
                json=view(
                    "qwen3-embedding", "installing", progress={**progress, "step": "models", "index": 3}
                ),
            ),
            httpx.Response(200, json=view("qwen3-embedding", "installed")),
        ]
    )
    install = server.json(
        "POST",
        "/components/qwen3-embedding/install",
        view("qwen3-embedding", "installing", progress=progress),
        status=202,
    )
    result = run_cli(["component", "install", "qwen3-embedding", "--yes", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert body(install) == {"accept_license": False}
    out = result.output
    assert t("components.step.packages", lang) in out and t("components.step.models", lang) in out
    assert "3/6" in out and "4/6" in out
    assert t("cli.component.next.qwen3_embedding", lang) in out
    assert "orange model set embedder local:qwen3-embedding-0.6b" in out


def test_install_failure_exits_1_with_the_error(server: FakeServer) -> None:
    error = {
        "code": "components.model_hash_mismatch",
        "message": "mismatch",
        "details": {
            "component": "qwen3-reranker",
            "file": "model.safetensors",
            "expected": "aa",
            "got": "bb",
        },
    }
    server.route("GET", "/components/qwen3-reranker").mock(
        side_effect=[
            httpx.Response(200, json=view("qwen3-reranker")),
            httpx.Response(200, json=view("qwen3-reranker", "failed", error=error, log_tail=["checking"])),
        ]
    )
    server.json(
        "POST", "/components/qwen3-reranker/install", view("qwen3-reranker", "installing"), status=202
    )
    result = run_cli(["component", "install", "qwen3-reranker", "--yes"])
    assert result.exit_code == 1
    assert t("errors.components.model_hash_mismatch", "en", **error["details"]) in result.output


def test_licence_needs_acceptance(server: FakeServer, monkeypatch: pytest.MonkeyPatch) -> None:
    server.json("GET", "/components/mineru", view("mineru"))
    refused = server.error(
        "POST",
        "/components/mineru/install",
        "components.license_not_accepted",
        422,
        component="mineru",
        license="LicenseRef-MinerU-Open-Source-License",
        license_url="https://example.org/licence",
    )
    # not interactive, no flag: the server's refusal (no prompt)
    result = run_cli(["component", "install", "mineru", "--json"])
    assert result.exit_code == 1 and refused.called
    assert "components.license_not_accepted" in result.output
    # interactive: the licence question; "no" aborts before anything is sent
    monkeypatch.setattr(components_cmd, "is_interactive", lambda: True)
    calls = len(refused.calls)
    declined = run_cli(["component", "install", "mineru"], input="n\n")
    assert declined.exit_code == 1 and len(refused.calls) == calls
    assert "LicenseRef-MinerU-Open-Source-License" in declined.output


def test_licence_accepted_by_flag_or_prompt(server: FakeServer, monkeypatch: pytest.MonkeyPatch) -> None:
    server.route("GET", "/components/mineru").mock(
        side_effect=[
            httpx.Response(200, json=view("mineru")),
            httpx.Response(200, json=view("mineru", "installed")),
        ]
        * 2
    )
    install = server.json("POST", "/components/mineru/install", view("mineru", "installing"), status=202)
    result = run_cli(["component", "install", "mineru", "--accept-license", "--yes"])
    assert result.exit_code == 0, result.output
    assert body(install) == {"accept_license": True}
    assert t("cli.component.next.mineru", "en") in result.output
    monkeypatch.setattr(components_cmd, "is_interactive", lambda: True)
    prompted = run_cli(["component", "install", "mineru"], input="y\n")
    assert prompted.exit_code == 0, prompted.output
    assert body(install) == {"accept_license": True}


def test_install_no_follow_and_already_installed(server: FakeServer) -> None:
    server.route("GET", "/components/texlive").mock(
        side_effect=[
            httpx.Response(200, json=view("texlive")),
            httpx.Response(200, json=view("texlive", "installed")),
        ]
    )
    server.json("POST", "/components/texlive/install", view("texlive", "installing"), status=202)
    started = run_cli(["component", "install", "texlive", "--yes", "--no-follow"])
    assert started.exit_code == 0 and t("cli.component.started", "en", id="texlive") in started.output
    again = run_cli(["component", "install", "texlive"])
    assert again.exit_code == 0 and t("cli.component.already_installed", "en", id="texlive") in again.output


@pytest.mark.parametrize("lang", LOCALES)
@pytest.mark.parametrize(
    ("cid", "note"),
    [
        ("qwen3-embedding", "cli.component.privacy_note"),
        ("grobid", "cli.component.privacy_note_grobid"),  # Docker does not cut its network: say so
        ("texlive", "cli.component.privacy_note_texlive"),
    ],
)
def test_install_plan_states_what_runs_offline(server: FakeServer, lang: str, cid: str, note: str) -> None:
    server.json("GET", f"/components/{cid}", view(cid))
    server.json("POST", f"/components/{cid}/install", view(cid, "installing"), status=202)
    result = run_cli(["component", "install", cid, "--yes", "--no-follow", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert t(note, lang) in result.output
    others = {"cli.component.privacy_note", "cli.component.privacy_note_grobid", "cli.component.privacy_note_texlive"}
    assert not [k for k in others - {note} if t(k, lang) in result.output]


def test_ctrl_c_cancels_on_the_server(server: FakeServer, monkeypatch: pytest.MonkeyPatch) -> None:
    server.json(
        "GET",
        "/components/grobid",
        view("grobid", "installing", progress={"step": "pull", "index": 1, "total": 4}),
    )
    cancel = server.json("POST", "/components/grobid/cancel", view("grobid", "failed"))

    def interrupt(_seconds: float) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(components_cmd.time, "sleep", interrupt)
    result = run_cli(["component", "install", "grobid", "--yes"])
    assert result.exit_code == 130
    assert cancel.called


@pytest.mark.parametrize("lang", LOCALES)
def test_remove(server: FakeServer, lang: str) -> None:
    server.json("GET", "/components/qwen3-embedding", view("qwen3-embedding", "installed"))
    delete = server.json("DELETE", "/components/qwen3-embedding", None, status=204)
    result = run_cli(["component", "remove", "qwen3-embedding", "--yes", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert delete.called and t("cli.component.removed", lang, id="qwen3-embedding") in result.output
    server.json("GET", "/components/texlive", view("texlive"))
    absent = run_cli(["component", "remove", "texlive", "--lang", lang])
    assert absent.exit_code == 0 and t("cli.component.not_installed", lang, id="texlive") in absent.output


def test_remove_needs_confirmation_in_json_mode(server: FakeServer) -> None:
    server.json("GET", "/components/qwen3-embedding", view("qwen3-embedding", "installed"))
    delete = server.json("DELETE", "/components/qwen3-embedding", None, status=204)
    result = run_cli(["component", "remove", "qwen3-embedding", "--json"])
    assert result.exit_code == 1 and not delete.called


@pytest.mark.parametrize("lang", LOCALES)
def test_model_list_shows_local_models(server: FakeServer, lang: str) -> None:
    items = [
        {
            "id": "local:qwen3-embedding-0.6b",
            "provider": "local",
            "name": "qwen3-embedding-0.6b",
            "family": "qwen3",
            "protocol": None,
            "context_window": None,
            "component": "qwen3-embedding",
            "installed": True,
            "type": "embedding",
        },
        {
            "id": "local:qwen3-reranker-0.6b",
            "provider": "local",
            "name": "qwen3-reranker-0.6b",
            "family": "qwen3",
            "protocol": None,
            "context_window": None,
            "component": "qwen3-reranker",
            "installed": False,
            "type": "reranking",
        },
    ]
    server.json("GET", "/models", {"items": items, "total": 2})
    result = run_cli(["model", "list", "--lang", lang])
    assert result.exit_code == 0, result.output
    out = result.output
    assert "local:qwen3-embedding-0.6b" in out
    assert t("cli.model.local_installed", lang) in out
    assert t("cli.model.local_missing", lang, component="qwen3-reranker") in out
    assert t("cli.model.local_hint", lang) in out


def test_help_is_localized() -> None:
    for lang in LOCALES:
        result = run_cli(["--lang", lang, "component", "--help"])
        assert result.exit_code == 0
        assert t("cli.help.component.install", lang) in result.output
