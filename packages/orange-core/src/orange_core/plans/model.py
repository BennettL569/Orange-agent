"""What an experiment plan says: a document that a person carries out. Orange never runs any of it.

:class:`PlanContent` is the whole plan. A draft may leave everything open; :func:`missing` names what locking
needs. What the user sends goes through :func:`parse_plan`, which refuses unknown fields and names that mean the
same; the log is read with the models as they are, so a field of a newer Orange is ignored.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from functools import lru_cache
from itertools import pairwise
from typing import Annotated, Any, Literal, TypeVar

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError

from orange_core.plans.errors import PlanInvalid
from orange_core.points.events import claim_texts

__all__ = [
    "BEFORE_PLAN",
    "MAX_REASON_CHARS",
    "NO_RANDOMNESS",
    "PlanClaim",
    "PlanContent",
    "PlanRunItem",
    "PlanValue",
    "PlannedItem",
    "PlannedMetric",
    "card_hypothesis",
    "changed_fields",
    "mentions",
    "missing",
    "norm",
    "parse_plan",
    "read_input",
]

_M = TypeVar("_M", bound=BaseModel)

NO_RANDOMNESS = "none"
#: Why a run is set aside when it was left out at the first lock; anything else is the user's own words.
BEFORE_PLAN = "before_plan"
MAX_REASON_CHARS = 1000
_MAX_NAME = 120
_MAX_NOTE = 500
#: How a run says that it is the method itself (label ``plan``), so no baseline or ablation may have the name.
_METHOD_NAMES = ("method", "ours", "our method", "本文方法")

_DASHES = dict.fromkeys(map(ord, "\u2010\u2011\u2012\u2013\u2014\u2212"), "-")
#: A ``-`` joins (and then counts no more than a space) before a word, and before a number after a Latin letter or a
#: digit, with the same spacing on both sides. Any other one is a sign: ``-5``, ``T = -10``, ``攻角-5``, ``1e-4``.
_JOINER = re.compile(r"(?<=\w)(\s*)-\1(?=[^\W\d])|(?<=[a-z0-9])(?<!\de)(\s*)-\2(?=\d)")


@lru_cache(maxsize=8192)
def norm(text: str | None) -> str:
    """Names that differ only in case, white space, ``_`` or a joining ``-`` are the same name. Two numbers stay two
    (``1-10`` is not ``11-0``). Empty for a text without a letter or digit, which is no name."""
    key = unicodedata.normalize("NFKC", text or "").casefold().translate(_DASHES)
    key = re.sub(r"[\s_]+", " ", _JOINER.sub(" ", key))
    key = re.sub(r"(?<!\d) | (?!\d)", "", key)
    return key if any(map(str.isalnum, key)) else ""


@lru_cache(maxsize=8192)
def mentions(text: str, name: str) -> bool:
    """``name`` is a word of ``text``: ``accuracy`` of ``val_accuracy``, ``acc`` of ``svhn/acc``, ``CIFAR-100`` of
    ``cifar100/acc``, but not ``acc`` of ``vaccine``. So ``text`` may mean the same; only the user knows."""
    whole, part = (unicodedata.normalize("NFKC", t).casefold() for t in (text, name))
    words = re.findall(r"[^\W\d_]+|\d+", part)
    if not words:
        return False
    pattern = words[0]
    for last, word in pairwise(words):  # two numbers stay two, as in ``norm``
        pattern += (r"[\W_]+" if last.isdigit() and word.isdigit() else r"[\W_]*") + word
    before, after = (edge if char.isascii() else "" for edge, char in ((r"(?<![a-z0-9])", words[0][0]), (r"(?![a-z0-9])", words[-1][-1])))
    return re.search(before + pattern + after, whole) is not None


METHOD_KEYS = frozenset(norm(name) for name in _METHOD_NAMES)


def _line(value: Any) -> Any:
    return "" if value is None else " ".join(value.split()) if isinstance(value, str) else value


def _text(value: Any) -> Any:
    if value is None:
        return ""
    return value.replace("\r\n", "\n").replace("\r", "\n").strip() if isinstance(value, str) else value


_Name = Annotated[str, Field(max_length=_MAX_NAME), BeforeValidator(_line)]
_Note = Annotated[str, Field(max_length=_MAX_NOTE), BeforeValidator(_text)]
_Text = Annotated[str, BeforeValidator(_text)]
_CONFIG = ConfigDict(frozen=True, use_attribute_docstrings=True)


class PlannedItem(BaseModel):
    """A baseline, a dataset (or test case) or an ablation."""

    model_config = _CONFIG

    name: _Name = ""
    note: _Note = ""


class PlannedMetric(BaseModel):
    """A metric and its direction; unit, data split and the way it is measured go into the note."""

    model_config = _CONFIG

    name: _Name = ""
    better: Literal["higher", "lower"] | None = None
    """Never guessed: ``null`` until the user has said it."""
    note: _Note = ""


class PlanContent(BaseModel):
    """The plan as the user writes it."""

    model_config = _CONFIG

    hypothesis: _Text = Field(default="", max_length=4000)
    metrics: list[PlannedMetric] = Field(default_factory=list, max_length=10)
    """In no order of importance: every metric that was planned is planned."""
    baselines: list[PlannedItem] = Field(default_factory=list, max_length=20)
    datasets: list[PlannedItem] = Field(default_factory=list, max_length=20)
    seeds: Annotated[int, Field(strict=True, ge=1, le=100)] | Literal["none"] | None = None
    """Random seeds per method and dataset; ``none``: the computation has no randomness."""
    ablations: list[PlannedItem] = Field(default_factory=list, max_length=20)
    success: _Text = Field(default="", max_length=2000)
    stop: _Text = Field(default="", max_length=2000)
    steps: _Text = Field(default="", max_length=8000)
    budget: _Text = Field(default="", max_length=1000)
    limits: _Text = Field(default="", max_length=2000)
    """What the result will not show."""


class PlanClaim(BaseModel):
    """The card's own hypothesis and method at the moment of a lock."""

    model_config = _CONFIG

    hypothesis: str = ""
    method: str = ""


