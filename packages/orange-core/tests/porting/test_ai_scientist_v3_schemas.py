"""Contract schemas ported from SakanaAI/AI-Scientist-v3 (plan D1′ "契约 schema").

Valid upstream examples must pass; the schema-expressible invalid cases of the upstream tests
(``tests/paper/test_paper_review.py``, ``tests/final_evaluation/test_evaluation_evidence.py``) and of
the upstream validators must fail.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from orange_core.points.model import ResearchPoint
from orange_core.venues.schema import VenueProfile

REPO = Path(__file__).resolve().parents[4]
SCHEMAS = REPO / "schemas" / "third_party" / "ai-scientist-v3"
EXAMPLES = SCHEMAS / "examples"
UPSTREAM = REPO / "third_party" / "AI-Scientist-v3" / "UPSTREAM.md"
MAPPING = REPO / "docs" / "porting" / "ai-scientist-v3.md"

CONTRACTS = [
    "idea_bundle",
    "target_rubrics",
    "evaluation_evidence",
    "claims_grounding",
    "paper_review",
    "venue",
]
DERIVED = [c for c in CONTRACTS if c != "claims_grounding"]

Validate = Callable[[dict[str, Any], Any], list[str]]


def upstream_commit() -> str:
    match = re.search(r"\| Commit \| `([0-9a-f]{40})` \|", UPSTREAM.read_text(encoding="utf-8"))
    assert match, "UPSTREAM.md must record the 40-hex commit"
    return match.group(1)


def schema(name: str) -> dict[str, Any]:
    return json.loads((SCHEMAS / f"{name}.schema.json").read_text(encoding="utf-8"))


def example(name: str) -> Any:
    path = EXAMPLES / name
    text = path.read_text(encoding="utf-8")
    return yaml.safe_load(text) if path.suffix == ".yaml" else json.loads(text)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# --- the schemas themselves -------------------------------------------------------------------


def test_exactly_the_planned_contracts_are_ported() -> None:
    assert sorted(p.name for p in SCHEMAS.glob("*.schema.json")) == sorted(
        f"{c}.schema.json" for c in CONTRACTS
    )


@pytest.mark.parametrize("name", CONTRACTS)
def test_schema_is_valid_draft7(name: str, check_schema: Callable[[dict[str, Any]], list[str]]) -> None:
    data = schema(name)
    assert check_schema(data) == []
    assert data["title"]


@pytest.mark.parametrize("name", DERIVED)
def test_derived_schema_names_its_upstream_source(name: str) -> None:
    data = schema(name)
    comment = data["$comment"]
    assert f"SakanaAI/AI-Scientist-v3@{upstream_commit()}" in comment
    assert "Apache-2.0" in comment and "Sakana AI" in comment
    assert "Not expressible" in comment  # every derived schema lists what it cannot check
    assert data["$id"].endswith(f"/ai-scientist-v3/{name}.schema.json")
    assert data["description"]


def test_verbatim_files_are_byte_identical_to_upstream() -> None:
    """Files UPSTREAM.md records as verbatim copies still have the upstream sha256."""
    upstream = UPSTREAM.read_text(encoding="utf-8")
    verbatim = {
        SCHEMAS
        / "claims_grounding.schema.json": "d2e751eb5c2aca0ccd3a1ff56b55cea7946edf8b61d86c2328edf1603a04ad56",
        EXAMPLES
        / "idea_bundle.circpack.json": "ba413d1913d1909315b1bc27aada0b0564b9333e4396db97982c63e3f20c4b6e",
        EXAMPLES
        / "target_rubrics.circpack.json": "931fe43f516c4e338847e80b6eab747e43a500ad7525b2c43dc52893addf97ca",
        EXAMPLES / "venue.iclr.yaml": "90c8b63e0d317f40c865641f8174b0ae0dc19605276f180036c39753e958d0fd",
        EXAMPLES / "venue.alife.yaml": "d34f5eb64b1ddf97a0e284213d93b0f6652e2c5e4e556154c929810f0209bb30",
        SCHEMAS / "LICENSE": "420f6e94d4266a7628735be654b7a99ead74976feb9e99f50bd834d92d03b6e5",
        UPSTREAM.parent / "LICENSE": "420f6e94d4266a7628735be654b7a99ead74976feb9e99f50bd834d92d03b6e5",
    }
    for path, digest in verbatim.items():
        assert sha256(path) == digest, path
        assert digest in upstream, f"{path.name}: hash not recorded in UPSTREAM.md"


def test_rubric_definitions_are_shared_verbatim() -> None:
    """idea_bundle embeds the rubric definition of target_rubrics; the two copies must not drift."""
    bundle, rubrics = schema("idea_bundle"), schema("target_rubrics")
    assert bundle["definitions"] == rubrics["definitions"]
    assert bundle["properties"]["target_rubrics"]["allOf"] == rubrics["allOf"]


# --- valid examples ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("contract", "file"),
    [
        ("idea_bundle", "idea_bundle.circpack.json"),
        ("target_rubrics", "target_rubrics.circpack.json"),
        ("evaluation_evidence", "evaluation_evidence.example.json"),
        ("claims_grounding", "claims_grounding.example.json"),
        ("paper_review", "paper_review.example.json"),
        ("venue", "venue.iclr.yaml"),
        ("venue", "venue.alife.yaml"),
    ],
)
def test_upstream_examples_are_valid(contract: str, file: str, validate: Validate) -> None:
    assert validate(schema(contract), example(file)) == []


def test_example_bundle_rubrics_equal_target_rubrics_file() -> None:
    """Upstream rule: target_rubrics.json is exactly idea_bundle.json.target_rubrics."""
    assert example("idea_bundle.circpack.json")["target_rubrics"] == example("target_rubrics.circpack.json")


def test_every_example_is_used() -> None:
    assert {p.name for p in EXAMPLES.iterdir()} == {
        "idea_bundle.circpack.json",
        "target_rubrics.circpack.json",
        "evaluation_evidence.example.json",
        "claims_grounding.example.json",
        "paper_review.example.json",
        "venue.iclr.yaml",
        "venue.alife.yaml",
    }


# --- invalid payloads -------------------------------------------------------------------------


def _set(data: Any, path: tuple[Any, ...], value: Any) -> Any:
    out = copy.deepcopy(data)
    node = out
    for key in path[:-1]:
        node = node[key]
    if value is _DELETE:
        del node[path[-1]]
    else:
        node[path[-1]] = value
    return out


_DELETE = object()

EVIDENCE_INVALID = [
    # from upstream INVALID_EPISODE_CASES (the JSON-expressible ones)
    (("episodes", 0, "seed"), True),
    (("episodes", 0, "correct"), 1),
    (("episodes", 0, "duration_seconds"), -1),
    (("episodes", 0, "candidate_diagnostics"), {"foo": "not numeric"}),
    (("episodes", 0, "candidate_timeseries"), [{"series_name": "../bad", "step": 0, "value": 1}]),
    (("episodes", 0, "candidate_timeseries"), [{"series_name": "loss", "step": 0.5, "value": 1}]),
    (("episodes", 0, "path"), "/etc/passwd"),
    # from the upstream validator
    (("schema_version",), 2),
    (("episodes",), []),
    (("plane",), "extra top-level key"),
    (("episodes", 0, "seed"), 2**63),
    (("episodes", 0, "candidate_diagnostics"), {".hidden": 1}),
    (("episodes", 0, "candidate_timeseries"), [{"series_name": "loss", "step": 0}]),
    (("episodes", 0, "candidate_timeseries"), [{"series_name": "loss", "step": -1, "value": 1}]),
    (("episodes", 0, "score"), _DELETE),
    # trailing newline: Python's re.search lets '$' match before it (upstream uses fullmatch / \Z)
    (("episodes", 0, "candidate_timeseries"), [{"series_name": "loss\n", "step": 0, "value": 1}]),
    (("episodes", 0, "candidate_diagnostics"), {"loss\n": 1}),
]


@pytest.mark.parametrize(("path", "value"), EVIDENCE_INVALID)
def test_invalid_evaluation_evidence_is_rejected(
    path: tuple[Any, ...], value: Any, validate: Validate
) -> None:
    payload = _set(example("evaluation_evidence.example.json"), path, value)
    assert validate(schema("evaluation_evidence"), payload)


def _major(**changes: Any) -> dict[str, Any]:
    return {**example("paper_review.example.json")["major_comments"][0], **changes}


REVIEW_INVALID = [
    # from upstream INCONSISTENT_REVIEW_PAYLOADS (duplicate ids are not expressible in JSON Schema)
    ("pass_with_major_comments", {"status": "pass", "score": {"value": 7, "label": "accept"}}),
    ("revise_without_major_comments", {"major_comments": [], "score": {"value": 6, "label": "weak_accept"}}),
    ("revise_with_major_comments_omitted", {"major_comments": _DELETE}),
    ("major_comment_without_evidence", {"major_comments": [_major(id="missing-proof", evidence=[])]}),
    (
        "major_comment_evidence_omitted",
        {"major_comments": [{k: v for k, v in _major().items() if k != "evidence"}]},
    ),
    # from the Pydantic models
    ("unknown_status", {"status": "accept"}),
    ("score_too_low", {"score": {"value": 0, "label": "x"}}),
    ("score_too_high", {"score": {"value": 11, "label": "x"}}),
    ("score_not_integer", {"score": {"value": 5.5, "label": "x"}}),
    ("blank_summary", {"summary": "   "}),
    ("extra_field", {"verdict": "accept"}),
    ("issue_extra_field", {"major_comments": [_major(severity="high")]}),
    ("issue_blank_requested_change", {"minor_comments": [{**_major(), "requested_change": ""}]}),
]


@pytest.mark.parametrize(("case", "changes"), REVIEW_INVALID, ids=[c for c, _ in REVIEW_INVALID])
def test_invalid_paper_review_is_rejected(case: str, changes: dict[str, Any], validate: Validate) -> None:
    payload = example("paper_review.example.json")
    for key, value in changes.items():
        payload = _set(payload, (key,), value)
    assert validate(schema("paper_review"), payload), case


def test_valid_pass_review_without_comments(validate: Validate) -> None:
    payload = {"status": "pass", "summary": "Ready.", "score": {"value": 8, "label": "accept"}}
    assert validate(schema("paper_review"), payload) == []


def _rubric(**changes: Any) -> dict[str, Any]:
    return {"id": "uses_x", "description": "The program uses X", "type": "implementation", **changes}


IDEA_INVALID = [
    ("missing_plan", ("implementation_plan",), _DELETE),
    ("empty_plan", ("implementation_plan",), []),
    ("blank_plan_item", ("implementation_plan",), ["  "]),
    ("blank_title", ("title",), ""),
    ("unnormalized_id", ("idea_id",), "Idea 1"),
    ("extra_key", ("score",), 1),
    ("rubric_bad_id", ("target_rubrics", 0, "id"), "Bad Id"),
    ("rubric_extra_key", ("target_rubrics", 0, "weight"), 1),
    (
        "verification_on_metric",
        ("target_rubrics", 2, "verification"),
        {"type": "source_contains", "patterns": ["x"]},
    ),
    ("verification_wrong_type", ("target_rubrics", 0, "verification"), {"type": "regex", "patterns": ["x"]}),
    (
        "verification_too_many",
        ("target_rubrics", 0, "verification"),
        {"type": "source_contains", "patterns": ["x"] * 9},
    ),
    ("verification_as_prose", ("target_rubrics", 0, "verification"), "check the source"),
    ("no_metric_rubric", ("target_rubrics",), [_rubric()]),
    ("no_implementation_rubric", ("target_rubrics",), [_rubric(id="score_ok", type="metric")]),
    ("id_trailing_newline", ("idea_id",), "idea_1\n"),
    ("rubric_id_trailing_newline", ("target_rubrics", 0, "id"), "uses_x\n"),
    ("rubric_type_trailing_newline", ("target_rubrics", 0, "type"), "implementation\n"),
    ("rubric_type_with_hyphen", ("target_rubrics", 0, "type"), "code-check"),  # Orange tightening
]


@pytest.mark.parametrize(("case", "path", "value"), IDEA_INVALID, ids=[c for c, _, _ in IDEA_INVALID])
def test_invalid_idea_bundle_is_rejected(
    case: str, path: tuple[Any, ...], value: Any, validate: Validate
) -> None:
    payload = _set(example("idea_bundle.circpack.json"), path, value)
    assert validate(schema("idea_bundle"), payload), case
    if path[0] == "target_rubrics" and len(path) > 1:  # the same rubric list as target_rubrics.json
        assert validate(schema("target_rubrics"), payload["target_rubrics"]), case


def test_valid_rubric_verification_is_accepted(validate: Validate) -> None:
    rubrics = example("target_rubrics.circpack.json")
    rubrics[0]["verification"] = {"type": "source_contains", "patterns": ["def reheat("]}
    assert validate(schema("target_rubrics"), rubrics) == []


VENUE_INVALID = [
    ("upper_case_name", ("name",), "ICLR"),
    ("absolute_brief", ("brief",), "/etc/brief.md"),
    ("dotdot_template", ("template_dir",), "templates/../../etc"),
    ("no_markers", ("latex_markers",), []),
    ("missing_checks", ("checks",), _DELETE),
    ("unknown_check", ("checks",), ["page_count"]),
    ("extra_key", ("deadline",), "2026-01-01"),
    ("budget_without_max", ("page_budget", "max_body_pages"), _DELETE),
    ("budget_zero_pages", ("page_budget", "max_body_pages"), 0),
    ("budget_bool_pages", ("page_budget", "max_body_pages"), True),
    ("budget_zero_ratio", ("page_budget", "min_last_body_page_fill_ratio"), 0),
    ("budget_ratio_above_one", ("page_budget", "min_last_body_page_fill_ratio"), 1.5),
    ("budget_unknown_key", ("page_budget", "max_pages"), 9),
    ("budget_exclude_null", ("page_budget", "exclude_references"), None),
    ("budget_columns_null", ("page_budget", "body_columns"), None),  # upstream: int(None) TypeError
    ("name_trailing_newline", ("name",), "iclr\n"),
    ("brief_trailing_newline", ("brief",), "configs/venue/iclr.md\n"),
]


@pytest.mark.parametrize(("case", "path", "value"), VENUE_INVALID, ids=[c for c, _, _ in VENUE_INVALID])
def test_invalid_venue_is_rejected(case: str, path: tuple[Any, ...], value: Any, validate: Validate) -> None:
    assert validate(schema("venue"), _set(example("venue.iclr.yaml"), path, value)), case


def test_documented_looseness_integer_valued_float_pages(validate: Validate) -> None:
    """JSON Schema 'integer' accepts 9.0 (upstream: type(value) is int); recorded in the $comment."""
    assert (
        validate(schema("venue"), _set(example("venue.iclr.yaml"), ("page_budget", "max_body_pages"), 9.0))
        == []
    )
    assert "9.0" in schema("venue")["$comment"]
    assert "booleans are not accepted" not in schema("venue")["$comment"]  # draft-07 'integer' does that


def test_every_anchored_pattern_rejects_a_trailing_newline() -> None:
    """Each '^…$' pattern sits next to "not": {"pattern": "\\n"} (Python and ECMA-262 then agree)."""

    def walk(node: Any, where: str) -> None:
        if isinstance(node, dict):
            pattern = node.get("pattern")
            if isinstance(pattern, str) and pattern.endswith("$"):
                assert node.get("not") == {"pattern": "\\n"}, where
            for key, value in node.items():
                walk(value, f"{where}.{key}")
        elif isinstance(node, list):
            for i, value in enumerate(node):
                walk(value, f"{where}[{i}]")

    for name in CONTRACTS:
        walk(schema(name), name)


def test_advisory_venue_without_budget_or_author_block(validate: Validate) -> None:
    venue = _set(example("venue.alife.yaml"), ("page_budget",), None)
    venue = _set(venue, ("author_block",), None)
    assert validate(schema("venue"), venue) == []


@pytest.mark.parametrize(
    "payload",
    [
        {"claims": []},
        {"claims": [{"claim": "x"}]},
        {"claims": [{"claim": "x", "source_ids": []}]},
        {"claims": [{"claim": "", "source_ids": ["s1"]}]},
        {"claims": [{"claim": "x", "source_ids": [""]}]},
        {},
    ],
)
def test_invalid_claims_grounding_is_rejected(payload: dict[str, Any], validate: Validate) -> None:
    assert validate(schema("claims_grounding"), payload)


# --- the mapping document ---------------------------------------------------------------------

POINT_FIELDS = [
    "id", "slug", "title", "hypothesis", "method", "validation", "risks", "resources", "ethics_block",
    "closest_work", "problem", "motivation", "claimed_delta", "scores", "rigor", "venue_fit",
    "evidence_type", "reasoning_reviews", "refuted_by", "conclusion",
]  # fmt: skip
VENUE_FIELDS = [
    "id", "template", "length", "warnings", "scope", "review_criteria", "notes", "kind", "venue_type",
    "discipline", "systems", "article_types", "evidence_bar", "weights", "ai_policy", "default_confidence",
]  # fmt: skip


def test_mapping_doc_covers_every_contract_and_real_fields() -> None:
    text = MAPPING.read_text(encoding="utf-8")
    for contract in CONTRACTS:
        assert f"{contract}.schema.json" in text, contract
    for field in POINT_FIELDS:
        assert field in ResearchPoint.model_fields, field
        assert re.search(rf"`(ResearchPoint\.)?{field}[`.]", text), field
    for field in VENUE_FIELDS:
        assert field in VenueProfile.model_fields, field
        assert re.search(rf"`{field}[`.]", text), field
    for nested in ("success_threshold", "kill_criteria", "mve_plan"):
        assert nested in ResearchPoint.model_fields["validation"].annotation.model_fields  # type: ignore[union-attr]
        assert nested in text
    assert upstream_commit() in text
