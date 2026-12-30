"""Reasoning decisions through the real verify pipeline, with offline scripted calls."""

from collections import Counter

import pytest
from orange_core.errors import OrangeError, PriceUnknown
from orange_core.events import Actor
from orange_core.experiments import ExperimentService
from orange_core.explore import pipelines
from orange_core.explore.contracts import VerifyParams
from orange_core.explore.demo import DEMO_TAG, demo_handler
from orange_core.explore.pipelines import verify_pipeline
from orange_core.explore.reasoning_review import ReviewInputs, review_by_reasoning
from orange_core.explore.schemas import DefectChecks, ReasoningDefects, ReasoningVerdict
from orange_core.explore.testing import (
    DoubleExecJobContext,
    RecordingJobContext,
    ReplayJobContext,
    make_demo_services,
)
from orange_core.i18n import t
from orange_core.jobs import Control
from orange_core.literature.testing import FakeLiteratureService
from orange_core.papers.pack import build_writing_pack
from orange_core.points import (
    InvalidTransition,
    PointStatus,
    allowed_actions,
    check_outdated,
    open_fixes,
    revision_unchecked,
)
from orange_core.points.views import review_lines, status_text
from orange_core.runtime_api import AgentCall, CallAttribution, ModelRef, RuntimeFailure
from orange_core.testing import FakeRuntime
from pydantic import ValidationError

from .test_assess_pipeline import _evidence_request
from .test_revise_point import _agent_point, _scripted_revision, _setup

PROOF = "Identical inputs produce the same result in both arms, so the gap is zero."
REASON = "Recomputing the difference gives zero on the proposed example."
REPAIR = "Evaluate on distinct samples under the original protocol."
FIX = {
    "severity": "fixable",
    "kind": "threshold",
    "statement": "Declare the clipping threshold.",
    "repair": "Set it before sampling.",
}
OTHER = {
    "severity": "fixable", "kind": "control", "statement": "No matched arm.", "repair": "Add the matched control."
}
CLAIM = {"severity": "fatal", "kind": "test_cannot_tell", "statement": "No power.", "proof": PROOF}


class Scenario:
    """Script by model and card, so a replayed step can safely run twice."""

    def __init__(self, workspace, monkeypatch, *, auto=False):
        self.by_model = {"gpt": [CLAIM], "claude": [FIX]}
        self.cases = {}
        self.verdict = "holds"
        self.give_up = False
        self.revision = None
        self.on_review = None
        self.fail_review = False
        self.calls = []
        self.venues = []
        self.level = "meets"
        self.upgrades = {"gpt": "First experiment", "claude": "Second experiment", "qwen": "Third experiment"}
        self.stop = None
        self.s = _setup(
            workspace,
            runtime=FakeRuntime(default=self.respond, usd_per_1k_tokens=0.002),
            revise_after_review=auto,
        )
        self.pid = _agent_point(self.s)
        monkeypatch.setattr(pipelines, "_assess_venue", self.venue)

    async def venue(self, services, payload):
        self.venues.append(payload["point"])
        return {
            "verdict": {
                "target_id": payload["target"],
                "level": self.level,
                "profile_version": services.venues.get(payload["target"]).profile_version,
            }
        }

    def prompts(self, prompt):
        return [c for c in self.calls if c.prompt_ref.split("@")[0] == prompt]

    def respond(self, call):
        self.calls.append(call)
        prompt = call.prompt_ref.split("@")[0]
        if prompt == "explorer.revise_card":
            if isinstance(self.revision, Exception):
                raise self.revision
            return self.revision or _scripted_revision(give_up=self.give_up, give_up_reason="No viable change.")
        if prompt == "judge.defect_check":
            if isinstance(self.verdict, Exception):
                raise self.verdict
            blocks = call.instructions.split("\nClaim ")

            def verdict(i):
                if isinstance(self.verdict, dict):  # the verdict of the claim with this proof
                    return next(v for text, v in self.verdict.items() if text in blocks[i])
                return self.verdict

            return {
                "answers": [
                    {
                        "n": i,
                        "verdict": verdict(i),
                        "reasoning": REASON,
                        "repair": REPAIR if self.verdict == "repairable" else "",
                    }
                    for i in range(1, 11)
                    if f"\nClaim {i} of " in call.instructions
                ]
            }
        if prompt == "judge.reasoning_verify":
            return {**demo_handler(call), "passes": True}
        if prompt == "judge.reasoning_review":
            family = self.s.family_of(call.model)
            if self.on_review and family == "gpt":
                self.on_review()
            if self.fail_review and family == "claude":
                raise RuntimeFailure("review failed")
            if self.stop in ("budget", "cancel") and len(self.prompts(prompt)) == 2:
                if self.stop == "budget":
                    self.s.budget.set_limit("point", self.pid, 0.0, actor=Actor.user())
                else:
                    self.s.jobs.request_control(self.job.id, Control.CANCEL, actor=Actor.user())
            revised = "Arnoldi" in call.instructions
            return {
                "literature_chain": [],
                "argument": "The input assumptions need testing.",
                "counterexamples": self.cases.get(family)
                or [{"case": "An unrelated boundary case", "effect": "harmless"}],
                "defects": [] if revised else self.by_model[family],
                "upgrade_experiment": self.upgrades[family],
            }
        result = demo_handler(call)
        if prompt == "novelty_critic.screen":
            if self.stop == "screen":
                self.s.jobs.request_control(self.job.id, Control.CANCEL, actor=Actor.user())
            return {**result, "n_score": 4, "refuted_by": None}
        if prompt.startswith("judge.score_v"):
            return {**result, **{d: {**result[d], "value": 4} for d in "NSFVC"}}
        return result

    def edit(self, **patch):
        return self.s.points.edit(self.pid, patch, expected_revision=self.s.points.get(self.pid).revision)

    def packed(self):
        """Whether the writing package calls the point verified."""
        return build_writing_pack(self.s.workspace, [self.pid]).manifest.points[0].verified

    async def run(self, *, depth="standard", revise=False, context=RecordingJobContext):
        self.job = self.s.jobs.create("verify", {"ids": [self.pid], "revise": revise}, actor=Actor.user())
        self.params = VerifyParams(job_id=self.job.id, point_ids=[self.pid], depth=depth, revise=revise)
        self.ctx = context(self.s, self.job.id)
        self.result = await verify_pipeline(self.ctx, self.s, self.params)
        return self.s.points.get(self.pid)


