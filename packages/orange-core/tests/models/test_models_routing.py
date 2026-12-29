"""orange_core.models.routing: three-level routing, panels, family constraints, privacy."""

from __future__ import annotations

import itertools
from typing import Any

import pytest
from orange_core.config import AppConfig, ModelsSection, ProjectConfig, ProviderConfig
from orange_core.models.catalog import ModelCatalog
from orange_core.models.errors import (
    FamilyConflict,
    InvalidModelRef,
    LocalOnlyViolation,
    PanelSingleFamily,
    PanelTooSmall,
    PanelUnset,
    RoleUnknown,
    RoleUnset,
    RoleWithoutModel,
    RoutingError,
)
from orange_core.models.routing import (
    RoutePlan,
    RouteSource,
    check_constraints,
    plan_panel,
    resolve_all,
    resolve_panel,
    resolve_role,
    set_command,
)
from orange_core.runtime_api import ModelRef

DS = "deepseek:deepseek-v4-pro"
GLM = "zai:glm-5.3"
QWEN = "dashscope:qwen4-max"
CLAUDE = "anthropic:claude-opus-4-5-20251101"
KIMI = "moonshot:kimi-k3"
LOCAL_QWEN = "ollama:qwen3:8b"
LOCAL_LLAMA = "ollama:llama3.3:70b"


@pytest.fixture(scope="module")
def catalog() -> ModelCatalog:
    return ModelCatalog.load(overrides=[])


def app_cfg(**models: Any) -> AppConfig:
    return AppConfig(models=ModelsSection(**models))


def project_cfg(local_only: bool = False, **models: Any) -> ProjectConfig:
    cfg = ProjectConfig(models=ModelsSection(**models))
    cfg.privacy.local_models_only = local_only
    return cfg


# --- three-level precedence ----------------------------------------------------------------------------


@pytest.mark.parametrize(("task", "project", "app"), list(itertools.product([False, True], repeat=3)))
def test_precedence_exhaustive(catalog: ModelCatalog, task: bool, project: bool, app: bool) -> None:
    a = app_cfg(roles={"explorer": DS} if app else {})
    p = project_cfg(roles={"explorer": GLM} if project else {})
    override = QWEN if task else None
    if not (task or project or app):
        with pytest.raises(RoleUnset):
            resolve_role("explorer", app=a, project=p, task_override=override, catalog=catalog)
        plan = resolve_role("explorer", app=a, project=p, catalog=catalog, required=False)
        assert plan.source is RouteSource.UNSET and plan.primary is None and plan.models == []
        return
    plan = resolve_role("explorer", app=a, project=p, task_override=override, catalog=catalog)
    expected = (
        (RouteSource.TASK, QWEN) if task else (RouteSource.PROJECT, GLM) if project else (RouteSource.APP, DS)
    )
    assert (plan.source, plan.primary.ref if plan.primary else None) == expected


def test_project_none_uses_app(catalog: ModelCatalog) -> None:
    plan = resolve_role("writer", app=app_cfg(roles={"writer": CLAUDE}), project=None, catalog=catalog)
    assert plan.source is RouteSource.APP and plan.primary == ModelRef.parse(CLAUDE)
    assert plan.configured_as == "writer"
    assert plan.require_primary() == ModelRef.parse(CLAUDE)


def test_task_override_accepts_model_ref(catalog: ModelCatalog) -> None:
    plan = resolve_role("writer", app=app_cfg(), task_override=ModelRef.parse(KIMI), catalog=catalog)
    assert plan.primary == ModelRef.parse(KIMI) and plan.source is RouteSource.TASK


@pytest.mark.parametrize(
    ("project_roles", "app_roles", "expected", "configured_as"),
    [
        ({"explorer.gap": GLM}, {"explorer": DS}, GLM, "explorer.gap"),
        ({}, {"explorer.gap": GLM, "explorer": DS}, GLM, "explorer.gap"),
        ({}, {"explorer": DS}, DS, "explorer"),
        ({"explorer": QWEN}, {"explorer.gap": GLM}, QWEN, "explorer"),  # level beats key specificity
    ],
)
def test_sub_roles(
    catalog: ModelCatalog, project_roles: dict, app_roles: dict, expected: str, configured_as: str
) -> None:
    plan = resolve_role(
        "explorer.gap",
        app=app_cfg(roles=app_roles),
        project=project_cfg(roles=project_roles),
        catalog=catalog,
    )
    assert plan.primary.ref == expected  # type: ignore[union-attr]
    assert plan.configured_as == configured_as
    assert plan.role == "explorer.gap"


# --- fallbacks -----------------------------------------------------------------------------------------


