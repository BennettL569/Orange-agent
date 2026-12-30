"""DEMO mode: deterministic, offline stand-ins for every LLM step and for literature search.

orange-server uses this when ``ORANGE_RUNTIME=demo``: the whole flow (direction → scan → scope
question → rounds → candidates → verification → venue fit → report) runs without any model provider
or network access. Everything an LLM would have written is clearly marked ``[DEMO]``.

* :func:`build_demo_runtime` → :class:`~orange_core.testing.FakeRuntime` whose default handler
  dispatches on the prompt id of each call (``call.prompt_ref``) and derives a plausible output from
  the rendered prompt (hash-based, so the same input always gives the same output). The writing
  roles' prompts are answered by :mod:`orange_core.papers.writing_demo`.
* :func:`demo_app_config` → an :class:`~orange_core.config.AppConfig` routing every role to demo
  model ids from distinct families (a valid judge panel), so routing and panel rules still apply.
* :func:`demo_literature` → an offline :class:`~orange_core.literature.LiteratureService` over the
  literature fixtures of the repository (``packages/orange-core/tests/fixtures/literature``), or a
  small embedded list of well-known papers when the fixtures are not available (installed wheel).
  It never touches the network.
* :class:`DemoProvider` and :class:`DemoTrace` simulate the remote side for the M0 crash drill
  (``scripts/m0_crash_drill.py``): latency per model call and per literature search, and an
  append-only JSONL trace of every request. The ``llm`` request lines carry the usage and price of
  each call, so the trace doubles as the demo provider's bill. Billing is conservative: a request is
  billed when the provider receives it, also when its response never reaches Orange (the server
  was killed meanwhile).
"""

from __future__ import annotations

import asyncio
import hashlib
import itertools
import json
import logging
import os
import re
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, ClassVar

from pydantic import BaseModel

from orange_core.config import AppConfig, LiteratureSection, ModelsSection
from orange_core.literature import LiteratureHttp, LiteratureService, Work, WorkIds
from orange_core.literature.http import CORE_SOURCES, record_literature_call
from orange_core.literature.sources.base import SourceSearch
from orange_core.literature.testing import CorpusSource, FakeLiteratureService
from orange_core.runtime_api import AgentCall, AgentResult, NeedsInput, QuestionCategory
from orange_core.testing import FakeRuntime, FakeRuntimeError

__all__ = [
    "DEMO_MODELS",
    "DEMO_PANEL",
    "DEMO_TAG",
    "DemoProvider",
    "DemoTrace",
    "build_demo_runtime",
    "demo_app_config",
    "demo_handler",
    "demo_literature",
    "demo_works",
]

log = logging.getLogger(__name__)

DEMO_TAG = "[DEMO]"

#: Role → demo model (``provider:model``); model ids map to real families so diversity rules apply.
DEMO_MODELS: dict[str, str] = {
    "orchestrator": "demo:claude-demo-1",
    "direction_clarifier": "demo:claude-demo-1",
    "explorer": "demo:deepseek-demo-1",
    "literature_scout": "demo:qwen-demo-1",
    "novelty_critic": "demo:gpt-demo-1",
    "venue_assessor": "demo:qwen-demo-1",
    "judge": "demo:gpt-demo-1",
    # the writing job (orange_core.papers.writing; handlers in orange_core.papers.writing_demo)
    "outliner": "demo:claude-demo-1",
    "section_writer": "demo:deepseek-demo-1",
    "latex_fixer": "demo:qwen-demo-1",
    # the review stage (orange_core.papers.reviewing; handlers in orange_core.papers.review_demo)
    "methods_reviewer": "demo:gpt-demo-1",
    "citation_reviewer": "demo:claude-demo-1",
    # the review panel (off unless switched on; the panel itself is below)
    "review_panel": "demo:gpt-demo-1",
    "area_chair": "demo:qwen-demo-1",
    # approvals of the chat's tool calls (approvals_reviewer = "auto_review")
    "approval_reviewer": "demo:qwen-demo-1",
}
DEMO_PANEL: list[str] = ["demo:gpt-demo-1", "demo:claude-demo-1", "demo:qwen-demo-1"]
DEMO_REVIEW_PANEL: list[str] = ["demo:gpt-demo-1", "demo:claude-demo-1"]


def demo_app_config(base: AppConfig | None = None) -> AppConfig:
    """``base`` (default: empty) with every explore role and the judge panel routed to demo models."""
    app = (base or AppConfig()).model_copy(deep=True)
    panels = {"judge": list(DEMO_PANEL), "review_panel": list(DEMO_REVIEW_PANEL)}
    app.models = ModelsSection(roles=dict(DEMO_MODELS), panels=panels, fallbacks={})
    return app


# ============================================================================================
# helpers
# ============================================================================================


def _h(*parts: Any) -> int:
    digest = hashlib.sha256("\x1f".join(str(p) for p in parts).encode("utf-8")).hexdigest()
    return int(digest[:12], 16)