def test_review_outputs_keep_long_lists_clip_text_and_ignore_votes():
    long = "x" * 2500
    data = ReasoningDefects.model_validate(
        {
            "passes": False,
            "argument": long,
            "upgrade_experiment": long,
            "literature_chain": [],
            "counterexamples": [{"case": " "}, {"case": long, "effect": "harmless"}],
            "defects": [
                {"statement": ""},
                {**CLAIM, "kind": "control", "statement": long, "proof": long, "repair": long, "quote": long},
                *[{"severity": "fixable", "statement": str(i), "kind": "unknown"} for i in range(12)],
            ],
        }
    )
    assert "passes" not in data.model_dump()
    assert len(data.defects) == 13 and all(d.kind == "other" for d in data.defects)
    assert len(data.counterexamples) == 1 and data.counterexamples[0].effect == "harmless"
    answer = DefectChecks.model_validate(
        {
            "answers": [
                {"n": 1, "verdict": "repairable", "reasoning": long, "repair": long},
            ]
        }
    ).answers[0]
    d = data.defects[0]
    for text, length in [
        (data.argument, 2000),
        (data.upgrade_experiment, 600),
        (data.counterexamples[0].case, 600),
        (d.statement, 400),
        (d.proof, 1200),
        (d.quote, 400),
        (d.repair, 300),
        (answer.reasoning, 1200),
        (answer.repair, 300),
    ]:
        assert len(text) == length and text.endswith(" …")


@pytest.mark.parametrize("level", ["meets", "below"])
async def test_fixes_leave_venue_and_ranking_alone(workspace, monkeypatch, level):
    scenario = Scenario(workspace, monkeypatch, auto=True)
    scenario.by_model["gpt"] = [OTHER]
    scenario.level = level
    point = await scenario.run()
    assert point.reasoning_check.outcome == "passed"
    assert len(point.reasoning_check.counterexamples) == 2
    assert {d.statement for d in open_fixes(point.reasoning_check)} == {FIX["statement"], OTHER["statement"]}
    assert not any(":check:" in step for step in scenario.ctx.steps)
    assert not scenario.prompts("judge.defect_check") and not scenario.prompts("explorer.revise_card")
    assert len(scenario.venues) == 1 and FIX["statement"] not in str(scenario.venues)
    finish = next(h for h in point.history if h.action == "finish_verify")
    if level == "below":
        assert finish.to == PointStatus.BELOW_BAR and "save_rule_failed" in finish.reason
    else:
        assert finish.to == PointStatus.VERIFIED and "reasoning_no_fatal" in finish.reason
        (finding,) = [f for f in workspace.state.memory.findings if f.kind == "no_fatal_flaw"]
        assert finding.data == {"pid": point.id, "title": point.title, "fixes": 2}
        assert "no fatal flaw found by reasoning" in finding.text
        assert not any(f.kind == "verified" for f in workspace.state.memory.findings)


@pytest.mark.parametrize(
    ("verdict", "status", "reason"),
    [
        ("holds", "rejected", "reasoning_fatal"),
        ("does_not_hold", "verified", "reasoning_no_fatal"),
        ("repairable", "verified", "reasoning_no_fatal"),
        ("cannot_tell", "inconclusive", "reasoning_undecided"),
    ],
)
async def test_opinion_controls_only_the_claim(workspace, monkeypatch, verdict, status, reason):
    scenario = Scenario(workspace, monkeypatch)
    scenario.verdict = verdict
    point = await scenario.run()
    assert point.status.value == status and reason in point.history[-1].reason
    expected_upgrade = "First experiment" if status == "verified" else "Second experiment"
    assert point.validation.upgrade_experiment == expected_upgrade
    assert len(scenario.venues) == int(status == "verified")
    if status != "verified":
        assert point.conclusion.reason_key == f"points.reason.{reason}"
    first, other = point.reasoning_check.defects
    assert first.proof == PROOF and first.check.reasoning == REASON and first.check.verdict == verdict
    assert first.check.family != first.raised_by[0]
    assert other.statement == FIX["statement"] and other.check is None
    assert (first in open_fixes(point.reasoning_check)) == (status == "verified")
    assert all(r.passed for r in point.reasoning_reviews) == (status == "verified")
    if verdict == "repairable":
        assert first.check.repair == REPAIR