class PlanRunItem(BaseModel):
    """What the user says a run is."""

    model_config = _CONFIG

    kind: Literal["method", "baseline", "ablation", "none"]
    """``none``: not part of the plan."""
    name: _Name = ""
    """Name of the baseline or ablation."""
    datasets: list[str] | None = None
    """Planned datasets of the run; ``null``: as the run itself says."""
    why: _Note = ""
    """Why the run is not part of the plan (``before_plan``: left out when the plan was first locked)."""


class PlanValue(BaseModel):
    """A value of the result files that the user says is the planned metric."""

    model_config = _CONFIG

    name: str = Field(min_length=1, max_length=200)
    """As in the ledger."""
    split: str | None = Field(default=None, max_length=64)
    """``null``: any split."""
    dataset: str | None = None
    """Planned dataset of the value; ``null``: that of the run."""


# --------------------------------------------------------------------------------------------
# what the user sends
# --------------------------------------------------------------------------------------------

_CODES = {
    "extra_forbidden": "unknown_field",
    "string_type": "not_text",
    "string_too_long": "too_long",
    "too_long": "too_many",
    "model_type": "not_mapping",
}
#: Fields with one message, whatever pydantic finds (it reports every type it tried for the seeds).
_OWN_CODES = ("seeds", "better")


def _problems(exc: ValidationError) -> list[dict[str, Any]]:
    """``[{field, code, limit?}]``, one per field."""
    out: dict[str, dict[str, Any]] = {}
    for error in exc.errors(include_url=False, include_input=False):
        loc = ("seeds",) if error["loc"][:1] == ("seeds",) else error["loc"]
        where = ".".join(str(part) for part in loc)
        own = loc[-1] if loc and loc[-1] in _OWN_CODES else None
        problem: dict[str, Any] = {"field": where, "code": own or _CODES.get(error["type"], "invalid")}
        limit = (error.get("ctx") or {}).get("max_length")
        if limit is not None:
            problem["limit"] = limit
        out.setdefault(where, problem)
    return list(out.values())


