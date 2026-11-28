"""The builtin seed skills shipped in content/skills (plan §5.8)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from orange_core import __version__
from orange_core.resources import skills_root
from orange_core.skills import SkillLayer, discover_skills, parse_skill_md
from orange_core.skills.integrity import builtin_skill_hashes, main, read_builtin_manifest
from orange_core.skills.loader import version_tuple

SEEDS = {
    "novelty-check": "verify",
    "research-point-card": "explore",
    "venue-fit-review": "venue",
    "academic-glossary-zh-en": "writing",
}
CJK = re.compile(r"[一-鿿]")


def test_all_seeds_load_from_builtin_layer() -> None:
    catalog = discover_skills()
    assert catalog.skipped == []
    builtin = {s.name: s for s in catalog.skills if s.layer is SkillLayer.BUILTIN}
    assert set(SEEDS) <= set(builtin)
    for name, stage in SEEDS.items():
        info = builtin[name]
        assert info.stage == stage
        assert info.compatible and info.warnings == []
        assert not info.has_scripts and not info.requires_confirmation
        assert info.skill_version == "1"
        assert version_tuple(info.min_version or "") is not None
        assert version_tuple(info.min_version or "") <= version_tuple(__version__)  # type: ignore[operator]


@pytest.mark.parametrize("name", sorted(SEEDS))
def test_seed_frontmatter_and_files(name: str) -> None:
    skill_dir = skills_root() / name
    parsed = parse_skill_md(skill_dir)
    assert len(parsed.description) <= 1024
    assert CJK.search(parsed.description) and re.search(r"[A-Za-z]{4,}", parsed.description)  # bilingual
    assert parsed.body.startswith("# ")
    # the body is English (Chinese only inside glossary tables); references hold the Chinese notes
    first_lines = "\n".join(parsed.body.splitlines()[:5])
    assert not CJK.search(first_lines)
    zh = skill_dir / "references" / "zh-CN.md"
    assert zh.is_file() and CJK.search(zh.read_text(encoding="utf-8"))
    files = sorted(p.relative_to(skill_dir).as_posix() for p in skill_dir.rglob("*") if p.is_file())
    assert files == ["SKILL.md", "references/zh-CN.md"]


def test_seeds_accepted_by_harness() -> None:
    loader = pytest.importorskip("pydantic_ai_harness.skills._loader")
    for name in SEEDS:
        path = skills_root() / name / "SKILL.md"
        skill = loader.parse_skill(path.read_text(encoding="utf-8"), str(path))
        assert skill.name == name and skill.model_invocable


def test_glossary_is_consistent() -> None:
    body = parse_skill_md(skills_root() / "academic-glossary-zh-en").body
    rows = [line for line in body.splitlines() if line.startswith("| ") and not line.startswith("| English")]
    terms: dict[str, str] = {}
    for row in rows:
        cells = [c.strip() for c in row.strip("|").split("|")]
        assert len(cells) == 2, row
        english, chinese = cells
        assert english not in terms, f"duplicate term {english}"
        assert CJK.search(chinese) or "keep" in chinese, row
        terms[english] = chinese
    assert len(terms) >= 80
    renderings = [c for c in terms.values() if "keep" not in c]
    assert len(renderings) == len(set(renderings)), "two English terms share one Chinese rendering"


def test_seed_text_rules() -> None:
    novelty = (skills_root() / "novelty-check" / "SKILL.md").read_text(encoding="utf-8")
    assert "doi:" in novelty and "never from memory" in novelty
    venue = (skills_root() / "venue-fit-review" / "SKILL.md").read_text(encoding="utf-8")
    assert "Never output or imply an acceptance probability" in venue
    for level in ("meets", "borderline", "below", "out_of_scope"):
        assert f"`{level}`" in venue
    card = (skills_root() / "research-point-card" / "SKILL.md").read_text(encoding="utf-8")
    assert "falsif" in card.lower() and "MVE" in card
    # the default caps of plan §5.3, including the per-point LLM budget, in both languages
    assert "≤ 10 CNY of LLM spend per point" in card
    card_zh = (skills_root() / "research-point-card" / "references" / "zh-CN.md").read_text(encoding="utf-8")
    assert "每个点的 LLM 费用不超过 10 元" in card_zh


@pytest.mark.parametrize("name", sorted(SEEDS))
def test_seed_descriptions_have_no_folding_spaces_in_chinese(name: str) -> None:
    """Regression: folded YAML (>-) turned a line break inside a Chinese sentence into a space."""
    description = parse_skill_md(skills_root() / name).description
    assert not re.search(r"[\u3000-\u9fff\uff00-\uffef] [\u3000-\u9fff\uff00-\uffef]", description)


def test_shipped_integrity_manifest_matches_the_seeds() -> None:
    """content/skills/SHA256SUMS.json (plan §5.8: L0 verified with SHA-256) is up to date.
    Regenerate with: uv run python -m orange_core.skills.manifest"""
    root = skills_root()
    assert read_builtin_manifest(root) == builtin_skill_hashes(root)
    # ported skills (docs/porting) ship alongside the four original seeds
    assert set(SEEDS) <= set(read_builtin_manifest(root) or {})
    assert main(["--check"]) == 0


def test_seed_dirs_contain_no_stray_files() -> None:
    root: Path = skills_root()
    for name in SEEDS:
        assert not any(p.name.startswith(".") for p in (root / name).rglob("*"))