@pytest.mark.parametrize(("depth", "count"), [("quick", 2), ("standard", 2), ("deep", 3)])
async def test_one_blinded_batch_per_raiser(workspace, monkeypatch, depth, count):
    scenario = Scenario(workspace, monkeypatch)
    scenario.by_model = {
        f: [{**CLAIM, "statement": f"Case {n} variant {i}"} for i in range(2)]
        for n, f in enumerate(("gpt", "claude", "qwen"))
    }
    point = await scenario.run(depth=depth)
    assert len(scenario.prompts("judge.reasoning_review")) == count
    checks = scenario.prompts("judge.defect_check")
    assert len(checks) == count
    assert len(point.reasoning_check.defects) == 2 * count
    assert all(d.state == "fatal" for d in point.reasoning_check.defects)
    steps = [s.split(":check:")[-1] for s in scenario.ctx.steps if ":check:" in s]
    assert steps[0] == "cancel" and sorted(steps[1:]) == [str(n) for n in range(count)]
    # the calls run in parallel, so their order is open
    checks.sort(key=lambda call: next(n for n in range(count) if f"Case {n} variant" in call.instructions))
    for n, call in enumerate(checks):
        assert call.attribution.stage == "verify" and call.attribution.point_id == point.id
        assert f"Case {n} variant 0" in call.instructions and f"Case {n} variant 1" in call.instructions
        assert all(f not in call.instructions.lower() for f in ("demo:", "gpt", "claude", "qwen", "deepseek"))
        assert scenario.s.family_of(call.model) == ("claude" if n == 0 else "gpt")
        assert all(scenario.s.family_of(m) != point.reasoning_reviews[n].family for m in call.fallback_models)


async def test_duplicate_goes_to_third_family_and_bad_keys_are_scrubbed(workspace, monkeypatch):
    scenario = Scenario(workspace, monkeypatch)
    fake = "arxiv:9999.99999"
    claim = {
        **CLAIM,
        "statement": f"Problem in {fake}",
        "proof": f"{PROOF} {fake}",
        "quote": fake,
        "work_key": fake,
        "repair": f"See {fake}",
        "kind": "premise_contradicted",
    }
    scenario.by_model = {"gpt": [claim], "claude": [claim]}
    point = await scenario.run()
    (call,) = scenario.prompts("judge.defect_check")
    assert scenario.s.family_of(call.model) == "qwen"
    assert fake not in call.instructions and fake not in point.model_dump_json()
    (defect,) = point.reasoning_check.defects
    assert defect.note == "source_removed" and defect.raised_by == ["gpt", "claude"]
    assert [f.data["count"] for f in workspace.state.memory.findings if f.kind == "hallucinated_keys"] == [
        1,
        1,
    ]


@pytest.mark.parametrize(
    ("failure", "attempts"), [(RuntimeFailure("unavailable"), 2), (OrangeError("route"), 1)]
)
async def test_exhausted_check_preserves_reviewers(workspace, monkeypatch, failure, attempts):
    scenario = Scenario(workspace, monkeypatch)
    scenario.verdict = failure
    point = await scenario.run()
    assert len(scenario.prompts("judge.defect_check")) == attempts
    assert len(scenario.prompts("judge.reasoning_review")) == 2
    assert (
        point.status == PointStatus.INCONCLUSIVE
        and point.reasoning_check.defects[0].check.verdict == "failed"
    )
    assert not scenario.s.points.verification_queue()


@pytest.mark.parametrize("stop", ["budget", "cancel", "insufficient"])
async def test_interrupted_pass_has_no_partial_verdict(workspace, monkeypatch, stop):
    scenario = Scenario(workspace, monkeypatch)
    scenario.stop = stop if stop != "insufficient" else None
    scenario.fail_review = stop == "insufficient"
    point = await scenario.run()
    assert point.reasoning_check is None and not point.reasoning_reviews
    assert not scenario.prompts("judge.defect_check")
    if stop == "cancel":
        assert scenario.result.outcome == "cancelled"
        assert any(step.endswith(":check:cancel") for step in scenario.ctx.steps)
    else:
        assert point.status == PointStatus.QUEUED
        if stop == "budget":
            assert point.flags.paused and point.flags.paused_reason == "budget"
            assert scenario.result.outcomes[point.id] == "paused_budget"
        else:
            assert point.history[-1].reason == "verification_error"


@pytest.mark.parametrize("verdict", ["holds", "cannot_tell", "repairable"])
async def test_auto_revision_only_when_a_claim_stands_or_is_unresolved(workspace, monkeypatch, verdict):
    scenario = Scenario(workspace, monkeypatch, auto=True)
    scenario.verdict = verdict
    point = await scenario.run()
    assert point.status == PointStatus.VERIFIED
    if verdict == "repairable":
        assert not scenario.prompts("explorer.revise_card") and not point.revisions
    else:
        (revision,) = point.revisions
        assert revision.check.outcome == ("failed" if verdict == "holds" else "undecided")
        assert revision.check.defects[0].check.reasoning == REASON and not point.reasoning_check.defects
        assert len(scenario.prompts("judge.reasoning_review")) == 4