def _section(text: str, tag: str) -> str:
    """Content of the data block ``<tag>`` … ``</tag>`` (tags on their own lines; mentions of the tag in
    the prompt's prose are ignored)."""
    found = re.findall(rf"^<{tag}>\n(.*?)\n</{tag}>$", text, re.DOTALL | re.MULTILINE)
    return found[-1].strip() if found else ""


def _keys(works_block: str) -> list[str]:
    return re.findall(r"^\[([a-z]+:[^\]\s]+)\]", works_block, re.MULTILINE)


def _titles(works_block: str) -> dict[str, str]:
    return dict(re.findall(r"^\[([a-z]+:[^\]\s]+)\] ([^\n(]+)", works_block, re.MULTILINE))


def _field(card: str, label: str) -> str:
    m = re.search(rf"^{label}: (.*)$", card, re.MULTILINE)
    return m.group(1).strip() if m else ""


def _words(text: str, n: int) -> str:
    words = re.findall(r"[\w\-]+", text)
    return " ".join(words[:n]) if words else "the direction"


_HAS = {
    "problem": (
        "problem",
        "question",
        "challenge",
        "predict",
        "improve",
        "detect",
        "reduce",
        "问题",
        "预测",
        "提升",
    ),
    "method": (
        "method",
        "model",
        "network",
        "transformer",
        "operator",
        "learning",
        "algorithm",
        "方法",
        "模型",
        "网络",
    ),
    "data": ("dataset", "data ", "benchmark", "corpus", "数据"),
    "metric": ("accuracy", "f1", "metric", "error", "auc", "bleu", "rmse", "recall", "指标", "精度", "误差"),
    "compute": ("gpu", "cpu", "compute", "budget", "hour", "算力", "显卡"),
}

_METHODS = (
    "contrastive pre-training with hard negatives",
    "curriculum sampling by estimated difficulty",
    "sparse mixture-of-experts routing",
    "temperature-scaled uncertainty calibration",
    "graph message passing over citation links",
    "dense passage retrieval augmentation",
    "low-rank adapter fine-tuning",
    "pool-based active learning",
    "teacher-student knowledge distillation",
    "do-calculus causal intervention",
    "entropy-minimizing test-time adaptation",
    "self-consistency majority voting",
    "procedurally generated synthetic corpora",
    "block-sparse attention kernels",
    "first-order meta-learning (Reptile)",
    "Bayesian ensembling of checkpoints",
    "chain-of-verification prompting",
)
_TARGETS = (
    "long-tail entity queries",
    "systematically noisy annotations",
    "covariate shift between hospitals",
    "languages with tiny corpora",
    "multi-hop compositional questions",
    "typo-level adversarial perturbations",
    "year-over-year temporal drift",
    "few-shot regimes below fifty labels",
    "legal-to-medical domain transfer",
    "stale encyclopedic knowledge",
    "mutually contradicting source documents",
    "rare-disease case reports",
)
_METRICS = (
    "error rate",
    "expected calibration error",
    "recall@10",
    "macro-F1",
    "robust accuracy",
    "exact match",
)
_THEMES = (
    ("Robust evaluation under shift", "high", "high", "low"),
    ("Efficient methods at small compute", "medium", "medium", "low"),
    ("Data quality and new benchmarks", "medium", "low", "medium"),
    ("Failure analysis and interpretability", "low", "low", "low"),
    ("Scaling and transfer across domains", "high", "high", "high"),
)
_OFFSET = {"gap": 0, "transfer": 5, "data": 11}


# ============================================================================================
# handlers
# ============================================================================================


def _analyze(call: AgentCall[Any]) -> dict[str, Any]:
    direction = _section(call.instructions, "direction")
    answers = _section(call.instructions, "earlier_answers")
    lowered = f" {direction.lower()} "
    checklist = [
        {
            "item": "domain",
            "present": bool(direction.strip()),
            "value": _words(direction, 8),
            "evidence": direction[:80],
        }
    ]
    for item, needles in _HAS.items():
        present = any(n in lowered for n in needles) or f"- {item}:" in answers
        entry: dict[str, Any] = {"item": item, "present": present}
        if present:
            entry["value"] = f"{DEMO_TAG} stated in the direction"
            entry["evidence"] = next((n.strip() for n in needles if n in lowered), item)
        else:
            entry["question"] = f"{DEMO_TAG} Please specify the {item} for this direction."
            entry["suggestions"] = {
                "problem": ["Improve accuracy", "Improve robustness", "Reduce cost"],
                "method": ["Neural networks", "Classical baselines", "Either"],
                "data": ["Public benchmarks only", "Synthetic data", "Our own data"],
                "metric": ["Accuracy / F1", "Error rate", "Calibration"],
                "compute": ["CPU only", "One GPU", "A small cluster"],
            }[item]
        checklist.append(entry)
    return {"checklist": checklist, "summary": f"{DEMO_TAG} Direction about {_words(direction, 10)}."}


