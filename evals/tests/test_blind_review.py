"""Monthly blind review: blinding, plants, determinism, permissions, metrics and the record."""

from __future__ import annotations

import json
import math
import random
from datetime import UTC, datetime
from pathlib import Path

import pytest
from orange_evals.blind_review import (
    EligiblePoint,
    NoRatings,
    load_plants,
    pack,
    read_eligible,
    score,
)
from orange_evals.metrics import spearman


def _mk(pid: str, composite: float, orange_n: float, **kw: object) -> EligiblePoint:
    base = dict(
        point_id=pid,
        workspace="ws_test",
        title="A research idea",
        problem="a problem",
        hypothesis="a hypothesis",
        method="a method",
        datasets=["ds1"],
        mve="an MVE",
        closest_work=["Some prior work"],
        composite=composite,
        orange_n=orange_n,
    )
    base.update(kw)
    return EligiblePoint(**base)  # type: ignore[arg-type]


def _eligible(n: int) -> list[EligiblePoint]:
    return [_mk(f"P900{i}", 90.0 - i * 10, 5.0 - i) for i in range(n)]


def _fill_ratings(packet_dir: Path, ratings: dict[str, dict]) -> None:
    """ratings: point_id -> fields; map through the key to blind ids."""
    key = json.loads((packet_dir / "key.json").read_text(encoding="utf-8"))
    by_point = {v["point_id"]: bid for bid, v in key["items"].items()}
    lines = []
    for bid in key["items"]:
        lines.append(
            {"blind_id": bid, "worth_a_week": None, "N": None, "S": None, "already_done": None, "note": ""}
        )
    for pid, fields in ratings.items():
        bid = by_point[pid]
        for row in lines:
            if row["blind_id"] == bid:
                row.update(fields)
    (packet_dir / "ratings.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in lines) + "\n", encoding="utf-8"
    )


def test_blinding_hides_ids_scores_origin_models_costs(tmp_path: Path) -> None:
    out = tmp_path / "packet"
    pts = _eligible(3)
    plants = load_plants(1, "en", random.Random(1))
    pack(pts, plants, top=3, controls=0, seed=7, lang="en", out=out, month="2026-12")
    packet = (out / "packet.md").read_text(encoding="utf-8")
    ratings = (out / "ratings.jsonl").read_text(encoding="utf-8")
    for p in pts:
        assert p.point_id not in packet
        assert p.point_id not in ratings
        assert str(p.composite) not in packet
    for word in ("cost_usd", "deepseek:", "venue_fit", "ws_test"):
        assert word not in packet
    # the card text is shown
    assert "a hypothesis" in packet and "an MVE" in packet


def test_plant_insertion_and_key(tmp_path: Path) -> None:
    out = tmp_path / "packet"
    plants = load_plants(2, "en", random.Random(3))
    key = pack(_eligible(5), plants, top=5, controls=0, seed=11, lang="en", out=out, month="2026-12")
    flags = [v["plant"] for v in key["items"].values()]
    assert sum(flags) == 2 and len(flags) == 7
    # plants have no closest-work line (the known tell)
    packet = (out / "packet.md").read_text(encoding="utf-8")
    plant_bids = [b for b, v in key["items"].items() if v["plant"]]
    for bid in plant_bids:
        section = packet.split(f"## {bid}")[1].split("## ")[0]
        assert "Closest work" not in section


def test_determinism_with_seed(tmp_path: Path) -> None:
    a, b = tmp_path / "a", tmp_path / "b"
    k1 = pack(_eligible(6), [], top=6, controls=0, seed=42, lang="en", out=a, month="2026-12")
    k2 = pack(_eligible(6), [], top=6, controls=0, seed=42, lang="en", out=b, month="2026-12")
    assert k1["items"] == k2["items"]
    c = tmp_path / "c"
    k3 = pack(_eligible(6), [], top=6, controls=0, seed=43, lang="en", out=c, month="2026-12")
    assert k3["items"] != k1["items"]


def test_blind_id_width_scales_past_99(tmp_path: Path) -> None:
    out = tmp_path / "packet"
    key = pack(_eligible(100), [], top=100, controls=0, seed=1, lang="en", out=out, month="2026-12")
    ids = list(key["items"])
    assert len(ids) == 100
    assert "B001" in ids and "B099" in ids and "B100" in ids  # 3-digit width
    assert "B01" not in ids  # not the 2-digit form
    # small packets keep the 2-digit form
    out2 = tmp_path / "small"
    key2 = pack(_eligible(17), [], top=17, controls=0, seed=1, lang="en", out=out2, month="2026-12")
    assert "B01" in key2["items"] and "B17" in key2["items"]


