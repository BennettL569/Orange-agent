"""novelty-prior and novelty-fresh (plan §5.14; M0 P0-1 ①).

Both sets treat each item like a research point the user added: the literature lookup is the verify
pipeline's own (:func:`orange_core.explore.pipelines.verify_literature`: the short, diverse keyword
queries of :func:`~orange_core.explore.pipelines.verify_queries` over title, problem, method and claimed
delta, one any-term query of the strongest of those keywords, ``CARD_PER_QUERY`` results per query and
source, OpenAlex for the first 2 searches, a broadened retry for a source that found nothing, rank
fusion, the citation-graph neighbours of the first hits and a local re-ranking against the card). The
eval sees only the idea card — never the source's title, identifiers or authors
(``tests/test_no_leakage.py``). Then the novelty critic (``novelty_critic.screen``) judges the idea
against the retrieved works, and its output is sanitised like in the pipeline.

* **novelty-prior** — gated: ``recall_at_10`` (the source paper is among the first 10 merged works;
  retrieval only, no LLM: the verify pipeline's lookup of a point whose search-term expansion is off or
  failed). Informational (P0-1 ①): ``critic_identified_rate`` (the critic names the source as
  ``refuted_by``) and ``critic_closest_rate`` (the source is among the critic's closest works); with
  ``--runtime real`` and a routed ``literature_scout`` also ``recall_at_10_expanded``: the same lookup
  after the pipeline's search-term expansion (``literature_scout.search_terms``, step ``<tag>:terms``),
  i.e. what a quick verification of a user-added point retrieves. Not computed under the demo runtime
  (scripted terms say nothing about retrieval).
* **novelty-fresh** — gated: ``false_refutation_rate`` (the critic sets ``refuted_by``, i.e. N = 0,
  for an idea that was new at its publication date). Retrieval is cut off before the publication
  date: works are retrieved with a larger budget (the pipeline's depth per query, 30 merged), the
  citation stage expands only from works known to be published before the cutoff (never from the
  source: :meth:`FreshDating.may_seed`), every work published on or after the cutoff — and the source
  itself — is dropped, and the first 15
  remaining works are shown to the critic (the size the verify pipeline uses). Publication dates come from the year, the
  arXiv id (month), the OpenAlex record and the Crossref record (posted / published dates; a DOI
  registered before the cutoff dates the work before it). A work that still cannot be placed is
  dropped and counted: ``undated_share`` above :data:`MAX_UNDATED_SHARE` makes the set an error
  (the cutoff would then hide too much of the earlier work).

A failed critic call counts against the metrics: as a refutation in novelty-fresh (the gated rate is
an upper bound then; ``false_refutation_rate_scored`` leaves them out), as "not identified" in
novelty-prior. More than 10 % failed calls make the set an error.

Offline (``--offline``) the recorded responses carry no abstracts. The local ordering does not need
them: a novelty fixture keeps each abstract's profile over the set's card terms
(``httpfixtures.ProfileSpec``), so the replay ranks the works like the live run that recorded them
(:meth:`EvalLiterature.check_card` and the report's notes say when a fixture cannot: no profiles, or a
card changed). The critic, however, sees titles and venues only, unlike the pipeline (up to 400
characters of abstract): with ``--runtime real`` an offline novelty run under-states refutations and is
not representative (a note says so in the report); measure the critic with live literature.
"""

from __future__ import annotations

import re
import time
from collections import Counter
from datetime import date, datetime
from typing import Any
from urllib.parse import quote

from orange_core.literature import Work, title_similarity

from orange_evals import adapters
from orange_evals.datasets import Dataset, NoveltyFreshItem, NoveltyPriorItem
from orange_evals.literature import EvalLiterature, open_literature, set_vocabulary
from orange_evals.metrics import false_refutation_rate, recall_at_k
from orange_evals.runners.base import LedgerUsage, RunContext, SetResult, Stopwatch, finish
from orange_evals.runtime import RuntimeUnavailable, new_workspace, services_for