def test_fallbacks_from_most_specific_level_deduped(catalog: ModelCatalog) -> None:
    a = app_cfg(roles={"writer": DS}, fallbacks={"writer": [GLM]})
    p = project_cfg(fallbacks={"writer": [QWEN, DS, QWEN, KIMI]})
    plan = resolve_role("writer", app=a, project=p, catalog=catalog)
    assert plan.source is RouteSource.APP
    assert plan.fallback_source is RouteSource.PROJECT
    assert [m.ref for m in plan.fallbacks] == [QWEN, KIMI]  # primary and duplicates removed
    assert [m.ref for m in plan.models] == [DS, QWEN, KIMI]
    # task override replaces only the primary
    plan2 = resolve_role("writer", app=a, task_override=CLAUDE, catalog=catalog)
    assert plan2.primary.ref == CLAUDE and [m.ref for m in plan2.fallbacks] == [GLM]  # type: ignore[union-attr]


# --- alias pinning --------------------------------------------------------------------------------------


def test_aliases_are_pinned_and_reported(catalog: ModelCatalog) -> None:
    a = app_cfg(
        roles={"reviewer": "anthropic:claude-sonnet-4-5"}, fallbacks={"reviewer": ["deepseek:deepseek-chat"]}
    )
    plan = resolve_role("reviewer", app=a, catalog=catalog)
    assert plan.primary.ref == "anthropic:claude-sonnet-4-5-20250929"  # type: ignore[union-attr]
    codes = {w.code: w for w in plan.warnings}
    assert codes["models.pin.resolved"].details["resolved"] == "anthropic:claude-sonnet-4-5-20250929"
    assert codes["models.pin.unpinned"].ref == "deepseek:deepseek-chat"
    assert [m.ref for m in plan.fallbacks] == ["deepseek:deepseek-chat"]


def test_undated_flagged_and_local_unknown_not(catalog: ModelCatalog) -> None:
    plan = resolve_role("writer", app=app_cfg(roles={"writer": "anthropic:claude-opus-5-5"}), catalog=catalog)
    assert [w.code for w in plan.warnings] == ["models.pin.undated"]
    assert plan.warnings[0].details["release_date"] == "2026-09-22"
    plan2 = resolve_role("writer", app=app_cfg(roles={"writer": LOCAL_QWEN}), catalog=catalog)
    assert plan2.warnings == []
    plan3 = resolve_role("writer", app=app_cfg(roles={"writer": "deepseek:brand-new"}), catalog=catalog)
    assert [w.code for w in plan3.warnings] == ["models.pin.unknown"]


def test_unknown_pin_warning_suppressed_for_known_relay_and_priced_models(catalog: ModelCatalog) -> None:
    from orange_core.config import ModelPrice

    price = ModelPrice(input=1.0, output=2.0)
    a = AppConfig(
        providers={
            "my-relay": ProviderConfig(
                kind="openai-compatible",
                base_url="https://relay.invalid/v1",
                model_prices={"glm-5.4-priced": price},
            ),
            "dashscope": ProviderConfig(
                kind="openai-compatible",
                preset="dashscope",
                model_prices={"qwen-brand-new": price},
            ),
        },
        models=ModelsSection(
            roles={
                "explorer": "my-relay:glm-5.4",
                "writer": "my-relay:glm-5.4-priced",
                "reviewer": "my-relay:glm-typo",
                "outliner": "dashscope:qwen-brand-new",
                "typesetter": "dashscope:qwen-cached-only",
                "literature_scout": "dashscope:qwen-typo",
            },
            panels={"judge": ["my-relay:glm-5.4", "my-relay:claude-opus-5-5", "my-relay:deepseek-v4-pro"]},
        ),
    )
    known = {
        "my-relay": frozenset({"glm-5.4", "claude-opus-5-5", "deepseek-v4-pro"}),
        # Preset providers must ignore cached lists and only suppress models in model_prices.
        "dashscope": frozenset({"qwen-cached-only"}),
    }
    plans = resolve_all(app=a, catalog=catalog, known_models=known)

    def pin_codes(role: str) -> list[str]:
        return [w.code for w in plans[role].warnings if w.code.startswith("models.pin.")]

    assert pin_codes("explorer") == []
    assert pin_codes("writer") == []
    assert pin_codes("judge") == []
    assert pin_codes("reviewer") == ["models.pin.unknown"]
    assert pin_codes("outliner") == []
    assert pin_codes("typesetter") == ["models.pin.unknown"]
    assert pin_codes("literature_scout") == ["models.pin.unknown"]
    # Without known_models, model_prices still suppresses models.pin.unknown while cached-only relay warns.
    without_cache = resolve_role("writer", app=a, catalog=catalog)
    assert [w.code for w in without_cache.warnings if w.code.startswith("models.pin.")] == []
    uncached_relay = resolve_role("explorer", app=a, catalog=catalog)
    assert [w.code for w in uncached_relay.warnings if w.code.startswith("models.pin.")] == ["models.pin.unknown"]


# --- errors ---------------------------------------------------------------------------------------------