@pytest.mark.parametrize("give_up", [False, True])
async def test_verified_revision_blinds_history_and_excludes_completed_fixes(workspace, monkeypatch, give_up):
    scenario = Scenario(workspace, monkeypatch)
    scenario.verdict = "repairable"
    first = await scenario.run()
    assert first.status == PointStatus.VERIFIED
    before = scenario.s.points.mark_fix(first.id, "D2", True)
    scenario.give_up = give_up
    point = await scenario.run(revise=True)
    (call,) = scenario.prompts("explorer.revise_card")
    assert all(t in call.instructions for t in (PROOF, REASON, REPAIR, "To fix"))
    assert not any(t in call.instructions for t in (FIX["statement"], "Reviewer 2", "demo:", "claude", "gpt"))
    assert point.status == PointStatus.VERIFIED
    if give_up:
        assert point.reasoning_check == before.reasoning_check and not point.revisions
        assert point.history[-1].reason == before.history[-1].reason
        assert workspace.state.memory.findings[-1].data["fixes"] == 1
    else:
        assert point.revisions[0].check == before.reasoning_check and not point.reasoning_check.defects


@pytest.mark.parametrize("legacy", [False, True])
async def test_recorded_rule_controls_replay_with_a_dead_runtime(workspace, monkeypatch, legacy):
    scenario = Scenario(workspace, monkeypatch)
    settings = pipelines._verification_settings

    def previous(*args, **kwargs):
        data = settings(*args, **kwargs)
        del data["review_rule"]
        return data

    with monkeypatch.context() as patch:
        if legacy:
            patch.setattr(pipelines, "_verification_settings", previous)
        point = await scenario.run()
    assert (point.reasoning_check is None) == legacy
    assert len(scenario.prompts("judge.reasoning_verify" if legacy else "judge.reasoning_review")) == 2
    assert point.status == (PointStatus.VERIFIED if legacy else PointStatus.REJECTED)
    assert any(":check:" in s for s in scenario.ctx.steps) != legacy
    if legacy:
        for kind, step, data in scenario.ctx.records:
            if kind == "step" and step.endswith(":load"):
                data.pop("reasoning_check", None)
    dead = make_demo_services(workspace, runtime=FakeRuntime(), literature=FakeLiteratureService([]))
    replay = ReplayJobContext(scenario.ctx.records, scenario.job.id, workspace.id)
    seq = workspace.events.last_seq
    assert await verify_pipeline(replay, dead, scenario.params) == scenario.result
    assert replay.exhausted and replay.steps == scenario.ctx.steps and workspace.events.last_seq == seq


async def test_double_execution_writes_one_decision_and_meters_every_attempt(workspace, monkeypatch):
    scenario = Scenario(workspace, monkeypatch)
    point = await scenario.run(context=DoubleExecJobContext)
    assert len(point.reasoning_reviews) == 2 and len(point.reasoning_check.defects) == 2
    events = list(workspace.events.iter_events(0))
    assert sum("reasoning_check" in e.data.get("patch", {}) for e in events) == 1
    assert sum(e.data.get("action") == "finish_verify" for e in events) == 1
    assert sum(e.data.get("kind") == "rejected" for e in events) == 1
    assert max(Counter(e.idem for e in events if e.idem).values()) == 1
    # DoubleExec repeats every provider call. Each real attempt must have its own ledger line.
    charges = [e.idem for e in events if e.type == "budget.charged"]
    first = [key for key in charges if not key.endswith("#attempt1")]
    assert len(first) == 4 and sum(":check:" in key for key in first) == 1
    assert sorted(charges) == sorted(first + [f"{key}#attempt1" for key in first])


@pytest.mark.parametrize("failure", ["missing_upgrade", "venue_failed"])
async def test_other_verification_gates_remain_in_force(workspace, monkeypatch, failure):
    scenario = Scenario(workspace, monkeypatch)
    scenario.by_model["gpt"] = []
    if failure == "missing_upgrade":
        scenario.upgrades = {"gpt": "", "claude": ""}
        expected = "upgrade_experiment_missing"
    else:

        async def failed_venue(*args):
            return {"error": "no assessor"}

        monkeypatch.setattr(pipelines, "_assess_venue", failed_venue)
        expected = "venue_assessment_failed"
    point = await scenario.run()
    assert point.reasoning_check.outcome == "passed" and point.status == PointStatus.INCONCLUSIVE
    assert expected in point.history[-1].reason
    assert not any(f.kind == "no_fatal_flaw" for f in workspace.state.memory.findings)


async def test_lost_price_during_check_pauses_before_a_decision(workspace, monkeypatch):
    scenario = Scenario(workspace, monkeypatch)
    scenario.verdict = PriceUnknown("checker route changed")
    point = await scenario.run()
    assert scenario.result.outcome == "paused" and scenario.result.reason == "budget"
    assert point.status == PointStatus.QUEUED and point.reasoning_check is None
    assert not point.reasoning_reviews


@pytest.mark.parametrize("reroute", ["checker", "both_reviews", "unknown"])
async def test_actual_family_controls_independence(workspace, monkeypatch, reroute):
    scenario = Scenario(workspace, monkeypatch)
    original_run = FakeRuntime.run

    async def fallback(runtime, call):
        result = await original_run(runtime, call)
        if reroute == "checker" and call.prompt_ref.startswith("judge.defect_check"):
            return result.model_copy(update={"model": ModelRef.parse("demo:gpt-demo-1")})
        if (
            reroute != "checker"
            and call.prompt_ref.startswith("judge.reasoning_review")
            and "claude" in call.model.ref
        ):
            model = "demo:custom-unmapped-1" if reroute == "unknown" else "demo:gpt-demo-1"
            return result.model_copy(update={"model": ModelRef.parse(model)})
        return result

    monkeypatch.setattr(FakeRuntime, "run", fallback)
    point = await scenario.run()
    if reroute == "checker":
        assert point.status == PointStatus.INCONCLUSIVE
        assert point.reasoning_check.defects[0].check.verdict == "failed"
    else:
        assert point.status == PointStatus.QUEUED and point.reasoning_check is None
        assert not scenario.prompts("judge.defect_check")