def test_refuses_out_inside_repo(tmp_path: Path) -> None:
    from orange_evals.blind_review import REPO_ROOT

    with pytest.raises(ValueError, match="inside the git repository"):
        pack(
            _eligible(3),
            [],
            top=3,
            controls=0,
            seed=1,
            lang="en",
            out=REPO_ROOT / "evals" / "_blind_test_out",
            month="2026-12",
        )


def test_permissions(tmp_path: Path) -> None:
    out = tmp_path / "packet"
    pack(_eligible(3), [], top=3, controls=0, seed=1, lang="en", out=out, month="2026-12")
    assert out.stat().st_mode & 0o777 == 0o700
    for name in ("packet.md", "ratings.jsonl", "key.json"):
        assert (out / name).stat().st_mode & 0o777 == 0o600


def test_zh_cn_labels(tmp_path: Path) -> None:
    out = tmp_path / "packet"
    pack(_eligible(2), [], top=2, controls=0, seed=1, lang="zh-CN", out=out, month="2026-12")
    packet = (out / "packet.md").read_text(encoding="utf-8")
    for label in ("标题", "问题", "假设", "方法", "新颖性"):
        assert label in packet


def test_spearman_ties_and_small_n() -> None:
    assert spearman([1, 2, 3], [1, 2, 3]) == pytest.approx(1.0)
    # ties averaged: xs=[1,1,2] -> ranks [1.5,1.5,3]; ys=[1,2,3] -> [1,2,3]
    assert spearman([1, 1, 2], [1, 2, 3]) == pytest.approx(1.5 / math.sqrt(1.5 * 2))
    assert spearman([1, 2], [1, 2]) is None  # n < 3
    assert spearman([1, 1, 1], [1, 2, 3]) is None  # no variance


def test_metrics_hand_computed(tmp_path: Path) -> None:
    out = tmp_path / "packet"
    pts = _eligible(5)  # composites 90,80,70,60,50; orange_N 5,4,3,2,1
    plants = load_plants(2, "en", random.Random(5))
    pack(pts, plants, top=5, controls=0, seed=9, lang="en", out=out, month="2026-12")
    ratings = {
        "P9000": {"worth_a_week": True, "N": 5, "S": 5},
        "P9001": {"worth_a_week": True, "N": 4, "S": 4},
        "P9002": {"worth_a_week": False, "N": 3, "S": 3},
        "P9003": {"worth_a_week": False, "N": 2, "S": 2},
        "P9004": {"worth_a_week": False, "N": 1, "S": 1},
    }
    key = json.loads((out / "key.json").read_text(encoding="utf-8"))
    plant_bids = [b for b, v in key["items"].items() if v["plant"]]
    for i, bid in enumerate(plant_bids):
        ratings[key["items"][bid]["point_id"]] = {"already_done": i == 0}
    _fill_ratings(out, ratings)
    result = score(out, record=tmp_path / "record.jsonl")
    m = result["metrics"]
    assert m["top5_worth_a_week"] == 2 and m["precision_at_5"] == pytest.approx(0.4)
    assert m["precision_at_5_pass"] is True
    assert m["spearman_composite"] == pytest.approx(1.0)
    assert m["spearman_N"] == pytest.approx(1.0)
    assert m["mean_abs_N_diff"] == pytest.approx(0.0)
    assert m["plants_caught"] == 1 and m["plants_total"] == 2
    assert result["n_rated"] == 7


def test_record_contents_and_notes(tmp_path: Path) -> None:
    out = tmp_path / "packet"
    pack(_eligible(2), [], top=2, controls=0, seed=2, lang="en", out=out, month="2026-12")
    _fill_ratings(out, {"P9000": {"worth_a_week": True, "N": 4, "S": 3, "note": "secret idea text"}})
    record = tmp_path / "rec.jsonl"
    score(out, record=record)
    lines = [json.loads(x) for x in record.read_text(encoding="utf-8").splitlines()]
    summary = [x for x in lines if x.get("record") == "summary"]
    points = [x for x in lines if x.get("record") != "summary"]
    assert len(summary) == 1 and summary[0]["month"] == "2026-12"
    assert len(points) == 1  # only the rated point
    assert points[0]["rater"] == "owner" and points[0]["point_id"] == "P9000"
    assert "note" not in points[0]  # notes excluded by default
    assert "secret idea text" not in record.read_text(encoding="utf-8")
    # --replace required to overwrite; --include-notes adds the note
    with pytest.raises(ValueError, match="--replace"):
        score(out, record=record)
    score(out, record=record, replace=True, include_notes=True)
    assert "secret idea text" in record.read_text(encoding="utf-8")