K = 10
#: The verify pipeline's depth per query and source (``pipelines.CARD_PER_QUERY``).
PER_QUERY = adapters.CARD_PER_QUERY
#: novelty-fresh reads the verify pipeline's depth per query and a larger merged pool (the cutoff drops
#: the works published later).
FRESH_PER_QUERY = adapters.CARD_PER_QUERY
FRESH_POOL = 30
#: Share of the retrieved (non-source) works the cutoff could not date above which novelty-fresh is
#: an error: dropping them hides earlier work and makes false refutations look rarer.
MAX_UNDATED_SHARE = 0.2
OFFLINE_CRITIC_NOTE = (
    "offline literature: the recorded responses carry no abstracts, so the critic saw titles and venues "
    "only (the pipeline shows up to 400 characters of abstract); refutations are under-stated, run with "
    "live literature to measure the critic"
)
_ARXIV_NEW = re.compile(r"^(\d{2})(\d{2})\.\d{4,5}$")


def idea_queries(item: NoveltyPriorItem) -> list[str]:
    return adapters.verify_queries(item.idea.as_card())


def is_source(work: Work, item: NoveltyPriorItem) -> bool:
    if set(work.aliases()) & set(item.source_ids):
        return True
    if title_similarity(work.title, item.source_title) >= 0.9:
        return work.year is None or abs(work.year - item.source_year) <= 1
    return False


class _SearchSpy:
    """Delegates to the LiteratureService and keeps the per-source failures that
    ``cheap_novelty_candidates`` does not expose (a failing source is skipped silently there)."""

    def __init__(self, service: Any) -> None:
        self._service = service
        self.source_errors: dict[str, int] = {}

    async def search(self, *args: Any, **kwargs: Any) -> Any:
        res = await self._service.search(*args, **kwargs)
        for source, code in res.source_errors.items():
            key = f"{source}:{code}"
            self.source_errors[key] = self.source_errors.get(key, 0) + 1
        return res

    def outgoing_query(self, *args: Any, **kwargs: Any) -> str:
        return str(self._service.outgoing_query(*args, **kwargs))

    def __getattr__(self, name: str) -> Any:  # keyword_sources, settings … of the real service
        return getattr(self._service, name)


async def retrieve(
    lit: EvalLiterature,
    item: NoveltyPriorItem,
    *,
    per_query: int,
    limit: int,
    expanded: list[str] | None = None,
    seed_filter: Any = None,
) -> dict[str, Any]:
    """The verify pipeline's lookup for the item's card (``expanded``: the search-term expansion's
    queries, which the pipeline puts where an explorer's queries go; ``seed_filter``: which works may
    seed the citation stage — novelty-fresh's cutoff, :meth:`FreshDating.may_seed`)."""
    card = item.idea.as_card()
    if expanded:
        card["queries"] = list(expanded)
    check = getattr(lit, "check_card", None)  # tests pass a bare service holder
    if callable(check):
        check(card)  # a replay's local ordering is the live one only if the profiles cover the card
    queries = adapters.verify_queries(card)
    spy = _SearchSpy(lit.service)
    started = time.monotonic()
    found = await adapters.verify_literature(spy, card, limit=limit, per_query=per_query, seed_filter=seed_filter)
    return {
        "queries": queries,
        "outgoing": list(found.outgoing_queries),
        "any_queries": list(getattr(found, "any_queries", [])),
        "citation_lookups": list(getattr(found, "citation_lookups", [])),
        "errors": dict(found.errors),
        "source_errors": spy.source_errors,
        "retrieval_s": round(time.monotonic() - started, 1),
        "works": list(found.works),
    }


# --------------------------------------------------------------------------------------------
# critic
# --------------------------------------------------------------------------------------------