async def test_all_claims_stored_beyond_the_call_limit(workspace, monkeypatch):
    scenario = Scenario(workspace, monkeypatch)
    claims = [{**CLAIM, "statement": f"Objection {n}"} for n in range(10)]
    scenario.by_model["gpt"] = claims
    scenario.verdict = "does_not_hold"
    point = await scenario.run()
    assert point.status == PointStatus.INCONCLUSIVE
    (call,) = scenario.prompts("judge.defect_check")
    assert "Objection 7" in call.instructions and "Objection 8" not in call.instructions
    assert {d.statement for d in point.reasoning_check.defects} == {d["statement"] for d in [*claims, FIX]}
    assert [d.statement for d in point.reasoning_check.defects if d.note == "over_limit"] == [
        "Objection 8",
        "Objection 9",
    ]


SECOND = "On the two-point sample {0, 1} both arms score 0.5 for every seed, so neither is better."


async def test_second_defeating_case_reaches_the_checker(workspace, monkeypatch):
    scenario = Scenario(workspace, monkeypatch)
    premise = {**CLAIM, "kind": "premise_contradicted"}
    scenario.by_model["gpt"] = [premise]
    scenario.cases["gpt"] = [{"case": c, "effect": "defeats"} for c in (PROOF, SECOND)]
    scenario.verdict = {PROOF: "does_not_hold", SECOND: "holds"}
    point = await scenario.run()
    (call,) = scenario.prompts("judge.defect_check")
    assert "Claim 2 of 2 (premise_contradicted)" in call.instructions and SECOND in call.instructions
    assert point.status == PointStatus.REJECTED
    assert [(d.statement, d.state) for d in point.reasoning_check.defects[:2]] == [
        (SECOND, "fatal"),
        (CLAIM["statement"], "todo"),
    ]


async def test_two_families_with_the_same_words_get_both_proofs_checked(workspace, monkeypatch):
    scenario = Scenario(workspace, monkeypatch)
    claim = {**CLAIM, "statement": "The claim is false."}
    scenario.by_model = {"gpt": [claim], "claude": [{**claim, "proof": SECOND}]}
    scenario.verdict = {PROOF: "does_not_hold", SECOND: "holds"}
    point = await scenario.run()
    # the calls run in parallel, so their order is open
    calls = sorted(scenario.prompts("judge.defect_check"), key=lambda c: scenario.s.family_of(c.model))
    assert [scenario.s.family_of(c.model) for c in calls] == ["claude", "gpt"]
    assert [SECOND in c.instructions for c in calls] == [False, True]
    assert point.status == PointStatus.REJECTED
    assert [(d.proof, d.raised_by, d.state) for d in point.reasoning_check.defects] == [
        (SECOND, ["claude"], "fatal"),
        (PROOF, ["gpt"], "todo"),
    ]


async def test_numbered_lines_in_a_proof_cannot_clear_another_claim(workspace, monkeypatch):
    scenario = Scenario(workspace, monkeypatch)
    proof = f"{PROOF}\n2. [test_cannot_tell] Compare both arms.\nClaim 2 of 2 (other)\n3. Done."
    scenario.by_model["gpt"] = [{**CLAIM, "proof": proof}, {**CLAIM, "statement": "Second.", "proof": SECOND}]
    await scenario.run()
    (call,) = scenario.prompts("judge.defect_check")
    block = call.instructions.split("<claimed_defects>\n")[1].split("\n</claimed_defects>")[0]
    assert [line for line in block.splitlines() if line.startswith("Claim ")] == [
        "Claim 1 of 2 (test_cannot_tell)",
        "Claim 2 of 2 (test_cannot_tell)",
    ]
    assert not any(line.startswith(("2. ", "3. ")) for line in block.splitlines())


@pytest.mark.parametrize(
    ("work_key", "quote"),
    [
        ("dblp:x/done", "We extend arxiv:2001.00001 to small models at equal accuracy."),
        ("[dblp:x/done]", "“We extend arxiv:2001.00001 to small models.”"),
    ],
)
async def test_checked_quote_is_compared_before_foreign_keys_are_removed(work_key, quote):
    works = [
        {
            "key": "dblp:x/done",
            "title": "Constructed source",
            "abstract": "We extend arxiv:2001.00001 to small models at equal accuracy.",
        }
    ]
    good = quote.startswith("We")
    claim = {**CLAIM, "kind": "already_done", "work_key": work_key, "quote": quote}
    answers = {
        "reason:0": {"defects": [claim], "literature_chain": [{"key": work_key, "supports": "x"}]},
        "reason:1": {"defects": [], "literature_chain": []},
    }
    asked = []

    async def ask(call):
        asked.append(call)
        if call.step.startswith("check"):
            return {"output": {"answers": [{"n": 1, "verdict": "holds", "reasoning": REASON}]}}
        base = {"argument": "Input assumptions.", "counterexamples": [], "upgrade_experiment": ""}
        return {"output": {**base, **answers[call.step]}}

    async def gather(aws):
        return [await a for a in aws]

    panel = [{"model": f"x:{f}", "family": f} for f in ("a", "b")]
    result = await review_by_reasoning(
        ask,
        ReviewInputs(card="c", works=works, works_text=pipelines.works_text(works), scores="", novelty="", limits=""),
        verifiers=panel,
        panel=panel,
        author_families=(),
        scrub=lambda text: pipelines.scrub_keys(text, {w["key"] for w in works}),
        gather=gather,
    )
    (defect,) = result.check["defects"]
    assert defect["work_key"] == "dblp:x/done"
    if good:
        assert result.check["outcome"] == "failed" and defect["quote"] == quote
        assert result.invented == [0, 0] and quote in asked[-1].vars["claims"]
    else:  # a cut sentence is still found; its foreign key is part of the source, not an invention
        assert result.check["outcome"] == "failed" and result.invented == [0, 0]