def _scan(call: AgentCall[Any]) -> dict[str, Any]:
    direction = _section(call.instructions, "direction")
    works = _section(call.instructions, "works")
    keys = _keys(works)
    topic = _words(direction, 4)
    subs = []
    for i, (theme, heat, competition, compute) in enumerate(_THEMES[:4]):
        chosen = keys[i::4][:3]
        subs.append(
            {
                "title": f"{DEMO_TAG} {theme} for {topic}",
                "summary": f"{DEMO_TAG} {theme} in {topic}: an illustrative sub-direction generated offline.",
                "heat": heat,
                "competition": competition,
                "compute_need": compute,
                "venue_match": ("high", "medium", "medium", "low")[i],
                "key_works": chosen,
                "datasets": [],
                "open_problems": [f"{DEMO_TAG} open problem {i + 1} of {theme.lower()}"],
            }
        )
    return {
        "overview": f"{DEMO_TAG} Offline scan of {topic} over {len(keys)} retrieved works.",
        "subdirections": subs,
    }


_TITLE_TEMPLATES = {
    "gap": (
        "Does {method} survive {target}?",
        "Untested assumption: {method} under {target}",
        "Where {method} breaks: {target}",
    ),
    "transfer": (
        "Porting {method} to {target}",
        "{method} borrowed for {target}",
        "Cross-field transfer: {method} meets {target}",
    ),
    "data": (
        "Benchmark probing {target} via {method}",
        "New stress suite: {target} against {method}",
        "Measuring {target} where {method} is assumed",
    ),
}
_HYPOTHESES = (
    "{method} cuts {metric} by {gain} percent once {target} appear; smaller gains refute it.",
    "Under {target}, {metric} improves {gain} points with {method}, otherwise the idea fails.",
    "{target} expose a {gain} point {metric} gap that {method} closes.",
    "Adding {method} keeps {metric} stable ({gain} point tolerance) across {target}.",
)


def _explore(call: AgentCall[Any], perspective: str) -> dict[str, Any]:
    direction = _section(call.instructions, "direction")
    m = re.search(r"exploration round (\d+)", call.instructions)
    rnd = int(m.group(1)) if m else 1
    m = re.search(r"at most (\d+) research idea cards", call.instructions)
    max_cards = int(m.group(1)) if m else 2
    subs = re.findall(
        r"^- (sd\d+[\w-]*): ", _section(call.instructions, "selected_subdirections"), re.MULTILINE
    )
    topic = _words(direction, 4)
    cards = []
    for k in range(min(max_cards, 2)):
        idx = rnd * 7 + k * 3 + _OFFSET.get(perspective, 0)
        method = _METHODS[idx % len(_METHODS)]
        target = _TARGETS[(idx * 5 + rnd) % len(_TARGETS)]
        metric = _METRICS[(idx + k) % len(_METRICS)]
        gain = 3 + _h(perspective, rnd, k) % 8
        templates = _TITLE_TEMPLATES.get(perspective, _TITLE_TEMPLATES["gap"])
        title = templates[(rnd + k) % len(templates)].format(method=method, target=target)
        hypothesis = _HYPOTHESES[(idx + rnd) % len(_HYPOTHESES)].format(
            method=method, target=target, metric=metric, gain=gain
        )
        cards.append(
            {
                "title": f"{DEMO_TAG} {title[0].upper()}{title[1:]}",
                "problem": f"{DEMO_TAG} {target.capitalize()} are not well handled in {topic}.",
                "hypothesis": hypothesis[0].upper() + hypothesis[1:],
                "motivation": f"{DEMO_TAG} {target.capitalize()} are common in practice.",
                "method": f"{DEMO_TAG} Apply {method} and compare with two standard baselines.",
                "datasets": ["public benchmark subset"],
                "claimed_delta": f"{DEMO_TAG} First systematic test of {method} on {target}.",
                "validation_idea": f"{DEMO_TAG} 10% data subset, 3 seeds, compare {metric}.",
                "search_queries": [f"{method} {target}", f"{topic} {method}"],
                "risks": [f"{DEMO_TAG} The effect may vanish with stronger baselines."],
                "subdirection": subs[(k + rnd) % len(subs)] if subs else None,
            }
        )
    return {"cards": cards}


def _screen(call: AgentCall[Any]) -> dict[str, Any]:
    card = _section(call.instructions, "idea_card")
    works = _section(call.instructions, "works")
    keys = _keys(works)
    title = _field(card, "Title")
    h = _h("screen", title)
    closest = [
        {
            "key": key,
            "differences": {
                "problem": f"{DEMO_TAG} related problem",
                "method": f"{DEMO_TAG} different method",
                "data": f"{DEMO_TAG} other data",
                "finding": "",
            },
        }
        for key in keys[:2]
    ]
    refuted = keys[0] if keys and h % 11 == 0 else None
    n_score = 0 if refuted else (3 if not keys else (2, 3, 3, 4)[h % 4])
    return {
        "n_score": n_score,
        "refuted_by": refuted,
        "closest": closest,
        "rationale": f"{DEMO_TAG} Compared with {len(keys)} retrieved works.",
    }