def test_role_unset_message_tells_how_to_fix(catalog: ModelCatalog) -> None:
    with pytest.raises(RoleUnset) as exc:
        resolve_role("venue_assessor", app=app_cfg(), project=project_cfg(), catalog=catalog)
    err = exc.value
    assert err.code == "models.role_unset"
    assert isinstance(err, RoutingError)
    assert err.details == {
        "role": "venue_assessor",
        "how": "model",
        "command": "orange model set venue_assessor <provider:model>",
    }
    assert "orange model set venue_assessor <provider:model>" in err.message
    assert set_command("x") == "orange model set x <provider:model>"
    with pytest.raises(RoleUnset):
        RoutePlan(role="writer").require_primary()


def test_unknown_and_non_llm_roles(catalog: ModelCatalog) -> None:
    with pytest.raises(RoleUnknown):
        resolve_role("poet", app=app_cfg(), catalog=catalog)
    # an unknown role that is explicitly configured is accepted (forward compatibility)
    plan = resolve_role("poet", app=app_cfg(roles={"poet": DS}), catalog=catalog)
    assert plan.primary.ref == DS  # type: ignore[union-attr]
    assert resolve_role("poet", app=app_cfg(), task_override=DS, catalog=catalog).source is RouteSource.TASK
    with pytest.raises(RoleWithoutModel) as exc:
        resolve_role("run_monitor", app=app_cfg(roles={"run_monitor": DS}), catalog=catalog)
    assert exc.value.code == "models.role_no_llm"


def test_invalid_refs(catalog: ModelCatalog) -> None:
    with pytest.raises(InvalidModelRef) as exc:
        resolve_role("writer", app=app_cfg(), task_override="no-colon", catalog=catalog)
    assert exc.value.details["level"] == "task"
    a = app_cfg(roles={"writer": DS})
    a.models.fallbacks = {}
    # bypass config validation to simulate a hand-edited bad value
    object.__setattr__(a.models, "fallbacks", {"writer": ["broken"]})
    with pytest.raises(InvalidModelRef):
        resolve_role("writer", app=a, catalog=catalog)


# --- local-only privacy ---------------------------------------------------------------------------------


def test_local_only_project(catalog: ModelCatalog) -> None:
    p = project_cfg(local_only=True, roles={"explorer": DS})
    with pytest.raises(LocalOnlyViolation) as exc:
        resolve_role("explorer", app=app_cfg(), project=p, catalog=catalog)
    assert exc.value.details == {"role": "explorer", "model": DS, "provider": "deepseek", "hint": "none"}
    p2 = project_cfg(
        local_only=True, roles={"explorer": LOCAL_QWEN}, fallbacks={"explorer": [DS, LOCAL_LLAMA]}
    )
    plan = resolve_role("explorer", app=app_cfg(), project=p2, catalog=catalog)
    assert [m.ref for m in plan.fallbacks] == [LOCAL_LLAMA]
    assert [w.code for w in plan.warnings] == ["models.warning.local_only_dropped"]
    # a model server on the network is accepted only when the user flagged it as their own
    p3 = project_cfg(local_only=True, roles={"explorer": "lab:qwen3-32b"})
    unflagged = AppConfig(providers={"lab": ProviderConfig(kind="local", base_url="http://10.1.2.3:8000/v1")})
    with pytest.raises(LocalOnlyViolation) as exc:
        resolve_role("explorer", app=unflagged, project=p3, catalog=catalog)
    # the refusal says how to mark the server as the user's own
    assert exc.value.details["hint"] == "self_hosted" and exc.value.details["provider"] == "lab"
    a = AppConfig(
        providers={
            "lab": ProviderConfig(
                kind="local", base_url="http://10.1.2.3:8000/v1", self_hosted=True, self_hosted_host="10.1.2.3"
            )
        }
    )
    assert resolve_role("explorer", app=a, project=p3, catalog=catalog).primary.ref == "lab:qwen3-32b"  # type: ignore[union-attr]
    # … also a cloud VM the user runs, reached over https with an OpenAI-compatible API
    vm = AppConfig(
        providers={
            "vm": ProviderConfig(
                kind="openai-compatible",
                base_url="https://llm.my-lab.org/v1",
                self_hosted=True,
                self_hosted_host="llm.my-lab.org",
            )
        }
    )
    p4 = project_cfg(local_only=True, roles={"explorer": "vm:qwen3-32b"})
    assert resolve_role("explorer", app=vm, project=p4, catalog=catalog).primary.ref == "vm:qwen3-32b"  # type: ignore[union-attr]
    # repointed to a third-party cloud API (PATCH /config, a hand edit): refused, no self-hosted hint
    # for a plain-http public address either
    groq = vm.model_copy(
        update={
            "providers": {
                "vm": vm.providers["vm"].model_copy(update={"base_url": "https://api.groq.com/openai/v1"})
            }
        }
    )
    with pytest.raises(LocalOnlyViolation) as exc:
        resolve_role("explorer", app=groq, project=p4, catalog=catalog)
    assert exc.value.details["hint"] == "self_hosted"  # groq is not a preset: the user may confirm it
    public = AppConfig(providers={"vm": ProviderConfig(kind="local", base_url="http://8.8.8.8:8000/v1")})
    with pytest.raises(LocalOnlyViolation) as exc:
        resolve_role("explorer", app=public, project=p4, catalog=catalog)
    assert exc.value.details["hint"] == "none"
    # a loopback URL (e.g. an `ssh -L` tunnel) is this computer
    tunnel = AppConfig(providers={"t": ProviderConfig(kind="local", base_url="http://127.0.0.1:8000/v1")})
    p5 = project_cfg(local_only=True, roles={"explorer": "t:qwen3-32b"})
    assert resolve_role("explorer", app=tunnel, project=p5, catalog=catalog).primary.ref == "t:qwen3-32b"  # type: ignore[union-attr]


