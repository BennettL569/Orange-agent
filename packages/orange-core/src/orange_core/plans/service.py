"""Writing, locking and reading the experiment plan of a research point.

The plan is a document that a person carries out: Orange runs nothing, starts no job and makes no script. Only the
user writes one (no agent tool can), and no model is asked.

One plan per point, with versions. A draft may be incomplete and is saved as it is. :meth:`PlanService.lock` fixes
it: date, checksum and the exact text of ``contract.yaml`` go into the log, and that version never changes. Later
changes are a new version with a reason.

Every write names the number it depends on (``draft_seq`` for the draft, ``plan_seq`` for what is locked and said);
another number is a ``conflict``. So answering a question in one window does not disturb the draft in another. A
request that was carried out already (a double click, a lost answer) changes nothing and is no conflict.

Files are written by :func:`orange_core.plans.files.subscribe_plan_files`, not here.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field

from orange_core.clock import utcnow
from orange_core.errors import ConflictError
from orange_core.events import Actor, NewEvent
from orange_core.experiments import ExperimentService, LedgerUnreadable, RunMark, normalize_display_id
from orange_core.experiments.model import RunSummary
from orange_core.i18n import t
from orange_core.plans import events as ev
from orange_core.plans.comparison import Comparison
from orange_core.plans.errors import (
    PlanIncomplete,
    PlanInvalid,
    PlanMetricUnknown,
    PlanNotLocked,
    PlanPointArchived,
    PlanReasonRequired,
    PlanRunUnknown,
    PlanUnchanged,
    PlanVersionNotFound,
)
from orange_core.plans.events import PlanVerdict, PlanVersion, PointPlan, SaidItem, SaidValues
from orange_core.plans.files import contract_path, contract_text, file_state, holds_contract
from orange_core.plans.model import (
    BEFORE_PLAN,
    MAX_REASON_CHARS,
    PlanClaim,
    PlanContent,
    PlannedItem,
    PlanRunItem,
    PlanValue,
    changed_fields,
    missing,
    norm,
    parse_plan,
    read_input,
)
from orange_core.plans.rules import PlanCheck
from orange_core.plans.sheet import render_sheet
from orange_core.points.model import PlanAnswerRun
from orange_core.points.service import PointNotFound

if TYPE_CHECKING:  # pragma: no cover
    from orange_core.experiments import Experiment, LedgerEntry
    from orange_core.points.model import ResearchPoint
    from orange_core.workspace import Workspace

__all__ = [
    "BEFORE_PLAN",
    "PlanCard",
    "PlanCurrent",
    "PlanService",
    "PlanSuggestions",
    "PlanVersionRow",
    "PlanView",
    "SuggestedMetric",
]

log = logging.getLogger(__name__)

NOT_MEASURED = "not_measured"
_DEFAULT_SEEDS = 3
_MAX_SUGGESTIONS = 200


class PlanCard(BaseModel):
    """What the card says about the claim and its test, to copy from."""

    hypothesis: str
    method: str
    mve_plan: str
    upgrade_experiment: str
    success: str
    stop: str


class SuggestedMetric(BaseModel):
    name: str
    better: Literal["higher", "lower"] | None = None
    """As last used for this name in a plan or in evidence of this project."""


class PlanSuggestions(BaseModel):
    """Names used elsewhere in the project. Nothing of it is filled in by itself."""

    metrics: list[SuggestedMetric]
    baselines: list[str]
    datasets: list[str]


class PlanVersionRow(BaseModel):
    version: int
    locked_at: datetime
    locked_by: str
    reason: str
    sha256: str
    changed: list[str]
    """Fields that differ from the version before (``plans.field.<name>``)."""
    clock_back: bool
    """An earlier version has a later date: the clock of the computer was changed in between."""


class PlanCurrent(BaseModel):
    """The version in force, or the one that was asked for."""

    version: int
    title: str
    plan: PlanContent
    claim: PlanClaim
    reason: str
    locked_at: datetime
    sha256: str
    experiment_id: str
    path: str
    file: Literal["ok", "missing", "changed"]


class PlanView(BaseModel):
    """What a client shows of a point's plan."""

    point_id: str
    archived: bool
    """The research point is archived: its plan can be read, and no change is taken."""
    draft: PlanContent | None
    draft_seq: int
    draft_saved_at: datetime | None
    prefill: PlanContent | None
    """What the card says already, for a plan that has neither a draft nor a version."""
    prefill_from: list[str]
    """Fields of ``prefill`` that come from the card."""
    prefill_cut: list[str]
    """Those of them for which the card says more than fits."""
    card: PlanCard
    missing: list[str]
    """What locking the draft (or the prefilled plan) still needs."""
    suggest: PlanSuggestions
    earlier_runs: list[str]
    """Runs of the point that were imported and not left out of the plan. Void runs never count."""
    plan_seq: int
    versions: list[PlanVersionRow]
    current: PlanCurrent | None
    claim_differs: bool
    """The card has another hypothesis or method than when the version in force was locked
    (:meth:`~orange_core.plans.events.PlanVersion.claim_differs`)."""
    comparison: Comparison | None
    """The version in force beside the results (:mod:`orange_core.plans.rules`); ``null`` without a version, or when
    ``results_unreadable``."""
    results_unreadable: bool
    """``results/ledger.jsonl`` could not be read, so nothing was compared."""
    evidence_since: list[PlanAnswerRun]
    """Runs of the recorded evidence of which the user has said something else since
    (:meth:`~orange_core.plans.rules.PlanCheck.since`)."""
    runs: dict[str, SaidItem]
    values: dict[str, SaidValues]
    verdict: PlanVerdict | None