def _score(call: AgentCall[Any], variant: int) -> dict[str, Any]:
    card = _section(call.instructions, "idea_card")
    novelty = _section(call.instructions, "novelty_screen")
    keys = _keys(_section(call.instructions, "works"))
    title = _field(card, "Title")
    h = _h("score", title)
    m = re.search(r"n_score=(\d)", novelty)
    cap = int(m.group(1)) if m else 3
    feasibility = 1 if h % 13 == 0 else 3 + h % 2
    values = {
        "N": min(cap, 2 + (h >> 3) % 3),
        "S": 2 + (h >> 5) % 3 if variant != 2 else 3,
        "F": feasibility,
        "V": 3,
        "C": 3 + (h >> 7) % 2,
    }
    cite = f" [{keys[0]}]" if keys else ""
    out: dict[str, Any] = {
        dim: {"value": value, "evidence": [f"{DEMO_TAG} hypothesis: {_field(card, 'Hypothesis')[:120]}"]}
        for dim, value in values.items()
    }
    out["N"]["evidence"].append(f"{DEMO_TAG} closest retrieved work{cite}")
    out["rationale"] = f"{DEMO_TAG} Judge variant {variant}."
    return out


def _reason(call: AgentCall[Any]) -> dict[str, Any]:
    card = _section(call.instructions, "research_point")
    keys = _keys(_section(call.instructions, "works"))
    title = _field(card, "Title")
    h = _h("reason", title)
    passes = h % 5 != 0
    if h % 7 == 0:  # a split decision between families
        passes = _h(call.model.model) % 2 == 0
    return {
        "passes": passes,
        "literature_chain": [
            {"key": k, "supports": f"{DEMO_TAG} establishes the baseline setting"} for k in keys[:2]
        ],
        "argument": f"{DEMO_TAG} The mechanism is plausible for '{title[:80]}' under the stated assumptions.",
        "counterexamples_considered": [f"{DEMO_TAG} a stronger tuned baseline"],
        "failure_modes": [f"{DEMO_TAG} the effect is within seed noise"],
        "upgrade_experiment": f"{DEMO_TAG} 10% subset, 3 seeds, success if the gain exceeds 2 points; stop otherwise.",
    }


def _reasoning_review(call: AgentCall[Any]) -> dict[str, Any]:
    previous = _reason(call)
    if previous["passes"]:
        defects = [
            {"severity": "fixable", "kind": "control", "statement": f"{DEMO_TAG} Missing control.",
             "repair": f"{DEMO_TAG} Compare with a tuned baseline at matched compute."},
            {"severity": "fixable", "kind": "threshold", "statement": f"{DEMO_TAG} Seed noise may mask the gain.",
             "repair": f"{DEMO_TAG} Set a minimum gain above the seed variation."},
        ]
    else:
        defects = [{
            "severity": "fatal", "kind": "premise_contradicted",
            "statement": f"{DEMO_TAG} Equal inputs contradict the claimed strict gain.",
            "proof": f"{DEMO_TAG} On identical constant inputs both methods return the same value, so the gain is zero.",
        }]
    return {
        **{k: previous[k] for k in ("literature_chain", "argument", "upgrade_experiment")},
        "counterexamples": [], "defects": defects,
    }


def _defect_check(call: AgentCall[Any]) -> dict[str, Any]:
    title = _field(_section(call.instructions, "research_point"), "Title")
    verdict = {0: "cannot_tell", 1: "repairable"}.get(_h("check", title) % 5, "holds")
    reason = {
        "holds": "Both outputs coincide, so a strict gain is impossible.",
        "repairable": "A test on a constant input alone cannot measure the average gain.",
        "cannot_tell": "The input domain is not specified well enough to settle this case.",
    }[verdict]
    numbers = re.findall(r"^Claim (\d+) of ", _section(call.instructions, "claimed_defects"), re.MULTILINE)
    return {"answers": [
        {"n": int(n), "verdict": verdict, "reasoning": f"{DEMO_TAG} {reason}",
         "repair": f"{DEMO_TAG} Evaluate the average on a representative sample." if verdict == "repairable" else ""}
        for n in numbers
    ]}