# --- panels ---------------------------------------------------------------------------------------------


def test_panel_ok_with_sources(catalog: ModelCatalog) -> None:
    a = app_cfg(panels={"judge": [DS, GLM, QWEN]})
    assert [m.ref for m in resolve_panel(app=a, catalog=catalog)] == [DS, GLM, QWEN]
    p = project_cfg(panels={"judge": [CLAUDE, KIMI, DS]})
    plan = plan_panel(app=a, project=p, catalog=catalog)
    assert plan.source is RouteSource.PROJECT
    assert plan.families == {CLAUDE: "claude", KIMI: "kimi", DS: "deepseek"}
    task = plan_panel(app=a, project=p, task_override=[DS, GLM, KIMI], catalog=catalog)
    assert task.source is RouteSource.TASK


def test_panel_unset(catalog: ModelCatalog) -> None:
    with pytest.raises(PanelUnset) as exc:
        resolve_panel(app=app_cfg(), project=project_cfg(), catalog=catalog)
    assert exc.value.details["min_size"] == 3 and exc.value.details["min_families"] == 2


@pytest.mark.parametrize(
    "members",
    [
        [DS, GLM],
        [DS, DS, GLM],  # duplicates do not count
        [DS, "deepseek:deepseek-v4-pro", GLM],
        [],
    ],
)
def test_panel_too_small(catalog: ModelCatalog, members: list[str]) -> None:
    with pytest.raises(PanelTooSmall) as exc:
        resolve_panel(app=app_cfg(), task_override=members, catalog=catalog)
    assert exc.value.code == "models.panel_too_small"
    assert exc.value.details["size"] == len(set(members))
    assert exc.value.details["min_size"] == 3


@pytest.mark.parametrize(
    "members",
    [
        ["anthropic:claude-opus-5-5", "anthropic:claude-sonnet-5-5", "anthropic:claude-haiku-5-5"],
        # same lineage through different providers
        ["zai:glm-5.3", "dashscope:glm-5.2", "volcengine:glm-5-2-260617"],
        # unknown families never count
        ["vllm:a", "vllm:b", DS],
    ],
)
def test_panel_single_family(catalog: ModelCatalog, members: list[str]) -> None:
    with pytest.raises(PanelSingleFamily) as exc:
        resolve_panel(app=app_cfg(), task_override=members, catalog=catalog)
    assert exc.value.code == "models.panel_single_family"
    assert exc.value.details["family_count"] < 2


def test_panel_unknown_family_member_allowed_with_warning(catalog: ModelCatalog) -> None:
    plan = plan_panel(app=app_cfg(), task_override=[DS, GLM, "vllm:house"], catalog=catalog)
    assert plan.families["vllm:house"] is None
    assert [w.code for w in plan.warnings] == ["models.warning.family_unknown"]


def test_panel_custom_thresholds_and_aliases(catalog: ModelCatalog) -> None:
    members = resolve_panel(
        "pairwise",
        app=app_cfg(panels={"pairwise": ["anthropic:claude-sonnet-4-5", DS]}),
        catalog=catalog,
        min_size=2,
    )
    assert [m.ref for m in members] == ["anthropic:claude-sonnet-4-5-20250929", DS]


def test_panel_local_only(catalog: ModelCatalog) -> None:
    p = project_cfg(local_only=True, panels={"judge": [LOCAL_QWEN, LOCAL_LLAMA, DS]})
    with pytest.raises(LocalOnlyViolation):
        resolve_panel(app=app_cfg(), project=p, catalog=catalog)


# --- family constraints ---------------------------------------------------------------------------------