def test_record_names_a_model_as_the_rater(tmp_path: Path) -> None:
    out = tmp_path / "packet"
    pack(_eligible(2), [], top=2, controls=0, seed=2, lang="en", out=out, month="2026-12")
    _fill_ratings(out, {"P9000": {"worth_a_week": True, "N": 4, "S": 3}})
    record = tmp_path / "rec.jsonl"
    score(out, record=record, rater="codex:gpt-6.3-astra")
    lines = [json.loads(x) for x in record.read_text(encoding="utf-8").splitlines()]
    assert [x["rater"] for x in lines] == ["codex:gpt-6.3-astra"] * 2  # the point and the summary
    with pytest.raises(ValueError, match="--rater"):
        score(out, record=tmp_path / "other.jsonl", rater=" ")
    assert not (tmp_path / "other.jsonl").exists()


def test_unrated_excluded_and_validation(tmp_path: Path) -> None:
    out = tmp_path / "packet"
    pack(_eligible(2), [], top=2, controls=0, seed=2, lang="en", out=out, month="2026-12")
    # zero rated -> NoRatings, nothing written
    with pytest.raises(NoRatings, match="no ratings yet"):
        score(out, record=tmp_path / "r.jsonl")
    assert not (tmp_path / "r.jsonl").exists()
    # invalid N
    _fill_ratings(out, {"P9000": {"N": 9}})
    with pytest.raises(ValueError, match="0–5"):
        score(out, record=tmp_path / "r2.jsonl")


def test_precision_top_group_fixed_unrated_top5_does_not_pull_in_6th(tmp_path: Path) -> None:
    out = tmp_path / "packet"
    # 6 top points; the top-5 group is P9000..P9004. Leave P9000 (the highest) unrated.
    pack(_eligible(6), [], top=6, controls=0, seed=4, lang="en", out=out, month="2026-12")
    _fill_ratings(
        out,
        {
            "P9001": {"worth_a_week": True, "N": 4, "S": 4},
            "P9002": {"worth_a_week": True, "N": 3, "S": 3},
            "P9003": {"worth_a_week": False, "N": 2, "S": 2},
            "P9004": {"worth_a_week": False, "N": 1, "S": 1},
            "P9005": {"worth_a_week": True, "N": 1, "S": 1},  # 6th: rated, but NOT in the top-5 group
        },
    )
    m = score(out, record=tmp_path / "r.jsonl")["metrics"]
    assert m["n_top5"] == 5 and m["n_top5_rated"] == 4  # P9000 unrated; P9005 not pulled in
    assert m["top5_worth_a_week"] == 2  # P9001, P9002 (not P9005)
    assert m["precision_at_5"] == pytest.approx(2 / 4)
    assert m["precision_at_5_pass"] is True  # >= 2 even though only part of the group is rated


def test_precision_partial_rating_pass_and_incomplete(tmp_path: Path) -> None:
    # partial rating with 2 worth_a_week -> pass true
    out = tmp_path / "a"
    pack(_eligible(5), [], top=5, controls=0, seed=5, lang="en", out=out, month="2026-12")
    _fill_ratings(
        out,
        {
            "P9000": {"worth_a_week": True, "N": 5, "S": 5},
            "P9001": {"worth_a_week": True, "N": 4, "S": 4},
            "P9002": {"worth_a_week": False, "N": 3, "S": 3},
        },
    )
    m = score(out, record=tmp_path / "a.jsonl")["metrics"]
    assert m["n_top5_rated"] == 3 and m["precision_at_5_pass"] is True
    # partial rating with fewer than 2 -> pass null (incomplete)
    out2 = tmp_path / "b"
    pack(_eligible(5), [], top=5, controls=0, seed=6, lang="en", out=out2, month="2026-12")
    _fill_ratings(
        out2,
        {
            "P9000": {"worth_a_week": True, "N": 5, "S": 5},
            "P9001": {"worth_a_week": False, "N": 4, "S": 4},
            "P9002": {"worth_a_week": False, "N": 3, "S": 3},
        },
    )
    m2 = score(out2, record=tmp_path / "b.jsonl")["metrics"]
    assert m2["top5_worth_a_week"] == 1 and m2["precision_at_5_pass"] is None


