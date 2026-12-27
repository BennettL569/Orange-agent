from __future__ import annotations

import stat
import tomllib
import uuid
from datetime import UTC, datetime

import pytest
from orange_core.clock import frozen_clock
from orange_core.config import (
    SUPPORTED_SCHEMA_VERSION,
    ApiConfig,
    AppConfig,
    ConfigError,
    ConfigNotFound,
    ConfigParseError,
    ProjectConfig,
    ProviderConfig,
    VenueTarget,
    changed_keys,
    dump_toml,
    load_app_config,
    load_project_config,
    patch_config,
    save_app_config,
    save_project_config,
)


def test_project_defaults():
    with frozen_clock(datetime(2026, 11, 27, 12, 0, 0, 500, tzinfo=UTC)):
        cfg = ProjectConfig()
    assert cfg.schema_version == SUPPORTED_SCHEMA_VERSION == 1
    uuid.UUID(cfg.project.workspace_id)
    assert cfg.project.created_at == datetime(2026, 11, 27, 12, tzinfo=UTC)
    assert cfg.locale.ui_locale == "en"
    assert cfg.venues.save_threshold == "borderline"
    assert cfg.points.verify_mode == "auto"
    assert cfg.points.verify_depth == "standard"
    assert cfg.points.ask_policy == "balanced"
    e = cfg.explore
    assert (e.max_rounds, e.top_k, e.idle_rounds_stop, e.cards_per_explorer) == (10, 3, 3, 3)
    assert e.explorers == ["gap", "transfer", "data"]
    assert (e.max_hours, e.exploration_c, e.candidate_max_unselected_rounds) == (8.0, 0.5, 3)
    b = cfg.budget
    assert (b.currency, b.usd_to_cny, b.project_limit) == ("CNY", 7.2, None)
    assert (b.explore_window, b.per_point_verify, b.contract_approval_over) == (50.0, 10.0, 20.0)
    assert (cfg.mve.wall_clock_hours, cfg.mve.gpu_hours, cfg.mve.llm_cost_per_point) == (2, 1, 10.0)
    assert cfg.literature.sources == ["openalex", "crossref", "arxiv", "dblp", "openreview", "europepmc"]
    assert cfg.literature.doi_cross_check is True
    assert cfg.literature.mailto is None
    assert cfg.literature.external_search == "keywords_only"
    assert cfg.privacy.local_models_only is False
    assert cfg.git.auto_commit is True and cfg.git.hide_in_gui is True
    assert cfg.executors.default == "local"


def _models_below(model: type, seen: set[type]) -> None:
    import typing

    if model in seen:
        return
    seen.add(model)
    for field in model.model_fields.values():
        stack = [field.annotation]
        while stack:
            tp = stack.pop()
            if isinstance(tp, type) and hasattr(tp, "model_fields"):
                _models_below(tp, seen)
            stack.extend(typing.get_args(tp))


def test_fields_are_documented():
    """Every key of orange.toml and config.toml has a description (shown by the settings page)."""
    models: set[type] = set()
    for root in (ProjectConfig, AppConfig):
        _models_below(root, models)
    assert {ProviderConfig, ApiConfig, VenueTarget} <= models
    for model in models:
        for name, field in model.model_fields.items():
            assert field.description, f"{model.__name__}.{name} lacks a docstring"


def test_project_roundtrip(tmp_path):
    cfg = ProjectConfig()
    cfg.project.name = "Graph learning"
    cfg.venues.targets = [
        VenueTarget(id="ccf-a", priority="primary"),
        VenueTarget(id="tkde", priority="fallback"),
    ]
    cfg.models.roles = {"explorer": "deepseek:deepseek-v3.2"}
    cfg.models.panels = {"judge": ["openai:gpt-5.1", "anthropic:claude-sonnet-4-5"]}
    cfg.budget.project_limit = 500.0
    path = tmp_path / "orange.toml"
    save_project_config(path, cfg)
    loaded = load_project_config(path)
    assert loaded == cfg
    assert path.read_text().startswith("# Orange project manifest")
    tomllib.loads(path.read_text())  # valid TOML


def test_unknown_keys_survive_roundtrip(tmp_path):
    path = tmp_path / "orange.toml"
    path.write_text(
        """
schema_version = 1
future_top = "keep me"

[project]
workspace_id = "1b4e28ba-2fa1-11d2-883f-0016d3cca427"
name = "X"
created_at = 2026-11-27T12:00:00Z
colour = "orange"

[budget]
currency = "USD"
gpu_rate = 3.5

[[venues.targets]]
id = "neurips"
priority = "primary"
note = "dream"

[brand_new_section]
a = 1
nested = { b = [1, 2] }
""",
        encoding="utf-8",
    )
    cfg = load_project_config(path)
    assert cfg.budget.currency == "USD"
    save_project_config(path, cfg)
    data = tomllib.loads(path.read_text())
    assert data["future_top"] == "keep me"
    assert data["project"]["colour"] == "orange"
    assert data["budget"]["gpu_rate"] == 3.5
    assert data["venues"]["targets"][0]["note"] == "dream"
    assert data["brand_new_section"] == {"a": 1, "nested": {"b": [1, 2]}}
    assert load_project_config(path) == cfg


