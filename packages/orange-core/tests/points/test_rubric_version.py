"""``RUBRIC_VERSION`` follows the judge prompts (plan §5.20): a change of the scoring prompts' rubric must
come with a new ``RUBRIC_VERSION`` (older scores then become legacy and can be re-scored), and the other
way round."""

from __future__ import annotations

import re
from pathlib import Path

from orange_core.points.scoring import RUBRIC_VERSION

PROMPTS = Path(__file__).resolve().parents[4] / "content" / "prompts" / "judge"
SCORING_PROMPTS = ("score_v1.md", "score_v2.md", "score_v3.md")


def _front_matter_rubric(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    head = text.split("---", 2)[1]
    match = re.search(r"^rubric_version:\s*(\S+)\s*$", head, re.MULTILINE)
    assert match, f"{path.name} has no rubric_version"
    return match.group(1)


def test_rubric_version_matches_the_judge_prompts() -> None:
    versions = {name: _front_matter_rubric(PROMPTS / name) for name in SCORING_PROMPTS}
    assert len(set(versions.values())) == 1, f"the scoring prompts disagree: {versions}"
    prompt_version = next(iter(versions.values()))
    assert RUBRIC_VERSION == f"rubric-{prompt_version}", (
        "the judge prompts' rubric_version changed: bump RUBRIC_VERSION in orange_core/points/scoring.py "
        "(older scores become legacy and 'orange point rescore' re-scores them)"
    )
