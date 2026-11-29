"""DEMO stand-ins of the review roles (``ORANGE_RUNTIME=demo``; ``docs/dev/WRITING.md`` part 3 §8).

:func:`demo_review_handlers` maps ``methods_reviewer.review``, ``citation_reviewer.review`` and
``section_writer.revise`` to deterministic functions that read the data blocks of the rendered prompt
(``<text>`` with its ``L<n>|`` lines, ``<values>``, ``<citations>``, ``<rigor>``, ``<items>``,
``<current_text>``) and answer like a model would:

* the methods reviewer asks, as a ``major`` item with ledger and line evidence, for the spread over
  seeds of the first printed value — until the section says it was revised — and also proposes one
  item whose evidence does not exist and whose quote is not in the text, so Orange's checks visibly
  drop it, and one with a wrong quote, which Orange lowers;
* the citation reviewer asks the authors to check the first cited work against its abstract (``minor``);
* the reviser appends one sentence to the section and maps every item to it.

Everything is tagged ``[DEMO]``; nothing touches the network. :mod:`orange_core.explore.demo`
dispatches to these handlers.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from orange_core.runtime_api import AgentCall

__all__ = ["DEMO_REVISION_MARK", "demo_review_handlers"]

DEMO_TAG = "[DEMO]"
#: The sentence the DEMO reviser adds; the DEMO methods reviewer is satisfied once it is in the text.
DEMO_REVISION_MARK = "[DEMO] Revised after the pre-submission self-check"
DEMO_REVISION_MARK_ZH = "[DEMO] 已根据投稿前自查修改"


def _block(text: str, tag: str) -> str:
    found = re.findall(rf"^<{tag}>\n(.*?)\n</{tag}>$", text, re.DOTALL | re.MULTILINE)
    return found[-1].strip() if found else ""


def _zh(call: AgentCall[Any]) -> bool:
    return (call.output_language or "").lower().startswith("zh")


def _lines(call: AgentCall[Any]) -> list[tuple[int, str]]:
    return [(int(n), line) for n, line in re.findall(r"^L(\d+)\| (.*)$", _block(call.instructions, "text"), re.MULTILINE)]


def _sections(call: AgentCall[Any]) -> list[tuple[str, str]]:
    return re.findall(r"^- ([a-z0-9][a-z0-9_-]*): (.+)$", _block(call.instructions, "sections"), re.MULTILINE)


def _section_at(call: AgentCall[Any], number: int) -> str | None:
    """The section whose heading is the last one before line ``number`` (headings as printed)."""
    sections = _sections(call)
    found = None
    for n, line in _lines(call):
        if n > number:
            break
        for name, heading in sections:
            if heading.strip() and line.strip().endswith(heading.strip()) and len(line) <= len(heading) + 8:
                found = name
    return found


def _external(call: AgentCall[Any]) -> bool:
    return "someone else's manuscript" in _block(call.instructions, "paper")


def _methods(call: AgentCall[Any]) -> dict[str, Any]:
    zh = _zh(call)
    lines = _lines(call)
    text = "\n".join(line for _n, line in lines)
    revised = DEMO_REVISION_MARK in text or DEMO_REVISION_MARK_ZH in text
    values = re.findall(r"^- ledger:([A-Za-z0-9.-]+) prints (.+?) \(", _block(call.instructions, "values"), re.MULTILINE)
    rigor = re.findall(r"^- rigor:([a-z_]+):", _block(call.instructions, "rigor"), re.MULTILINE)
    items: list[dict[str, Any]] = []
    if _external(call):
        if lines:
            n, line = lines[0]
            items.append({
                "id": "M1", "severity": "minor", "section": None, "quote": line[:120],
                "issue": f"{DEMO_TAG} " + ("示例意见：请核对文中报告的数字有无来源。" if zh else
                                           "Example item: check that every reported number has a source."),
                "evidence": [f"line:{n}"],
                "required_change": f"{DEMO_TAG} " + ("为每个结果说明来源和运行次数。" if zh else
                                                     "State the source and the number of runs of every result."),
            })  # fmt: skip
        return {"summary": f"{DEMO_TAG} " + ("离线演示的审稿意见。" if zh else "Offline demo review."),
                "items": items, "checklist": []}  # fmt: skip
    if values and not revised:
        key, printed = values[0]
        where = next(((n, line) for n, line in lines if printed.strip() and printed.strip() in line), None)
        if where is not None:
            n, line = where
            items.append({
                "id": "M1", "severity": "major", "section": _section_at(call, n), "quote": line[:160],
                "issue": f"{DEMO_TAG} " + ("该结果只来自一次运行，没有报告不同随机种子之间的波动。" if zh else
                                           "The result comes from a single run; the spread over seeds is not reported."),
                "evidence": [f"ledger:{key}", f"line:{n}"],
                "required_change": f"{DEMO_TAG} " + ("报告多个随机种子的均值和波动，或说明这是单次运行的结果。" if zh else
                                                     "Report mean and spread over several seeds, or say that it is a single run."),
            })  # fmt: skip
        items.append({  # a wrong quote: Orange lowers it one level
            "id": "M2", "severity": "major", "section": None, "quote": f"{DEMO_TAG} a sentence the paper does not contain",
            "issue": f"{DEMO_TAG} " + ("基线的调参预算没有说明。" if zh else "The tuning budget of the baselines is not stated."),
            "evidence": [f"ledger:{key}"],
            "required_change": f"{DEMO_TAG} " + ("说明每个基线的调参预算。" if zh else "State the tuning budget of every baseline."),
        })  # fmt: skip
    items.append({  # no evidence that resolves and no quote of the text: Orange drops it
        "id": "M3", "severity": "blocker", "section": None, "quote": f"{DEMO_TAG} invented quote",
        "issue": f"{DEMO_TAG} " + ("一条没有证据的意见（演示：会被丢弃）。" if zh else "An item without evidence (demo: it is dropped)."),
        "evidence": ["ledger:demo.does-not-exist"],
        "required_change": f"{DEMO_TAG} -",
    })  # fmt: skip
    checklist = [
        {"item": item, "verdict": "pass" if item == "preregistered_metric" and values else "unclear", "evidence": [],
         "note": f"{DEMO_TAG}"}
        for item in rigor
    ]  # fmt: skip
    return {"summary": f"{DEMO_TAG} " + ("离线演示的方法审稿意见。" if zh else "Offline demo review of the methods."),
            "items": items, "checklist": checklist}  # fmt: skip


def _citations(call: AgentCall[Any]) -> dict[str, Any]:
    zh = _zh(call)
    keys = re.findall(r"^cite:([^\s]+) ", _block(call.instructions, "citations"), re.MULTILINE)
    lines = _lines(call)
    items: list[dict[str, Any]] = []
    if keys:
        where = next(((n, line) for n, line in lines if "earlier work" in line or "已核验的工作" in line), None)
        if where is not None:
            n, line = where
            items.append({
                "id": "C1", "severity": "minor", "section": _section_at(call, n), "quote": line[:160],
                "issue": f"{DEMO_TAG} " + ("只凭摘要无法确认被引工作支持这句话。" if zh else
                                           "The abstract alone does not show that the cited work supports this sentence."),
                "evidence": [f"cite:{keys[0]}", f"line:{n}"],
                "required_change": f"{DEMO_TAG} " + ("核对被引工作中支持这句话的段落。" if zh else
                                                     "Check the passage of the cited work that supports the sentence."),
            })  # fmt: skip
    return {"summary": f"{DEMO_TAG} " + ("离线演示的引用审稿意见。" if zh else "Offline demo review of the citations."),
            "items": items}  # fmt: skip


def _revise(call: AgentCall[Any]) -> dict[str, Any]:
    zh = _zh(call)
    current = _block(call.instructions, "current_text")
    if current == "(empty)":
        current = ""
    ids = re.findall(r"^- ([A-Z]\d+) \[", _block(call.instructions, "items"), re.MULTILINE)
    mark = DEMO_REVISION_MARK_ZH if zh else DEMO_REVISION_MARK
    sentence = mark + ("：结果来自证据账本中记录的运行。" if zh else ": the results come from the runs recorded in the evidence ledger.")
    body = current.rstrip() + "\n\n" + sentence + "\n"
    responses = [{"item_id": i, "action": "changed", "change": f"{DEMO_TAG} " + ("补充了一句说明。" if zh else "Added a sentence."),
                  "reason": ""} for i in ids]  # fmt: skip
    return {"body": body, "responses": responses, "notes": []}


def demo_review_handlers() -> dict[str, Callable[[AgentCall[Any]], Any]]:
    """Prompt id → DEMO handler of the review roles."""
    return {
        "methods_reviewer.review": _methods,
        "citation_reviewer.review": _citations,
        "section_writer.revise": _revise,
    }
