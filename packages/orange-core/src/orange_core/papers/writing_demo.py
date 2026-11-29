"""DEMO stand-ins of the writing roles (``ORANGE_RUNTIME=demo``; ``docs/dev/WRITING.md`` part 2 §8).

:func:`demo_writing_handlers` maps the prompt ids ``outliner.outline``, ``section_writer.write``,
``section_writer.repair`` and ``latex_fixer.fix`` to deterministic functions that read the data
blocks of the rendered prompt (``<sections>``, ``<evidence>``, ``<references>`` …) and produce what a
model would: an outline whose quantitative claims point at the paper's ledger values (and one claim
whose support does not exist, so the grounding visibly weakens it), and section bodies that cite only
listed citekeys as ``[@key]`` and write results only as ``\\ov{key}``. Everything is tagged ``[DEMO]``
and contains no hand-typed number. :func:`seed_demo_library` gives an empty library a few works
verified against the offline demo corpus, so a demo paper has verified citations.

:mod:`orange_core.explore.demo` dispatches to these handlers; nothing here touches the network.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from typing import Any

from orange_core.runtime_api import AgentCall

__all__ = ["DEMO_LIBRARY_SIZE", "demo_writing_handlers", "seed_demo_library"]

log = logging.getLogger(__name__)

DEMO_TAG = "[DEMO]"
#: Works :func:`seed_demo_library` verifies into an empty library.
DEMO_LIBRARY_SIZE = 4
_EVIDENCE_SECTIONS = ("experiments", "main-results", "results", "evaluation", "method")


def _block(text: str, tag: str) -> str:
    found = re.findall(rf"^<{tag}>\n(.*?)\n</{tag}>$", text, re.DOTALL | re.MULTILINE)
    return found[-1].strip() if found else ""


def _zh(call: AgentCall[Any]) -> bool:
    return (call.output_language or "").lower().startswith("zh")


def _value_keys(call: AgentCall[Any]) -> list[str]:
    return re.findall(r"^- \\ov\{([A-Za-z0-9.-]+)\}", _block(call.instructions, "evidence"), re.MULTILINE)


def _citekeys(call: AgentCall[Any]) -> list[str]:
    return re.findall(r"^- \[@([^\]\s]+)\]", _block(call.instructions, "references"), re.MULTILINE)


def _sections(call: AgentCall[Any]) -> list[tuple[str, str]]:
    return re.findall(r"^- ([a-z0-9][a-z0-9_-]*): (.+)$", _block(call.instructions, "sections"), re.MULTILINE)


def _field(block: str, label: str) -> str:
    m = re.search(rf"^{label}: (.*)$", block, re.MULTILINE)
    return m.group(1).strip() if m else ""


def _outline(call: AgentCall[Any]) -> dict[str, Any]:
    zh = _zh(call)
    sections = _sections(call)
    keys = _value_keys(call)
    cites = _citekeys(call)
    paper = _block(call.instructions, "paper")
    title = _field(paper, "Title") or "the paper"
    feedback = _block(call.instructions, "requested_changes")
    names = [n for n, _ in sections]
    evidence_section = next((n for n in _EVIDENCE_SECTIONS if n in names), names[-1] if names else None)
    claims: list[dict[str, Any]] = []
    for k, key in enumerate(keys[:2], start=1):
        claims.append(
            {
                "id": f"C{k}",
                "text": f"{DEMO_TAG} "
                + ("该方法在所记录的指标上有所提升。" if zh else "The method improves the recorded metric."),
                "kind": "quantitative",
                "support": [{"kind": "ledger", "ref": key}],
                "section": evidence_section,
            }
        )
    if cites:
        claims.append(
            {
                "id": f"C{len(claims) + 1}",
                "text": f"{DEMO_TAG} "
                + (
                    "已有工作没有在这一设定下进行比较。"
                    if zh
                    else "Earlier work did not compare in this setting."
                ),
                "kind": "comparative",
                "support": [{"kind": "citation", "ref": cites[0]}],
                "section": "related-work"
                if "related-work" in names
                else (names[1] if len(names) > 1 else None),
            }
        )
    claims.append(  # its support does not exist: the grounding weakens it
        {
            "id": f"C{len(claims) + 1}",
            "text": f"{DEMO_TAG} "
            + (
                "该方法在所有基准上都优于全部基线。"
                if zh
                else "The method beats every baseline on every benchmark."
            ),
            "kind": "comparative",
            "support": [{"kind": "ledger", "ref": "demo.unrecorded-claim"}],
            "weaker": f"{DEMO_TAG} "
            + (
                "该方法在所测试的设定下表现有竞争力。"
                if zh
                else "The method is competitive in the tested setting."
            ),
            "section": evidence_section,
        }
    )
    claims.append(
        {
            "id": f"C{len(claims) + 1}",
            "text": f"{DEMO_TAG} "
            + (
                "文中说明了方法的适用范围和局限。"
                if zh
                else "The paper states the scope and the limits of the approach."
            ),
            "kind": "qualitative",
            "support": [],
            "section": "conclusion" if "conclusion" in names else None,
        }
    )
    plans = []
    for name, heading in sections:
        goal = (
            f"{DEMO_TAG} 本节说明{heading}。"
            if zh
            else f"{DEMO_TAG} This section presents the {heading.lower()}."
        )
        plans.append(
            {
                "name": name,
                "goal": goal,
                "points": [f"{DEMO_TAG} " + ("要点" if zh else "key point") + f" ({heading})"],
                "claims": [c["id"] for c in claims if c.get("section") == name],
            }
        )
    notes = [
        f"{DEMO_TAG} " + ("这是离线演示生成的大纲。" if zh else "Outline generated offline by the demo.")
    ]
    if feedback and feedback.lower() != "none":
        notes.append(f"{DEMO_TAG} " + ("已按要求修改：" if zh else "Revised as requested: ") + feedback[:200])
    summary = f"{DEMO_TAG} " + (f"《{title}》的主要结论。" if zh else f"The main message of {title}.")
    return {"summary": summary, "sections": plans, "claims": claims, "notes": notes}


def _body(call: AgentCall[Any]) -> dict[str, Any]:
    zh = _zh(call)
    plan = _block(call.instructions, "section_plan")
    name = _field(plan, "Name")
    heading = _field(plan, "Heading") or name
    goal = _field(plan, "Goal")
    keys = _value_keys(call)
    cites = _citekeys(call)
    lead = goal if goal.startswith(DEMO_TAG) else f"{DEMO_TAG} {goal or heading}"
    paras = [lead]
    if cites:
        cited = "; @".join(cites[:2])
        paras.append(
            f"{DEMO_TAG} 本节建立在已核验的工作之上 [@{cited}]。"
            if zh
            else f"{DEMO_TAG} This builds on verified earlier work [@{cited}]."
        )
    needed: list[dict[str, str]] = []
    if name in _EVIDENCE_SECTIONS and keys and name != "method":
        values = ", ".join(f"\\ov{{{k}}}" for k in keys[:3])
        paras.append(
            f"{DEMO_TAG} 证据账本中记录的结果为 {values}。"
            if zh
            else f"{DEMO_TAG} The results recorded in the evidence ledger are {values}."
        )
    if name in ("related-work", "background", "taxonomy"):
        topic = _field(_block(call.instructions, "paper"), "Keywords") or heading
        needed.append({"description": topic[:120], "reason": f"{DEMO_TAG} background for {heading}"})
        paras.append(
            f"{DEMO_TAG} 还需要一篇综述性文献。\\todo{{citation needed: {heading}}}" if zh
             else f"{DEMO_TAG} A survey of this area is still missing. \\todo{{citation needed: {heading}}}"
        )  # fmt: skip
    if name == "abstract":
        paras = [paras[0]]
    return {"body": "\n\n".join(paras) + "\n", "needed_references": needed, "notes": []}


def _repair(call: AgentCall[Any]) -> dict[str, Any]:
    draft = _block(call.instructions, "draft")
    cites = set(_citekeys(call))
    keys = set(_value_keys(call))
    # the demo repair drops what the checks named: unknown citekeys, unknown value keys, typed numbers
    text = re.sub(
        r"\[@([^\]]+)\]",
        lambda m: (
            m.group(0) if all(k.strip().lstrip("@") in cites for k in re.split(r";", m.group(1))) else ""
        ),
        draft,
    )
    text = re.sub(r"\\ovn?\{([^{}]*)\}", lambda m: m.group(0) if m.group(1) in keys else "", text)
    text = re.sub(r"\\(?:cite[a-zA-Z]*|orangeraw)\{[^{}]*\}", "", text)
    text = re.sub(r"(?<![A-Za-z{\\.-])\d+(?:\.\d+)?", "", text)
    return {"body": text, "needed_references": [], "notes": [f"{DEMO_TAG} repaired"]}


def _fix(call: AgentCall[Any]) -> dict[str, Any]:
    return {"files": [], "explanation": f"{DEMO_TAG} The demo fixer changes nothing."}


def demo_writing_handlers() -> dict[str, Callable[[AgentCall[Any]], Any]]:
    """Prompt id → DEMO handler of the writing roles."""
    return {
        "outliner.outline": _outline,
        "section_writer.write": _body,
        "section_writer.repair": _repair,
        "latex_fixer.fix": _fix,
    }


async def seed_demo_library(literature: Any, library: Any, *, size: int = DEMO_LIBRARY_SIZE) -> list[str]:
    """DEMO mode: when ``library`` has no citable entry, verify up to ``size`` works of the offline
    demo corpus (``literature.works``) with the demo literature service and add them. Returns the
    citekeys added (none when the library already has citable entries)."""
    if any(e.citable for e in library.list()):
        return []
    added: list[str] = []
    for work in sorted(getattr(literature, "works", []), key=lambda w: (-(w.cited_by or 0), w.key))[
        : size * 3
    ]:
        if len(added) >= size:
            break
        try:
            result = await literature.verify_reference(
                title=work.title,
                doi=work.ids.doi,
                arxiv=work.ids.arxiv,
                authors=[a.display_name for a in work.authors[:3]] or None,
                year=work.year,
            )
        except Exception as exc:  # the demo corpus is local; a failure only means one work fewer
            log.warning("demo library: cannot verify %s: %s", work.key, exc)
            continue
        if not result.verified or result.work is None:
            continue
        entry = library.add(result.work, verification=result)
        if entry.citable and entry.citekey not in added:
            added.append(entry.citekey)
    return added