def test_reviewer_must_differ_from_writer(catalog: ModelCatalog) -> None:
    a = app_cfg(roles={"writer": "anthropic:claude-opus-5-5", "reviewer": "anthropic:claude-sonnet-5-5"})
    plan = resolve_role("reviewer", app=a, catalog=catalog)
    with pytest.raises(FamilyConflict) as exc:
        check_constraints(plan, app=a, catalog=catalog)
    assert exc.value.code == "models.same_family"
    assert exc.value.details["family"] == "claude"
    assert exc.value.details["other_role"] == "writer"
    # symmetric: checking the writer finds the reviewer
    writer = resolve_role("writer", app=a, catalog=catalog)
    with pytest.raises(FamilyConflict):
        check_constraints(writer, app=a, catalog=catalog)
    issues = check_constraints(plan, app=a, catalog=catalog, strict=False)
    assert [(i.code, i.strength, i.family) for i in issues] == [
        ("models.constraint.same_family", "required", "claude")
    ]


def test_reviewer_different_family_ok_and_fallback_warning(catalog: ModelCatalog) -> None:
    a = app_cfg(
        roles={"writer": CLAUDE, "reviewer": DS},
        fallbacks={"reviewer": ["anthropic:claude-opus-5-5", GLM]},
    )
    plan = resolve_role("reviewer", app=a, catalog=catalog)
    issues = check_constraints(plan, app=a, catalog=catalog)
    assert [(i.code, i.ref) for i in issues] == [
        ("models.constraint.fallback_same_family", "anthropic:claude-opus-5-5")
    ]


def test_constraints_with_explicit_other_plans(catalog: ModelCatalog) -> None:
    a = app_cfg()
    reviewer = RoutePlan(role="reviewer", primary=ModelRef.parse(DS), source=RouteSource.TASK)
    writer = RoutePlan(
        role="writer", primary=ModelRef.parse("deepseek:deepseek-flash"), source=RouteSource.TASK
    )
    with pytest.raises(FamilyConflict):
        check_constraints(reviewer, app=a, catalog=catalog, others={"writer": writer})
    assert check_constraints(reviewer, app=a, catalog=catalog) == []  # writer unset → nothing to compare


def test_novelty_critic_preference_is_a_warning(catalog: ModelCatalog) -> None:
    a = app_cfg(roles={"explorer": DS, "novelty_critic": "deepseek:deepseek-flash"})
    plan = resolve_role("novelty_critic", app=a, catalog=catalog)
    issues = check_constraints(plan, app=a, catalog=catalog)
    assert [(i.code, i.strength, i.other_role) for i in issues] == [
        ("models.constraint.same_family", "preferred", "explorer")
    ]
    explorer_issues = check_constraints(
        resolve_role("explorer.gap", app=a, catalog=catalog), app=a, catalog=catalog
    )
    assert [i.other_role for i in explorer_issues] == ["novelty_critic"]
    ok = app_cfg(roles={"explorer": DS, "novelty_critic": CLAUDE})
    assert (
        check_constraints(resolve_role("novelty_critic", app=ok, catalog=catalog), app=ok, catalog=catalog)
        == []
    )


def test_unknown_family_cannot_be_verified(catalog: ModelCatalog) -> None:
    a = app_cfg(roles={"writer": "vllm:house-writer", "reviewer": DS})
    issues = check_constraints(resolve_role("reviewer", app=a, catalog=catalog), app=a, catalog=catalog)
    assert [i.code for i in issues] == ["models.constraint.family_unknown"]


def test_one_model_is_one_family_even_when_its_family_is_unknown(catalog: ModelCatalog) -> None:
    for writer, reviewer in (("vllm:house-writer", "vllm:house-writer"), ("ollama:house-writer", "vllm:house-writer"),
                             ("deepseek:deepseek-chat", "openrouter:deepseek/deepseek-chat")):  # fmt: skip
        a = app_cfg(roles={"writer": writer, "reviewer": reviewer})
        with pytest.raises(FamilyConflict) as exc:
            check_constraints(resolve_role("reviewer", app=a, catalog=catalog), app=a, catalog=catalog)
        assert exc.value.details["other_role"] == "writer", (writer, reviewer)
    # a fallback that is the writer's very model is reported like one of its family
    a = app_cfg(roles={"writer": "vllm:house-writer", "reviewer": DS}, fallbacks={"reviewer": ["ollama:house-writer"]})
    issues = check_constraints(resolve_role("reviewer", app=a, catalog=catalog), app=a, catalog=catalog)
    assert [i.code for i in issues] == ["models.constraint.family_unknown"]  # the primaries cannot be compared
    known = app_cfg(roles={"writer": CLAUDE, "reviewer": DS}, fallbacks={"reviewer": [CLAUDE]})
    issues = check_constraints(resolve_role("reviewer", app=known, catalog=catalog), app=known, catalog=catalog)
    assert [(i.code, i.ref) for i in issues] == [("models.constraint.fallback_same_family", CLAUDE)]


def test_unconstrained_and_unset_plans(catalog: ModelCatalog) -> None:
    a = app_cfg(roles={"orchestrator": DS})
    assert (
        check_constraints(resolve_role("orchestrator", app=a, catalog=catalog), app=a, catalog=catalog) == []
    )
    assert check_constraints(RoutePlan(role="reviewer"), app=a, catalog=catalog) == []