def _complete(call: AgentCall[Any]) -> Any:
    idea = _section(call.instructions, "idea")
    answers = _section(call.instructions, "earlier_answers")
    if answers.strip() in ("", "none") and not re.search(r"data|benchmark|corpus|数据", idea, re.IGNORECASE):
        return NeedsInput(
            question=f"{DEMO_TAG} Which dataset should this idea be tested on?",
            why=f"{DEMO_TAG} The hypothesis cannot be made testable without a dataset.",
            options=["A public benchmark", "Synthetic data", "Our own data"],
            category=QuestionCategory.DATASET,
        )
    topic = _words(idea, 8)
    out: dict[str, Any] = {
        "title": f"{DEMO_TAG} {topic}",
        "motivation": f"{DEMO_TAG} Establish whether {topic} improves the benchmark.",
        "claimed_delta": f"{DEMO_TAG} Improved performance over the baseline.",
        "hypothesis": f"{DEMO_TAG} The idea '{topic}' improves the main metric by at least 2 points; less refutes it.",
        "method": f"{DEMO_TAG} Implement '{topic}' and compare with two standard baselines.",
        "problem": f"{DEMO_TAG} {topic}",
        "datasets": ["public benchmark subset"],
        "validation_idea": f"{DEMO_TAG} 10% subset, 3 seeds.",
        "search_queries": [topic],
    }
    # one sourced assumption (plan §5.6), deterministic: a default parameter resting on the earlier answer
    earlier = re.search(r"\b(Q\d{4})\b", answers)
    if earlier:
        out["assumptions"] = [
            {
                "text": f"{DEMO_TAG} Report results as mean ± standard deviation over 3 seeds.",
                "category": "default_param",
                "basis_kind": "prior_answer",
                "basis_ref": earlier.group(1),
                "question": f"{DEMO_TAG} How many seeds should the validation report?",
                "options": ["3 seeds", "5 seeds"],
            }
        ]
    return out


def _revise_card(call: AgentCall[Any]) -> dict[str, Any]:
    """``explorer.revise_card``: deterministic offline update addressing reviewer objections."""
    card = _section(call.instructions, "card")
    title = _field(card, "Title") or f"{DEMO_TAG} Scoped research idea"
    problem = _field(card, "Problem") or f"{DEMO_TAG} Narrowed problem setting."
    hypothesis = _field(card, "Hypothesis") or f"{DEMO_TAG} The mechanism improves the target metric."
    method = _field(card, "Method") or f"{DEMO_TAG} Apply the updated protocol against two baselines."
    delta = _field(card, "Claimed delta") or f"{DEMO_TAG} Targeted evaluation under explicit scope."
    datasets_raw = _field(card, "Datasets")
    datasets = [d.strip() for d in datasets_raw.split(",") if d.strip()] if datasets_raw else ["public benchmark subset"]
    topic = _latin_words(title, 4) or _words(title, 4)
    new_title = title if title.endswith("(scoped)") else f"{title[:105].rstrip()} (scoped)"
    return {
        "title": new_title,
        "problem": f"{problem} Scoped to the regime where the stated assumptions hold."[:800],
        "hypothesis": f"{hypothesis} Restricting evaluation to the stated regime isolates the mechanism."[:600],
        "method": f"{method} Use matched random splits and control for confounding baselines."[:1000],
        "claimed_delta": delta[:1000],
        "datasets": datasets[:5],
        "validation_idea": (
            f"{DEMO_TAG} 10% subset, 3 random seeds; success if the target metric beats both baselines "
            "consistently across seeds, stop if the gain stays within seed variance."
        ),
        "search_queries": [f"{topic} scoped benchmark", f"{topic} controlled baseline"],
        "changes": [
            {
                "objection": f"{DEMO_TAG} The original claim was too broad for the stated assumptions.",
                "response": f"{DEMO_TAG} Narrowed the hypothesis and method to the matched regime with explicit stop criteria.",
            }
        ],
        "give_up": False,
        "give_up_reason": "",
    }


def _latin_words(text: str, n: int) -> str:
    """The first ``n`` Latin-script words of ``text`` (empty when there are none)."""
    words = re.findall(r"[A-Za-z][A-Za-z0-9\-]*", text)
    return " ".join(words[:n])


def _search_terms(call: AgentCall[Any]) -> dict[str, Any]:
    card = _section(call.instructions, "idea_card")
    title_text = _field(card, "Title")
    method_text = _field(card, "Method")
    if call.output_language == "en":
        # the retrieval language (plan §5.13): English keywords even for a Chinese card, so the
        # offline demo behaves like a real model; fall back as today when there are none
        queries = [q for q in (_latin_words(title_text, 4), _latin_words(method_text, 4)) if q]
        if queries:
            return {"queries": queries}
    title = _words(title_text, 4)
    method = _words(method_text, 4)
    return {"queries": [q for q in (title, method) if q]}


def _scope_match(call: AgentCall[Any]) -> dict[str, Any]:
    return {
        "fit": 4,
        "verdict": "in_scope",
        "matched_topics": [f"{DEMO_TAG} topic"],
        "concerns": [],
        "rationale": f"{DEMO_TAG} The point matches the target's typical topics.",
    }


def _review(call: AgentCall[Any]) -> dict[str, Any]:
    criteria = re.findall(r"^- ([a-z][\w-]*) \(weight", call.instructions, re.MULTILINE)
    title = _field(call.user_prompt, "Title")
    h = _h("review", title, call.model.model)
    level = ("meets", "borderline", "borderline")[h % 3]
    return {
        "level": level,
        "criteria": [{"criterion_id": c, "score": 3, "comment": f"{DEMO_TAG} adequate"} for c in criteria],
        "strengths": [f"{DEMO_TAG} clear hypothesis"],
        "weaknesses": [f"{DEMO_TAG} evidence is reasoning only"],
        "missing": [f"{DEMO_TAG} an experiment with 3 seeds"] if level != "meets" else [],
        "rationale": f"{DEMO_TAG} Simulated review.",
    }