def test_precision_fully_rated_below_threshold_fails(tmp_path: Path) -> None:
    out = tmp_path / "packet"
    pack(_eligible(5), [], top=5, controls=0, seed=7, lang="en", out=out, month="2026-12")
    _fill_ratings(
        out,
        {
            "P9000": {"worth_a_week": True, "N": 5, "S": 5},
            "P9001": {"worth_a_week": False, "N": 4, "S": 4},
            "P9002": {"worth_a_week": False, "N": 3, "S": 3},
            "P9003": {"worth_a_week": False, "N": 2, "S": 2},
            "P9004": {"worth_a_week": False, "N": 1, "S": 1},
        },
    )
    m = score(out, record=tmp_path / "r.jsonl")["metrics"]
    assert m["n_top5_rated"] == 5 and m["top5_worth_a_week"] == 1
    assert m["precision_at_5_pass"] is False  # whole group rated, below 2


def test_precision_zero_rated_exit2_no_file(tmp_path: Path) -> None:
    import argparse

    from orange_evals.blind_review import cmd_score

    out = tmp_path / "packet"
    pack(_eligible(3), [], top=3, controls=0, seed=8, lang="en", out=out, month="2026-12")
    record = tmp_path / "human" / "2026-12.jsonl"
    ns = argparse.Namespace(
        dir=str(out), record=str(record), replace=False, include_notes=False, rater="owner"
    )
    assert cmd_score(ns) == 2
    assert not record.exists()


def test_read_eligible_from_workspace(workspace) -> None:
    from orange_core.points import PointService

    svc = PointService(workspace)
    p = svc.add_user_point("a research idea about retrieval", title="Retrieval idea")

    def scored(value: float) -> dict:
        return {
            "value": value,
            "evidence": ["doi:10.1000/example"],
            "judges": [
                {"model": "demo:gpt-demo-1", "family": "gpt", "value": value},
                {"model": "demo:claude-demo-1", "family": "claude", "value": value},
                {"model": "demo:qwen-demo-1", "family": "qwen", "value": value},
            ],
        }

    svc.record_scores(p.id, {"N": scored(3), "S": scored(4), "F": scored(3)})
    month = datetime.now(UTC).strftime("%Y-%m")
    eligible = read_eligible([workspace.root], month)
    assert len(eligible) == 1
    assert eligible[0].point_id == p.id
    assert eligible[0].composite is not None and eligible[0].orange_n == 3.0
    # an unscored point is not eligible
    svc.add_user_point("another idea", title="Unscored")
    assert len(read_eligible([workspace.root], month)) == 1


def test_the_same_point_id_in_two_workspaces_is_not_counted_twice(tmp_path: Path) -> None:
    out = tmp_path / "packet"
    eligible = [_mk(f"P000{i}", 90.0 - i, 3.0, workspace="ws_a") for i in range(1, 6)]
    eligible.append(_mk("P0001", 10.0, 1.0, workspace="ws_b"))  # the control has the id of a top point
    key = pack(eligible, [], top=5, controls=1, seed=1, lang="en", out=out, month="2026-12")
    rows = [
        {"blind_id": bid, "worth_a_week": v["workspace"] == "ws_b", "N": 3, "S": 3, "already_done": None, "note": ""}
        for bid, v in key["items"].items()
    ]
    (out / "ratings.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    m = score(out, record=tmp_path / "rec.jsonl")["metrics"]
    assert (m["top5_worth_a_week"], m["n_top5_rated"], m["precision_at_5_pass"]) == (0, 5, False)
    assert (m["controls_worth_a_week"], m["n_controls_rated"]) == (1, 1)


def test_verified_ranks_points_orange_advises_against_last(tmp_path: Path) -> None:
    eligible = [
        _mk("P0001", 95.0, 4.0, status="rejected"),
        _mk("P0002", 90.0, 4.0, status="candidate"),
        _mk("P0003", 60.0, 3.0, status="inconclusive"),
        _mk("P0004", 50.0, 3.0, status="verified"),
    ]
    key = pack(
        eligible, [], top=2, controls=5, seed=1, lang="en", out=tmp_path / "p", month="2026-12", verified=True
    )
    items = {v["point_id"]: v for v in key["items"].values()}
    assert "P0002" not in items  # never verified
    assert [(p, items[p]["rank"], items[p]["control"]) for p in ("P0003", "P0004", "P0001")] == [
        ("P0003", 1, False),
        ("P0004", 2, False),
        ("P0001", 3, True),
    ]


@pytest.mark.parametrize("n", [0, 1])
def test_the_packet_mentions_published_ideas_only_when_there_are_some(tmp_path: Path, n: int) -> None:
    out = tmp_path / "packet"
    plants = load_plants(n, "en", random.Random(3))
    pack(_eligible(5), plants, top=5, controls=0, seed=11, lang="en", out=out, month="2026-12")
    assert ("published ideas" in (out / "packet.md").read_text(encoding="utf-8")) is bool(n)