class _Judgement(BaseModel):
    """What the user sends as a verdict."""

    verdict: Literal["reached", "not_reached", "unclear"] | None
    note: str = Field(max_length=2000)


class PlanService:
    """The experiment plans of one workspace."""

    def __init__(self, ws: Workspace) -> None:
        self.ws = ws

    # --- reads ---------------------------------------------------------------------------------
    def _point(self, pid: str) -> ResearchPoint:
        point = self.ws.state.points.get(pid)
        if point is None:
            raise PointNotFound(f"research point {pid} does not exist", details={"point_id": pid})
        return point

    def get(self, pid: str) -> PointPlan:
        self._point(pid)
        return self.ws.state.plans.of(pid)

    def version(self, pid: str, number: int | None = None) -> PlanVersion:
        """The version ``number`` (the one in force without a number)."""
        versions = self.get(pid).versions
        if number is None and versions:
            return versions[-1]
        found = next((v for v in versions if v.version == number), None)
        if found is None:
            raise PlanVersionNotFound(
                f"the plan of {pid} has no version {number}", details={"point_id": pid, "version": number}
            )
        return found

    def runs_of(self, pid: str, *, void: bool = False) -> list[str]:
        """Runs imported for the point; void ones only with ``void``."""
        runs = tuple(self.ws.state.experiments.runs.values())
        return sorted(r.id for r in runs if self.point_of(r) == pid and (void or r.mark is not RunMark.VOID))

    def point_of(self, run: RunSummary) -> str | None:
        """The research point that a run, or else its experiment, was made for."""
        experiment = self.ws.state.experiments.experiments.get(run.experiment_id)
        return run.point_id or (experiment.point_id if experiment is not None else None)

    def prefill(self, pid: str) -> tuple[PlanContent, list[str], list[str]]:
        """What the card says already, the fields that come from it, and those for which it says more than fits.
        Metrics and baselines stay open: an invented one is worse than an empty field."""
        card = self._point(pid)
        cut: dict[str, None] = {}

        def fit(name: str, value: Any, limit: int) -> Any:
            if len(value) > limit:
                cut[name] = None
            return value[:limit]

        datasets: dict[str, dict[str, str]] = {}
        for text in card.resources.datasets:
            line = " ".join(text.split())
            short = len(line) <= 120
            datasets.setdefault(norm(line), {"name": line} if short else {"note": fit("datasets", line, 500)})
        datasets.pop("", None)
        cost = ""
        if card.resources.est_cost_cny:
            locale = self.ws.config.locale.ui_locale
            cost = "\n" + t("plans.prefill.cost", locale, cost=card.resources.est_cost_cny)
        plan = card.validation
        found = {
            "hypothesis": fit("hypothesis", card.hypothesis.strip(), 4000),
            "datasets": fit("datasets", list(datasets.values()), 20),
            "success": fit("success", plan.success_threshold.strip(), 2000),
            "stop": fit("stop", plan.kill_criteria.strip(), 2000),
            "steps": fit("steps", plan.mve_plan.strip() or plan.upgrade_experiment.strip(), 8000),
            "budget": fit("budget", card.resources.compute.strip(), 1000 - len(cost)) + cost,
        }
        content = PlanContent.model_validate({**found, "seeds": _DEFAULT_SEEDS})
        return content, [name for name in found if getattr(content, name)], list(cut)

    def _ledger(self) -> list[LedgerEntry] | None:
        """Every value of the project; ``None`` when the file cannot be read: the plan is shown all the same."""
        try:
            return ExperimentService(self.ws).ledger()
        except LedgerUnreadable as exc:
            log.warning("cannot read the results: %s", exc)
            return None

    def check(self, card: ResearchPoint, ledger: Iterable[LedgerEntry]) -> PlanCheck | None:
        """The locked plan of ``card`` beside its runs; ``None`` without a locked plan."""
        plan = self.ws.state.plans.of(card.id)
        if plan.locked is None:
            return None
        runs = tuple(self.ws.state.experiments.runs.values())
        known = {run.id for run in runs}
        own = [rid for rid in self.runs_of(card.id, void=True) if rid in known]
        entries: dict[str, list[LedgerEntry]] = {rid: [] for rid in own}
        for entry in ledger:
            if entry.run_id in entries:
                entries[entry.run_id].append(entry)
        return PlanCheck(plan, card, runs=runs, own=own, entries=entries)

    def suggestions(self, pid: str, ledger: Iterable[LedgerEntry]) -> PlanSuggestions:
        better: dict[str, tuple[int, str]] = {}
        metrics: dict[str, str] = {}
        baselines: dict[str, str] = {}
        datasets = {norm(d.name): d.name for d in tuple(self.ws.state.datasets.datasets.values())}

        def used(name: str, direction: str | None, seq: int) -> None:
            metrics.setdefault(norm(name), name)
            if direction and seq >= better.get(norm(name), (0, ""))[0]:
                better[norm(name)] = (seq, direction)

        for other in tuple(self.ws.state.plans.plans.values()):
            for version in other.versions:
                for metric in version.plan.metrics:
                    used(metric.name, metric.better, version.seq)
                if other.point_id != pid:
                    baselines.update({norm(b.name): b.name for b in version.plan.baselines})
        for point in tuple(self.ws.state.points.values()):
            evidence = point.experiment_evidence
            if evidence is not None:
                used(evidence.metric, evidence.better, evidence.recorded_seq)
        void = {run.id for run in tuple(self.ws.state.experiments.runs.values()) if not run.citable}
        for entry in ledger:
            if entry.run_id not in void:
                used(entry.name, None, 0)
        return PlanSuggestions(
            metrics=[
                SuggestedMetric(name=name, better=better[key][1] if key in better else None)
                for key, name in list(metrics.items())[:_MAX_SUGGESTIONS]
            ],
            baselines=list(baselines.values())[:_MAX_SUGGESTIONS],
            datasets=list(datasets.values())[:_MAX_SUGGESTIONS],
        )

    def view(self, pid: str, version: int | None = None) -> PlanView:
        """Reads only, so it also works in a read-only workspace. ``version``: show that version as
        ``current``."""
        card, plan = self._point(pid), self.get(pid)
        last = plan.locked
        shown = self.version(pid, version) if version is not None else last
        prefill, source, cut = (None, [], []) if plan.draft or last else self.prefill(pid)
        open_plan = plan.draft or prefill
        ledger = self._ledger()
        check = None if ledger is None else self.check(card, ledger)
        rows = []
        for before, v in zip((None, *plan.versions), plan.versions, strict=False):
            rows.append(
                PlanVersionRow(
                    changed=changed_fields((before.plan, before.claim), (v.plan, v.claim)) if before else [],
                    clock_back=any(o.version < v.version and o.locked_at > v.locked_at for o in plan.versions),
                    **v.model_dump(include={"version", "locked_at", "locked_by", "reason", "sha256"}),
                )
            )
        return PlanView(
            point_id=pid,
            archived=card.is_archived,
            draft=plan.draft,
            draft_seq=plan.draft_seq,
            draft_saved_at=plan.draft_saved_at,
            prefill=prefill,
            prefill_from=source,
            prefill_cut=cut,
            card=PlanCard(
                hypothesis=card.hypothesis,
                method=card.method,
                mve_plan=card.validation.mve_plan,
                upgrade_experiment=card.validation.upgrade_experiment,
                success=card.validation.success_threshold,
                stop=card.validation.kill_criteria,
            ),
            missing=missing(open_plan) if open_plan is not None else [],
            suggest=self.suggestions(pid, ledger or []),
            earlier_runs=[r for r in self.runs_of(pid) if r not in plan.runs or plan.runs[r].kind != "none"],
            plan_seq=plan.plan_seq,
            versions=rows,
            current=None
            if shown is None
            else PlanCurrent(
                version=shown.version,
                title=shown.title,
                plan=shown.plan,
                claim=shown.claim,
                reason=shown.reason,
                locked_at=shown.locked_at,
                sha256=shown.sha256,
                experiment_id=shown.experiment_id,
                path=contract_path(plan, shown),
                file=file_state(self.ws, plan, shown),
            ),
            claim_differs=last is not None and last.claim_differs(card),
            comparison=check.compare() if check else None,
            results_unreadable=ledger is None,
            evidence_since=check.since(card.experiment_evidence) if check and card.experiment_evidence else [],
            runs=plan.runs,
            values=plan.values,
            verdict=plan.verdict,
        )

    def export(
        self, pid: str, *, version: int | None = None, draft: bool = False, locale: str | None = None
    ) -> tuple[str, str]:
        """``(file name, Markdown)`` of the sheet: of ``version``, else of the version in force. With ``draft``, or
        when nothing is locked yet, of what a lock would lock now: the draft, without one the version in force or what
        the card says already, each with the hypothesis and method of the card as it is now."""
        card, plan = self._point(pid), self.get(pid)
        locale = locale or self.ws.config.locale.ui_locale
        if version is None and (draft or not plan.versions):
            content = plan.draft or (plan.locked.plan if plan.locked else self.prefill(pid)[0])
            text = render_sheet(
                content, point=pid, title=card.title, claim=_claim(card), version=None, locale=locale
            )
            return f"{pid}-plan-draft.md", text
        v = self.version(pid, version)
        text = render_sheet(v.plan, point=pid, title=v.title, claim=v.claim, version=v, locale=locale)
        return f"{pid}-plan-v{v.version}.md", text

    # --- writes --------------------------------------------------------------------------------
    def _writable(self, pid: str) -> PointPlan:
        plan = self.get(pid)
        if self._point(pid).is_archived:
            raise PlanPointArchived(f"{pid} is archived", details={"point_id": pid})
        return plan

    def _locked(self, pid: str) -> tuple[PointPlan, PlanVersion]:
        plan = self._writable(pid)
        if plan.locked is None:
            raise PlanNotLocked(f"the plan of {pid} is not locked", details={"point_id": pid})
        return plan, plan.locked

    def _commit(self, pid: str, type_: str, data: dict[str, Any], actor: Actor | None, idem: str | None = None) -> None:
        self.ws.commit(NewEvent(type=type_, actor=actor or Actor.user(), subject=pid, data=data, idem=idem))

    @staticmethod
    def _conflict(plan: PointPlan) -> ConflictError:
        return ConflictError(
            f"the experiment plan of {plan.point_id} changed since it was read",
            details={"point_id": plan.point_id, "draft_seq": plan.draft_seq, "plan_seq": plan.plan_seq},
        )

    def save_draft(
        self, pid: str, raw: PlanContent | Mapping[str, Any] | None, *, draft_seq: int, actor: Actor | None = None
    ) -> PointPlan:
        """Save the whole draft, complete or not; ``None`` discards it, and so does a draft that says what is
        locked. Nothing new writes nothing."""
        content = None if raw is None else parse_plan(raw)
        with self.ws.transaction():
            plan = self._writable(pid)
            if plan.locked is not None and content == plan.locked.plan:
                content = None
            if content == plan.draft:
                return plan
            if draft_seq != plan.draft_seq:
                raise self._conflict(plan)
            data = {"plan": None if content is None else content.model_dump(mode="json")}
            self._commit(pid, ev.PLAN_SAVED, data, actor)
        return self.get(pid)

    def lock(
        self,
        pid: str,
        *,
        draft_seq: int,
        plan_seq: int,
        plan: PlanContent | Mapping[str, Any] | None = None,
        reason: str = "",
        count_earlier_runs: bool = False,
        actor: Actor | None = None,
    ) -> PointPlan:
        """Lock ``plan`` (the draft without one) as the next version.

        Runs imported before the first lock are left out of the plan (the user's own answers keep counting for
        them) unless ``count_earlier_runs``. The plan gets the point's only experiment when there is exactly one
        and nobody else's ``contract.yaml`` lies there, else a new one; later versions stay with it."""
        sent = None if plan is None else parse_plan(plan)
        actor, reason = actor or Actor.user(), reason.strip()
        if len(reason) > MAX_REASON_CHARS:
            raise _refused("reason", "too_long", limit=MAX_REASON_CHARS)
        request = {"reason": reason, "draft_seq": draft_seq, "count_earlier_runs": bool(count_earlier_runs)}
        idem = f"plan:{pid}:{plan_seq}:locked"
        with self.ws.transaction():
            now = self._writable(pid)
            last = now.locked
            if plan_seq != now.plan_seq:
                done = self.ws.events.get_by_idem(idem)
                same = done is not None and request == {key: done.data.get(key) for key in request}
                if same and (sent is None or sent == PlanContent.model_validate(done.data["plan"])):
                    return now
                raise self._conflict(now)
            if draft_seq != now.draft_seq:
                raise self._conflict(now)
            content = sent or now.draft or (last.plan if last else self.prefill(pid)[0])
            if needed := missing(content):
                raise PlanIncomplete(f"the plan of {pid} is not complete", details={"missing": needed})
            card = self._point(pid)
            claim = _claim(card)
            if last is not None:
                if not changed_fields((last.plan, last.claim), (content, claim)):
                    raise PlanUnchanged(f"version {last.version} says the same", details={"version": last.version})
                if not reason:
                    raise PlanReasonRequired("say why the plan changes", details={"point_id": pid})
            # the next full second: a run that started within this one must not look later than the lock
            at = (utcnow() + timedelta(microseconds=999_999)).strftime("%Y-%m-%dT%H:%M:%SZ")
            batch: list[NewEvent] = []
            if last is not None:
                experiment_id, folder = last.experiment_id, last.dir
            else:
                experiment, created = self._experiment_for(pid, card.title, actor)
                experiment_id, folder = experiment.id, experiment.dir
                batch += created
            number = len(now.versions) + 1
            title = " ".join(card.title.split())
            text = contract_text(
                content, claim, point=pid, title=title, version=number, locked_at=at, reason=reason
            )
            data = {
                "version": number,
                "title": title,
                "claim": claim.model_dump(),
                "plan": content.model_dump(mode="json"),
                "contract": text,
                "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                "locked_at": at,
                "experiment_id": experiment_id,
                "dir": folder,
                **request,
            }
            batch.append(NewEvent(type=ev.PLAN_LOCKED, actor=actor, subject=pid, data=data, idem=idem))
            earlier = [] if last is not None or count_earlier_runs else self.runs_of(pid)
            if earlier:
                item = PlanRunItem(kind="none", why=BEFORE_PLAN).model_dump(mode="json")
                matched = {"runs": dict.fromkeys(earlier, item), "values": {}}
                key = f"plan:{pid}:{plan_seq}:matched"
                batch.append(NewEvent(type=ev.PLAN_MATCHED, actor=actor, subject=pid, data=matched, idem=key))
            self.ws.commit(batch)
        return self.get(pid)

    def _experiment_for(self, pid: str, title: str, actor: Actor) -> tuple[Experiment, list[NewEvent]]:
        service = ExperimentService(self.ws)
        own = [e for e in service.list_experiments() if e.point_id == pid]
        if len(own) == 1 and not holds_contract(self.ws, own[0].dir):
            return own[0], []
        new = service.new_experiment(title, pid)
        return new, [service.created_event(new, actor)]

    def match(
        self,
        pid: str,
        *,
        plan_seq: int,
        runs: Mapping[str, Any] | None = None,
        values: Mapping[str, Any] | None = None,
        actor: Actor | None = None,
    ) -> PointPlan:
        """Say which planned item a run is, and which value of the results is a planned metric. Only the named
        runs and metrics change; ``None`` forgets what was said. Makes no new version."""
        with self.ws.transaction():
            plan, last = self._locked(pid)
            data = {"runs": self._said_runs(pid, last, runs or {}), "values": self._said_values(pid, plan, values or {})}
            idem = f"plan:{pid}:{plan_seq}:matched"
            if plan_seq != plan.plan_seq:
                done = self.ws.events.get_by_idem(idem)
                if done is not None and done.data == data:
                    return plan
                raise self._conflict(plan)
            old_runs = {k: v.model_dump(mode="json", exclude={"at"}) for k, v in plan.runs.items()}
            # the plan may spell a metric in another way now than when its value was explained
            before = {k: plan.said_values(k) for k in data["values"]}
            old_values = {k: v.model_dump(mode="json")["values"] for k, v in before.items() if v is not None}
            if all(old_runs.get(k) == v for k, v in data["runs"].items()) and all(
                old_values.get(k) == v for k, v in data["values"].items()
            ):
                return plan
            self._commit(pid, ev.PLAN_MATCHED, data, actor, idem)
        return self.get(pid)

    def _said_runs(self, pid: str, last: PlanVersion, raw: Mapping[str, Any]) -> dict[str, Any]:
        known = self.runs_of(pid, void=True)
        keys = {rid: normalize_display_id(rid, "R") for rid in raw}
        unknown = [rid for rid, key in keys.items() if key not in known]
        if unknown:
            raise PlanRunUnknown(f"{', '.join(unknown)}: no run of {pid}", details={"point_id": pid, "runs": unknown})
        out: dict[str, Any] = {}
        for rid, value in raw.items():
            at = f"runs.{keys[rid]}"
            out[keys[rid]] = None
            if value is None:
                continue
            item = read_input(PlanRunItem, value, at=at)
            named = {"baseline": last.plan.baselines, "ablation": last.plan.ablations}.get(item.kind)
            out[keys[rid]] = {
                "kind": item.kind,
                "name": "" if named is None else _planned(item.name, named, f"{at}.name"),
                "datasets": [_planned(d, last.plan.datasets, f"{at}.datasets") for d in item.datasets or []] or None,
                "why": item.why if item.kind == "none" else "",
            }
        return out

    def _said_values(self, pid: str, plan: PointPlan, raw: Mapping[str, Any]) -> dict[str, Any]:
        """A metric that only an earlier version has can be explained too: that version is still looked at. What was
        said before may be sent again, although the run that held the value is void now."""
        if not raw:
            return {}
        metrics = {norm(m.name): m.name for v in plan.versions for m in v.plan.metrics}
        unknown = [name for name in raw if norm(name) not in metrics]
        if unknown:
            raise PlanMetricUnknown(f"{', '.join(unknown)}: not in the plan", details={"metrics": unknown})
        there: dict[str, set[str]] = {}
        if any(isinstance(value, list) for value in raw.values()):
            runs = set(self.runs_of(pid))
            for e in ExperimentService(self.ws).ledger():
                if e.run_id in runs:
                    there.setdefault(e.name, set()).add(e.split or "")
        datasets = [d for v in reversed(plan.versions) for d in v.plan.datasets]
        out: dict[str, Any] = {}
        for metric, value in raw.items():
            name = metrics[norm(metric)]
            out[name] = value
            if value is None or value == NOT_MEASURED:
                continue
            if not isinstance(value, list) or not value:
                raise _refused(f"values.{name}", "invalid")
            out[name], old = [], plan.said_values(name)
            before = old.values if old is not None and isinstance(old.values, list) else []
            for i, entry in enumerate(value):
                at = f"values.{name}.{i}"
                said = read_input(PlanValue, entry, at=at)
                if said not in before:
                    if said.name not in there:
                        raise _refused(f"{at}.name", "not_in_results")
                    if said.split is not None and said.split not in there[said.name]:
                        raise _refused(f"{at}.split", "split_not_in_results")
                data = None if said.dataset is None else _planned(said.dataset, datasets, f"{at}.dataset")
                out[name].append({"name": said.name, "split": said.split, "dataset": data})
        return out

    def judge(
        self,
        pid: str,
        verdict: Literal["reached", "not_reached", "unclear"] | None,
        *,
        note: str = "",
        actor: Actor | None = None,
    ) -> PointPlan:
        """The user's own verdict on what counts as success (``None`` takes it back)."""
        said = read_input(_Judgement, {"verdict": verdict, "note": note.strip()})
        with self.ws.transaction():
            plan, last = self._locked(pid)
            old = plan.verdict.model_dump(include={"version", "verdict", "note"}) if plan.verdict else None
            data = {"version": last.version, "verdict": verdict, "note": said.note if verdict else ""}
            if data == old or (verdict is None and old is None):
                return plan
            self._commit(pid, ev.PLAN_JUDGED, data, actor)
        return self.get(pid)


def _claim(card: ResearchPoint) -> PlanClaim:
    return PlanClaim(hypothesis=card.hypothesis, method=card.method)


def _refused(field: str, code: str, **params: Any) -> PlanInvalid:
    return PlanInvalid(f"{field}: {code}", details={"errors": [{"field": field, "code": code, **params}]})


def _planned(name: str, items: list[PlannedItem], field: str) -> str:
    """The name as the plan spells it."""
    found = next((item.name for item in items if norm(item.name) == norm(name)), None)
    if found is None:
        raise _refused(field, "not_planned")
    return found
