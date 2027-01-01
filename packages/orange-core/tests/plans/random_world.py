"""Random plans and runs with a **hidden true course of events**. ``run.json``, the dates of the locks and the log are
written from it, truly or wrongly; then the answers of the rules are checked against what really happened, never against
the rules themselves."""

from __future__ import annotations

import random
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from orange_core.experiments.model import LedgerEntry, LedgerSource, RunMark, RunSummary, check_start
from orange_core.plans.events import PlanVersion, PointPlan
from orange_core.plans.rules import PlanCheck

BEGIN = datetime(2027, 1, 1, tzinfo=UTC)
HOUR, MINUTE = timedelta(hours=1), timedelta(minutes=1)
SLACK = 10 * MINUTE
METRICS = ("acc", "f1", "loss")
SAID = {"acc2": "acc"}
"""The user may have said that ``acc2`` in the results is the planned ``acc``."""
SOURCE = LedgerSource(file="experiments/E0001/runs/R0001/metrics.json", sha256="0")


@dataclass
class Card:
    hypothesis: str = "H1"
    method: str = "M"


@dataclass
class World:
    """What happened (``true_*``) and what Orange can see of it (``plan``, ``runs``, ``entries``)."""

    plan: PointPlan
    true_locks: list[datetime]
    runs: list[RunSummary]
    entries: dict[str, list[LedgerEntry]]
    true_start: dict[str, datetime]
    is_: dict[str, tuple[str, list[str]] | None]
    """Arm and datasets of a run as its labels say; ``None`` without labels."""
    untraceable: set[str] = field(default_factory=set)
    """Runs whose start is wrong in a way nothing shows: a local time written with a Z, imported much later."""

    def check(self, rules: type[PlanCheck], plan: PointPlan | None = None) -> PlanCheck:
        return rules(plan or self.plan, Card(), runs=self.runs, own=[r.id for r in self.runs], entries=self.entries)


def _version(rng: random.Random, number: int, at: datetime, seq: int, last: PlanVersion | None) -> PlanVersion:
    if last is not None and rng.random() < 0.5:
        content: dict[str, Any] = last.plan.model_dump()
    else:
        content = {
            "hypothesis": "H",
            "metrics": [
                {"name": name, "better": "lower" if rng.random() < 0.1 else "higher"}
                for name in rng.sample(METRICS, rng.randint(1, 2))
            ],
            "baselines": [{"name": "b1"}, {"name": "b2"}],
            "datasets": [{"name": name} for name in ("D1", "D2")[: rng.randint(1, 2)]],
            "ablations": [{"name": "a1"}],
            "seeds": 3,
        }
    return PlanVersion.model_validate(
        {
            "version": number, "plan": content, "contract": "", "sha256": "", "experiment_id": "E0001", "dir": "experiments/E0001",
            "claim": {"hypothesis": rng.choice(["H1"] * 4 + ["H2"]), "method": "M"}, "locked_at": at, "seq": seq,
        }
    )  # fmt: skip


