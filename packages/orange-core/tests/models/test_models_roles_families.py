"""orange_core.models.roles (plan §5.7 table) and orange_core.models.families."""

from __future__ import annotations

import pytest
from orange_core import i18n
from orange_core.models.errors import RoleUnknown
from orange_core.models.families import LINEAGE_RULES, family_from_model_id, lineage
from orange_core.models.presets import load_presets
from orange_core.models.roles import ROLES, Permission, Tier, base_role, get_role, is_known_role, llm_roles

#: the plan §5.7 table, plus ``approval_reviewer`` (plan D1′: the chat's ``approvals_reviewer = "auto_review"``)
PLAN_ROLES = (
    "orchestrator", "direction_clarifier", "approval_reviewer", "explorer", "literature_scout", "novelty_critic", "judge",
    "venue_assessor", "experiment_designer", "experiment_engineer", "run_monitor", "data_analyst",
    "writer", "typesetter", "citation_verifier", "reviewer", "outliner", "section_writer", "latex_fixer",
    "methods_reviewer", "citation_reviewer", "review_panel", "area_chair", "embedder", "reranker",
)  # fmt: skip

EXPECTED_TIERS = {
    "orchestrator": Tier.STRONG_REASONING,
    "direction_clarifier": Tier.STRONG_REASONING,
    "approval_reviewer": Tier.MID,
    "explorer": Tier.MID,
    "literature_scout": Tier.CHEAP_LONG_CONTEXT,
    "novelty_critic": Tier.STRONG_REASONING,
    "judge": Tier.STRONG_REASONING,
    "venue_assessor": Tier.STRONG_REASONING,
    "experiment_designer": Tier.STRONG_REASONING,
    "experiment_engineer": Tier.CODING,
    "run_monitor": Tier.NONE,
    "data_analyst": Tier.CODING,
    "writer": Tier.WRITING,
    "typesetter": Tier.CHEAP_LONG_CONTEXT,
    "citation_verifier": Tier.CHEAP_LONG_CONTEXT,
    "reviewer": Tier.STRONG_REASONING,
    "outliner": Tier.STRONG_REASONING,
    "section_writer": Tier.WRITING,
    "latex_fixer": Tier.CODING,
    "methods_reviewer": Tier.STRONG_REASONING,
    "citation_reviewer": Tier.STRONG_REASONING,
    "review_panel": Tier.STRONG_REASONING,
    "area_chair": Tier.STRONG_REASONING,
    "embedder": Tier.LOCAL_SMALL,
    "reranker": Tier.LOCAL_SMALL,
}


def test_registry_covers_plan_table_in_order() -> None:
    assert tuple(ROLES) == PLAN_ROLES


@pytest.mark.parametrize("role", PLAN_ROLES)
def test_role_tier_and_labels(role: str) -> None:
    spec = ROLES[role]
    assert spec.tier is EXPECTED_TIERS[role]
    assert spec.permissions
    for locale in ("en", "zh-CN"):
        for key in (spec.name_key, spec.description_key, spec.tier_key):
            assert i18n.t(key, locale) != key, (locale, key)


def test_permission_and_tier_labels_exist() -> None:
    for locale in ("en", "zh-CN"):
        for perm in Permission:
            assert i18n.t(f"models.permission.{perm.value}", locale) != f"models.permission.{perm.value}"
        for tier in Tier:
            assert i18n.t(f"models.tier.{tier.value}", locale) != f"models.tier.{tier.value}"


def test_provider_labels_exist_for_every_preset() -> None:
    for pid in load_presets():
        for locale in ("en", "zh-CN"):
            assert i18n.t(f"models.provider.{pid}", locale) != f"models.provider.{pid}"