# --- resolve_all ----------------------------------------------------------------------------------------


def test_resolve_all(catalog: ModelCatalog) -> None:
    a = app_cfg(roles={"writer": DS})
    object.__setattr__(a.models, "roles", {"writer": DS, "reviewer": "broken"})
    plans = resolve_all(app=a, catalog=catalog)
    assert "run_monitor" not in plans
    assert plans["writer"].primary.ref == DS  # type: ignore[union-attr]
    assert plans["orchestrator"].source is RouteSource.UNSET
    assert plans["reviewer"].primary is None
    assert plans["reviewer"].warnings[0].code == "errors.models.invalid_ref"


def test_default_catalog_is_loaded_when_not_given() -> None:
    plan = resolve_role("writer", app=app_cfg(roles={"writer": "anthropic:claude-sonnet-4-5"}))
    assert plan.primary.ref == "anthropic:claude-sonnet-4-5-20250929"  # type: ignore[union-attr]


def test_every_emitted_code_has_a_message(catalog: ModelCatalog) -> None:
    from orange_core import i18n
    from orange_core.models.catalog import Pinning

    codes = [f"models.pin.{p.value}" for p in Pinning] + [
        "models.warning.local_only_dropped",
        "models.warning.family_unknown",
        "models.constraint.same_family",
        "models.constraint.family_unknown",
        "models.constraint.fallback_same_family",
    ]
    for locale in ("en", "zh-CN"):
        for code in codes:
            assert i18n.t(code, locale) != code, (locale, code)
    p = project_cfg(local_only=True, roles={"explorer": LOCAL_QWEN}, fallbacks={"explorer": [DS]})
    [warning] = resolve_role("explorer", app=app_cfg(), project=p, catalog=catalog).warnings
    text = i18n.t(warning.code, "en", **warning.details)
    assert DS in text and "{" not in text
    alias = resolve_role(
        "writer", app=app_cfg(roles={"writer": "anthropic:claude-sonnet-4-5"}), catalog=catalog
    )
    text = i18n.t(alias.warnings[0].code, "zh-CN", **alias.warnings[0].details)
    assert "claude-sonnet-4-5-20250929" in text and "{" not in text


# --- regressions (review round 2) ---------------------------------------------------------------------

PANEL = [DS, GLM, CLAUDE]


def test_resolve_all_reports_a_configured_judge_panel(catalog: ModelCatalog) -> None:
    plans = resolve_all(app=app_cfg(panels={"judge": PANEL}), catalog=catalog)
    judge = plans["judge"]
    assert judge.primary is not None and judge.primary.ref == DS
    assert [m.ref for m in judge.fallbacks] == [GLM, CLAUDE]
    assert judge.source is RouteSource.APP and judge.from_panel
    # the project level wins, as for single roles
    p = project_cfg(panels={"judge": [KIMI, QWEN, CLAUDE]})
    judge = resolve_all(app=app_cfg(panels={"judge": PANEL}), project=p, catalog=catalog)["judge"]
    assert judge.primary.ref == KIMI and judge.source is RouteSource.PROJECT  # type: ignore[union-attr]
    # a single model set for the judge role is ignored: the panel always wins, with a warning
    judge = resolve_all(app=app_cfg(roles={"judge": QWEN}, panels={"judge": PANEL}), catalog=catalog)["judge"]
    assert judge.primary.ref == DS and judge.from_panel  # type: ignore[union-attr]
    ignored = [w for w in judge.warnings if w.code == "models.warning.panel_role_model_ignored"]
    assert len(ignored) == 1 and ignored[0].ref == QWEN
    assert ignored[0].details == {"role": "judge", "ref": QWEN}


def test_resolve_all_panel_role_model_ignored_without_panel(catalog: ModelCatalog) -> None:
    # a lone roles.judge value (no panel) leaves the role unset, but says why
    judge = resolve_all(app=app_cfg(roles={"judge": QWEN}), catalog=catalog)["judge"]
    assert judge.primary is None and judge.source is RouteSource.UNSET and not judge.from_panel
    assert [w.code for w in judge.warnings] == ["models.warning.panel_role_model_ignored"]
    # the project level value is reported too (most specific wins)
    p = project_cfg(roles={"judge": KIMI})
    judge = resolve_all(app=app_cfg(roles={"judge": QWEN}), project=p, catalog=catalog)["judge"]
    assert judge.warnings[0].ref == KIMI


def test_check_panel_validates_size_and_families(catalog: ModelCatalog) -> None:
    from orange_core.models.routing import check_panel

    plan = check_panel("judge", [DS, GLM, CLAUDE], app=app_cfg(), catalog=catalog)
    assert [m.ref for m in plan.members] == [DS, GLM, CLAUDE]
    with pytest.raises(PanelTooSmall):
        check_panel("judge", [DS, GLM], app=app_cfg(), catalog=catalog)
    with pytest.raises(PanelSingleFamily):
        check_panel(
            "judge",
            [DS, "deepseek:deepseek-v4-flash", "dashscope:deepseek-v4-pro"],
            app=app_cfg(),
            catalog=catalog,
        )
    # duplicates are removed; an unknown-family member is allowed with a warning
    plan = check_panel("judge", [DS, DS, GLM, "vllm:house"], app=app_cfg(), catalog=catalog)
    assert [m.ref for m in plan.members] == [DS, GLM, "vllm:house"]
    assert [w.code for w in plan.warnings] == ["models.warning.family_unknown"]


