"""model / provider / api / kb / skill / budget against a respx-mocked server, in en and zh-CN."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from orange_cli import sdk
from orange_cli.testing import FakeServer, make_workspace, run_cli
from orange_core.i18n import t

LOCALES = ["en", "zh-CN"]
SECRET = "sk-test-SECRET-value-123456"


@pytest.fixture(autouse=True)
def _no_spawn(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sdk, "spawn_server", lambda home: pytest.fail("the CLI must not spawn a server here"))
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


@pytest.fixture
def bare_server(orange_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeServer]:
    """A server while the current directory is not inside a workspace."""
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    monkeypatch.chdir(outside)
    with FakeServer(orange_home) as fake:
        yield fake


def body(route: Any, index: int = -1) -> Any:
    return json.loads(route.calls[index].request.content)


# ============================================================================================
# models
# ============================================================================================

MODELS = [
    {
        "id": "deepseek:deepseek-v3.2",
        "provider": "deepseek",
        "name": "DeepSeek V3.2",
        "family": "deepseek",
        "protocol": "openai-chat",
        "context_window": 128000,
    },
    {
        "id": "openai:gpt-5.1-2025-11-13",
        "provider": "openai",
        "name": "GPT-5.1",
        "family": "gpt",
        "protocol": "openai-responses",
        "context_window": 400000,
    },
]


@pytest.mark.parametrize("lang", LOCALES)
def test_model_list(bare_server: FakeServer, lang: str) -> None:
    route = bare_server.json("GET", "/models", {"items": MODELS})
    result = run_cli(["model", "list", "--provider", "deepseek", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert route.calls.last.request.url.params["provider"] == "deepseek"
    assert "deepseek:deepseek-v3.2" in result.output and "gpt-5.1" not in result.output
    assert "128,000" in result.output
    assert t("models.protocol.openai-chat", lang) in result.output
    assert t("cli.model.count", lang, count=1) in result.output


@pytest.mark.parametrize("lang", LOCALES)
def test_model_set_project_scope(server: FakeServer, lang: str) -> None:
    route = server.json(
        "PUT",
        "/models/routing",
        {
            "roles": [
                {"role": "explorer", "model": "deepseek:deepseek-v3.2", "source": "project", "fallbacks": []}
            ]
        },
    )
    result = run_cli(["model", "set", "explorer", "deepseek:deepseek-v3.2", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert body(route) == {
        "scope": "project",
        "workspace": server.ws,
        "roles": {"explorer": "deepseek:deepseek-v3.2"},
    }
    assert (
        t(
            "cli.model.set_done",
            lang,
            role=t("models.role.explorer.name", lang),
            model="deepseek:deepseek-v3.2",
            scope=t("cli.scope.project", lang),
        )
        in result.output
    )


def test_model_set_app_scope_and_outside_workspace(bare_server: FakeServer) -> None:
    route = bare_server.json("PUT", "/models/routing", {"roles": []})
    result = run_cli(["model", "set", "judge", "openai:gpt-5.1-2025-11-13"])
    assert result.exit_code == 0, result.output
    assert body(route) == {"scope": "app", "roles": {"judge": "openai:gpt-5.1-2025-11-13"}}
    assert t("cli.model.app_scope_note", "en") in result.output


def test_model_set_rejects_bad_reference(bare_server: FakeServer) -> None:
    result = run_cli(["model", "set", "judge", "gpt-5", "--lang", "zh-CN"])
    assert result.exit_code == 1
    assert t("errors.cli.model.bad_ref", "zh-CN", model="gpt-5") in result.output


@pytest.mark.parametrize("lang", LOCALES)
def test_model_routing(server: FakeServer, lang: str) -> None:
    route = server.json(
        "GET",
        "/models/routing",
        {
            "roles": [
                {
                    "role": "explorer",
                    "model": "deepseek:deepseek-v3.2",
                    "source": "project",
                    "fallbacks": ["openai:gpt-5.1"],
                },
                {"role": "judge", "model": None, "source": "unset", "fallbacks": []},
            ],
            "providers": [],
        },
    )
    result = run_cli(["model", "routing", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert route.calls.last.request.url.params["workspace"] == server.ws
    out = result.output
    assert t("models.role.explorer.name", lang) in out and t("models.role.judge.name", lang) in out
    assert t("models.source.project", lang) in out and t("models.source.unset", lang) in out
    assert "openai:gpt-5.1" in out


PANEL = ["deepseek:deepseek-v4-pro", "moonshot:kimi-k3", "dashscope:qwen4-max"]


def _panel_routing(members: list[str], source: str = "project") -> dict[str, Any]:
    return {
        "roles": [
            {
                "role": "judge",
                "model": members[0] if members else None,
                "source": source if members else "unset",
                "fallbacks": members[1:],
                "from_panel": bool(members),
                "panel": {"app": None, "project": members if source == "project" else None},
                "warnings": [],
            }
        ],
        "providers": [],
    }


@pytest.mark.parametrize("lang", LOCALES)
def test_model_panel_project_scope(server: FakeServer, lang: str) -> None:
    route = server.json("PUT", "/models/routing", _panel_routing(PANEL))
    result = run_cli(["model", "panel", "judge", *PANEL, "--lang", lang])
    assert result.exit_code == 0, result.output
    assert body(route) == {
        "scope": "project",
        "workspace": server.ws,
        "roles": {},
        "panels": {"judge": PANEL},
    }
    assert (
        t(
            "cli.model.panel_done",
            lang,
            role=t("models.role.judge.name", lang),
            scope=t("cli.scope.project", lang),
        )
        in result.output
    )
    assert PANEL[0] in result.output and PANEL[2] in result.output


def test_model_panel_without_name_defaults_to_judge(bare_server: FakeServer) -> None:
    route = bare_server.json("PUT", "/models/routing", _panel_routing(PANEL, source="app"))
    result = run_cli(["model", "panel", *PANEL])
    assert result.exit_code == 0, result.output
    assert body(route) == {"scope": "app", "roles": {}, "panels": {"judge": PANEL}}
    assert t("cli.model.app_scope_note", "en") in result.output


def test_model_panel_clear(server: FakeServer) -> None:
    route = server.json("PUT", "/models/routing", _panel_routing([]))
    result = run_cli(["model", "panel", "judge", "--clear"])
    assert result.exit_code == 0, result.output
    assert body(route) == {"scope": "project", "workspace": server.ws, "roles": {}, "panels": {"judge": None}}
    assert (
        t(
            "cli.model.panel_cleared",
            "en",
            role=t("models.role.judge.name", "en"),
            scope=t("cli.scope.project", "en"),
        )
        in result.output
    )


def test_model_panel_clear_with_models_is_usage_error(bare_server: FakeServer) -> None:
    result = run_cli(["model", "panel", "judge", PANEL[0], "--clear"])
    assert result.exit_code == 2
    assert t("errors.cli.model.panel_clear_with_models", "en") in result.output


def test_model_panel_nothing_is_usage_error(bare_server: FakeServer) -> None:
    result = run_cli(["model", "panel", "judge"])
    assert result.exit_code == 2
    assert t("errors.cli.model.panel_nothing", "en") in result.output


def test_model_panel_rejects_bad_reference(bare_server: FakeServer) -> None:
    result = run_cli(["model", "panel", "judge", "gpt-5", PANEL[1], PANEL[2]])
    assert result.exit_code == 1
    assert t("errors.cli.model.bad_ref", "en", model="gpt-5") in result.output


@pytest.mark.parametrize("lang", LOCALES)
def test_model_panel_non_panel_role_renders_server_error(bare_server: FakeServer, lang: str) -> None:
    bare_server.error("PUT", "/models/routing", "models.not_panel", 422, "writer is not a panel", role="writer")
    result = run_cli(["model", "panel", "writer", "a:b", "c:d", "e:f", "--lang", lang])
    assert result.exit_code == 1
    assert t("errors.models.not_panel", lang, role="writer") in result.output


@pytest.mark.parametrize("lang", LOCALES)
def test_model_fallbacks_set_and_clear(server: FakeServer, lang: str) -> None:
    route = server.json("PUT", "/models/routing", {"roles": [], "providers": []})
    result = run_cli(["model", "fallbacks", "explorer", PANEL[0], PANEL[1], "--lang", lang])
    assert result.exit_code == 0, result.output
    assert body(route) == {
        "scope": "project",
        "workspace": server.ws,
        "roles": {},
        "fallbacks": {"explorer": [PANEL[0], PANEL[1]]},
    }
    assert (
        t(
            "cli.model.fallbacks_done",
            lang,
            role=t("models.role.explorer.name", lang),
            models=f"{PANEL[0]}, {PANEL[1]}",
            scope=t("cli.scope.project", lang),
        )
        in result.output
    )

    cleared = server.json("PUT", "/models/routing", {"roles": [], "providers": []})
    result = run_cli(["model", "fallbacks", "explorer", "--clear", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert body(cleared) == {
        "scope": "project",
        "workspace": server.ws,
        "roles": {},
        "fallbacks": {"explorer": None},
    }
    assert (
        t(
            "cli.model.fallbacks_cleared",
            lang,
            role=t("models.role.explorer.name", lang),
            scope=t("cli.scope.project", lang),
        )
        in result.output
    )


def test_model_fallbacks_nothing_is_usage_error(bare_server: FakeServer) -> None:
    result = run_cli(["model", "fallbacks", "explorer"])
    assert result.exit_code == 2
    assert t("errors.cli.model.fallbacks_nothing", "en") in result.output


def test_model_fallbacks_clear_with_models_is_usage_error(bare_server: FakeServer) -> None:
    result = run_cli(["model", "fallbacks", "explorer", PANEL[0], "--clear"])
    assert result.exit_code == 2
    assert t("errors.cli.model.fallbacks_clear_with_models", "en") in result.output


@pytest.mark.parametrize("lang", LOCALES)
def test_model_routing_prints_warnings(server: FakeServer, lang: str) -> None:
    server.json(
        "GET",
        "/models/routing",
        {
            "roles": [
                {
                    "role": "explorer",
                    "model": "deepseek:deepseek-v3.2",
                    "source": "project",
                    "fallbacks": [],
                    "warnings": [
                        {"code": "models.pin.exact", "ref": "deepseek:deepseek-v3.2", "details": {}},
                        {
                            "code": "models.pin.unpinned",
                            "ref": "deepseek:deepseek-v3.2",
                            "details": {"requested": "deepseek:deepseek-v3.2"},
                        },
                    ],
                },
                {
                    "role": "judge",
                    "model": None,
                    "source": "unset",
                    "fallbacks": [],
                    "warnings": [
                        {
                            "code": "errors.models.panel_too_small",
                            "details": {"panel": "judge", "size": 2, "min_size": 3},
                        }
                    ],
                },
            ],
            "providers": [],
        },
    )
    result = run_cli(["model", "routing", "--lang", lang])
    assert result.exit_code == 0, result.output
    out = result.output
    assert t("models.pin.unpinned", lang, requested="deepseek:deepseek-v3.2") in out
    assert t("errors.models.panel_too_small", lang, panel="judge", size=2, min_size=3) in out
    # models.pin.exact is not rendered as a note of its own
    assert f"{t('models.role.explorer.name', lang)}: {t('models.pin.exact', lang)}" not in out


@pytest.mark.parametrize("lang", LOCALES)
def test_model_routing_deduplicates_equal_warnings(server: FakeServer, lang: str) -> None:
    note = {"code": "models.pin.unknown", "ref": "relay:typo", "details": {"requested": "relay:typo"}}
    server.json(
        "GET",
        "/models/routing",
        {
            "roles": [
                {"role": "orchestrator", "model": "relay:typo", "source": "app", "fallbacks": [], "warnings": [note]},
                {"role": "explorer", "model": "relay:typo", "source": "app", "fallbacks": [], "warnings": [note]},
                {"role": "writer", "model": "relay:typo", "source": "app", "fallbacks": [], "warnings": [note]},
                {
                    "role": "reviewer",
                    "model": "relay:other",
                    "source": "app",
                    "fallbacks": [],
                    "warnings": [
                        {"code": "models.pin.unknown", "ref": "relay:other", "details": {"requested": "relay:other"}}
                    ],
                },
            ],
            "providers": [],
        },
    )
    result = run_cli(["model", "routing", "--lang", lang], env={"COLUMNS": "240"})
    assert result.exit_code == 0, result.output
    out = result.output
    same_text = t("models.pin.unknown", lang, requested="relay:typo")
    other_text = t("models.pin.unknown", lang, requested="relay:other")
    grouped_roles = ", ".join(t(f"models.role.{r}.name", lang) for r in ("orchestrator", "explorer", "writer"))
    assert out.count(same_text) == 1
    assert f"{grouped_roles}: {same_text}" in out
    assert f"{t('models.role.reviewer.name', lang)}: {other_text}" in out


def test_model_set_prints_warnings_for_the_role(bare_server: FakeServer) -> None:
    bare_server.json(
        "PUT",
        "/models/routing",
        {
            "roles": [
                {
                    "role": "explorer",
                    "model": "deepseek:deepseek-v3.2",
                    "source": "app",
                    "fallbacks": [],
                    "warnings": [
                        {
                            "code": "models.pin.resolved",
                            "details": {
                                "requested": "deepseek:deepseek-v3.2",
                                "resolved": "deepseek:deepseek-v3.2-20251201",
                            },
                        }
                    ],
                }
            ],
            "providers": [],
        },
    )
    result = run_cli(["model", "set", "explorer", "deepseek:deepseek-v3.2"])
    assert result.exit_code == 0, result.output
    assert (
        t(
            "models.pin.resolved",
            "en",
            requested="deepseek:deepseek-v3.2",
            resolved="deepseek:deepseek-v3.2-20251201",
        )
        in result.output
    )


# ============================================================================================
# providers & APIs (keys are sent once and never printed)
# ============================================================================================

PROVIDERS = [
    {
        "id": "deepseek",
        "label": None,
        "kind": "openai-compatible",
        "region": "cn",
        "key_present": True,
        "enabled": True,
        "configured": True,
        "preset": "deepseek",
    },
    {
        "id": "ollama",
        "label": "My Ollama",
        "kind": "local",
        "region": None,
        "key_present": False,
        "enabled": False,
        "configured": True,
        "preset": "ollama",
    },
]


@pytest.mark.parametrize("lang", LOCALES)
def test_provider_list(bare_server: FakeServer, lang: str) -> None:
    bare_server.json("GET", "/providers", {"items": PROVIDERS})
    result = run_cli(["provider", "list", "--lang", lang])
    assert result.exit_code == 0, result.output
    out = result.output
    assert t("models.provider.deepseek", lang) in out and "My Ollama" in out
    assert t("models.kind.openai-compatible", lang) in out
    assert t("models.region.cn", lang) in out
    assert t("models.status.key_present", lang) in out and t("models.status.key_missing", lang) in out


POLICY_PROVIDERS = [
    {
        "id": "vendor-checked",
        "label": "Vendor Checked",
        "kind": "openai-compatible",
        "region": "intl",
        "key_present": True,
        "enabled": True,
        "configured": True,
        "data_policy": {
            "basis": "vendor_policy",
            "training_use": "no",
            "retention": "30 days",
            "source_url": "https://vendor.example/policy",
            "checked_at": "2026-11-01",
        },
    },
    {
        "id": "vendor-unchecked",
        "label": "Vendor Unchecked",
        "kind": "openai-compatible",
        "region": "intl",
        "key_present": True,
        "enabled": True,
        "configured": True,
        "data_policy": {
            "basis": "vendor_policy",
            "training_use": "opt_out",
            "source_url": "https://vendor.example/terms",
            "checked_at": None,
        },
    },
    {
        "id": "local-run",
        "label": "Local Run",
        "kind": "local",
        "region": None,
        "key_present": False,
        "enabled": True,
        "configured": True,
        "local": True,
        "locality": "this_machine",
        "data_policy": {"basis": "local_inference", "training_use": "no"},
    },
    {
        "id": "local-gone",
        "label": "Local Gone",
        "kind": "local",
        "region": None,
        "key_present": False,
        "enabled": True,
        "configured": True,
        "local": False,
        "locality": "remote",
        "data_policy": {"basis": "local_inference", "training_use": "no"},
    },
    {
        "id": "no-policy",
        "label": "No Policy",
        "kind": "openai-compatible",
        "region": "intl",
        "key_present": True,
        "enabled": True,
        "configured": True,
        "data_policy": None,
    },
]


@pytest.mark.parametrize("lang", LOCALES)
def test_provider_list_training_column(bare_server: FakeServer, lang: str) -> None:
    bare_server.json("GET", "/providers", {"items": POLICY_PROVIDERS})
    result = run_cli(["provider", "list", "--lang", lang], env={"COLUMNS": "200"})
    assert result.exit_code == 0, result.output
    out = result.output
    assert t("cli.provider.col.training", lang) in out
    assert t("models.training_use.no", lang) in out
    assert t("models.training_use.opt_out", lang) in out
    assert t("models.data_policy.local_short", lang) in out  # the still-local runtime
    # no --policy: the long statement and the source lines are not printed
    assert t("models.data_policy.local_inference", lang) not in out
    assert (
        t("models.data_policy.checked", lang, date="2026-11-01", source="https://vendor.example/policy")
        not in out
    )


@pytest.mark.parametrize("lang", LOCALES)
def test_provider_list_policy_lines(bare_server: FakeServer, lang: str) -> None:
    bare_server.json("GET", "/providers", {"items": POLICY_PROVIDERS})
    result = run_cli(["provider", "list", "--policy", "--lang", lang], env={"COLUMNS": "200"})
    assert result.exit_code == 0, result.output
    out = result.output
    # vendor policy: training use; retention stated; checked date + source
    assert t("models.data_policy.retention_stated", lang) in out
    assert (
        t("models.data_policy.checked", lang, date="2026-11-01", source="https://vendor.example/policy")
        in out
    )
    # unchecked vendor: no retention, "not checked yet" with its source
    assert t("models.data_policy.unchecked", lang, source="https://vendor.example/terms") in out
    # local runtime: the long statement, never a "checked" line for it
    assert t("models.data_policy.local_inference", lang) in out
    # a provider that is no longer local has no policy line; nor does one without a policy
    assert "local-gone:" not in out and "no-policy:" not in out


@pytest.mark.parametrize("lang", LOCALES)
def test_provider_list_distinguishes_checked_unknown_and_unpaid_only(
    bare_server: FakeServer, lang: str
) -> None:
    items = [
        {
            "id": "never-checked",
            "label": "Never Checked",
            "kind": "openai-compatible",
            "region": "intl",
            "key_present": False,
            "enabled": True,
            "configured": False,
            "data_policy": {
                "basis": "vendor_policy",
                "training_use": "unknown",
                "source_url": "https://unchecked.example/terms",
                "checked_at": None,
            },
        },
        {
            "id": "checked-silent",
            "label": "Checked Silent",
            "kind": "openai-compatible",
            "region": "cn",
            "key_present": False,
            "enabled": True,
            "configured": False,
            "data_policy": {
                "basis": "vendor_policy",
                "training_use": "unknown",
                "source_url": "https://silent.example/privacy",
                "checked_at": "2026-12-27",
            },
        },
        {
            "id": "google-like",
            "label": "Google Like",
            "kind": "gemini",
            "region": "intl",
            "key_present": False,
            "enabled": True,
            "configured": False,
            "data_policy": {
                "basis": "vendor_policy",
                "training_use": "unpaid_only",
                "source_url": "https://free-only.example/terms",
                "checked_at": "2026-12-27",
            },
        },
    ]
    bare_server.json("GET", "/providers", {"items": items})
    table = run_cli(["provider", "list", "--lang", lang], env={"COLUMNS": "240"})
    assert table.exit_code == 0, table.output
    assert t("models.training_use.unknown", lang) in table.output
    assert t("models.training_use.not_stated", lang) in table.output
    assert t("models.training_use.unpaid_only", lang) in table.output

    with_policy = run_cli(["provider", "list", "--policy", "--lang", lang], env={"COLUMNS": "240"})
    assert with_policy.exit_code == 0, with_policy.output
    assert (
        f"never-checked: {t('models.training_use.unknown', lang)}; "
        f"{t('models.data_policy.unchecked', lang, source='https://unchecked.example/terms')}"
        in with_policy.output
    )
    assert (
        f"checked-silent: {t('models.training_use.not_stated', lang)}; "
        f"{t('models.data_policy.checked', lang, date='2026-12-27', source='https://silent.example/privacy')}"
        in with_policy.output
    )
    assert (
        f"google-like: {t('models.training_use.unpaid_only', lang)}; "
        f"{t('models.data_policy.checked', lang, date='2026-12-27', source='https://free-only.example/terms')}"
        in with_policy.output
    )

    route = bare_server.json("POST", "/providers", {**PROVIDERS[0], "id": "ds"})
    result = run_cli(
        ["provider", "add", "ds", "--preset", "deepseek", "--region", "cn", "--key-stdin", "--lang", lang],
        input=SECRET + "\n",
    )
    assert result.exit_code == 0, result.output
    assert body(route) == {
        "id": "ds",
        "kind": "openai-compatible",
        "preset": "deepseek",
        "region": "cn",
        "api_key": SECRET,
    }
    assert SECRET not in result.output
    assert t("cli.provider.added", lang, id="ds") in result.output


def test_provider_add_without_key_hints_and_never_prompts(bare_server: FakeServer) -> None:
    route = bare_server.json("POST", "/providers", {**PROVIDERS[0], "id": "ds", "key_present": False})
    result = run_cli(["provider", "add", "ds", "--preset", "deepseek"])
    assert result.exit_code == 0, result.output
    assert "api_key" not in body(route)
    assert t("cli.provider.key_hint", "en", id="ds") in result.output


def test_provider_add_custom_kind_and_unknown_preset(bare_server: FakeServer) -> None:
    route = bare_server.json("POST", "/providers", {"id": "mine", "kind": "anthropic-compatible"})
    result = run_cli(
        ["provider", "add", "mine", "--kind", "anthropic-compatible", "--base-url", "https://x.example/v1"]
    )
    assert result.exit_code == 0, result.output
    assert body(route) == {"id": "mine", "kind": "anthropic-compatible", "base_url": "https://x.example/v1"}
    result = run_cli(["provider", "add", "x", "--preset", "no-such-preset"])
    assert result.exit_code == 1
    result = run_cli(["provider", "add", "x"])
    assert result.exit_code == 1
    assert t("errors.cli.provider.kind_required", "en") in result.output


@pytest.mark.parametrize("lang", LOCALES)
def test_provider_key_prompt_hidden(bare_server: FakeServer, lang: str) -> None:
    route = bare_server.json("PUT", "/providers/deepseek/key", {**PROVIDERS[0], "key_present": True})
    result = run_cli(["provider", "key", "deepseek", "--lang", lang], input=SECRET + "\n")
    assert result.exit_code == 0, result.output
    assert body(route) == {"api_key": SECRET}
    assert SECRET not in result.output
    assert t("cli.provider.key_saved", lang, id="deepseek") in result.output


def test_provider_key_stdin_and_empty(bare_server: FakeServer) -> None:
    route = bare_server.json("PUT", "/providers/deepseek/key", PROVIDERS[0])
    assert run_cli(["provider", "key", "deepseek", "--key-stdin"], input=f"  {SECRET}\n").exit_code == 0
    assert body(route) == {"api_key": SECRET}
    result = run_cli(["provider", "key", "deepseek", "--key-stdin"], input="\n")
    assert result.exit_code == 1
    assert t("errors.cli.key_empty", "en") in result.output


@pytest.mark.parametrize("lang", LOCALES)
def test_provider_test_ok_and_failure(bare_server: FakeServer, lang: str) -> None:
    bare_server.json("POST", "/providers/deepseek/test", {"ok": True, "latency_ms": 231.4})
    result = run_cli(["provider", "test", "deepseek", "--lang", lang])
    assert result.exit_code == 0
    assert t("cli.test.ok", lang, id="deepseek", latency=231) in result.output
    bare_server.json("POST", "/providers/ollama/test", {"ok": False, "message": "connection refused"})
    result = run_cli(["provider", "test", "ollama", "--lang", lang])
    assert result.exit_code == 1
    assert t("cli.test.failed", lang, id="ollama", message="connection refused") in result.output


@pytest.mark.parametrize("lang", LOCALES)
def test_api_list_add_test(bare_server: FakeServer, lang: str) -> None:
    bare_server.json(
        "GET",
        "/apis",
        {
            "items": [
                {
                    "id": "openalex",
                    "kind": "openalex",
                    "key_present": False,
                    "mailto": "me@example.org",
                    "enabled": True,
                    "usage_today": 12,
                    "daily_limit": None,
                    "credits": {"used": 120, "remaining": 99880, "limit": 100000},
                    "rate_limit": {"state": "ok", "requests_today": 12},
                },
                {
                    "id": "openreview",
                    "kind": "openreview",
                    "key_present": False,
                    "enabled": True,
                    "usage_today": 3,
                    "rate_limit": {"state": "backing_off", "retry_after_s": 42.4, "requests_today": 3},
                },
                {
                    "id": "semantic_scholar",
                    "kind": "semantic_scholar",
                    "enabled": False,
                    "terms": "non_commercial",
                    "rate_limit": {"state": "off"},
                },
                {"id": "unpaywall", "kind": "unpaywall", "enabled": True, "usage_today": 7, "daily_limit": 100000},
            ]
        },
    )
    result = run_cli(["api", "list", "--lang", lang])
    assert result.exit_code == 0, result.output
    out = " ".join(result.output.split())
    assert "me@example.org" in out and "99880/100000" in out and "7/100000" in out
    assert t("literature.api_status.ok", lang) in out
    assert t("literature.api_status.backing_off", lang, seconds=42) in out
    assert t("literature.api_status.off", lang) in out
    assert " ".join(t("literature.api_status.semantic_scholar_terms", lang).split()) in out
    save = bare_server.json("POST", "/apis", {"id": "s2", "kind": "semantic_scholar", "key_present": True})
    result = run_cli(
        ["api", "add", "s2", "--kind", "semantic_scholar", "--key-stdin", "--lang", lang], input=SECRET
    )
    assert result.exit_code == 0, result.output
    assert body(save) == {"id": "s2", "kind": "semantic_scholar", "api_key": SECRET}
    assert SECRET not in result.output
    assert t("cli.api.saved", lang, id="s2") in result.output
    result = run_cli(["api", "add", "crossref", "--kind", "crossref", "--mailto", "me@example.org"])
    assert body(save) == {"id": "crossref", "kind": "crossref", "mailto": "me@example.org"}
    bare_server.json("POST", "/apis/s2/test", {"ok": True, "latency_ms": 80})
    assert (
        t("cli.test.ok", lang, id="s2", latency=80) in run_cli(["api", "test", "s2", "--lang", lang]).output
    )


@pytest.mark.parametrize("lang", LOCALES)
def test_api_enable_disable(bare_server: FakeServer, lang: str) -> None:
    save = bare_server.json(
        "POST", "/apis", {"id": "semantic_scholar", "kind": "semantic_scholar", "enabled": True, "terms": "non_commercial"}
    )
    result = run_cli(["api", "enable", "semantic_scholar", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert body(save) == {"id": "semantic_scholar", "enabled": True}
    out = " ".join(result.output.split())
    assert t("cli.api.enabled", lang, id="semantic_scholar") in out
    assert " ".join(t("literature.api_status.semantic_scholar_terms", lang).split()) in out
    bare_server.json("POST", "/apis", {"id": "europepmc", "kind": "europepmc", "enabled": False})
    result = run_cli(["api", "disable", "europepmc", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert body(save) == {"id": "europepmc", "enabled": False}
    assert t("cli.api.disabled", lang, id="europepmc") in result.output
    # the server switched an entry saved under another id (``[apis.s2]``): the confirmation names it
    bare_server.json(
        "POST", "/apis", {"id": "s2", "kind": "semantic_scholar", "enabled": True, "terms": "non_commercial"}
    )
    result = run_cli(["api", "enable", "semantic_scholar", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert body(save) == {"id": "semantic_scholar", "enabled": True}
    assert t("cli.api.enabled", lang, id="s2") in " ".join(result.output.split())


def test_json_output_never_contains_secrets(bare_server: FakeServer) -> None:
    bare_server.json("POST", "/providers", {"id": "ds", "kind": "openai-compatible", "api_key": SECRET})
    result = run_cli(["--json", "provider", "add", "ds", "--preset", "deepseek", "--key-stdin"], input=SECRET)
    assert result.exit_code == 0
    assert SECRET not in result.stdout
    assert json.loads(result.stdout)["api_key"] == "***"


# ============================================================================================
# knowledge packs & skills
# ============================================================================================


@pytest.mark.parametrize("lang", LOCALES)
def test_kb_add_and_list(server: FakeServer, tmp_path: Path, lang: str) -> None:
    pack = tmp_path / "pack"
    pack.mkdir()
    add = server.json("POST", "/kb", {"id": "protein-basics", "layer": "project"})
    result = run_cli(["kb", "add", str(pack), "--lang", lang])
    assert result.exit_code == 0, result.output
    assert body(add) == {"path": str(pack.resolve()), "scope": "project", "workspace": server.ws}
    assert (
        t("cli.kb.added", lang, path=str(pack.resolve()), scope=t("cli.layer.project", lang)) in result.output
    )
    result = run_cli(["kb", "add", str(pack), "--scope", "user"])
    assert body(add) == {"path": str(pack.resolve()), "scope": "user"}
    lst = server.json(
        "GET",
        "/kb",
        {
            "items": [
                {
                    "manifest": {"id": "protein-basics", "name": "Protein basics", "version": "1.0"},
                    "layer": "user",
                    "files": 4,
                }
            ]
        },
    )
    result = run_cli(["kb", "list", "--lang", lang])
    assert result.exit_code == 0
    assert lst.calls.last.request.url.params["workspace"] == server.ws
    assert "Protein basics" in result.output and t("cli.layer.user", lang) in result.output


def test_kb_add_missing_path(server: FakeServer, tmp_path: Path) -> None:
    result = run_cli(["kb", "add", str(tmp_path / "nope")])
    assert result.exit_code == 1


@pytest.mark.parametrize("lang", LOCALES)
def test_kb_add_files(server: FakeServer, tmp_path: Path, lang: str) -> None:
    a, b = tmp_path / "a.md", tmp_path / "papers"
    a.write_text("# A\n", encoding="utf-8")
    b.mkdir()
    add = server.json("POST", "/kb", {"kind": "files", "layer": "project", "files": ["notes/a.md"], "indexing": True})
    result = run_cli(["kb", "add", str(a), str(b), "--subdir", "notes", "--overwrite", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert body(add, -2) == {
        "path": str(a.resolve()),
        "scope": "project",
        "workspace": server.ws,
        "subdir": "notes",
        "overwrite": True,
    }
    assert body(add)["path"] == str(b.resolve())
    scope = t("cli.layer.project", lang)
    assert t("cli.kb.added_files", lang, count=1, path=str(a.resolve()), scope=scope) in result.output
    assert t("cli.kb.index_note", lang) in result.output
    as_json = run_cli(["--json", "kb", "add", str(a), str(b)])
    assert as_json.exit_code == 0 and len(json.loads(as_json.stdout)["items"]) == 2


@pytest.mark.parametrize("lang", LOCALES)
def test_kb_status(server: FakeServer, lang: str) -> None:
    status = server.json(
        "GET",
        "/kb/status",
        {
            "workspace": server.ws,
            "layers": [
                {"layer": "project", "label": "Project", "exists": True, "docs": 3, "chunks": 12, "failed": 0,
                 "hidden_text": 1, "needs_rebuild": False, "reasons": []},
                {"layer": "user", "label": "User", "exists": True, "docs": 1, "chunks": 2, "failed": 1,
                 "hidden_text": 0, "needs_rebuild": True, "reasons": ["embedder"]},
            ],
            "embedder": {"state": "unusable", "model": "openai:text-embedding-3-small", "reason": "local_only"},
            "reranker": {"state": "unset", "model": None, "reason": None},
            "watch": True,
            "refreshing": False,
            "stale": ["project"],
            "last_refresh_at": 1764800000.0,
            "last_error": None,
            "last_report": {"problems": [{"code": "hidden_text_removed", "message": "Hidden text removed."}]},
        },
    )  # fmt: skip
    result = run_cli(["kb", "status", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert status.calls.last.request.url.params["workspace"] == server.ws
    assert status.calls.last.request.url.params["locale"] == lang
    output = " ".join(result.output.split())
    assert "openai:text-embedding-3-small" in output
    assert t("cli.kb.reason.local_only", lang) in output and t("cli.kb.state.unset", lang) in output
    assert t("cli.kb.index.rebuild", lang, reasons="embedder") in output
    assert "Hidden text removed." in output
    assert t("cli.kb.status.stale", lang, layers=t("cli.layer.project", lang)) in output
    # a missing reranker does not make search keyword-only (review finding): its own text
    unset = t("cli.kb.rerank_state.unset", lang)
    reranker_line = t("cli.kb.status.reranker", lang, model=t("cli.kb.no_model", lang), status=unset)
    assert reranker_line in output


@pytest.mark.parametrize("lang", LOCALES)
def test_kb_status_vectors_pending_and_reranker(server: FakeServer, lang: str) -> None:
    server.json(
        "GET",
        "/kb/status",
        {
            "workspace": server.ws,
            "layers": [
                {"layer": "project", "label": "Project", "exists": True, "docs": 5, "chunks": 5, "failed": 0,
                 "hidden_text": 0, "vectors_pending": 2, "needs_rebuild": False, "reasons": []},
                {"layer": "session", "exists": True, "docs": 1, "chunks": 1, "failed": 0, "hidden_text": 0,
                 "vectors_pending": 1, "needs_rebuild": False, "reasons": []},
            ],
            "embedder": {"state": "ready", "model": "ollama:bge-m3", "reason": None},
            "reranker": {"state": "unusable", "model": "anthropic:claude", "reason": "no_rerank"},
            "watch": True,
            "refreshing": False,
            "stale": [],
            "retry_at": 1764800000.0,
            "last_error": None,
        },
    )  # fmt: skip
    result = run_cli(["kb", "status", "--lang", lang])
    assert result.exit_code == 0, result.output
    output = " ".join(result.output.split())
    unusable = f"{t('cli.kb.rerank_state.unusable', lang)} ({t('cli.kb.reason.no_rerank', lang)})"
    assert t("cli.kb.status.reranker", lang, model="anthropic:claude", status=unusable) in output
    assert t("cli.kb.state.unusable", lang) not in output  # never "keyword search only" for the reranker
    when = datetime.fromtimestamp(1764800000.0).strftime("%Y-%m-%d %H:%M:%S")
    assert t("cli.kb.status.vectors_pending", lang, count=3, time=when) in output
    assert t("cli.layer.session", lang) in output


@pytest.mark.parametrize("lang", LOCALES)
def test_kb_refresh(server: FakeServer, lang: str) -> None:
    refresh = server.json("POST", "/kb/refresh", {"started": True})
    result = run_cli(["kb", "refresh", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert body(refresh) == {"workspace": server.ws, "rebuild": False, "wait": False, "locale": lang}
    assert t("cli.kb.refresh_started", lang) in " ".join(result.output.split())

    server.json("POST", "/kb/refresh", {"changed": True, "summary": "2 added", "problems": []})
    result = run_cli(["kb", "refresh", "--rebuild", "--wait", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert body(refresh)["rebuild"] is True and body(refresh)["wait"] is True
    assert t("cli.kb.refreshed", lang, summary="2 added") in " ".join(result.output.split())


@pytest.mark.parametrize("lang", LOCALES)
def test_skill_add_and_list(server: FakeServer, tmp_path: Path, lang: str) -> None:
    folder = tmp_path / "lit-review"
    folder.mkdir()
    add = server.json(
        "POST", "/skills", {"name": "lit-review", "layer": "project", "requires_confirmation": True}
    )
    result = run_cli(["skill", "add", str(folder), "--lang", lang])
    assert result.exit_code == 0, result.output
    assert body(add) == {"path": str(folder.resolve()), "scope": "project", "workspace": server.ws}
    assert t("cli.skill.added", lang, name="lit-review", scope=t("cli.layer.project", lang)) in result.output
    assert t("cli.skill.scripts_note", lang) in result.output
    server.json(
        "GET", "/skills", {"items": [{"name": "lit-review", "layer": "builtin", "description": "Reviews"}]}
    )
    server.json("GET", "/skills/overrides", {"items": []})
    result = run_cli(["skill", "list", "--lang", lang])
    assert "Reviews" in result.output and t("cli.layer.builtin", lang) in result.output


# ============================================================================================
# budget
# ============================================================================================

BUDGET = {
    "currency": "CNY",
    "limit": 100.0,
    "spent": 42.5,
    "by_role": {"explorer": 30.0, "judge": 12.5},
    "by_stage": {"planning": 5.0},
    "by_point": {"P0007": 7.0},
}


@pytest.mark.parametrize("lang", LOCALES)
def test_budget_by_role(server: FakeServer, lang: str) -> None:
    route = server.json("GET", server.wpath("/budget"), BUDGET)
    result = run_cli(["budget", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert route.calls.last.request.url.params["by"] == "role"
    out = result.output
    assert t("budget.spent_of_limit", lang, spent=42.5, limit=100, currency="CNY") in out
    assert t("budget.by.role", lang) in out
    assert t("models.role.explorer.name", lang) in out and "¥30" in out


def test_budget_by_model_summary_rows(server: FakeServer) -> None:
    payload = {
        **BUDGET,
        "summary": {
            "by": "model",
            "rows": [
                {"key": "deepseek:deepseek-v3.2", "cost": 40.0, "calls": 12},
                {"key": None, "cost": 2.5, "calls": 1},
            ],
        },
    }
    route = server.json("GET", server.wpath("/budget"), payload)
    result = run_cli(["budget", "--by", "model"])
    assert result.exit_code == 0, result.output
    assert route.calls.last.request.url.params["by"] == "model"
    assert "deepseek:deepseek-v3.2" in result.output and "12" in result.output
    assert t("budget.key.none", "en") in result.output


def test_budget_no_limit_and_no_spend(server: FakeServer) -> None:
    server.json("GET", server.wpath("/budget"), {"currency": "USD", "limit": None, "spent": 0})
    result = run_cli(["budget", "--by", "day", "--lang", "zh-CN"])
    assert t("budget.spent_no_limit", "zh-CN", spent=0, currency="USD") in result.output
    assert t("cli.budget.no_spend", "zh-CN") in result.output


@pytest.mark.parametrize("lang", LOCALES)
def test_budget_breakdown_missing_from_server(server: FakeServer, lang: str) -> None:
    """Regression: `--by day` printed "Nothing spent yet." although money was spent — the server
    response has no `by_day` at all (an absent breakdown is not an empty one)."""
    server.json("GET", server.wpath("/budget"), BUDGET)
    result = run_cli(["budget", "--by", "day", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert t("cli.budget.breakdown_unavailable", lang) in result.output
    assert t("cli.budget.no_spend", lang) not in result.output
    # an empty breakdown the server did send still means nothing was spent on it
    server.json("GET", server.wpath("/budget"), {**BUDGET, "by_day": {}})
    assert t("cli.budget.no_spend", lang) in run_cli(["budget", "--by", "day", "--lang", lang]).output


@pytest.mark.parametrize("lang", LOCALES)
def test_budget_by_day_uses_the_by_day_breakdown(server: FakeServer, lang: str) -> None:
    by_day = {"2026-11-27": 1.25, "2026-11-25": 0.5}
    route = server.json("GET", server.wpath("/budget"), {**BUDGET, "by_day": by_day})
    result = run_cli(["budget", "--by", "day", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert route.calls.last.request.url.params["by"] == "day"
    out = result.output
    assert t("cli.budget.breakdown_unavailable", lang) not in out
    assert out.index("2026-11-25") < out.index("2026-11-27")  # chronological
    assert "¥1.25" in out and "¥0.5" in out
    # rows as a list ({key|day, cost, calls}) are understood too
    rows = [{"day": "2026-11-26", "cost": 2.0, "calls": 3}, {"key": "2026-11-24", "cost": 1.0, "calls": 1}]
    server.json("GET", server.wpath("/budget"), {**BUDGET, "by_day": rows})
    out = run_cli(["budget", "--by", "day", "--lang", lang]).output
    assert out.index("2026-11-24") < out.index("2026-11-26") and t("cli.budget.col.calls", lang) in out


@pytest.mark.parametrize("lang", LOCALES)
def test_budget_stages_are_labelled(server: FakeServer, lang: str) -> None:
    """Regression: ledger stages (score, screen, complete_card …) were printed as raw keys."""
    stages = {"score": 0.74, "screen": 0.19, "complete_card": 0.01, "verify.complete_card": 0.02, "odd": 0.1}
    server.json("GET", server.wpath("/budget"), {**BUDGET, "by_stage": stages})
    out = run_cli(["budget", "--by", "stage", "--lang", lang]).output
    for key in ("score", "screen", "complete_card"):
        assert t(f"cli.budget.stage.{key}", lang) in out
    assert f"{t('cli.budget.stage.verify', lang)} · {t('cli.budget.stage.complete_card', lang)}" in out
    assert "odd" in out


@pytest.mark.parametrize("by", ["point", "model", "stage", "role"])
def test_budget_unattributed_key_is_localized(server: FakeServer, by: str) -> None:
    """Regression: the server's "unattributed" key was shown as the raw English word."""
    server.json("GET", server.wpath("/budget"), {**BUDGET, f"by_{by}": {"unattributed": 2.5, "x": 1.0}})
    result = run_cli(["budget", "--by", by, "--lang", "zh-CN"])
    assert result.exit_code == 0, result.output
    assert t("budget.key.none", "zh-CN") in result.output
    assert "unattributed" not in result.output