def test_special_rules() -> None:
    assert (
        ROLES["judge"].needs_panel
        and ROLES["judge"].panel_min_size == 3
        and ROLES["judge"].panel_min_families == 2
    )
    assert ROLES["reviewer"].must_differ_from == ("writer", "section_writer")
    for role in ("methods_reviewer", "citation_reviewer"):  # the review stage (docs/dev/WRITING.md part 3)
        assert ROLES[role].must_differ_from == ("writer", "section_writer")
    panel = ROLES["review_panel"]
    assert panel.needs_panel and (panel.panel_min_size, panel.panel_min_families) == (2, 2)
    assert not ROLES["area_chair"].needs_panel
    for role in ("review_panel", "area_chair"):
        assert ROLES[role].must_differ_from == ("writer", "section_writer")
    assert ROLES["novelty_critic"].prefer_differ_from == ("explorer",)
    assert ROLES["explorer"].instances == 3
    assert not ROLES["run_monitor"].uses_llm
    assert ROLES["embedder"].kind == "embedding" and ROLES["reranker"].kind == "reranking"
    assert Permission.NO_SHELL in ROLES["literature_scout"].permissions
    assert {Permission.SANDBOXED, Permission.NO_API_KEYS, Permission.NETWORK_ALLOWLIST} <= set(
        ROLES["experiment_engineer"].permissions
    )
    assert Permission.ORANGE_TOOLS_ONLY in ROLES["orchestrator"].permissions
    for spec in ROLES.values():
        for other in (*spec.must_differ_from, *spec.prefer_differ_from):
            assert other in ROLES
    assert {r.id for r in llm_roles()} == set(PLAN_ROLES) - {"run_monitor", "embedder", "reranker"}


def test_sub_roles() -> None:
    assert base_role("explorer.gap") == "explorer"
    assert base_role("writer") == "writer"
    assert get_role("explorer.transfer") is ROLES["explorer"]
    assert is_known_role("judge.extra") and not is_known_role("poet")
    with pytest.raises(RoleUnknown) as exc:
        get_role("poet")
    assert exc.value.code == "models.role_unknown"
    assert exc.value.details["role"] == "poet"


@pytest.mark.parametrize(
    ("name", "family"),
    [
        ("claude-opus", "claude"),
        ("claude-sonnet", "claude"),
        ("gpt-mini", "gpt"),
        ("gpt-oss", "gpt"),
        ("o", "gpt"),
        ("o-pro", "gpt"),
        ("text-embedding", "gpt"),
        ("gemini-flash", "gemini"),
        ("gemma", "gemini"),
        ("nano-banana", "gemini"),
        ("deepseek-pro", "deepseek"),
        ("qwen-max", "qwen"),
        ("qwen-coder-flash", "qwen"),
        ("kimi-pro", "kimi"),
        ("glm-flash", "glm"),
        ("glmv-turbo", "glm"),
        ("minimax-m", "minimax"),
        ("seed-pro", "doubao"),
        ("grok-4", "grok"),
        ("magistral", "mistral"),
        ("Codestral", "mistral"),
        ("llama", "llama"),
        ("", None),
        (None, None),
        ("orangeish", None),
    ],
)
def test_lineage(name: str | None, family: str | None) -> None:
    assert lineage(name) == family


@pytest.mark.parametrize(
    ("model_id", "family"),
    [
        ("qwen3:8b", "qwen"),
        ("Qwen/Qwen3-32B", "qwen"),
        ("deepseek-ai/DeepSeek-V3", "deepseek"),
        ("zai-org/GLM-4.6", "glm"),
        ("thudm/something-new", "glm"),
        ("meta-llama/Llama-3.3-70B-Instruct", "llama"),
        ("x-ai/grok-4", "grok"),
        ("bytedance-seed/seed-oss-36b", "doubao"),
        ("acme/unknown", None),
        ("unknown", None),
    ],
)
def test_family_from_model_id(model_id: str, family: str | None) -> None:
    assert family_from_model_id(model_id) == family


def test_lineage_rules_are_anchored() -> None:
    for pattern, _family in LINEAGE_RULES:
        assert pattern.pattern.startswith("^")
