"""DEMO stand-ins of the review roles (``ORANGE_RUNTIME=demo``; ``docs/dev/WRITING.md`` part 3 §8).

:func:`demo_review_handlers` maps ``methods_reviewer.review``, ``area_chair.merge``, ``citation_reviewer.review`` and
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

__all__ = ["DEMO_REVISION_MARK", "demo_review_handlers", "demo_support"]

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


def _panel_member(call: AgentCall[Any]) -> dict[str, Any]:
    """A panel reviewer on the Claude demo model says the first item in other words and more mildly, and
    adds one minor item of its own (which the DEMO area chair sets aside)."""
    zh = _zh(call)
    out = _methods(call)
    lines = _lines(call)
    if _external(call) or not call.model.model.startswith("claude") or not lines:
        return out
    n, line = lines[0]
    shared = next((i for i in out["items"] if i["id"] == "M1"), None)
    items = []
    if shared is not None:
        items.append({
            **shared, "severity": "minor",
            "issue": f"{DEMO_TAG} " + ("只有一次运行，结论的稳定性无法判断。" if zh else
                                       "With one run it is unclear how stable the result is."),
            "required_change": f"{DEMO_TAG} " + ("给出多次运行的波动。" if zh else "Give the variation over repeated runs."),
        })  # fmt: skip
    items.append({
        "id": "M2", "severity": "minor", "section": None, "quote": line[:120],
        "issue": f"{DEMO_TAG} " + ("标题行的措辞可以更具体。" if zh else "The wording of the first line could be more specific."),
        "evidence": [f"line:{n}"],
        "required_change": f"{DEMO_TAG} " + ("改得更具体。" if zh else "Make it more specific."),
    })  # fmt: skip
    return {**out, "items": items}


def _area_chair(call: AgentCall[Any]) -> dict[str, Any]:
    """Groups the items with the same quote and sets aside what only reviewer 2 raised about no
    particular number (the item the DEMO panel reviewer adds)."""
    zh = _zh(call)
    groups: dict[str, list[str]] = {}
    alone: list[str] = []
    own: set[str] = set()
    for line in _block(call.instructions, "reviews").splitlines():
        found = re.match(r"- (R(\d+)-\d+) \[(\w+)\]", line)
        if found is None:
            continue
        ident, reviewer, severity = found.groups()
        quote = re.search(r'\| quote: "(.*?)" \| issue:', line)
        if quote is None:
            alone.append(ident)
            continue
        groups.setdefault(quote.group(1), []).append(ident)
        if reviewer == "2" and severity == "minor" and "evidence: line:" in line:
            own.add(ident)
    out = []
    for members in [*groups.values(), *([x] for x in alone)]:
        if len(members) == 1 and members[0] in own:
            out.append({"items": members, "decision": "set_aside", "agreement": "",
                        "reason": f"{DEMO_TAG} " + ("这一行是排版内容，不需要修改。" if zh else
                                                   "The line named is typesetting and needs no change.")})  # fmt: skip
            continue
        agreement = ""
        if len({m.split("-")[0] for m in members}) > 1:
            agreement = f"{DEMO_TAG} " + ("两位审稿人都提出了这一点，严重程度不同。" if zh else
                                          "Both reviewers raise this; they differ in severity.")  # fmt: skip
        out.append({"items": members, "decision": "keep", "reason": "", "agreement": agreement})
    return {"assessment": f"{DEMO_TAG} " + ("离线演示的领域主席总评。" if zh else "Offline demo assessment of the area chair."),
            "groups": out}  # fmt: skip


def _review_methods(call: AgentCall[Any]) -> dict[str, Any]:
    return _panel_member(call) if call.role == "review_panel" else _methods(call)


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


_SUPPORT_STOP = frozenset(
    "a an and are as at be been being by can could did do does for from had has have in into is it "
    "its may might of on or our paper show showed shows study that the their them these they this "
    "to was we were which while with work".split()
)
_NEG_EN_RE = re.compile(
    r"\b(?:no|not|never|none|neither|nor|cannot|can't|won't|didn't|doesn't|don't|failed|fails|"
    r"without|unable|worse|inferior|contradicts?|refutes?|lacks?)\b",
    re.IGNORECASE,
)
_NEG_ZH_RE = re.compile(r"(?:没有|未能|不能|无法|并未|并不|不是|不会|不再|不|无|反而|更差|低于)")
_PASSAGE_HEAD_RE = re.compile(r"^\[(P\d+)\]\s*$", re.MULTILINE)
_LATIN_TOKEN_RE = re.compile(r"[a-z0-9]+(?:\.[0-9]+)?")
_CJK_RUN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]+")


def _content_words(text: str) -> set[str]:
    clean = re.sub(r"\[@[^\]\n]*\]", " ", text).casefold()
    words: set[str] = set()
    for token in _LATIN_TOKEN_RE.findall(clean):
        if token.isdigit() or "." in token:
            words.add(token)
        elif len(token) >= 3 and token not in _SUPPORT_STOP:
            words.add(token)
    for run in _CJK_RUN_RE.findall(clean):
        if len(run) == 1:
            words.add(run)
        else:
            words.update(run[i : i + 2] for i in range(len(run) - 1))
    return words


def _is_negated(text: str) -> bool:
    clean = re.sub(r"\[@[^\]\n]*\]", " ", text)
    return bool(_NEG_EN_RE.search(clean) or _NEG_ZH_RE.search(clean))


def _parse_passages(block: str) -> list[tuple[str, str]]:
    matches = list(_PASSAGE_HEAD_RE.finditer(block))
    if not matches:
        return [("P1", block.strip())] if block.strip() else []
    out: list[tuple[str, str]] = []
    for idx, m in enumerate(matches):
        start = m.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(block)
        body = block[start:end].strip()
        if body:
            out.append((m.group(1), body))
    return out


def _passage_sentences(text: str) -> list[str]:
    parts = [p.strip() for p in re.split(r"(?<=[.!?。！？])\s+|\n+", text) if p.strip()]
    return parts or ([text.strip()] if text.strip() else [])


def _usable_quote(sentence: str, full_passage: str) -> str:
    stripped = "".join(sentence.split()).strip("\"'“”‘’.…")
    cjk = sum(1 for ch in stripped if "\u3400" <= ch <= "\u9fff")
    need = 6 if cjk * 2 > len(stripped) else 12
    if len(stripped) >= need:
        return sentence[:500]
    return full_passage[:500]


def demo_support(call: AgentCall[Any]) -> dict[str, Any]:
    """Deterministic DEMO stand-in for ``citation_reviewer.support`` (prompt text only)."""
    zh = _zh(call)
    sentence = _block(call.instructions, "sentence")
    passages = _parse_passages(_block(call.instructions, "passages"))
    sent_words = _content_words(sentence)
    best: tuple[int, str, str, str] | None = None  # (overlap, pid, sent, passage_text)
    for pid, body in passages:
        for cand in _passage_sentences(body):
            overlap = len(sent_words & _content_words(cand))
            if best is None or overlap > best[0]:
                best = (overlap, pid, cand, body)
    threshold = 1 if len(sent_words) <= 2 else 2
    if best is None or best[0] < threshold:
        return {
            "verdict": "not_found",
            "passage": None,
            "quote": "",
            "explanation": f"{DEMO_TAG} "
            + (
                "离线演示：检索到的段落与该句重合很少，未能判定。"
                if zh
                else "Offline demo: retrieved passages share too few content words with the sentence."
            ),
        }
    _overlap, pid, cand, body = best
    quote = _usable_quote(cand, body)
    if _is_negated(sentence) != _is_negated(cand):
        return {
            "verdict": "contradicted",
            "passage": pid,
            "quote": quote,
            "explanation": f"{DEMO_TAG} "
            + (
                "离线演示：段落与引文句的肯定/否定极性相反。"
                if zh
                else "Offline demo: the passage and citing sentence have opposite polarity."
            ),
        }
    return {
        "verdict": "supported",
        "passage": pid,
        "quote": quote,
        "explanation": f"{DEMO_TAG} "
        + (
            "离线演示：段落与引文句共享关键内容词。"
            if zh
            else "Offline demo: the passage shares content words with the citing sentence."
        ),
    }


def demo_review_handlers() -> dict[str, Callable[[AgentCall[Any]], Any]]:
    """Prompt id → DEMO handler of the review roles."""
    return {
        "methods_reviewer.review": _review_methods,
        "area_chair.merge": _area_chair,
        "citation_reviewer.review": _citations,
        "citation_reviewer.support": demo_support,
        "section_writer.revise": _revise,
    }