class Critic:
    """Runs ``novelty_critic.screen`` through the explore services of a scratch workspace."""

    def __init__(self, ctx: RunContext, lit: EvalLiterature, set_name: str) -> None:
        env = ctx.env()  # RuntimeUnavailable propagates
        env.require(["novelty_critic"])
        self.ws = new_workspace(ctx.scratch / set_name / "ws")
        self.services = services_for(self.ws, env, lit.service)
        self.calls = 0
        self.errors = 0
        self.usage = LedgerUsage()

    def close(self) -> None:
        self.usage.add(self.services)
        self.ws.close()

    def apply(self, result: SetResult) -> None:
        """LLM usage and the failed-call accounting of the set."""
        self.usage.apply(result)
        result.run_errors, result.run_units, result.run_unit = self.errors, self.calls, "critic calls"

    async def screen(self, item: NoveltyPriorItem, works: list[Work]) -> dict[str, Any]:
        from orange_core.explore.schemas import NoveltyScreen

        s = self.services
        summaries = [adapters.work_summary(w) for w in works]
        allowed = {w["key"] for w in summaries}
        call = s.make_call(
            "novelty_critic",
            "novelty_critic.screen",
            {
                "card": adapters.card_text(item.idea.as_card()),
                "works": adapters.works_text(summaries),
                "n_anchors": adapters.n_anchors(),
            },
            NoveltyScreen,
            attribution=s.attribution("novelty_critic", stage="eval"),
            model_override=s.pick_model("novelty_critic").ref,
        )
        self.calls += 1
        try:
            res = await s.runtime.run(call)
        except Exception as exc:  # a failed call is recorded per item
            self.errors += 1
            return {"error": f"{type(exc).__name__}: {getattr(exc, 'code', '')} {exc}"[:300]}
        if res.output is None:
            self.errors += 1
            return {"error": "the critic asked a question instead of screening"}
        clean, discarded = adapters.sanitize_screen(res.output.model_dump(mode="json"), allowed)
        return {**clean, "discarded_keys": discarded, "model": res.model.ref, "prompt_ref": res.prompt_ref}


def _open_critic(ctx: RunContext, lit: EvalLiterature, set_name: str) -> tuple[Critic | None, str | None]:
    try:
        return Critic(ctx, lit, set_name), None
    except RuntimeUnavailable as exc:
        return None, str(exc)


class Expander:
    """The verify pipeline's search-term expansion (``literature_scout.search_terms``) — real runtime
    only."""

    def __init__(self, ctx: RunContext, set_name: str) -> None:
        env = ctx.env()
        env.require(["literature_scout"])
        self.ws = new_workspace(ctx.scratch / set_name / "ws-scout")
        self.services = services_for(self.ws, env)
        self.calls = 0
        self.errors = 0
        self.usage = LedgerUsage()

    def close(self) -> None:
        self.usage.add(self.services)
        self.ws.close()

    async def expand(self, item: NoveltyPriorItem) -> list[str] | None:
        from orange_core.explore import pipelines

        self.calls += 1
        try:
            res = await self.services.runtime.run(pipelines.search_terms_call(self.services, item.idea.as_card(), stage="eval"))
        except Exception:  # a failed call: no expanded lookup for the item
            self.errors += 1
            return None
        out = res.output.model_dump(mode="json") if res.output is not None else None
        return pipelines.expansion_queries(out)


def _open_expander(ctx: RunContext, set_name: str) -> Expander | None:
    if ctx.runtime == "demo":  # the expansion is a real model call (recorded ones replay too)
        return None
    try:
        return Expander(ctx, set_name)
    except RuntimeUnavailable:
        return None


# --------------------------------------------------------------------------------------------
# novelty-prior
# --------------------------------------------------------------------------------------------


