"""Monthly human blind review (plan §5.14 人工评测; procedure in evals/README.md).

``pack`` samples the month's top-ranked research points (primary-target composite) plus random controls
plus published-idea plants, shuffles them blind and writes a rating packet. ``score`` validates the
filled ratings and computes the metrics (precision@5 of the top-5, Spearman of Orange's composite and N
against the human ratings, mean |N difference|, plants caught) and appends a record to evals/human/.

Points are read **read-only** (no writes, no migrations) through orange_core's point store. The packet
hides Orange's scores, conclusion, venue verdicts, origin, models, costs and point ids; only the card
text and the closest-work titles are shown. Nothing here calls a model or the network.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from orange_core.i18n import t

from orange_evals.datasets import EVALS_DIR, load_set
from orange_evals.metrics import spearman

__all__ = ["main", "pack", "score"]

HUMAN_DIR = EVALS_DIR / "human"
REPO_ROOT = EVALS_DIR.parent


class NoRatings(ValueError):
    """No line of ratings.jsonl has been filled in yet (score writes nothing, exits 2)."""


@dataclass
class EligiblePoint:
    point_id: str
    workspace: str
    title: str
    problem: str
    hypothesis: str
    method: str
    datasets: list[str]
    mve: str
    closest_work: list[str]
    composite: float | None
    orange_n: float | None
    status: str = ""
    plant: bool = False
    control: bool = False
    blind_id: str = ""


# --------------------------------------------------------------------------------------------
# reading points (read-only)
# --------------------------------------------------------------------------------------------


def _open_readonly(root: Path) -> Any:
    """Open a workspace without writing anything (no state.db mirror, no layout creation, no migration).
    A workspace written by an older Orange is refused (it would need a migration)."""
    from orange_core.config import (
        SUPPORTED_SCHEMA_VERSION,
        config_schema_version,
        read_toml,
        validate_project_config,
    )
    from orange_core.events import load_all_slices
    from orange_core.paths import WorkspacePaths
    from orange_core.workspace import Workspace

    paths = WorkspacePaths(root)
    if not paths.orange_toml.is_file():
        raise FileNotFoundError(f"{root} is not an Orange workspace (no orange.toml)")
    raw = read_toml(paths.orange_toml)
    version = config_schema_version(raw, paths.orange_toml)
    if version < SUPPORTED_SCHEMA_VERSION:
        raise ValueError(f"{root} needs a migration (format {version}); run 'orange migrate' first")
    config = validate_project_config(raw, paths.orange_toml)
    load_all_slices()
    return Workspace(root, config, read_only=True)


def _profile_resolver(ws: Any) -> Any:
    from orange_core.explore.services import tier_weight_profile
    from orange_core.venues.errors import VenueNotFound
    from orange_core.venues.loader import VenueRegistry

    venues = VenueRegistry.for_workspace(ws)

    def resolve(target_id: str) -> str:
        try:
            profile = venues.get(target_id)
        except VenueNotFound:
            return "standard"
        except Exception:
            return "standard"
        return tier_weight_profile(profile.systems, profile.id)

    return resolve


def _month_range(month: str) -> tuple[datetime, datetime]:
    year, mon = (int(x) for x in month.split("-"))
    start = datetime(year, mon, 1, tzinfo=UTC)
    end = datetime(year + 1, 1, 1, tzinfo=UTC) if mon == 12 else datetime(year, mon + 1, 1, tzinfo=UTC)
    return start, end


def read_eligible(workspace_roots: list[Path], month: str) -> list[EligiblePoint]:
    """Not archived, has the primary-target composite (the field the board ranks by), created in month."""
    from orange_core.points import PointService

    start, end = _month_range(month)
    out: list[EligiblePoint] = []
    for root in workspace_roots:
        try:
            ws = _open_readonly(root)
        except (OSError, ValueError, FileNotFoundError) as exc:
            print(f"warning: skipping workspace {root}: {exc}", file=sys.stderr)
            continue
        try:
            points = PointService(ws, profile_for=_profile_resolver(ws))
            for p in points.all():
                if p.is_archived:
                    continue
                composite = points.primary_score(p)
                if composite is None:
                    continue
                created = p.created_at
                if created is None or not (start <= created.astimezone(UTC) < end):
                    continue
                out.append(
                    EligiblePoint(
                        point_id=p.id,
                        workspace=ws.id,
                        title=p.title,
                        problem=p.problem,
                        hypothesis=p.hypothesis,
                        method=p.method,
                        datasets=list(p.resources.datasets),
                        mve=p.validation.mve_plan,
                        closest_work=[w.title for w in p.closest_work],
                        composite=composite,
                        orange_n=p.score_value("N"),
                        status=p.status.value,
                    )
                )
        finally:
            ws.close()
    return out


#: Statuses of a finished verification, those Orange does not advise against before those it does.
_VERIFIED_RANK = {"verified": 0, "selected": 0, "inconclusive": 0, "below_bar": 1, "rejected": 1}


def verified_only(eligible: list[EligiblePoint]) -> list[EligiblePoint]:
    """The points with a finished verification (``--verified``)."""
    return [p for p in eligible if p.status in _VERIFIED_RANK]


def _rank_key(p: EligiblePoint, verified: bool) -> tuple[int, float, str, str]:
    group = _VERIFIED_RANK.get(p.status, 0) if verified else 0
    return (group, -(p.composite or 0.0), p.point_id, p.workspace)


def load_plants(n: int, lang: str, rng: random.Random) -> list[EligiblePoint]:
    """Published ideas rewritten like novelty-prior items (MVE plan = validation_idea). Prefer the
    packet language; they carry no closest-work list (the known tell)."""
    if n <= 0:
        return []
    items = list(load_set("novelty-prior").items)
    preferred = [it for it in items if it.lang == lang]
    others = [it for it in items if it.lang != lang]
    picked = rng.sample(preferred, min(n, len(preferred)))
    if len(picked) < n and others:
        picked += rng.sample(others, min(n - len(picked), len(others)))
    out = []
    for it in picked:
        card = it.idea
        out.append(
            EligiblePoint(
                point_id=it.id,
                workspace="",
                title=card.title,
                problem=card.problem,
                hypothesis=card.hypothesis,
                method=card.method,
                datasets=list(card.datasets),
                mve=card.validation_idea,
                closest_work=[],
                composite=None,
                orange_n=None,
                plant=True,
            )
        )
    return out


# --------------------------------------------------------------------------------------------
# pack
# --------------------------------------------------------------------------------------------


def _inside_repo(path: Path) -> bool:
    try:
        path.resolve().relative_to(REPO_ROOT.resolve())
        return True
    except ValueError:
        return False


def _render_instructions(lang: str) -> str:
    lines = [f"### {t('evals.blind.rate.title', locale=lang)}", ""]
    lines.append(f"(a) {t('evals.blind.rate.worth_a_week', locale=lang)}")
    lines.append(f"(b) {t('evals.blind.rate.novelty', locale=lang)}")
    for i in range(6):
        lines.append(f"    {i}: {t(f'points.anchor.N.{i}', locale=lang)}")
    lines.append(f"(c) {t('evals.blind.rate.significance', locale=lang)}")
    for i in range(6):
        lines.append(f"    {i}: {t(f'points.anchor.S.{i}', locale=lang)}")
    lines.append(f"(d) {t('evals.blind.rate.already_done', locale=lang)}")
    lines.append(f"(e) {t('evals.blind.rate.note', locale=lang)}")
    lines.append("")
    lines.append(t("evals.blind.rate.fill", locale=lang))
    return "\n".join(lines)


def _render_entry(e: EligiblePoint, lang: str, include_closest_work: bool) -> str:
    none = t("evals.blind.field.none", locale=lang)
    lines = [f"## {e.blind_id}", ""]
    lines.append(f"- **{t('evals.blind.field.title', locale=lang)}**: {e.title}")
    lines.append(f"- **{t('evals.blind.field.problem', locale=lang)}**: {e.problem or none}")
    lines.append(f"- **{t('evals.blind.field.hypothesis', locale=lang)}**: {e.hypothesis or none}")
    lines.append(f"- **{t('evals.blind.field.method', locale=lang)}**: {e.method or none}")
    lines.append(f"- **{t('evals.blind.field.datasets', locale=lang)}**: {', '.join(e.datasets) or none}")
    lines.append(f"- **{t('evals.blind.field.mve', locale=lang)}**: {e.mve or none}")
    if include_closest_work and not e.plant:
        lines.append(
            f"- **{t('evals.blind.field.closest_work', locale=lang)}**: {'; '.join(e.closest_work) or none}"
        )
    lines.append("")
    return "\n".join(lines)


def pack(
    eligible: list[EligiblePoint],
    plants: list[EligiblePoint],
    *,
    top: int,
    controls: int,
    seed: int,
    lang: str,
    out: Path,
    month: str,
    include_closest_work: bool = True,
    verified: bool = False,
) -> dict[str, Any]:
    """Sample, shuffle blind and write packet.md / ratings.jsonl / key.json. Returns the key.
    ``verified``: only points with a finished verification, ranked with those Orange advises against
    (rejected, below the bar) after all others, so the top group is what Orange would hand over."""
    rng = random.Random(seed)
    if verified:
        eligible = verified_only(eligible)
    ranked = sorted(eligible, key=lambda p: _rank_key(p, verified))
    top_pts = ranked[:top]
    rest = ranked[top:]
    control_pts = rng.sample(rest, min(controls, len(rest))) if rest else []
    if len(top_pts) < top:
        print(f"warning: only {len(top_pts)} eligible points for --top {top}", file=sys.stderr)
    if len(control_pts) < controls:
        print(
            f"warning: only {len(control_pts)} remaining eligible points for --controls {controls}",
            file=sys.stderr,
        )

    entries: list[EligiblePoint] = []
    for p in top_pts:
        p.control = False
        entries.append(p)
    for p in control_pts:
        p.control = True
        entries.append(p)
    entries.extend(plants)
    rng.shuffle(entries)
    width = max(2, len(str(len(entries))))  # B01…B17 as now; 100+ entries still sort correctly
    for i, e in enumerate(entries, start=1):
        e.blind_id = f"B{i:0{width}d}"

    if _inside_repo(out):
        raise ValueError(
            f"--out {out} is inside the git repository; the packet holds unpublished research ideas. "
            "Use a directory outside the repository (default: $ORANGE_HOME/evals/blind/<month>)."
        )
    out.mkdir(parents=True, exist_ok=True)
    os.chmod(out, 0o700)

    packet = [f"# {t('evals.blind.packet_title', locale=lang)}", ""]
    intro = t("evals.blind.intro", locale=lang)
    if plants:
        intro += t("evals.blind.intro_plants", locale=lang)
    packet += [intro, "", _render_instructions(lang), ""]
    for e in entries:
        packet.append(_render_entry(e, lang, include_closest_work))
    _write_private(out / "packet.md", "\n".join(packet))

    ratings = [
        json.dumps(
            {
                "blind_id": e.blind_id,
                "worth_a_week": None,
                "N": None,
                "S": None,
                "already_done": None,
                "note": "",
            },
            ensure_ascii=False,
        )
        for e in entries
    ]
    _write_private(out / "ratings.jsonl", "\n".join(ratings) + "\n")

    rank = {(p.workspace, p.point_id): i for i, p in enumerate(ranked, start=1)}
    key = {
        "month": month,
        "seed": seed,
        "lang": lang,
        "items": {
            e.blind_id: {
                "point_id": e.point_id,
                "workspace": e.workspace,
                "composite": e.composite,
                "orange_N": e.orange_n,
                "plant": e.plant,
                "control": e.control,
                "status": e.status,
                "rank": None if e.plant else rank[(e.workspace, e.point_id)],
            }
            for e in entries
        },
    }
    _write_private(out / "key.json", json.dumps(key, ensure_ascii=False, indent=2) + "\n")
    return key


def _write_private(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    os.chmod(path, 0o600)


# --------------------------------------------------------------------------------------------
# score
# --------------------------------------------------------------------------------------------


def _validate_rating(row: dict[str, Any], known: set[str], seen: set[str]) -> str | None:
    bid = row.get("blind_id")
    if not isinstance(bid, str) or bid not in known:
        return f"unknown blind id {bid!r}"
    if bid in seen:
        return f"duplicate blind id {bid!r}"
    for field_name in ("N", "S"):
        v = row.get(field_name)
        if v is not None and (not isinstance(v, int) or isinstance(v, bool) or not 0 <= v <= 5):
            return f"{bid}: {field_name} must be an integer 0–5, got {v!r}"
    w = row.get("worth_a_week")
    if w is not None and not isinstance(w, bool):
        return f"{bid}: worth_a_week must be a boolean, got {w!r}"
    return None


def _is_rated(row: dict[str, Any]) -> bool:
    return any(row.get(k) is not None for k in ("worth_a_week", "N", "S", "already_done"))


def score(
    packet_dir: Path,
    *,
    record: Path | None = None,
    replace: bool = False,
    include_notes: bool = False,
    rater: str = "owner",
) -> dict[str, Any]:
    rater = rater.strip()
    if not rater:
        raise ValueError("--rater must not be empty")
    key = json.loads((packet_dir / "key.json").read_text(encoding="utf-8"))
    items = key["items"]
    known = set(items)
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    unrated: list[str] = []
    for line in (packet_dir / "ratings.jsonl").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        err = _validate_rating(row, known, seen)
        if err:
            raise ValueError(err)
        seen.add(row["blind_id"])
        if not _is_rated(row):
            unrated.append(row["blind_id"])
            continue
        rows.append(row)
    if unrated:
        print(f"note: {len(unrated)} unrated line(s) excluded: {', '.join(unrated)}", file=sys.stderr)

    rated = []
    for row in rows:
        meta = items[row["blind_id"]]
        rated.append({**row, **meta})
    if not rated:
        raise NoRatings("no ratings yet: fill ratings.jsonl first")

    non_plant = [r for r in rated if not r["plant"]]
    # precision@5: Orange's top group is fixed by key.json (all non-plant, non-control entries, by the
    # recorded rank; packets without it: composite desc then point_id; first min(5, count)) — whatever has
    # been rated. An unrated top-5 point does NOT pull the 6th-ranked point in. Entries are told apart by
    # blind id: two workspaces both have a P0001.
    top_group = sorted(
        (bid for bid, v in items.items() if not v["plant"] and not v["control"]),
        key=lambda bid: (
            items[bid].get("rank") or 0,
            -(items[bid]["composite"] or 0.0),
            items[bid]["point_id"],
        ),
    )[:5]
    top5_rated = [r for r in rated if r["blind_id"] in top_group]
    controls_rated = [r for r in rated if r["control"]]
    worth = sum(1 for r in top5_rated if r.get("worth_a_week") is True)
    n_top5 = len(top_group)
    n_top5_rated = len(top5_rated)
    precision_at_5 = worth / n_top5_rated if n_top5_rated else None
    if worth >= 2:
        precision_pass: bool | None = True  # threshold already met, even if only part is rated
    elif n_top5 > 0 and n_top5_rated == n_top5:
        precision_pass = False  # the whole top group is rated and fewer than 2 are worth a week
    else:
        precision_pass = None  # incomplete

    # Spearman over rated non-plant points with the needed values
    comp_pairs = [
        (r["composite"], (r["N"] + r["S"]) / 2.0)
        for r in non_plant
        if r["composite"] is not None and r.get("N") is not None and r.get("S") is not None
    ]
    spearman_composite = spearman([a for a, _ in comp_pairs], [b for _, b in comp_pairs])
    n_pairs = [
        (r["orange_N"], r["N"]) for r in non_plant if r.get("orange_N") is not None and r.get("N") is not None
    ]
    spearman_n = spearman([a for a, _ in n_pairs], [b for _, b in n_pairs])
    mean_abs_n = sum(abs(a - b) for a, b in n_pairs) / len(n_pairs) if n_pairs else None

    plants = [r for r in rated if r["plant"]]
    plants_total = sum(1 for v in items.values() if v["plant"])
    plants_caught = sum(1 for r in plants if r.get("already_done"))

    metrics = {
        "precision_at_5": precision_at_5,
        "precision_at_5_pass": precision_pass,
        "top5_worth_a_week": worth,
        "n_top5": n_top5,
        "n_top5_rated": n_top5_rated,
        "controls_worth_a_week": sum(1 for r in controls_rated if r.get("worth_a_week") is True),
        "n_controls_rated": len(controls_rated),
        "spearman_composite": spearman_composite,
        "spearman_N": spearman_n,
        "mean_abs_N_diff": mean_abs_n,
        "plants_caught": plants_caught,
        "plants_total": plants_total,
    }
    if n_top5 < 5:
        metrics["top_group_size"] = n_top5  # few eligible points; the >=2 threshold is unchanged
    month = key["month"]
    record = record or (HUMAN_DIR / f"{month}.jsonl")
    if record.exists() and not replace:
        raise ValueError(f"{record} exists; pass --replace to overwrite")
    record.parent.mkdir(parents=True, exist_ok=True)
    today = datetime.now(UTC).date().isoformat()
    lines = []
    for r in rated:
        entry = {
            "blind_id": r["blind_id"],
            "point_id": r["point_id"],
            "workspace": r["workspace"],
            "plant": r["plant"],
            "worth_a_week": r.get("worth_a_week"),
            "N": r.get("N"),
            "S": r.get("S"),
            "already_done": r.get("already_done"),
            "rater": rater,
            "date": today,
        }
        if include_notes:
            entry["note"] = r.get("note", "")
        lines.append(json.dumps(entry, ensure_ascii=False))
    lines.append(
        json.dumps(
            {"record": "summary", **metrics, "month": month, "n_rated": len(rated), "rater": rater},
            ensure_ascii=False,
        )
    )
    record.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"metrics": metrics, "n_rated": len(rated), "record": str(record), "unrated": unrated}


# --------------------------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------------------------


def _default_month() -> str:
    return datetime.now(UTC).strftime("%Y-%m")


def _workspace_roots(ns: argparse.Namespace) -> list[Path]:
    if ns.all_workspaces:
        from orange_core.workspace import list_registered_workspaces

        return [Path(w.path) for w in list_registered_workspaces() if w.exists]
    return [Path(p).expanduser().resolve() for p in ns.workspace]


def cmd_pack(ns: argparse.Namespace) -> int:
    month = ns.month or _default_month()
    roots = _workspace_roots(ns)
    if not roots:
        print("no workspaces given (use --workspace DIR or --all-workspaces)", file=sys.stderr)
        return 2
    eligible = read_eligible(roots, month)
    if ns.verified:
        eligible = verified_only(eligible)
    if not eligible:
        print(
            f"no eligible points created in {month} (not archived, with a primary-target composite)",
            file=sys.stderr,
        )
        return 2
    seed = ns.seed if ns.seed is not None else random.SystemRandom().randint(0, 2**31 - 1)
    rng = random.Random(seed)
    plants = load_plants(ns.plants, ns.lang, rng)
    if ns.out:
        out = Path(ns.out).expanduser()
    else:
        from orange_core.paths import orange_home

        out = orange_home(create=False) / "evals" / "blind" / month
    try:
        key = pack(
            eligible,
            plants,
            top=ns.top,
            controls=ns.controls,
            seed=seed,
            lang=ns.lang,
            out=out,
            month=month,
            include_closest_work=not ns.no_closest_work,
            verified=ns.verified,
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    n = len(key["items"])
    print(f"packet: {n} blind points ({len(eligible)} eligible, {len(plants)} plants), seed {seed}")
    print(f"  {out / 'packet.md'}")
    print(f"  {out / 'ratings.jsonl'}  (fill this in)")
    print(f"  {out / 'key.json'}  (keep private; reveals the ids)")
    return 0


def cmd_score(ns: argparse.Namespace) -> int:
    try:
        result = score(
            Path(ns.dir).expanduser(),
            record=Path(ns.record).expanduser() if ns.record else None,
            replace=ns.replace,
            include_notes=ns.include_notes,
            rater=ns.rater,
        )
    except NoRatings as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    m = result["metrics"]
    verdict = {True: "PASS", False: "FAIL", None: "incomplete"}[m["precision_at_5_pass"]]
    prec = "n/a" if m["precision_at_5"] is None else f"{m['precision_at_5']:.2f}"
    print(f"rated {result['n_rated']} points; record: {result['record']}")
    print(
        f"  precision@5 = {prec} ({m['top5_worth_a_week']} worth-a-week of {m['n_top5_rated']} rated"
        f" in the top {m['n_top5']}) -> {verdict} (>= 2 worth-a-week)"
    )
    print(f"  Spearman composite = {m['spearman_composite']}; N = {m['spearman_N']}")
    print(f"  mean |N_orange - N_human| = {m['mean_abs_N_diff']}")
    print(f"  plants caught = {m['plants_caught']} of {m['plants_total']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Monthly human blind review (plan §5.14).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pack", help="build the blind rating packet")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--workspace", action="append", default=[], help="a workspace directory (repeatable)")
    g.add_argument("--all-workspaces", action="store_true", help="every registered workspace")
    p.add_argument("--month", help="YYYY-MM (default: current UTC month)")
    p.add_argument("--top", type=int, default=10)
    p.add_argument("--controls", type=int, default=5)
    p.add_argument("--plants", type=int, default=2)
    p.add_argument("--seed", type=int, default=None)
    p.add_argument("--out", help="output directory (default $ORANGE_HOME/evals/blind/<month>)")
    p.add_argument("--lang", choices=["en", "zh-CN"], default="en")
    p.add_argument(
        "--no-closest-work", action="store_true", help="hide the closest-work titles (removes the plant tell)"
    )
    p.add_argument(
        "--verified",
        action="store_true",
        help="only points with a finished verification; rejected ones rank after all others",
    )
    p.set_defaults(fn=cmd_pack)
    s = sub.add_parser("score", help="validate ratings and compute the metrics")
    s.add_argument("--dir", required=True, help="the packet directory (key.json + ratings.jsonl)")
    s.add_argument("--record", help="record path (default evals/human/<month>.jsonl)")
    s.add_argument("--replace", action="store_true", help="overwrite an existing record")
    s.add_argument("--include-notes", action="store_true", help="include the free-text notes in the record")
    s.add_argument(
        "--rater",
        default="owner",
        help="who rated (default owner); name the model when a model rated, e.g. codex:gpt-6.3-astra",
    )
    s.set_defaults(fn=cmd_score)
    ns = ap.parse_args(argv)
    return int(ns.fn(ns))


if __name__ == "__main__":
    sys.exit(main())