def _extract_points(call: AgentCall[Any]) -> dict[str, Any]:
    """Import (``explorer.extract_points``): one idea per Markdown heading or list item of the source (else
    per non-empty line), at most ``max_points``; DOIs / arXiv ids written on the line are kept."""
    text = _section(call.instructions, "source")
    lines = [m.strip() for m in re.findall(r"^\s*(?:#{1,6}|[-*+]|\d+[.)])\s+(.+)$", text, re.MULTILINE)]
    if not lines:
        lines = [line.strip() for line in text.splitlines() if line.strip()]
    try:
        limit = max(1, int(_section(call.instructions, "max_points") or 10))
    except ValueError:
        limit = 10
    points = []
    for line in lines[:limit]:
        papers = re.findall(r"\b10\.\d{4,9}/[^\s,;)]+|\barXiv:\s*\d{4}\.\d{4,5}", line, re.IGNORECASE)
        points.append({"title": f"{DEMO_TAG} {_words(line, 8)}"[:200], "idea": line[:1200], "papers": papers[:5]})
    return {"points": points}


def _approval(call: AgentCall[Any]) -> dict[str, Any]:
    """``approval_reviewer.review``: approve when the user's request names the call's resource (a point
    id) or, for resources without an id, mentions the tool's purpose; refuse otherwise (deterministic)."""
    request = _section(call.instructions, "user_request").lower()
    m = re.search(r'<tool name="([^"]*)" resource="([^"]*)">', call.instructions)
    tool, resource = (m.group(1), m.group(2)) if m else ("", "")
    words = {"explore": ("explor", "探索"), "new": ("add", "添加", "新")}.get(resource, ())
    if resource.lower() in request and resource not in ("", "*", "new", "explore"):
        approve = True
    else:
        approve = any(w in request for w in words)
    reason = (
        f"{DEMO_TAG} The user asked for this ({tool} on {resource})."
        if approve
        else f"{DEMO_TAG} The user's request does not mention {resource or tool}; ask them."
    )
    return {"approve": approve, "reason": reason}


_HANDLERS: dict[str, Callable[[AgentCall[Any]], Any]] = {
    "approval_reviewer.review": _approval,
    "direction_clarifier.analyze": _analyze,
    "direction_clarifier.scan_synthesis": _scan,
    "explorer.gap": lambda c: _explore(c, "gap"),
    "explorer.transfer": lambda c: _explore(c, "transfer"),
    "explorer.data": lambda c: _explore(c, "data"),
    "explorer.extract_points": _extract_points,
    "explorer.complete_card": _complete,
    "explorer.revise_card": _revise_card,
    "novelty_critic.screen": _screen,
    "literature_scout.search_terms": _search_terms,
    "judge.score_v1": lambda c: _score(c, 1),
    "judge.score_v2": lambda c: _score(c, 2),
    "judge.score_v3": lambda c: _score(c, 3),
    "judge.reasoning_review": _reasoning_review,
    "judge.defect_check": _defect_check,
    "judge.reasoning_verify": _reason,
    "venue_assessor.scope_match": _scope_match,
    "venue_assessor.simulated_review": _review,
}


def demo_handler(call: AgentCall[Any]) -> BaseModel | NeedsInput | dict[str, Any]:
    """The FakeRuntime handler of DEMO mode (dispatches on the prompt id of ``call.prompt_ref``)."""
    prompt_id = call.prompt_ref.split("@", 1)[0]
    handler = _HANDLERS.get(prompt_id)
    if handler is None:
        from orange_core.papers.review_demo import demo_review_handlers
        from orange_core.papers.writing_demo import demo_writing_handlers

        handler = demo_writing_handlers().get(prompt_id) or demo_review_handlers().get(prompt_id)
    if handler is None:
        raise FakeRuntimeError(f"DEMO runtime has no output for prompt {prompt_id!r} (role {call.role!r})")
    produced = handler(call)
    if isinstance(produced, NeedsInput) and not call.allow_needs_input:
        raise FakeRuntimeError(
            f"DEMO handler for {prompt_id!r} asked a question but the call does not allow it"
        )
    return produced


def build_demo_runtime(*, usd_per_1k_tokens: float = 0.002) -> FakeRuntime:
    """A :class:`FakeRuntime` that answers every explore / verify / venue prompt offline (``[DEMO]``).
    ``usd_per_1k_tokens`` gives the calls a small price so budget views show something (and the
    crash drill has a non-zero bill to reconcile)."""
    return FakeRuntime(default=demo_handler, usd_per_1k_tokens=usd_per_1k_tokens)


# ============================================================================================
# simulated remote side (M0 crash drill)
# ============================================================================================