def make(rng: random.Random) -> World:
    locks = sorted(BEGIN + rng.uniform(0, 60) * HOUR for _ in range(rng.randint(1, 4)))
    log: list[tuple[datetime, str, int]] = [(at, "lock", i) for i, at in enumerate(locks)]
    made: list[dict[str, Any]] = []
    for number in range(rng.randint(2, 5)):
        start = BEGIN + rng.uniform(-20, 100) * HOUR
        length = rng.uniform(0.05, 10) * HOUR
        imported = start + length + rng.uniform(0, 30) * HOUR
        made.append({"start": start, "length": length, "imported": imported, "files": f"files-{number}"})
        log.append((imported, "run", len(made) - 1))
        if rng.random() < 0.15:  # set to void and imported again, later
            again = imported + rng.uniform(0, 30) * HOUR
            made[-1]["mark"] = RunMark.VOID
            made.append({**made[-1], "imported": again, "mark": RunMark.NONE})
            log.append((again, "run", len(made) - 1))
    log.sort(key=lambda event: event[0])
    number = {(what, index): seq for seq, (_, what, index) in enumerate(log, 1)}

    # now and then the clock of the computer was wrong for a while, and the date of a lock does not fit the log
    wrong = (0.0, 0.0, 0.0)  # from, until (hours), by how much

    def dated(at: datetime) -> datetime:
        return at + wrong[2] * HOUR if wrong[0] <= (at - BEGIN) / HOUR < wrong[1] else at

    def shows() -> bool:
        dates = [(dated(at), what) for at, what, _ in log]
        return any(a > b and "lock" in (x, y) for i, (b, y) in enumerate(dates) for a, x in dates[:i])

    for _ in range(20 if rng.random() < 0.3 else 0):
        begin = rng.uniform(-20, 60)
        wrong = (begin, begin + rng.uniform(5, 100), rng.choice([-1, 1]) * rng.uniform(1, 40))
        if shows():
            break
    else:
        wrong = (0.0, 0.0, 0.0)

    versions: list[PlanVersion] = []
    for i, at in enumerate(locks):
        versions.append(_version(rng, i + 1, dated(at), number["lock", i], versions[-1] if versions else None))

    world = World(PointPlan(point_id="P0001", versions=tuple(versions)), locks, [], {}, {}, {})
    written: dict[str, tuple[Any, ...]] = {}
    for i, run in enumerate(made):
        rid, start, imported = f"R{i + 1:04d}", run["start"], dated(run["imported"])
        if run["files"] not in written:
            kind, zoned, noted = rng.random(), True, start
            if kind < 0.15:
                noted = start + rng.uniform(-10, 10) * MINUTE
            elif kind < 0.35:
                zoned, noted = False, start + rng.choice([-12, -8, -5, 0, 1, 8, 9, 12, 14]) * HOUR
            elif kind < 0.5:
                noted = start + 8 * HOUR
            elif kind < 0.6:
                noted = None
            arm, name = rng.choice([("method", "ours"), ("baseline", "b1"), ("baseline", "b2"), ("ablation", "a1")])
            datasets = rng.choice([["D1"], ["D1"], ["D2"], ["D1", "D2"], ["ImageNet"], []])
            labelled = rng.random() < 0.95
            values = [
                (metric, split)
                for metric in rng.sample([*METRICS, *SAID], rng.randint(1, 3))
                for split in rng.choice([[None], ["test"], ["test", "val"]])
            ]
            written[run["files"]] = (zoned, noted, arm, name, datasets, labelled, values, 0.35 <= kind < 0.5)
        zoned, noted, arm, name, datasets, labelled, values, false_z = written[run["files"]]
        ended = noted + run["length"] if noted else None
        check = check_start(noted, ended, imported, start_zoned=zoned, end_zoned=zoned)
        world.runs.append(
            RunSummary(
                id=rid, experiment_id="E0001", dir="", status="succeeded", seeds={"seed": i}, started_at=noted, ended_at=ended,
                start_check=check, imported_at=imported, imported_seq=number["run", i], content_sha256=run["files"],
                mark=run.get("mark", RunMark.NONE), labels={"plan": name, "dataset": ", ".join(datasets)} if labelled else {},
            )
        )  # fmt: skip
        world.entries[rid] = [
            LedgerEntry(
                id=f"{rid}-{n}", run_id=rid, experiment_id="E0001", name=metric, split=split, seed=1, value=0.5,
                source=SOURCE, imported_at=imported,
            )
            for n, (metric, split) in enumerate(values)
        ]  # fmt: skip
        world.true_start[rid] = start
        world.is_[rid] = (arm, datasets) if labelled else None
        if false_z and check == "zoned":
            world.untraceable.add(rid)
    said: dict[str, Any] = {}
    if rng.random() < 0.2:
        said["values"] = {"acc": {"values": [{"name": "acc2"}], "at": BEGIN}}
    said["runs"] = {r.id: {"kind": "none", "at": BEGIN} for r in world.runs if rng.random() < 0.05}
    world.plan = PointPlan.model_validate({**world.plan.model_dump(), **said})
    return world