async def run_prior(ds: Dataset[NoveltyPriorItem], ctx: RunContext) -> SetResult:
    set_name = "novelty-prior"
    watch = Stopwatch()
    items = list(ds.limit(ctx.limit).items)
    result = SetResult(set=set_name, version=ds.header.version, n_items=len(items))
    expander = _open_expander(ctx, set_name)
    expansions: dict[str, list[str] | None] = {}
    vocabulary = None
    if expander is not None and ctx.literature_mode in ("record", "record-missing"):
        # Profiles are fixed before the first response. Keep terms for both lookups, including
        # English queries that stand in for a CJK card, and pay for each expansion only once.
        vocabulary = set_vocabulary(set_name) or frozenset()
        for item in items:
            queries = expansions[item.id] = await expander.expand(item)
            if queries:
                vocabulary |= adapters.idea_vocabulary({**item.idea.as_card(), "queries": queries})
    lit = open_literature(
        set_name,
        ctx.literature_mode,
        scratch=ctx.scratch / set_name,
        privacy=ctx.privacy,
        fixtures_dir=ctx.fixtures_dir,
        vocabulary=vocabulary,
    )
    critic, critic_skip = _open_critic(ctx, lit, set_name)
    rows: list[dict[str, Any]] = []
    try:
        for n, item in enumerate(items, start=1):
            got = await retrieve(lit, item, per_query=PER_QUERY, limit=adapters.VERIFY_WORKS)
            works: list[Work] = got["works"]
            rank = next((i for i, w in enumerate(works[:K], start=1) if is_source(w, item)), None)
            expanded_rank: int | None = None
            expanded_queries: list[str] | None = None
            if expander is not None:
                expanded_queries = expansions[item.id] if item.id in expansions else await expander.expand(item)
                if expanded_queries:
                    more = await retrieve(
                        lit, item, per_query=PER_QUERY, limit=adapters.VERIFY_WORKS, expanded=expanded_queries
                    )
                    expanded_rank = next(
                        (i for i, w in enumerate(more["works"][:K], start=1) if is_source(w, item)), None
                    )
            row: dict[str, Any] = {
                "id": item.id,
                "field": item.field,
                "source": item.source,
                "rank": rank,
                "found_at_10": rank is not None,
                "queries_sent": got["outgoing"],
                "any_queries": got["any_queries"],
                "citation_lookups": got["citation_lookups"],
                "query_errors": got["errors"],
                "source_errors": got["source_errors"],
                "retrieval_s": got["retrieval_s"],
                "top10": [{"key": w.key, "title": w.title, "year": w.year} for w in works[:K]],
            }
            if expander is not None:
                row["expanded_queries"] = expanded_queries
                row["expanded_rank"] = expanded_rank
            if critic is not None:
                screen = await critic.screen(item, works)
                row["screen"] = screen
                source_keys = {w.key for w in works if is_source(w, item)}
                row["critic_identified"] = (
                    bool(screen.get("refuted_by")) and screen.get("refuted_by") in source_keys
                )
                row["critic_closest_hit"] = any(
                    c.get("key") in source_keys for c in screen.get("closest") or []
                )
            rows.append(row)
            ctx.log(
                f"  [{n}/{len(items)}] {item.id}: rank={rank}"
                + (f" critic_identified={row.get('critic_identified')}" if critic else "")
            )
    finally:
        if critic is not None:
            critic.close()
        if expander is not None:
            expander.close()
        await lit.aclose()

    ranks = [r["rank"] for r in rows]
    metrics: dict[str, Any] = {"recall_at_10": recall_at_k(ranks, K)}
    for field in ("cs_ai", "comp_sci_eng"):
        sub = [r["rank"] for r in rows if r["field"] == field]
        metrics[f"recall_at_10_{field}"] = recall_at_k(sub, K)
    if expander is not None:
        # an item whose expansion failed counts as not found
        metrics["recall_at_10_expanded"] = recall_at_k([r.get("expanded_rank") for r in rows], K)
        metrics["expansion_errors"] = expander.errors
    found = [r for r in ranks if r is not None]
    metrics["mean_rank_when_found"] = round(sum(found) / len(found), 3) if found else None
    metrics["items_with_query_errors"] = sum(1 for r in rows if r["query_errors"])
    metrics["source_errors"] = dict(sum((Counter(r["source_errors"]) for r in rows), Counter()))
    metrics["mean_retrieval_s"] = round(sum(r["retrieval_s"] for r in rows) / len(rows), 1) if rows else None
    if critic is not None:
        # a failed critic call counts as "not identified" (errored rows have both flags False)
        metrics["critic_identified_rate"] = (
            (sum(r["critic_identified"] for r in rows) / len(rows)) if rows else None
        )
        metrics["critic_closest_rate"] = (
            (sum(r["critic_closest_hit"] for r in rows) / len(rows)) if rows else None
        )
        metrics["critic_errors"] = critic.errors
        critic.apply(result)
        if ctx.runtime != "demo" and lit.mode == "replay":
            result.notes.append(OFFLINE_CRITIC_NOTE)
    if expander is not None:
        # the expansion's LLM calls are part of the set's usage (they are not critic calls)
        usage = critic.usage if critic is not None else LedgerUsage()
        usage.calls += expander.usage.calls
        usage.unknown_cost_calls += expander.usage.unknown_cost_calls
        usage.estimated_cost_usd = round(usage.estimated_cost_usd + expander.usage.estimated_cost_usd, 8)
        if expander.usage.cost_usd is not None:
            usage.cost_usd = round((usage.cost_usd or 0.0) + expander.usage.cost_usd, 8)
        usage.apply(result)
    result.items = rows
    result.metrics = metrics
    result.failures = [
        {
            "id": r["id"],
            "what": "source paper not in the top 10",
            "source": r["source"],
            "queries_sent": r["queries_sent"],
            "top3": [w["title"] for w in r["top10"][:3]],
            "query_errors": r["query_errors"],
        }
        for r in rows
        if r["rank"] is None
    ]
    result.config.update(
        {
            "literature": lit.describe(),
            "retrieval": {
                "lookup": "orange_core.explore.pipelines.verify_literature(card)",
                "queries": "orange_core.explore.pipelines.verify_queries(card)",
                "metered_searches": adapters.METERED_SEARCHES,
                "per_query": PER_QUERY,
                "merged_limit": adapters.VERIFY_WORKS,
                "k": K,
            },
            "critic": "skipped: " + critic_skip if critic_skip else "novelty_critic.screen",
            "critic_errors_count_as": "not identified, not among the closest",
            "adapter_fallbacks": list(adapters.uses_fallback),
        }
    )
    result.notes.extend(lit.notes())
    return finish(result, ctx, watch)