def test_resolve_all_invalid_or_missing_judge_panel(catalog: ModelCatalog) -> None:
    unset = resolve_all(app=app_cfg(), catalog=catalog)["judge"]
    assert unset.primary is None and unset.source is RouteSource.UNSET and unset.warnings == []
    small = resolve_all(app=app_cfg(panels={"judge": [DS, GLM]}), catalog=catalog)["judge"]
    assert small.primary is None and [w.code for w in small.warnings] == ["errors.models.panel_too_small"]
    mono = resolve_all(
        app=app_cfg(panels={"judge": [DS, "deepseek:deepseek-v4-flash", "dashscope:deepseek-v4-pro"]}),
        catalog=catalog,
    )["judge"]
    assert [w.code for w in mono.warnings] == ["errors.models.panel_single_family"]


def test_judge_unset_hint_points_to_the_panel_command(catalog: ModelCatalog) -> None:
    from orange_core import i18n

    with pytest.raises(RoleUnset) as exc:
        resolve_role("judge", app=app_cfg(), catalog=catalog)
    err = exc.value
    assert err.details["how"] == "panel"
    assert err.details["command"].startswith("orange model panel judge ")
    assert err.details["command"].count("<provider:model>") == 3
    assert "orange model set" not in err.message
    for locale in ("en", "zh-CN"):
        text = i18n.t(f"errors.{err.code}", locale, **err.details)
        assert "orange model panel judge" in text and "orange model set" not in text
    with pytest.raises(PanelUnset) as panel_exc:
        resolve_panel("judge", app=app_cfg(), catalog=catalog)
    assert panel_exc.value.details["command"] == err.details["command"]
    text = i18n.t("errors.models.panel_unset", "zh-CN", **panel_exc.value.details)
    assert "orange model panel judge" in text and "{" not in text


def test_panel_error_and_warning_names_distinguish_judge_and_review_panel(catalog: ModelCatalog) -> None:
    from orange_core import i18n

    # review_panel uses 审稿团 / review panel; judge uses 评审团 / judge panel
    for panel, zh_word, zh_other, en_word in (
        ("review_panel", "审稿团", "评审团", "review panel"),
        ("judge", "评审团", "审稿团", "judge panel"),
    ):
        with pytest.raises(PanelUnset) as unset_exc:
            resolve_panel(panel, app=app_cfg(), catalog=catalog)
        zh_unset = i18n.t("errors.models.panel_unset", "zh-CN", **unset_exc.value.details)
        en_unset = i18n.t("errors.models.panel_unset", "en", **unset_exc.value.details)
        assert zh_word in zh_unset and zh_other not in zh_unset
        assert en_word in en_unset

        with pytest.raises(RoleUnset) as role_exc:
            resolve_role(panel, app=app_cfg(), catalog=catalog)
        zh_role = i18n.t("errors.models.role_unset", "zh-CN", **role_exc.value.details)
        en_role = i18n.t("errors.models.role_unset", "en", **role_exc.value.details)
        assert zh_word in zh_role and zh_other not in zh_role
        assert en_word in en_role

        with pytest.raises(PanelTooSmall) as small_exc:
            resolve_panel(panel, app=app_cfg(panels={panel: [DS]}), catalog=catalog)
        zh_small = i18n.t("errors.models.panel_too_small", "zh-CN", **small_exc.value.details)
        en_small = i18n.t("errors.models.panel_too_small", "en", **small_exc.value.details)
        assert zh_word in zh_small and zh_other not in zh_small
        assert en_word in en_small

        members = [DS, "deepseek:deepseek-v4-flash"] if panel == "review_panel" else [
            DS, "deepseek:deepseek-v4-flash", "dashscope:deepseek-v4-pro"
        ]
        with pytest.raises(PanelSingleFamily) as fam_exc:
            resolve_panel(panel, app=app_cfg(panels={panel: members}), catalog=catalog)
        zh_fam = i18n.t("errors.models.panel_single_family", "zh-CN", **fam_exc.value.details)
        en_fam = i18n.t("errors.models.panel_single_family", "en", **fam_exc.value.details)
        assert zh_word in zh_fam and zh_other not in zh_fam
        assert en_word in en_fam

        zh_pr = i18n.t("errors.models.panel_role", "zh-CN", role=panel, min_size=2, min_families=2, command="cmd")
        en_pr = i18n.t("errors.models.panel_role", "en", role=panel, min_size=2, min_families=2, command="cmd")
        assert zh_word in zh_pr and zh_other not in zh_pr
        assert en_word in en_pr

        zh_ign = i18n.t("models.warning.panel_role_model_ignored", "zh-CN", role=panel, ref=DS)
        en_ign = i18n.t("models.warning.panel_role_model_ignored", "en", role=panel, ref=DS)
        assert zh_word in zh_ign and zh_other not in zh_ign
        assert en_word in en_ign

        plan = plan_panel(
            panel,
            app=app_cfg(panels={panel: [DS, GLM, "custom:unknown-model"]}),
            catalog=catalog,
        )
        fam_warn = next(w for w in plan.warnings if w.code == "models.warning.family_unknown")
        zh_fw = i18n.t(fam_warn.code, "zh-CN", **fam_warn.details)
        en_fw = i18n.t(fam_warn.code, "en", **fam_warn.details)
        assert zh_word in zh_fw and zh_other not in zh_fw
        assert en_word in en_fw