class DemoTrace:
    """Append-only JSONL trace of the simulated provider and literature sources.

    Every line is one JSON object with ``t`` (Unix time), ``pid`` (the writing process), ``kind``
    (``llm`` | ``literature``), ``phase`` (``request`` | ``response`` | ``error``) and ``id`` (one id
    per request). ``llm`` request lines also carry ``prompt``, ``role``, ``model``, ``job_id``,
    ``point_id``, ``idem``, ``input_tokens``, ``output_tokens`` and ``cost_usd``: the bill.

    Each line is written with one ``write`` and flushed at once, so a ``kill -9`` of the process
    loses nothing that was recorded (the data is in the kernel). Use :meth:`shared` so all
    workspaces of one process share one handle. The trace holds no prompt text, only prompt ids.
    """

    _shared: ClassVar[dict[str, DemoTrace]] = {}
    _shared_lock: ClassVar[threading.Lock] = threading.Lock()

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._file = self.path.open("a", encoding="utf-8")
        self._ids = itertools.count(1)
        self._pid = os.getpid()

    @classmethod
    def shared(cls, path: Path | str) -> DemoTrace:
        """The process-wide trace writing to ``path`` (created on first use)."""
        key = str(Path(path).expanduser().resolve())
        with cls._shared_lock:
            trace = cls._shared.get(key)
            if trace is None or trace._file.closed:
                trace = cls._shared[key] = cls(key)
            return trace

    def new_id(self, kind: str) -> str:
        """A request id unique across restarts: ``<kind>-<pid>-<n>``."""
        return f"{kind}-{self._pid}-{next(self._ids)}"

    def record(self, **fields: Any) -> None:
        line = json.dumps({"t": time.time(), "pid": self._pid, **fields}, ensure_ascii=False)
        with self._lock:
            self._file.write(line + "\n")
            self._file.flush()

    def close(self) -> None:
        with self._lock:
            self._file.close()


class DemoProvider:
    """:class:`~orange_core.runtime_api.AgentRuntime` simulating a remote provider around the demo
    :class:`FakeRuntime`: the answer is computed at once, the request is billed (a ``request`` line
    in ``trace`` with usage and price), then the response takes ``latency_s`` to arrive (a
    ``response`` line follows). A process killed during the latency loses the response but not the
    bill, as with a real provider. With a trace, the result's ``trace_id`` is the request id, so
    ledger entries (``budget.charged.trace_id``) can be matched to bill lines."""

    def __init__(self, inner: Any, *, latency_s: float = 0.0, trace: DemoTrace | None = None) -> None:
        self.inner = inner
        self.latency_s = max(0.0, float(latency_s))
        self.trace = trace

    def describe(self) -> dict[str, Any]:
        return {
            **self.inner.describe(),
            "demo_latency_s": self.latency_s,
            "demo_trace": self.trace is not None,
        }

    async def run(self, call: AgentCall[Any]) -> AgentResult[Any]:
        trace = self.trace
        rid = trace.new_id("llm") if trace is not None else None
        try:
            result: AgentResult[Any] = await self.inner.run(call)
        except Exception as exc:
            if trace is not None:
                trace.record(
                    kind="llm", phase="error", id=rid, prompt=call.prompt_ref, error=type(exc).__name__
                )
            raise
        if trace is not None:
            att = call.attribution
            usage = result.usage
            trace.record(
                kind="llm",
                phase="request",
                id=rid,
                prompt=call.prompt_ref.split("@", 1)[0],
                role=call.role,
                model=call.model.ref,
                job_id=att.job_id,
                point_id=att.point_id,
                idem=call.metadata.get("idem"),
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                cost_usd=usage.cost_usd,
            )
        if self.latency_s:
            await asyncio.sleep(self.latency_s)
        if trace is not None:
            trace.record(kind="llm", phase="response", id=rid)
            result = result.model_copy(update={"trace_id": rid})
        return result


# ============================================================================================
# literature
# ============================================================================================

_EMBEDDED: tuple[tuple[str, str, int, str], ...] = (
    ("1706.03762", "Attention Is All You Need", 2017, "NeurIPS"),
    ("2005.11401", "Retrieval-Augmented Generation for Knowledge-Intensive NLP Tasks", 2020, "NeurIPS"),
    ("2005.14165", "Language Models are Few-Shot Learners", 2020, "NeurIPS"),
    (
        "1810.04805",
        "BERT: Pre-training of Deep Bidirectional Transformers for Language Understanding",
        2019,
        "NAACL",
    ),
    ("1512.03385", "Deep Residual Learning for Image Recognition", 2016, "CVPR"),
    ("2010.08895", "Fourier Neural Operator for Parametric Partial Differential Equations", 2021, "ICLR"),
)


def _fixtures_root() -> Any:
    from orange_core.resources import content_root

    try:
        root = content_root().parent / "packages" / "orange-core" / "tests" / "fixtures" / "literature"
    except Exception:  # pragma: no cover - broken install
        return None
    return root if root.is_dir() else None