def test_contract_approval_over_is_unused_but_kept(tmp_path):
    """The setting is unused (Orange does not run experiments) but still loads and survives a save."""
    from orange_core.config import BudgetSection

    path = tmp_path / "orange.toml"
    path.write_text(
        """
schema_version = 1

[project]
workspace_id = "1b4e28ba-2fa1-11d2-883f-0016d3cca427"
name = "X"
created_at = 2026-11-27T12:00:00Z

[budget]
contract_approval_over = 35
""",
        encoding="utf-8",
    )
    cfg = load_project_config(path)
    assert cfg.budget.contract_approval_over == 35.0
    save_project_config(path, cfg)
    assert tomllib.loads(path.read_text())["budget"]["contract_approval_over"] == 35.0
    assert load_project_config(path).budget.contract_approval_over == 35.0
    assert BudgetSection.model_fields["contract_approval_over"].description.startswith("Unused")


@pytest.mark.parametrize(
    ("toml", "loc"),
    [
        ('[locale]\nui_locale = "fr"', "locale.ui_locale"),
        ("[explore]\ntop_k = 0", "explore.top_k"),
        ("[budget]\nusd_to_cny = -1", "budget.usd_to_cny"),
        ('[models.roles]\nexplorer = "no-colon"', "models.roles"),
        ('[models.fallbacks]\nexplorer = ["ok:model", "bad"]', "models.fallbacks"),
        ('[project]\nworkspace_id = "nope"', "project.workspace_id"),
        ('[points]\nverify_mode = "sometimes"', "points.verify_mode"),
        ('[[venues.targets]]\nid = "x"\npriority = "maybe"', "venues.targets.0.priority"),
    ],
)
def test_invalid_values_raise_config_error(tmp_path, toml, loc):
    path = tmp_path / "orange.toml"
    path.write_text(toml, encoding="utf-8")
    with pytest.raises(ConfigError) as exc:
        load_project_config(path)
    assert exc.value.code == "config.invalid"
    assert any(e["loc"].startswith(loc) for e in exc.value.details["errors"]), exc.value.details


def test_parse_error_and_missing(tmp_path):
    path = tmp_path / "orange.toml"
    path.write_text("this is = = not toml", encoding="utf-8")
    with pytest.raises(ConfigParseError) as exc:
        load_project_config(path)
    assert exc.value.code == "config.parse_error"
    with pytest.raises(ConfigNotFound):
        load_project_config(tmp_path / "missing.toml")


def test_validate_assignment():
    cfg = ProjectConfig()
    with pytest.raises(ValueError):
        cfg.explore.max_rounds = 0


def test_app_config_defaults_and_roundtrip(orange_home):
    cfg = load_app_config()
    assert cfg == AppConfig()
    assert cfg.server.port == 0
    assert cfg.telemetry.crash_reports is False
    cfg.providers["deepseek"] = ProviderConfig(
        kind="openai-compatible",
        base_url="https://api.deepseek.com",
        region="cn",
        key_ref="deepseek",
        preset="deepseek",
    )
    cfg.apis["openalex"] = ApiConfig(kind="openalex", mailto="me@example.org")
    cfg.models.roles["writer"] = "deepseek:deepseek-v3.2"
    path = save_app_config(cfg)
    assert path == orange_home / "config.toml"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    again = load_app_config()
    assert again == cfg
    assert again.providers["deepseek"].enabled is True
    assert again.apis["openalex"].mailto == "me@example.org"


def test_app_config_rejects_bad_provider_kind(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('[providers.x]\nkind = "carrier-pigeon"\n', encoding="utf-8")
    with pytest.raises(ConfigError):
        load_app_config(path)


def test_app_config_preserves_unknown_provider_keys(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('[providers.x]\nkind = "local"\nretention_days = 30\n', encoding="utf-8")
    cfg = load_app_config(path)
    save_app_config(cfg, path)
    assert tomllib.loads(path.read_text())["providers"]["x"]["retention_days"] == 30


def test_notifications_section_default_and_hand_written(tmp_path):
    assert AppConfig().notifications.os is False
    path = tmp_path / "config.toml"
    path.write_text("[notifications]\nos = true\n", encoding="utf-8")
    cfg = load_app_config(path)
    assert cfg.notifications.os is True
    # a hand-written section round-trips as a real setting now
    save_app_config(cfg, path)
    assert load_app_config(path).notifications.os is True
    assert patch_config(cfg, {"notifications": {"os": False}}).notifications.os is False


def test_patch_config_and_changed_keys():
    cfg = ProjectConfig()
    new = patch_config(cfg, {"budget": {"explore_window": 80}, "explore": {"explorers": ["gap"]}})
    assert new.budget.explore_window == 80
    assert new.explore.explorers == ["gap"]
    assert new.project.workspace_id == cfg.project.workspace_id
    assert changed_keys(cfg, new) == ["budget.explore_window", "explore.explorers"]
    reset = patch_config(new.model_copy(update={}), {"budget": {"project_limit": None}})
    assert reset.budget.project_limit is None
    with pytest.raises(ConfigError):
        patch_config(cfg, {"explore": {"top_k": -5}})


def test_dump_toml_omits_none():
    text = dump_toml(ProjectConfig())
    assert "project_limit" not in text
    assert "mailto" not in text
