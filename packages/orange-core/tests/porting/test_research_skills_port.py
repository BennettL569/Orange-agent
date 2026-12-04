"""Builtin skill seeds ported from Orchestra Research AI-Research-SKILLs and K-Dense Scientific Agent
Skills (plan §5.8 "K-Dense / Orchestra / AutoResearchClaw / PaperSpine：先做许可证核查再移植", D1′).

Same checks as the EvoSkills port: every ported skill is a valid builtin skill for Orange and for the
Harness, does not shadow or collide with another skill, records its upstream commit, carries the
attribution and the MIT license, stays script-free and keeps no upstream instructions that Orange's
rules forbid (fetching, figure generation through a paid API, adding citations on its own).
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

import pytest
from orange_core import __version__
from orange_core.resources import skills_root
from orange_core.skills import SkillLayer, discover_skills, parse_skill_md
from orange_core.skills.integrity import read_builtin_manifest, scan_skill_files, strict_tree_hash
from orange_core.skills.loader import version_tuple

REPO = Path(__file__).resolve().parents[4]
THIRD_PARTY = REPO / "third_party"
PORTING_DOCS = REPO / "docs" / "porting"

#: Orange name -> (stage, third_party project, attribution name, upstream path)
PORTED = {
    "research-brainstorming": (
        "explore",
        "AI-Research-SKILLs",
        "Orchestra Research AI-Research-SKILLs",
        "21-research-ideation/brainstorming-research-ideas",
    ),
    "creative-research-thinking": (
        "explore",
        "AI-Research-SKILLs",
        "Orchestra Research AI-Research-SKILLs",
        "21-research-ideation/creative-thinking-for-research",
    ),
    "claim-appraisal": (
        "verify",
        "scientific-agent-skills",
        "K-Dense Scientific Agent Skills",
        "skills/scientific-critical-thinking",
    ),
}
#: Upstream reference files copied into claim-appraisal (upstream name -> Orange name)
KDENSE_REFERENCES = {
    "common_biases.md": "common-biases.md",
    "logical_fallacies.md": "logical-fallacies.md",
    "statistical_pitfalls.md": "statistical-pitfalls.md",
    "experimental_design.md": "experimental-design.md",
}
UPSTREAM_NAMES = {path.rsplit("/", 1)[1] for *_, path in PORTED.values()}
CJK = re.compile(r"[一-鿿]")


def upstream_commit(project: str) -> str:
    match = re.search(
        r"\| Commit \| `([0-9a-f]{40})` \|",
        (THIRD_PARTY / project / "UPSTREAM.md").read_text(encoding="utf-8"),
    )
    assert match, f"third_party/{project}/UPSTREAM.md must record the 40-hex commit"
    return match.group(1)


def builtin_skill_names() -> set[str]:
    return {p.name for p in skills_root().iterdir() if (p / "SKILL.md").is_file()}


# --- loading ----------------------------------------------------------------------------------


def test_ported_skills_load_from_the_builtin_layer_without_shadowing() -> None:
    catalog = discover_skills()  # ORANGE_HOME is isolated by the autouse fixture: no user layer
    assert catalog.skipped == []
    builtin = {s.name: s for s in catalog.skills if s.layer is SkillLayer.BUILTIN}
    assert set(PORTED) <= set(builtin)
    assert not set(PORTED) & UPSTREAM_NAMES  # installing the upstream skills cannot collide
    assert len({s.name for s in catalog.skills}) == len(catalog.skills)
    assert not [s for s in catalog.shadowed if s.name in PORTED]
    for name, (stage, *_) in PORTED.items():
        info = builtin[name]
        assert info.shadowed == [] and info.active
        assert info.stage == stage
        assert info.compatible and info.warnings == [], info.warnings  # incl. builtin_unverified
        assert not info.has_scripts and not info.requires_confirmation
        assert info.skill_version == "1"
        assert version_tuple(info.min_version or "") <= version_tuple(__version__)  # type: ignore[operator]


def test_builtin_manifest_lists_the_ported_skills() -> None:
    """content/skills/SHA256SUMS.json was regenerated after the port."""
    manifest = read_builtin_manifest(skills_root()) or {}
    for name in PORTED:
        assert manifest.get(name) == strict_tree_hash(skills_root() / name), name


def test_ported_skills_accepted_by_harness() -> None:
    loader = pytest.importorskip("pydantic_ai_harness.skills._loader")
    for name in PORTED:
        path = skills_root() / name / "SKILL.md"
        skill = loader.parse_skill(path.read_text(encoding="utf-8"), str(path))
        assert skill.name == name
        assert skill.model_invocable and skill.user_invocable  # thinking guidance: offered to the model


# --- front matter and files -------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(PORTED))
def test_front_matter(name: str) -> None:
    parsed = parse_skill_md(skills_root() / name)
    assert parsed.name == name  # equals the folder name
    description = parsed.description
    assert len(description) <= 1024
    assert CJK.search(description) and re.search(r"[A-Za-z]{4,}", description)  # bilingual
    assert "<" not in description and ">" not in description
    assert not re.search(r"[　-鿿＀-￯] [　-鿿＀-￯]", description)  # no space inside a Chinese sentence
    orange = parsed.metadata["orange"]
    stage, project, _, upstream_path = PORTED[name]
    assert orange["stage"] == stage
    assert orange["source"] == f"{project}@{upstream_commit(project)}"
    assert orange["upstream-path"] == upstream_path
    assert parsed.metadata.keys() == {"orange"}  # upstream version / author / tags dropped
    assert parsed.warnings == []


@pytest.mark.parametrize("name", sorted(PORTED))
def test_attribution_license_and_orange_rules(name: str) -> None:
    _, project, display, upstream_path = PORTED[name]
    skill_dir = skills_root() / name
    body = parse_skill_md(skill_dir).body
    assert body.startswith("# ")
    quote: list[str] = []
    for line in body.splitlines()[1:]:
        if line.startswith(">"):
            quote.append(line.lstrip("> "))
        elif quote:
            break
    header = " ".join(" ".join(quote).split())  # the attribution blockquote right below the title
    assert f"Ported from {display}" in header
    assert f"`{upstream_path}`" in header
    assert upstream_commit(project) in header
    assert "MIT License" in header and "LICENSE.txt" in header
    assert f"third_party/{project}/CHANGES.md" in header
    assert not CJK.search(header)
    assert "## Orange rules" in body
    assert (skill_dir / "LICENSE.txt").read_bytes() == (THIRD_PARTY / project / "LICENSE").read_bytes()
    zh = (skill_dir / "references" / "zh-CN.md").read_text(encoding="utf-8")
    assert CJK.search(zh) and upstream_commit(project) in zh and "LICENSE.txt" in zh


@pytest.mark.parametrize("name", sorted(PORTED))
def test_orange_rules_cover_citations_numbers_and_side_effects(name: str) -> None:
    body = parse_skill_md(skills_root() / name).body
    rules = " ".join(body.split("## Orange rules", 1)[1].split("\n## ", 1)[0].split())
    assert "search_literature" in rules and "search_knowledge" in rules
    assert "No invented numbers" in rules
    assert "runs no code, installs nothing" in rules and "writes no files" in rules
    assert re.search(r"[Aa]sk", rules)


@pytest.mark.parametrize("name", sorted(PORTED))
def test_no_scripts_hidden_files_or_upstream_leftovers(name: str) -> None:
    skill_dir = skills_root() / name
    scan = scan_skill_files(skill_dir)
    assert not scan.has_scripts and not scan.has_symlinks and not scan.unreadable
    assert not any(p.name.startswith(".") for p in skill_dir.rglob("*"))
    files = {p.relative_to(skill_dir).as_posix() for p in skill_dir.rglob("*") if p.is_file()}
    assert {"SKILL.md", "LICENSE.txt", "references/zh-CN.md"} <= files
    assert all(f.endswith((".md", ".txt")) for f in files), files
    text = "\n".join((skill_dir / f).read_text(encoding="utf-8") for f in sorted(files) if f.endswith(".md"))
    for leftover in (
        "allowed-tools",
        "compatibility:",
        "scientific-skills:",
        "scientific-schematics",
        "OPENROUTER",
        "OpenRouter",
        "generate_schematic",
        "add the paper to the references",
        "tell the user you did so",
        "review_sources.md)",  # a dangling link to the reference file that is not shipped
    ):
        assert leftover not in text, leftover


@pytest.mark.parametrize("name", sorted(PORTED))
def test_referenced_files_and_skills_resolve(name: str) -> None:
    skill_dir = skills_root() / name
    names = builtin_skill_names()
    for md in [skill_dir / "SKILL.md", *sorted((skill_dir / "references").glob("*.md"))]:
        # the attribution blockquotes name upstream files, which are not part of the Orange skill
        text = "\n".join(
            line for line in md.read_text(encoding="utf-8").splitlines() if not line.startswith(">")
        )
        for ref in re.findall(r"`(references/[\w.-]+\.md)`", text):
            assert (skill_dir / ref).is_file(), f"{md.name}: {ref}"
        for link in re.findall(r"\]\(([^)#]+)\)", text):
            if "://" not in link:
                assert (md.parent / link).resolve().exists(), f"{md.name}: {link}"
        for ref in re.findall(r"`(third_party/[^`]+)`", text):
            assert ref == f"third_party/{PORTED[name][1]}/CHANGES.md", (md.name, ref)
        for token in re.findall(r"skills? `([a-z0-9]+(?:-[a-z0-9]+)+)`", text):
            assert token in names, f"{md.name}: skill {token} is not an Orange skill"


def test_kdense_references_are_upstream_text_with_a_header() -> None:
    project = "scientific-agent-skills"
    upstream = (THIRD_PARTY / project / "UPSTREAM.md").read_text(encoding="utf-8")
    refs = skills_root() / "claim-appraisal" / "references"
    shipped = {p.name for p in refs.glob("*.md")} - {"zh-CN.md"}
    assert shipped == set(KDENSE_REFERENCES.values())
    for upstream_name, orange_name in KDENSE_REFERENCES.items():
        text = (refs / orange_name).read_text(encoding="utf-8")
        head = " ".join(line.lstrip("> ") for line in text.splitlines() if line.startswith(">"))
        head = " ".join(head.split())
        assert f"references/{upstream_name}`" in head and upstream_commit(project) in head
        assert "MIT License" in head and "../LICENSE.txt" in head
        assert f"`claim-appraisal/references/{orange_name}`" in upstream
        assert f"`skills/scientific-critical-thinking/references/{upstream_name}`" in upstream
    body = parse_skill_md(skills_root() / "claim-appraisal").body
    for orange_name in KDENSE_REFERENCES.values():
        assert f"`references/{orange_name}`" in body


# --- third_party records and porting notes ---------------------------------------------------


@pytest.mark.parametrize("project", ["AI-Research-SKILLs", "scientific-agent-skills"])
def test_upstream_and_changes_cover_every_ported_skill(project: str) -> None:
    upstream = (THIRD_PARTY / project / "UPSTREAM.md").read_text(encoding="utf-8")
    changes = (THIRD_PARTY / project / "CHANGES.md").read_text(encoding="utf-8")
    assert "| License | MIT" in upstream and "| NOTICE | none" in upstream
    license_name = "LICENSE.md" if project == "scientific-agent-skills" else "LICENSE"
    digest = hashlib.sha256((THIRD_PARTY / project / "LICENSE").read_bytes()).hexdigest()
    assert f"| `{license_name}` | `{digest}` |" in upstream  # the recorded license is the one we ship
    assert "MIT License" in (THIRD_PARTY / project / "LICENSE").read_text(encoding="utf-8")
    for name, (_, proj, _, upstream_path) in PORTED.items():
        if proj != project:
            continue
        assert f"`{upstream_path}/SKILL.md`" in upstream
        assert f"`{name}/SKILL.md`" in upstream
        assert name in changes
    assert upstream_commit(project) in changes


def test_porting_notes_record_the_decisions() -> None:
    index = (PORTING_DOCS / "README.md").read_text(encoding="utf-8")
    for name in PORTED:
        assert f"`{name}`" in index, name
    paperspine = (PORTING_DOCS / "paperspine.md").read_text(encoding="utf-8")
    assert "not ported" in paperspine and "D11c" in paperspine and re.search(r"[0-9a-f]{40}", paperspine)
    assert not (THIRD_PARTY / "PaperSpine").exists()  # nothing copied, nothing recorded there
    arc = (PORTING_DOCS / "autoresearchclaw.md").read_text(encoding="utf-8")
    assert ".claude/skills/" in arc and "not ported" in arc
    for note in ("orchestra-ai-research-skills.md", "k-dense-scientific-agent-skills.md"):
        text = (PORTING_DOCS / note).read_text(encoding="utf-8")
        assert "What was checked and not taken" in text, note
