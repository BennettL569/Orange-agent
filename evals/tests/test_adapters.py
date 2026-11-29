"""The evals feed the LLM steps the inputs the verify pipeline builds, and retrieve literature with its
queries, through the public helpers of ``orange_core.explore.pipelines`` (evals/orange_evals/adapters.py).
If one of them is renamed or removed, the adapters fall back to local copies so a run still completes,
but the evals would then measure prompt inputs that may no longer match the pipeline. This test fails
instead, so the rename is noticed in the same change."""

from __future__ import annotations

from pathlib import Path

from orange_core.literature import Work, WorkIds
from orange_evals import adapters
from orange_evals.runtime import make_env, new_workspace, services_for


def test_every_pipeline_helper_the_evals_use_still_exists(tmp_path: Path) -> None:
    adapters.uses_fallback.clear()
    work = Work(ids=WorkIds(doi="10.1234/abc"), title="A title", year=2024)
    summary = adapters.work_summary(work)
    assert summary["key"] == work.key
    assert "A title" in adapters.works_text([summary])
    assert "Title: T" in adapters.card_text({"title": "T", "problem": "P"})
    assert adapters.n_anchors()
    card = {"title": "Graph transformers for crystal property prediction", "problem": "P", "method": "M"}
    from orange_core.explore import pipelines

    assert adapters.verify_queries(card) == pipelines.verify_queries(card) != []
    # the terms a novelty fixture's abstract profiles keep (evals/orange_evals/httpfixtures.py)
    assert adapters.idea_vocabulary(card) == pipelines.idea_vocabulary(card) and "crystal" in adapters.idea_vocabulary(card)
    assert "idea_vocabulary" in pipelines.__all__
    for public in ("card_text", "works_text", "work_summary", "n_anchors", "common_settings", "verify_queries"):
        assert public in pipelines.__all__
        if public != "verify_queries":  # the former private names stay as aliases
            assert getattr(pipelines, f"_{public}") is getattr(pipelines, public)
    clean, _ = adapters.sanitize_screen(
        {"n_score": 3, "refuted_by": "doi:10.9999/unknown", "closest": [], "rationale": "r"}, {work.key}
    )
    assert clean["refuted_by"] is None  # an unknown key is dropped, as in the pipeline
    ws = new_workspace(tmp_path / "ws")
    try:
        assert adapters.constraints_text(services_for(ws, make_env("demo")))
    finally:
        ws.close()
    assert adapters.uses_fallback == [], (
        "orange_core.explore.pipelines no longer has "
        f"{adapters.uses_fallback}: the evals would silently use stale local copies"
    )
    assert adapters.VERIFY_WORKS == 15 and adapters.CARD_WORKS == 10
    assert adapters.METERED_SEARCHES == pipelines.METERED_SEARCHES
    assert adapters.CARD_PER_QUERY == pipelines.CARD_PER_QUERY