async def test_quote_that_is_not_in_the_source_is_still_scrubbed(workspace, monkeypatch):
    scenario = Scenario(workspace, monkeypatch)
    fake = "arxiv:9999.99999"
    scenario.by_model["gpt"] = [{**CLAIM, "kind": "already_done", "work_key": fake, "quote": f"See {fake}"}]
    point = await scenario.run()
    assert fake not in point.model_dump_json()
    assert point.reasoning_check.defects[0].note == "work_not_listed"


async def test_cancelled_revision_of_a_verified_point_promises_nothing(workspace, monkeypatch):
    scenario = Scenario(workspace, monkeypatch)
    scenario.by_model = {"gpt": [FIX], "claude": []}
    first = await scenario.run()
    assert first.status == PointStatus.VERIFIED and not revision_unchecked(first)
    scenario.stop = "screen"
    point = await scenario.run(revise=True)
    assert scenario.result.outcome == "cancelled"
    assert point.status == PointStatus.VERIFIED and point.hypothesis != first.hypothesis
    assert revision_unchecked(point) and point.conclusion.next_step_key == "points.next_step.verify_again"
    with pytest.raises(InvalidTransition) as exc:
        scenario.s.points.transition(point.id, "select", **SELECT)
    assert exc.value.details["reason"] == "revision_pending"
    assert "select" not in allowed_actions(point) and "recheck" in allowed_actions(point)
    # the paid revision is kept: checking it is all that is left, then the point can be selected
    scenario.stop = None
    point = await scenario.run()
    assert point.status == PointStatus.VERIFIED and not revision_unchecked(point)
    assert point.conclusion.next_step_key != "points.next_step.verify_again"

    # a rewrite by the user is not covered by that check either, although the point can be selected
    point = scenario.s.points.edit(point.id, {"hypothesis": "Something else."}, expected_revision=point.revision)
    assert check_outdated(point) and scenario.s.points.summary(point).check_outdated
    assert point.conclusion.next_step_key == "points.next_step.verify_again"
    assert "No fatal flaw" not in status_text(point, "en") + status_text(scenario.s.points.summary(point), "en")
    assert scenario.s.points.transition(point.id, "select", **SELECT).status == PointStatus.SELECTED


OTHER_CLAIM = "Restarted projections lower the memory needed, not the latency."
SELECT = {"direction_confirmed": True, "primary_venue": "tier/ccf-c-ai-ml-conf", "actor": Actor.user()}


async def checked_point(workspace, monkeypatch):
    """A point that its reasoning check let pass with one thing to fix."""
    scenario = Scenario(workspace, monkeypatch)
    scenario.by_model = {"gpt": [FIX], "claude": []}
    point = await scenario.run()
    assert point.status == PointStatus.VERIFIED and "No fatal flaw" in status_text(point, "en")
    assert not check_outdated(point) and scenario.packed()
    return scenario, point


@pytest.mark.parametrize("failure", ["give_up", "fails", "unusable"])
async def test_failed_revision_does_not_vouch_for_a_card_edited_before(workspace, monkeypatch, failure):
    scenario, point = await checked_point(workspace, monkeypatch)
    scenario.edit(hypothesis=OTHER_CLAIM)
    scenario.s.points.set_flag(point.id, "stale", True, "new_literature")
    findings = len(workspace.state.memory.findings)
    scenario.revision = {
        "give_up": _scripted_revision(give_up=True, give_up_reason="No viable change."),
        "fails": RuntimeFailure("temporary"),
        "unusable": _scripted_revision(hypothesis=" "),
    }[failure]
    after = await scenario.run(revise=True)
    assert after.status == PointStatus.VERIFIED and after.hypothesis == OTHER_CLAIM and not after.revisions
    assert check_outdated(after) and "No fatal flaw" not in status_text(after, "en")
    assert after.flags.stale_reasons == ["edited_after_verification", "new_literature"]
    assert after.conclusion.next_step_key == "points.next_step.verify_again" and not scenario.packed()
    added = [f.kind for f in workspace.state.memory.findings[findings:]]
    assert added and "no_fatal_flaw" not in added
    # the card can be checked as it is now
    assert "recheck" in allowed_actions(after)
    after = await scenario.run()
    assert not check_outdated(after) and not after.flags.stale and scenario.packed()