def read_input(model: type[_M], raw: Any, *, at: str = "") -> _M:
    """``raw`` as sent by the user; unknown fields are errors. Raises :class:`PlanInvalid`; ``at``: the field
    that holds ``raw``."""
    try:
        return model.model_validate(raw, extra="forbid")
    except ValidationError as exc:
        errors = [{**e, "field": ".".join(part for part in (at, e["field"]) if part)} for e in _problems(exc)]
        raise PlanInvalid("some entries cannot be used", details={"errors": errors}) from None


def parse_plan(raw: PlanContent | Mapping[str, Any]) -> PlanContent:
    """The plan the user sent, complete or not; raises :class:`PlanInvalid`. Two names that results could not
    tell apart are refused as well."""
    plan = read_input(PlanContent, raw.model_dump() if isinstance(raw, PlanContent) else raw)
    errors = []
    for groups in (("metrics",), ("datasets",), ("baselines", "ablations")):
        seen: set[str] = set()
        for group in groups:
            for i, item in enumerate(getattr(plan, group)):
                key = norm(item.name)
                if key and key in seen:
                    errors.append({"field": f"{group}.{i}.name", "code": "duplicate"})
                elif key in METHOD_KEYS and "baselines" in groups:
                    errors.append({"field": f"{group}.{i}.name", "code": "reserved"})
                seen.add(key)
    if errors:
        raise PlanInvalid("names in the experiment plan are not distinct", details={"errors": errors})
    return plan


def missing(plan: PlanContent) -> list[str]:
    """The fields that locking needs and ``plan`` leaves open, in the order of the form."""
    out = [] if plan.hypothesis else ["hypothesis"]
    for group in ("metrics", "baselines", "datasets", "ablations"):
        items: Sequence[PlannedItem | PlannedMetric] = getattr(plan, group)
        if not items and group != "ablations":
            out.append(group)
        for i, item in enumerate(items):
            if not norm(item.name):
                out.append(f"{group}.{i}.name")
            if isinstance(item, PlannedMetric) and item.better is None:
                out.append(f"{group}.{i}.better")
    if plan.seeds is None:
        out.append("seeds")
    return out + [name for name in ("success", "stop") if not getattr(plan, name)]


def card_hypothesis(plan: PlanContent, claim: PlanClaim) -> str:
    """The card's hypothesis at the lock when the plan words it differently: the file and the sheet show both."""
    return "" if claim_texts(claim)[0] == " ".join(plan.hypothesis.split()) else claim.hypothesis.strip()


#: Order in which changes are named.
_COMPARED = (
    "hypothesis", "card_hypothesis", "method", "metrics", "baselines", "ablations", "datasets", "seeds", "success",
    "stop", "steps", "budget", "limits",
)  # fmt: skip


def changed_fields(before: tuple[PlanContent, PlanClaim], after: tuple[PlanContent, PlanClaim]) -> list[str]:
    """What the files of two versions say differently; the order of a list does not count. ``method`` and
    ``card_hypothesis`` are texts of the card."""

    def values(plan: PlanContent, claim: PlanClaim) -> dict[str, Any]:
        out: dict[str, Any] = {name: getattr(plan, name) for name in _COMPARED if name in PlanContent.model_fields}
        for name, value in out.items():
            if isinstance(value, list):
                out[name] = sorted(value, key=lambda item: norm(item.name))
        out["card_hypothesis"], out["method"] = card_hypothesis(plan, claim).split(), claim_texts(claim)[1]
        return out

    old, new = values(*before), values(*after)
    if claim_texts(before[1])[0] == claim_texts(after[1])[0]:
        new["card_hypothesis"] = old["card_hypothesis"]  # the card did not change, whatever the plan says now
    return [name for name in _COMPARED if old[name] != new[name]]