@pytest.mark.parametrize("lang", LOCALES)
def test_budget_raise(server: FakeServer, lang: str) -> None:
    route = server.json(
        "POST", server.wpath("/budget/raise"), {"currency": "CNY", "limit": 120, "spent": 42.5}
    )
    result = run_cli(["budget", "raise", "20", "--job", "1", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert body(route) == {"amount": 20.0, "scope": "job", "scope_id": "J0001"}
    assert t("cli.budget.raised", lang, amount=20, currency="CNY", kind="job", id="J0001") in result.output
    assert "J0001" in t("cli.budget.raised", lang, amount=20, currency="CNY", kind="job", id="J0001")
    assert t("cli.budget.resume_hint", lang, id="J0001") in result.output
    run_cli(["budget", "raise", "5"])
    assert body(route) == {"amount": 5.0, "scope": "project"}


# ============================================================================================
# untrusted text is never parsed as Rich markup
# ============================================================================================

TRAP = "[/INST] [bold]x[/bold] [a-z] [link=https://evil.example/x]https://docs.python.org[/link]"


@pytest.fixture
def markup_console(monkeypatch: pytest.MonkeyPatch) -> None:
    """Consoles that *do* parse markup, so the tests prove the tables escape dynamic cells."""
    import sys

    from orange_cli import state as state_module
    from rich.console import Console

    def make(*, stderr: bool = False) -> Console:
        stream = sys.stderr if stderr else sys.stdout
        return Console(file=stream, highlight=False, markup=True, width=300, soft_wrap=False)

    monkeypatch.setattr(state_module, "_make_console", make)


@pytest.mark.usefixtures("markup_console")
def test_settings_tables_print_server_text_verbatim(server: FakeServer) -> None:
    """Regression: skill descriptions, model names, provider labels … were parsed as Rich markup
    (`[bold]` vanished, `[/INST]` crashed, `[link=…]` forged a hyperlink)."""
    server.json("GET", "/skills", {"items": [{"name": "[s]kill", "layer": "project", "description": TRAP}]})
    server.json("GET", "/skills/overrides", {"items": []})
    server.json("GET", "/kb", {"items": [{"id": "kb[1]", "name": TRAP, "layer": "user"}]})
    server.json("GET", "/models", {"items": [{"id": "x:[y]", "name": TRAP, "family": "[f]"}]})
    server.json("GET", "/providers", {"items": [{"id": "p", "label": TRAP, "kind": "[k]"}]})
    server.json("GET", "/apis", {"items": [{"id": "a", "kind": "[k]", "mailto": TRAP}]})
    server.json("GET", "/models/routing", {"roles": [{"role": "judge", "model": "m", "fallbacks": [TRAP]}]})
    server.json("GET", server.wpath("/budget"), {"currency": "CNY", "spent": 1.0, "by_model": {TRAP: 1.0}})
    for args in (
        ["skill", "list"],
        ["kb", "list"],
        ["model", "list"],
        ["provider", "list"],
        ["api", "list"],
        ["model", "routing"],
        ["budget", "--by", "model"],
    ):
        result = run_cli(args)
        assert result.exit_code == 0, (args, result.output)
        assert TRAP in result.output, (args, result.output)


@pytest.mark.parametrize("lang", LOCALES)
def test_relay_lifecycle(bare_server: FakeServer, lang: str) -> None:
    fake = bare_server
    rel = {"id": "rel", "kind": "openai-compatible", "configured": True}
    add = fake.json("POST", "/providers", rel)
    edit = fake.json("PATCH", "/providers/rel", rel)
    test = fake.json("POST", "/providers/rel/test", {"ok": True, "cost_usd": 0.00225})
    models = fake.json("GET", "/providers/rel/models", {
        "items": [{"model": "gpt-5.5", "family": "gpt", "price": {
            "input": 2.5, "output": 15, "source": "reference",
        }}], "stale": False,
    })
    fake.json("GET", "/providers/rel/usage", {"app": ["judge"], "project": []})
    delete = fake.json("DELETE", "/providers/rel", status=204)
    fake.json("GET", "/providers", {"items": [{**rel, "model_prices": {"keep": {"input": 1, "output": 2}}}]})

    def invoke(*args: str) -> str:
        result = run_cli(["provider", args[0], "rel", *args[1:], "--lang", lang])
        assert result.exit_code == 0, result.output
        return result.output

    out = invoke("add", "--base-url", "https://relay.invalid/v1", "--price-multiplier", "0.5")
    assert body(add)["kind"] == rel["kind"] and body(add)["price_multiplier"] == 0.5
    assert "orange provider test rel" in out and "orange provider models rel" in out
    invoke("edit", "--price-multiplier", "0", "--label", "A")
    assert body(edit) == {"price_multiplier": 0, "label": "A"}
    assert "0.00225" in invoke("test", "--model", "gpt-5.5")
    assert body(test) == {"model": "gpt-5.5"}
    out = invoke("models", "--refresh")
    assert models.calls.last.request.url.params["refresh"] == "true"
    assert "gpt-5.5" in out and "2.5 / 15" in out and t("cli.provider.source.reference", lang) in out
    invoke("price", "foo", "--input", "0", "--output", "7", "--currency", "CNY")
    assert body(edit)["model_prices"] == {
        "keep": {"input": 1, "output": 2}, "foo": {"input": 0, "output": 7, "currency": "CNY"},
    }
    invoke("price", "keep", "--clear")
    assert body(edit) == {"model_prices": {}}
    decline = run_cli(["provider", "remove", "rel", "--lang", lang], input="n\n")
    assert decline.exit_code == 1 and "judge" in decline.output and not delete.called
    assert "judge" in invoke("remove", "--yes") and delete.called


def test_relay_price_validation_and_version_hint(bare_server: FakeServer) -> None:
    for args in (["edit", "rel", "--price-multiplier", "nan"], ["price", "rel", "m", "--input", "1"],
                 ["price", "rel", "m", "--input", "0", "--output", "inf"]):
        assert run_cli(["provider", *args]).exit_code == 1
    bare_server.json("POST", "/providers/rel/test", {
        "ok": False, "code": "connection.base_url_needs_version", "suggested_base_url": "https://rel.example/v1",
    })
    result = run_cli(["provider", "test", "rel"])
    assert result.exit_code == 1 and "https://rel.example/v1" in result.output


def test_model_test_shows_the_status_and_missing_usage(bare_server: FakeServer) -> None:
    bare_server.json("POST", "/providers/rel/test", {
        "ok": False, "code": "connection.model_refused", "status": 503, "cost_usd": None, "usage_estimated": False,
    })
    refused = run_cli(["provider", "test", "rel", "--model", "m"])
    assert refused.exit_code == 1 and "HTTP 503" in refused.output
    bare_server.json("POST", "/providers/rel/test", {
        "ok": True, "code": None, "latency_ms": 3, "cost_usd": 0.001, "usage_estimated": True,
    })
    assert t("cli.provider.test_usage_missing", "en")[:40] in run_cli(["provider", "test", "rel", "--model", "m"]).output


def test_model_panel_of_the_review_panel(bare_server: FakeServer) -> None:
    members = ["a:gpt-x", "b:claude-y"]
    route = bare_server.json("PUT", "/models/routing", {"roles": [], "providers": []})
    result = run_cli(["model", "panel", "review_panel", *members, "--lang", "en"])
    assert result.exit_code == 0, result.output
    assert body(route) == {"scope": "app", "roles": {}, "panels": {"review_panel": members}}


@pytest.mark.parametrize("lang", LOCALES)
def test_provider_price_cache_read_show_and_preservation(bare_server: FakeServer, lang: str) -> None:
    fake = bare_server
    rel = {"id": "rel", "kind": "openai-compatible", "configured": True}
    stored: dict[str, dict[str, Any]] = {}

    def set_stored(prices: dict[str, dict[str, Any]]) -> None:
        stored.clear()
        stored.update(prices)
        fake.json("GET", "/providers", {"items": [{**rel, "model_prices": dict(stored)}]})

    set_stored({})
    edit = fake.json("PATCH", "/providers/rel", rel)

    # 1. Set input, output and cache-read in CNY -> payload carries cache_read and output shows it with currency.
    res = run_cli([
        "provider", "price", "rel", "foo",
        "--input", "7.2", "--output", "14.4", "--cache-read", "1.8", "--currency", "CNY", "--lang", lang,
    ])
    assert res.exit_code == 0, res.output
    assert body(edit)["model_prices"] == {
        "foo": {"input": 7.2, "output": 14.4, "cache_read": 1.8, "currency": "CNY"},
    }
    assert "1.8" in res.output and "CNY" in res.output

    # 2. Calling without flags shows the stored value with its currency (no PATCH).
    set_stored({"foo": {"input": 7.2, "output": 14.4, "cache_read": 1.8, "cache_write": 9.0, "currency": "CNY"}})
    before_calls = len(edit.calls)
    shown = run_cli(["provider", "price", "rel", "foo", "--lang", lang])
    assert shown.exit_code == 0, shown.output
    assert len(edit.calls) == before_calls
    assert "7.2" in shown.output and "14.4" in shown.output and "1.8" in shown.output and "CNY" in shown.output

    # 3. Setting only input/output keeps stored cache_read & cache_write (and CNY) and says so in CLI output.
    res = run_cli(["provider", "price", "rel", "foo", "--input", "8", "--output", "16", "--lang", lang])
    assert res.exit_code == 0, res.output
    assert body(edit)["model_prices"] == {
        "foo": {"input": 8.0, "output": 16.0, "cache_read": 1.8, "cache_write": 9.0, "currency": "CNY"},
    }
    assert "1.8" in res.output and "CNY" in res.output
    assert ("Kept" in res.output or "保留" in res.output)

    # 4. Updating only --cache-read updates cache_read and keeps input/output/currency/cache_write.
    res = run_cli(["provider", "price", "rel", "foo", "--cache-read", "0.9", "--lang", lang])
    assert res.exit_code == 0, res.output
    assert body(edit)["model_prices"] == {
        "foo": {"input": 7.2, "output": 14.4, "cache_read": 0.9, "cache_write": 9.0, "currency": "CNY"},
    }

    # 5. Validation failures: negative, nan/inf, cache_read > input, lowering input below stored cache_read, --clear combo.
    for bad in (
        ["--input", "2", "--output", "4", "--cache-read", "-1"],
        ["--input", "2", "--output", "4", "--cache-read", "nan"],
        ["--input", "2", "--output", "4", "--cache-read", "inf"],
        ["--input", "2", "--output", "4", "--cache-read", "2.5"],
        ["--input", "1", "--output", "4"],
        ["--clear", "--cache-read", "0.5"],
    ):
        failed = run_cli(["provider", "price", "rel", "foo", *bad, "--lang", lang])
        assert failed.exit_code == 1, (bad, failed.output)

    # A new currency needs a new cached input price; a stored cache-write price is dropped, and said so.
    refused = run_cli([
        "provider", "price", "rel", "foo", "--input", "1", "--output", "2", "--currency", "USD", "--lang", lang,
    ])
    assert refused.exit_code == 1 and "CNY" in refused.output
    relabel = run_cli(["provider", "price", "rel", "foo", "--cache-read", "0.1", "--currency", "USD", "--lang", lang])
    assert relabel.exit_code == 1, relabel.output
    changed = run_cli([
        "provider", "price", "rel", "foo",
        "--input", "1", "--output", "2", "--cache-read", "0.1", "--currency", "USD", "--lang", lang,
    ])
    assert changed.exit_code == 0, changed.output
    assert body(edit)["model_prices"]["foo"] == {
        "input": 1.0, "output": 2.0, "cache_read": 0.1, "cache_write": None, "currency": "USD",
    }
    assert "9 CNY" in changed.output

    # 6. --clear removes everything (input, output, cache_read, cache_write).
    cleared = run_cli(["provider", "price", "rel", "foo", "--clear", "--lang", lang])
    assert cleared.exit_code == 0, cleared.output
    assert body(edit) == {"model_prices": {}}

    # 7. provider models displays cached input price when present.
    fake.json("GET", "/providers/rel/models", {
        "items": [{"model": "gpt-5.5", "family": "gpt", "price": {
            "input": 2.5, "output": 15, "cache_read": 0.25, "source": "reference",
        }}], "stale": False,
    })
    models_out = run_cli(["provider", "models", "rel", "--lang", lang])
    assert models_out.exit_code == 0, models_out.output
    assert "0.25" in models_out.output