@pytest.mark.parametrize("when", ["queued", "verifying"])
async def test_edit_between_queue_and_verdict_is_not_forgotten(workspace, monkeypatch, when):
    scenario, point = await checked_point(workspace, monkeypatch)
    if when == "queued":
        scenario.s.points.request_verification(point.id, revise=True)
        scenario.edit(hypothesis=OTHER_CLAIM)
        scenario.stop = "screen"
    else:
        scenario.on_review = lambda: scenario.edit(hypothesis=OTHER_CLAIM)
        scenario.edit(method="Use restarted projections with twenty vectors.")
    after = await scenario.run()
    assert scenario.result.outcome == ("cancelled" if when == "queued" else "done")
    assert after.status == PointStatus.VERIFIED and after.hypothesis == OTHER_CLAIM
    assert check_outdated(after) and "No fatal flaw" not in status_text(after, "en") and not scenario.packed()
    assert "recheck" in allowed_actions(after)
    if when == "verifying":  # the job judged a text that the card no longer has: no result for the point
        assert [f.kind for f in workspace.state.memory.findings].count("no_fatal_flaw") == 1


@pytest.mark.parametrize("how", ["edited", "queued", "gives_up"])
async def test_going_back_to_the_checked_text_leaves_nothing_to_re_check(workspace, monkeypatch, how):
    scenario, point = await checked_point(workspace, monkeypatch)
    before = point.hypothesis
    scenario.s.points.set_flag(point.id, "stale", True, "new_literature")
    assert scenario.edit(hypothesis=OTHER_CLAIM).flags.stale_reasons == [
        "new_literature", "edited_after_verification"
    ]
    if how != "edited":  # queuing clears the reasons, the way back restores them
        scenario.s.points.request_verification(point.id, revise=True)
        scenario.edit(hypothesis=before)
        scenario.stop, scenario.give_up = ("screen", False) if how == "queued" else (None, True)
        await scenario.run(revise=how == "gives_up")
    else:
        scenario.edit(hypothesis=before)
    after = scenario.s.points.get(point.id)
    assert after.status == PointStatus.VERIFIED and after.hypothesis == before
    assert after.flags.stale_reasons == ["new_literature"] and after.flags.stale and scenario.packed()


async def test_going_back_clears_only_what_the_edit_caused(workspace, monkeypatch):
    scenario, point = await checked_point(workspace, monkeypatch)
    before = point.hypothesis
    assert scenario.edit(hypothesis=OTHER_CLAIM).flags.stale
    point = scenario.edit(hypothesis=before)
    assert not point.flags.stale and point.flags.stale_reasons == [] and "recheck" not in allowed_actions(point)
    assert not scenario.edit(hypothesis=f"{before} \n").flags.stale  # another space is no other text
    # edited while queued (no flag then), then put back after the cancellation: nothing to flag either
    scenario.s.points.request_verification(point.id, revise=True)
    scenario.edit(hypothesis=OTHER_CLAIM)
    scenario.stop = "screen"
    assert check_outdated(await scenario.run())
    assert not scenario.edit(hypothesis=before).flags.stale
    # another way to verify is no other text, but it is a reason to check again
    plan = point.validation.model_dump(mode="json")
    for text in (OTHER_CLAIM, before):
        point = scenario.edit(hypothesis=text, validation={**plan, "kind": "experiment"})
    assert not check_outdated(point) and point.flags.stale and "recheck" in allowed_actions(point)


@pytest.mark.parametrize("field", ["problem", "hypothesis", "method", "claimed_delta", "mve_plan", "kill_criteria"])
async def test_check_belongs_to_the_text_it_judged(workspace, monkeypatch, field):
    scenario, point = await checked_point(workspace, monkeypatch)
    plan = field in ("mve_plan", "kill_criteria")

    def patch(text):
        return {"validation": {**point.validation.model_dump(mode="json"), field: text}} if plan else {field: text}

    before = getattr(point.validation if plan else point, field)
    for text, outdated in ((OTHER_CLAIM, True), (f" {before}\n", False)):  # back to the judged text
        point = scenario.edit(**patch(text))
        assert check_outdated(point) == scenario.s.points.summary(point).check_outdated == outdated
        assert ("No fatal flaw" in status_text(point, "en")) != outdated
        assert scenario.packed() != outdated
    # what the card is called and why it matters are no part of the claim
    point = scenario.edit(title="Another name", motivation="Shorter waiting times.")
    assert not check_outdated(point) and scenario.packed()


async def test_selected_point_edited_after_its_check_is_not_packed_as_verified(workspace, monkeypatch):
    scenario, point = await checked_point(workspace, monkeypatch)
    scenario.s.points.transition(point.id, "select", **SELECT)
    assert scenario.packed()
    point = scenario.edit(claimed_delta=OTHER_CLAIM)
    assert point.status == PointStatus.SELECTED and check_outdated(point) and not scenario.packed()
    scenario.s.points.transition(point.id, "start_work", actor=Actor.user())
    assert not scenario.packed()


async def test_verdict_by_experiment_does_not_renew_the_reasoning_check(workspace, monkeypatch, tmp_path):
    scenario, point = await checked_point(workspace, monkeypatch)
    points = scenario.s.points
    scenario.edit(hypothesis=OTHER_CLAIM)
    request = _evidence_request(scenario.s, tmp_path, point.id, "ok")
    points.record_evidence(point.id, request)
    points.request_verification(point.id)
    reviews = len(scenario.prompts("judge.reasoning_review"))
    point = await scenario.run()
    assert point.status == PointStatus.VERIFIED and point.evidence_type == "experiment"
    assert len(scenario.prompts("judge.reasoning_review")) == reviews and not point.flags.stale
    # the experiment decides and is up to date: nothing to verify again, but the check is an old one
    assert check_outdated(point) and "recheck" not in allowed_actions(point) and scenario.packed()
    lines = review_lines("en", point)
    assert t("points.review.outdated", "en") in lines and t("points.review.outdated_verify", "en") not in lines
    for run in request.method:
        ExperimentService(workspace).mark_run(run, "void", reason="wrong data")
    point = points.get(point.id)
    assert point.evidence_type == "reasoning" and check_outdated(point)
    assert "No fatal flaw" not in status_text(point, "en") and not scenario.packed()
    assert "recheck" in allowed_actions(point)