# --------------------------------------------------------------------------------------------
# novelty-fresh
# --------------------------------------------------------------------------------------------


def _arxiv_month(work: Work) -> tuple[int, int] | None:
    m = _ARXIV_NEW.match(work.ids.arxiv or "")
    return (2000 + int(m.group(1)), int(m.group(2))) if m else None


async def _openalex_date(lit: EvalLiterature, work: Work) -> date | None:
    ids = work.ids
    if ids.openalex:
        path = ids.openalex
    elif ids.doi:
        path = f"doi:{ids.doi}"
    elif ids.arxiv:
        path = f"doi:10.48550/arxiv.{ids.arxiv}"
    else:
        return None
    try:
        resp = await lit.http.request(
            "openalex", f"https://api.openalex.org/works/{path}", params={"select": "id,publication_date"}
        )
    except Exception:
        return None
    if resp.status != 200:
        return None
    data = resp.json_or_none() or {}
    try:
        return date.fromisoformat(str(data.get("publication_date")))
    except ValueError:
        return None


def _crossref_parts(value: Any) -> tuple[int, ...] | None:
    parts = (value or {}).get("date-parts") if isinstance(value, dict) else None
    if not parts or not isinstance(parts[0], list):
        return None
    head = tuple(p for p in parts[0] if isinstance(p, int))
    return head or None


async def _crossref_dates(lit: EvalLiterature, work: Work) -> tuple[list[tuple[int, ...]], date | None]:
    """``(publication date-parts with at least a month, DOI registration date)`` from the Crossref
    record of the work's DOI (``posted`` for preprints, ``published-online`` / ``-print``,
    ``published``, ``issued``)."""
    doi = work.ids.doi
    if not doi:
        return [], None
    try:
        resp = await lit.http.request("crossref", f"https://api.crossref.org/works/{quote(doi, safe='/')}")
    except Exception:
        return [], None
    if resp.status != 200:
        return [], None
    msg = (resp.json_or_none() or {}).get("message") or {}
    dated = [
        parts
        for key in ("posted", "published-online", "published-print", "published", "issued")
        if (parts := _crossref_parts(msg.get(key))) is not None and len(parts) >= 2
    ]
    created: date | None = None
    stamp = (msg.get("created") or {}).get("date-time") if isinstance(msg.get("created"), dict) else None
    if isinstance(stamp, str):
        try:
            created = datetime.fromisoformat(stamp.replace("Z", "+00:00")).date()
        except ValueError:
            created = None
    return dated, created


def _compare_parts(parts: tuple[int, ...], cutoff: date) -> bool | None:
    """Is a (year, month[, day]) date before the cutoff? ``None`` when the month is the cutoff's and
    there is no day."""
    ym, cut = tuple(parts[:2]), (cutoff.year, cutoff.month)
    if ym != cut:
        return ym < cut
    if len(parts) >= 3:
        return date(*parts[:3]) < cutoff
    return None