def _fixture_works() -> list[Work]:
    root = _fixtures_root()
    if root is None:
        return []
    from orange_core.literature.sources.arxiv import parse_atom
    from orange_core.literature.sources.dblp import works_from_sparql
    from orange_core.literature.sources.openalex import work_from_openalex

    works: list[Work] = []
    for path in sorted(root.glob("openalex.work*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        records = data.get("results") if isinstance(data, dict) and "results" in data else [data]
        for record in records or []:
            work = work_from_openalex(record) if isinstance(record, dict) else None
            if work is not None:
                works.append(work)
    for path in sorted(root.glob("*dblp.sparql.keyword_*.json")):
        try:
            works.extend(works_from_sparql(json.loads(path.read_text(encoding="utf-8"))))
        except (OSError, ValueError):
            continue
    for path in sorted(root.glob("handmade.arxiv.query.search.atom.xml")):
        try:
            works.extend(parse_atom(path.read_text(encoding="utf-8"))[0])
        except (OSError, ValueError):
            continue
    return works


def demo_works() -> list[Work]:
    """The offline demo corpus: fixture works (de-duplicated by title, retracted ones dropped) or the
    embedded fallback. Every work is visible to every connector of the demo service."""
    seen: set[str] = set()
    out: list[Work] = []
    for work in _fixture_works():
        title_key = " ".join(work.title.casefold().split())
        if not work.title or work.retracted or "retracted" in title_key or title_key in seen:
            continue
        seen.add(title_key)
        out.append(work.model_copy(update={"sources_seen": list(CORE_SOURCES)}))
    if not out:
        for arxiv_id, title, year, venue in _EMBEDDED:
            out.append(
                Work(
                    ids=WorkIds(arxiv=arxiv_id),
                    title=title,
                    year=year,
                    venue=venue,
                    sources_seen=list(CORE_SOURCES),
                )
            )
    return out


class _DemoCorpusSource(CorpusSource):
    """Like :class:`CorpusSource`, but ranks by any keyword overlap and, when nothing overlaps, returns
    the newest works (so a demo flow always has something to compare against). ``latency_s`` delays
    every search (simulated network); ``trace`` records it (:class:`DemoTrace`)."""

    latency_s: float = 0.0
    trace: DemoTrace | None = None

    async def search(self, query: str, *, limit: int = 20, year_from: int | None = None) -> SourceSearch:
        trace = self.trace
        rid = trace.new_id("lit") if trace is not None else None
        if trace is not None:
            trace.record(kind="literature", phase="request", id=rid, source=self.name)
        if self.latency_s:
            await asyncio.sleep(self.latency_s)
        result = self._search(query, limit=limit, year_from=year_from)
        if trace is not None:
            trace.record(
                kind="literature", phase="response", id=rid, source=self.name, works=len(result.works)
            )
        return result

    def _search(self, query: str, *, limit: int, year_from: int | None) -> SourceSearch:
        self.queries.append(query)
        record_literature_call(self.name)  # stands in for one request to the real service
        terms = [t for t in query.casefold().split() if len(t) > 2]
        visible = self._visible()
        scored = []
        for w in visible:
            text = " ".join([w.title, w.abstract or "", *w.topics]).casefold()
            score = sum(t in text for t in terms)
            if score:
                scored.append((score, w.cited_by or 0, w))
        scored.sort(key=lambda s: (-s[0], -s[1], s[2].key))
        works = [w for _, _, w in scored]
        if not works:
            works = sorted(visible, key=lambda w: (-(w.year or 0), w.key))[:3]
        if year_from is not None:
            recent = [w for w in works if w.year is None or w.year >= year_from]
            works = recent or works
        works = works[:limit]
        return SourceSearch(source=self.name, works=works, query=f"demo:{query}", total=len(works))


class _DemoLiterature(FakeLiteratureService):
    def __init__(self, works: list[Work], *, latency_s: float = 0.0, trace: DemoTrace | None = None) -> None:
        self.works = list(works)
        self.registries = {}
        self.unregistered = set()
        # FakeLiteratureService.__init__ is skipped. No record of retraction checks: this instance lives
        # as long as the demo server keeps the workspace open (a test hook must not grow there)
        self.retraction_checks = None
        self.retraction_fetched_at = None
        self.corpus_sources = {name: _DemoCorpusSource(name, self.works) for name in CORE_SOURCES}
        for source in self.corpus_sources.values():
            source.latency_s = max(0.0, float(latency_s))
            source.trace = trace
        LiteratureService.__init__(
            self,
            LiteratureHttp(use_cache=False, offline=True),
            LiteratureSection(external_search="keywords_only"),
            sources=self.corpus_sources,
        )


def demo_literature(
    works: list[Work] | None = None, *, latency_s: float = 0.0, trace: DemoTrace | None = None
) -> LiteratureService:
    """Offline literature service for DEMO mode (never touches the network). ``latency_s`` delays
    each source search, ``trace`` records it (both for the M0 crash drill)."""
    return _DemoLiterature(works if works is not None else demo_works(), latency_s=latency_s, trace=trace)