def test_novelty_critic_checked_against_explorer_perspectives(catalog: ModelCatalog) -> None:
    a = app_cfg(
        roles={
            "explorer.gap": "deepseek:deepseek-chat",
            "explorer.transfer": "deepseek:deepseek-chat",
            "explorer.data": "deepseek:deepseek-chat",
            "novelty_critic": "deepseek:deepseek-reasoner",
        }
    )
    plan = resolve_role("novelty_critic", app=a, catalog=catalog)
    issues = check_constraints(plan, app=a, catalog=catalog)
    same = [i for i in issues if i.code == "models.constraint.same_family"]
    assert sorted(i.other_role for i in same) == ["explorer.data", "explorer.gap", "explorer.transfer"]
    assert all(i.strength == "preferred" and i.family == "deepseek" for i in same)
    # only one perspective shares the family
    b = app_cfg(
        roles={"explorer.gap": DS, "explorer.data": GLM, "novelty_critic": "deepseek:deepseek-v4-flash"}
    )
    issues = check_constraints(resolve_role("novelty_critic", app=b, catalog=catalog), app=b, catalog=catalog)
    assert [(i.code, i.other_role) for i in issues] == [("models.constraint.same_family", "explorer.gap")]


def test_reviewer_checked_against_writer_sub_roles(catalog: ModelCatalog) -> None:
    a = app_cfg(
        roles={"writer.intro": "anthropic:claude-sonnet-4-5", "reviewer": "anthropic:claude-opus-4-1"}
    )
    plan = resolve_role("reviewer", app=a, catalog=catalog)
    with pytest.raises(FamilyConflict) as exc:
        check_constraints(plan, app=a, catalog=catalog)
    assert exc.value.details["other_role"] == "writer.intro"
    issues = check_constraints(plan, app=a, catalog=catalog, strict=False)
    assert [(i.code, i.other_role, i.strength) for i in issues] == [
        ("models.constraint.same_family", "writer.intro", "required")
    ]
    # the rule holds in the other direction too (a writer sub-role against the reviewer)
    with pytest.raises(FamilyConflict):
        check_constraints(resolve_role("writer.intro", app=a, catalog=catalog), app=a, catalog=catalog)


def test_sub_roles_routing_like_the_base_role_are_reported_once(catalog: ModelCatalog) -> None:
    # project [explore] explorers without their own entries resolve to the base explorer
    p = project_cfg(roles={"explorer": DS, "novelty_critic": "deepseek:deepseek-v4-flash"})
    plan = resolve_role("novelty_critic", app=app_cfg(), project=p, catalog=catalog)
    issues = check_constraints(plan, app=app_cfg(), project=p, catalog=catalog)
    assert [(i.code, i.other_role) for i in issues] == [("models.constraint.same_family", "explorer")]
    # explicit plans for sub-roles are used when given
    others = {
        "explorer.gap": RoutePlan(
            role="explorer.gap", primary=ModelRef.parse(CLAUDE), source=RouteSource.TASK
        )
    }
    a = app_cfg(roles={"explorer.gap": DS, "novelty_critic": "deepseek:deepseek-v4-flash"})
    plan = resolve_role("novelty_critic", app=a, catalog=catalog)
    assert check_constraints(plan, app=a, catalog=catalog, others=others) == []


def test_invalid_ref_message_has_no_raw_level_tokens() -> None:
    from orange_core import i18n

    for level, zh, en in [
        ("task", "本次任务的设置", "task setting"),
        ("project", "项目设置", "project setting"),
        ("app", "应用设置", "app-wide setting"),
    ]:
        details = {"role": "writer", "value": "deepseek", "level": level}
        text_zh = i18n.t("errors.models.invalid_ref", "zh-CN", **details)
        assert zh in text_zh and f"{level} 级" not in text_zh and "app" not in text_zh.replace("provider", "")
        assert en in i18n.t("errors.models.invalid_ref", "en", **details)