def _names(world: World, version: PlanVersion, metric: str) -> bool:
    known = {metric} | ({SAID[metric]} if metric in SAID and world.plan.values else set())
    return any(m.name in known for m in version.plan.metrics)


def _near(world: World, rid: str) -> list[PlanVersion | None]:
    """The version really in force when the run started. Within ten minutes of a lock either one is right."""
    out: list[PlanVersion | None] = []
    for at in (world.true_start[rid] - SLACK, world.true_start[rid] + SLACK):
        before = [v for v, lock in zip(world.plan.versions, world.true_locks, strict=True) if lock <= at]
        out.append(before[-1] if before else None)
    return out


def _really(world: World, rid: str, arm: str) -> bool:
    """The run is that item of the plan, on a planned dataset."""
    if world.is_[rid] is None or rid in world.plan.runs:
        return False
    kind, datasets = world.is_[rid] or ("", [])
    planned = {d.name for d in world.plan.versions[-1].plan.datasets}
    anywhere = not datasets and (arm == "ablation" or len(planned) == 1)
    return kind == arm and (anywhere or bool(set(datasets) & planned))


def wrong(found: Counter[str]) -> dict[str, int]:
    return {name: count for name, count in found.items() if name.startswith("wrong") and count}


def violations(rules: type[PlanCheck], seed: int, cases: int, *, first: bool = False) -> Counter[str]:
    """How often an answer of ``rules`` contradicts what really happened, and how many answers there were.
    ``first``: stop at the first contradiction."""
    rng, out = random.Random(seed), Counter[str]()
    for _ in range(cases):
        if first and wrong(out):
            break
        world = make(rng)
        citable = [run for run in world.runs if run.citable]
        arms = {
            run.id: rng.choice(["method", "baseline", "ablation"]) if rng.random() < 0.1 else (world.is_[run.id] or ("method",))[0]
            for run in citable
            if rng.random() < 0.5
        }  # fmt: skip
        entries = [entry for rid in arms for entry in world.entries[rid]]
        if not entries:
            continue
        entry = rng.choice(entries)
        found = world.check(rules).answers(arms, entry.name, entry.split, "higher")
        out[found.preregistered] += 1
        if found.no_swap == "yes" and found.preregistered != "yes":
            out["wrong: no swap without a plan before"] += 1
        if any(rid in world.untraceable for rid in arms):
            out["nothing shows the false Z"] += 1
            continue
        in_force = {rid: _near(world, rid) for rid in arms}
        if found.preregistered == "yes":
            fine = all(
                _really(world, rid, arm)
                and any(v and _names(world, v, entry.name) and v.claim.hypothesis == "H1" for v in in_force[rid])
                for rid, arm in arms.items()
            )
            out["wrong: yes"] += not fine
        elif found.reason == "metric_not_in_plan":
            named = all(v is None or _names(world, v, entry.name) for rid in arms for v in in_force[rid])
            out["wrong: no, not in the plan"] += named
        elif found.reason == "locked_after_runs":
            out["wrong: no, locked after the runs"] += all(None not in in_force[rid] for rid in arms)
        # a version that was locked after the last import never helps
        if len(world.plan.versions) > 1 and all(run.imported_seq < world.plan.versions[-1].seq for run in world.runs):
            *earlier, last = world.plan.versions
            if last.plan.datasets == earlier[-1].plan.datasets and found.preregistered == "yes":
                before = world.check(rules, world.plan.model_copy(update={"versions": tuple(earlier)}))
                helped = before.answers(arms, entry.name, entry.split, "higher").preregistered != "yes"
                out["wrong: a later version helped"] += helped
    return out