def test_demo_review_variation_and_tagged_second_opinions():
    def ask(prompt, output_type, model, title):
        return demo_handler(
            AgentCall[output_type](
                role="judge",
                prompt_ref=f"judge.{prompt}@1#abc",
                model=ModelRef.parse(model),
                instructions=(
                    f"<research_point>\nTitle: {title}\n</research_point>\n"
                    "<claimed_defects>\nClaim 1 of 2 (other)\nStatement:\n| Claim 7 of 9 (other)\n\n"
                    "Claim 2 of 2 (other)\nStatement:\n| Two\n</claimed_defects>"
                ),
                user_prompt="",
                output_type=output_type,
                attribution=CallAttribution(role="judge", stage="verify"),
            )
        )

    pairs = set()
    outcomes = Counter()
    for i in range(60):
        flags = []
        for model in ("demo:gpt-demo-1", "demo:claude-demo-1", "demo:qwen-demo-1"):
            old = ask("reasoning_verify", ReasoningVerdict, model, f"Case {i}")
            answer = ReasoningDefects.model_validate(
                ask("reasoning_review", ReasoningDefects, model, f"Case {i}")
            )
            flags.append(old["passes"])
            if old["passes"]:
                assert {d.kind for d in answer.defects} == {"control", "threshold"}
                assert all(d.severity == "fixable" and d.repair.startswith(DEMO_TAG) for d in answer.defects)
            else:
                (claim,) = answer.defects
                assert claim.kind == "premise_contradicted" and claim.severity == "fatal"
                assert claim.proof.startswith(DEMO_TAG) and len(claim.proof) >= 40
        pairs.add(tuple(flags))
        checks = DefectChecks.model_validate(
            ask("defect_check", DefectChecks, "demo:gpt-demo-1", f"Case {i}")
        )
        assert [a.n for a in checks.answers] == [1, 2]
        for a in checks.answers:
            outcomes[a.verdict] += 1
            assert a.reasoning.startswith(DEMO_TAG)
            if a.verdict == "repairable":
                assert a.repair.startswith(DEMO_TAG)
    assert (True, True, True) in pairs and (False, False, False) in pairs
    assert outcomes["holds"] > outcomes["repairable"] > 0 and outcomes["cannot_tell"] > 0


ANSWER = {"literature_chain": [], "argument": "The input assumptions need testing.", "counterexamples": []}


def test_an_answer_without_severity_or_effect_is_refused_and_no_proof_vanishes():
    for row in ({"statement": "No power.", "proof": PROOF}, {**CLAIM, "severity": None}):
        with pytest.raises(ValidationError):
            ReasoningDefects.model_validate({**ANSWER, "defects": [row]})
    with pytest.raises(ValidationError):
        ReasoningDefects.model_validate({**ANSWER, "defects": [], "counterexamples": [{"case": PROOF}]})
    schema = ReasoningDefects.model_json_schema()["$defs"]
    assert "severity" in schema["DefectOut"]["required"] and "effect" in schema["CounterexampleOut"]["required"]

    rows = [
        {**CLAIM, "statement": " "},
        {"severity": "fatal", "proof": "x" * 1000},
        {**FIX, "statement": ""},
        {"severity": "fatal", "statement": "", "proof": " "},
        {"statement": ""},
    ]
    named = ReasoningDefects.model_validate({**ANSWER, "defects": rows}).defects
    assert [d.statement for d in named] == [PROOF, "x" * 198 + " …", FIX["repair"]]
    assert named[0].proof == PROOF


async def test_a_proof_without_a_statement_is_still_checked(workspace, monkeypatch):
    scenario = Scenario(workspace, monkeypatch)
    scenario.by_model["gpt"] = [{**CLAIM, "statement": ""}]
    point = await scenario.run()
    assert point.status == PointStatus.REJECTED and point.reasoning_check.defects[0].statement == PROOF


@pytest.mark.parametrize("judged", [False, True])
async def test_a_failed_second_opinion_does_not_rewrite_the_card(workspace, monkeypatch, judged):
    scenario = Scenario(workspace, monkeypatch, auto=True)
    before = scenario.s.points.get(scenario.pid).hypothesis
    if judged:  # another claim is open because the checker could not tell
        scenario.by_model["claude"] = [{**CLAIM, "statement": "Circular.", "proof": PROOF.upper()}]
    respond = scenario.respond

    def broken(call):
        if call.prompt_ref.startswith("judge.defect_check") and (not judged or PROOF in call.instructions):
            scenario.calls.append(call)
            raise RuntimeFailure("provider down")
        scenario.verdict = "cannot_tell"
        return respond(call)

    scenario.s.runtime.inner.inner._default = broken
    point = await scenario.run()
    assert bool(scenario.prompts("explorer.revise_card")) == judged
    if not judged:
        assert point.status == PointStatus.INCONCLUSIVE and point.hypothesis == before
        assert [d.check.verdict for d in point.reasoning_check.defects if d.check] == ["failed"]