async def published_before(lit: EvalLiterature, work: Work, cutoff: date) -> bool | None:
    """``True``/``False`` when the work's first publication is known to be before / not before the
    cutoff; ``None`` when unknown."""
    if work.year is not None and work.year < cutoff.year:
        return True
    if work.year is not None and work.year > cutoff.year:
        return False
    month = _arxiv_month(work)
    if month is not None and month != (cutoff.year, cutoff.month):
        return month < (cutoff.year, cutoff.month)
    found = await _openalex_date(lit, work)
    if found is not None and (found.month, found.day) != (1, 1):
        # (OpenAlex writes YYYY-01-01 when only the year is known, e.g. conference papers: no month)
        if month is not None and (found.year, found.month) > month:
            # OpenAlex gives the journal date of a work that appeared on arXiv earlier
            return month < (cutoff.year, cutoff.month)
        return found < cutoff
    published, created = await _crossref_dates(lit, work)
    if created is not None and created < cutoff:
        return True  # the DOI was registered before the cutoff: the work existed by then
    decisions = [_compare_parts(parts, cutoff) for parts in published]
    if any(d is True for d in decisions):
        return True  # any publication date before the cutoff bounds the first one
    if decisions and all(d is False for d in decisions):
        return False
    return None


class FreshDating:
    """The publication-date cutoff of one novelty-fresh item, memoised per work (the seed filter and
    the cutoff ask about the same works)."""

    def __init__(self, lit: EvalLiterature, item: NoveltyFreshItem) -> None:
        self.lit, self.item = lit, item
        self._memo: dict[str, bool | None] = {}
        self.seeds_offered = 0
        self.seeds_refused = 0

    async def before(self, work: Work) -> bool | None:
        """:func:`published_before` the item's cutoff."""
        if work.key not in self._memo:
            self._memo[work.key] = await published_before(self.lit, work, self.item.published)
        return self._memo[work.key]

    async def may_seed(self, work: Work) -> bool:
        """The citation stage expands only from works known to be published before the cutoff, never
        from the source itself: at the idea's date neither the source nor later work existed, so their
        reference lists and citing works must not shape the pool shown to the critic."""
        self.seeds_offered += 1
        ok = not is_source(work, self.item) and (await self.before(work)) is True
        self.seeds_refused += not ok
        return ok


async def run_fresh(ds: Dataset[NoveltyFreshItem], ctx: RunContext) -> SetResult:
    set_name = "novelty-fresh"
    watch = Stopwatch()
    items = list(ds.limit(ctx.limit).items)
    result = SetResult(set=set_name, version=ds.header.version, n_items=len(items))
    lit = open_literature(
        set_name,
        ctx.literature_mode,
        scratch=ctx.scratch / set_name,
        privacy=ctx.privacy,
        fixtures_dir=ctx.fixtures_dir,
    )
    try:
        critic = Critic(ctx, lit, set_name)
    except RuntimeUnavailable:
        await lit.aclose()
        raise
    rows: list[dict[str, Any]] = []
    try:
        for n, item in enumerate(items, start=1):
            dating = FreshDating(lit, item)
            got = await retrieve(
                lit, item, per_query=FRESH_PER_QUERY, limit=FRESH_POOL, seed_filter=dating.may_seed
            )
            kept: list[Work] = []
            dropped_after = dropped_source = 0
            undated: list[dict[str, Any]] = []
            for w in got["works"]:
                if is_source(w, item):
                    dropped_source += 1
                    continue
                before = await dating.before(w)
                if before is None:
                    undated.append({"key": w.key, "title": w.title, "year": w.year})
                elif before:
                    kept.append(w)
                else:
                    dropped_after += 1
            shown = kept[: adapters.VERIFY_WORKS]
            screen = await critic.screen(item, shown)
            failed = "error" in screen
            # a failed critic call counts as a refutation: the gated rate is an upper bound then
            refuted = failed or bool(screen.get("refuted_by"))
            by_key = {w.key: w for w in shown}
            row = {
                "id": item.id,
                "field": item.field,
                "source": item.source,
                "cutoff": item.published.isoformat(),
                "queries_sent": got["outgoing"],
                "citation_lookups": got["citation_lookups"],
                "citation_seeds_refused": dating.seeds_refused,
                "query_errors": got["errors"],
                "source_errors": got["source_errors"],
                "retrieved": len(got["works"]),
                "shown": len(shown),
                "kept_before_cutoff": len(kept),
                "dropped_after_cutoff": dropped_after,
                "dropped_source": dropped_source,
                "undated_dropped": len(undated),
                "undated_works": undated,
                "screen": screen,
                "critic_failed": failed,
                "refuted": refuted,
                "refuted_by_title": by_key[screen["refuted_by"]].title
                if not failed and screen.get("refuted_by") in by_key
                else None,
            }
            rows.append(row)
            ctx.log(
                f"  [{n}/{len(items)}] {item.id}: shown={len(shown)} undated={len(undated)} "
                f"n_score={screen.get('n_score')} refuted={refuted}"
                f"{' ERROR ' + screen['error'] if failed else ''}"
            )
    finally:
        critic.close()
        await lit.aclose()
    scored = [r for r in rows if not r["critic_failed"]]
    n_scores = [r["screen"]["n_score"] for r in scored]
    candidates = sum(r["kept_before_cutoff"] + r["dropped_after_cutoff"] + r["undated_dropped"] for r in rows)
    undated_total = sum(r["undated_dropped"] for r in rows)
    undated_share = round(undated_total / candidates, 4) if candidates else None
    result.items = rows
    result.metrics = {
        "false_refutation_rate": false_refutation_rate([r["refuted"] for r in rows]),
        "false_refutation_rate_scored": false_refutation_rate([r["refuted"] for r in scored]),
        "mean_n_score": round(sum(n_scores) / len(n_scores), 3) if n_scores else None,
        "critic_errors": critic.errors,
        "works_dropped_after_cutoff": sum(r["dropped_after_cutoff"] for r in rows),
        "works_undated_dropped": undated_total,
        "undated_share": undated_share,
        "source_errors": dict(sum((Counter(r["source_errors"]) for r in rows), Counter())),
    }
    critic.apply(result)
    result.failures = [
        {
            "id": r["id"],
            "what": "new idea judged already refuted",
            "refuted_by": r["screen"].get("refuted_by"),
            "refuted_by_title": r["refuted_by_title"],
            "rationale": r["screen"].get("rationale"),
        }
        for r in rows
        if r["refuted"] and not r["critic_failed"]
    ] + [
        {"id": r["id"], "what": "critic call failed (counted as a refutation)", "error": r["screen"]["error"]}
        for r in rows
        if r["critic_failed"]
    ]
    result.config.update(
        {
            "literature": lit.describe(),
            "retrieval": {
                "lookup": "orange_core.explore.pipelines.verify_literature(card)",
                "queries": "orange_core.explore.pipelines.verify_queries(card)",
                "metered_searches": adapters.METERED_SEARCHES,
                "per_query": FRESH_PER_QUERY,
                "pool": FRESH_POOL,
                "shown": adapters.VERIFY_WORKS,
                "cutoff": "strictly before the item's 'published' date",
                "citation_seeds": "only works known to be published before the cutoff, never the source",
                "dating": "year, arXiv id month, OpenAlex publication_date, Crossref posted/published "
                "dates and DOI registration date",
                "max_undated_share": MAX_UNDATED_SHARE,
            },
            "adapter_fallbacks": list(adapters.uses_fallback),
        }
    )
    if ctx.runtime != "demo" and lit.mode == "replay":
        result.notes.append(OFFLINE_CRITIC_NOTE)
    result.notes.extend(lit.notes())
    result = finish(result, ctx, watch)
    if result.status == "ok" and undated_share is not None and undated_share > MAX_UNDATED_SHARE:
        result.status = "error"
        result.reason = (
            f"the publication-date cutoff could not date {undated_total} of {candidates} retrieved works "
            f"({undated_share:.0%} > {MAX_UNDATED_SHARE:.0%}): dropping them hides earlier work, so the "
            "false-refutation rate would be optimistic"
        )
    return result
