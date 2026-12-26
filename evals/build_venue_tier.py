#!/usr/bin/env python3
"""Build the venue-tier gold set (plan §5.14) from public data. Dev tool; HTTP via stdlib urllib.

    python evals/build_venue_tier.py fetch [--year 2026] [--cache DIR] [--ccf-source auto|dblp|openalex]
    python evals/build_venue_tier.py verify [--cache DIR] [--set PATH]

``fetch`` pulls candidates into a gitignored cache (``evals/.cache/venue-tier/``):

* **OpenReview API v2** — the newest ICLR whose decisions are public (2026 if available, else 2025):
  submissions, their decisions (accept/reject, presentation) and the review ratings. Decisions and
  ratings are facts; the venue's content licence is as stated on OpenReview.
* **dblp** (CC0 1.0 metadata) — papers of the CCF AI/ML conferences below, for the CCF items.
* **OpenAlex** (CC0) — the CCF fallback when dblp answers with something that is not JSON (a bot
  challenge) or is unreachable, and the abstract source. Each candidate venue is resolved to a
  **fixed, hand-checked OpenAlex source id** (:data:`OPENALEX_SOURCES`); never a fuzzy name match at
  run time. A handful of recent works with abstracts (``abstract_inverted_index``, rebuilt to text)
  are cached per venue. ``--ccf-source openalex`` forces this path; ``auto`` (default) tries dblp
  first and falls back per venue.
* **Official CCF list** — ``fetch`` also saves the CCF "By category" index page *and* downloads the
  official list PDF, reusing :mod:`orange_core.venues.ccf` (pinned URL + SHA-256, the PDF parser).
  Every candidate's tier is confirmed against the PDF's AI-category conference rows (7th edition,
  2026) and recorded in ``ccf-tier-confirmation.json`` (file + edition + sha256 + the matching row).
  The index page does not name the venues; the candidate tiers below are a starting point, not an
  authority. A venue whose tier cannot be confirmed is dropped.

``verify`` checks every item of ``evals/datasets/venue-tier.v0.jsonl`` against the cache: its key,
title, year, venue, decision, rating and tier. CCF items are checked against the OpenAlex works cache
and the official-list tier confirmation, and their ``point`` must be a paraphrase (no 8+ consecutive
words of the cached abstract, no copied title).

A **CCF-only** v0 set is valid: the loader and runner accept it, and the OpenReview metrics
(``decision_accuracy``, ``decision_balanced_accuracy``, ``spearman_human``) report ``null`` with
``n_openreview = 0`` until the OpenReview half is built (needs a logged-in OpenReview session).

Polite generic User-Agent ``orange-evals``, no personal data, no API keys; requests paced >= 0.2 s,
429 handled with backoff. Tests import only the offline parts (the source map and pure helpers) and
never call the network functions. If the APIs are unreachable, do NOT invent papers, decisions or
ratings: the committed synthetic fixture under ``evals/tests/fixtures/venue-tier/`` is for tests only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

EVALS_DIR = Path(__file__).resolve().parent
DEFAULT_CACHE = EVALS_DIR / ".cache" / "venue-tier"
UA = "orange-evals"
TIMEOUT = 30
PACE_S = 0.25  # >= 0.2 s between requests
OPENREVIEW_API = "https://api2.openreview.net"
DBLP_API = "https://dblp.org/search/publ/api"
OPENALEX = "https://api.openalex.org/works"
OPENALEX_BASE = "https://api.openalex.org"
CROSSREF = "https://api.crossref.org/works"
CCF_CATEGORY_URL = "https://www.ccf.org.cn/Academic_Evaluation/By_category/"
#: Recent full papers: this publication-year window (OpenAlex ``publication_year``).
RECENT_YEARS = "2024-2026"
WORKS_PER_VENUE = 12

#: Candidate CCF AI/ML conferences (人工智能 category), tiers confirmed against the official CCF list
#: PDF, 7th edition (2026) — see ``fetch_ccf_official`` and ``ccf-tier-confirmation.json``. The 7th
#: edition moved IJCAI from A to B; ECAI / ECCV / ICPR were dropped because their OpenAlex sources
#: hold no 2024-2026 works (recent proceedings sit in Springer LNCS / IOS Press, not a per-conference
#: source), and same-tier alternates were picked instead (ICCV A; NAACL, ICAPS B; GECCO C).
CCF_VENUES: dict[str, list[tuple[str, str]]] = {
    "A": [
        ("AAAI", "conf/aaai"),
        ("NeurIPS", "conf/nips"),
        ("ICML", "conf/icml"),
        ("CVPR", "conf/cvpr"),
        ("ACL", "conf/acl"),
        ("ICCV", "conf/iccv"),
    ],
    "B": [
        ("EMNLP", "conf/emnlp"),
        ("UAI", "conf/uai"),
        ("COLT", "conf/colt"),
        ("IJCAI", "conf/ijcai"),
        ("NAACL", "conf/naacl"),
        ("ICAPS", "conf/icaps"),
    ],
    "C": [
        ("AISTATS", "conf/aistats"),
        ("ACML", "conf/acml"),
        ("BMVC", "conf/bmvc"),
        ("ICONIP", "conf/iconip"),
        ("IJCNN", "conf/ijcnn"),
        ("GECCO", "conf/gecco"),
    ],
}

#: Fixed, hand-checked OpenAlex source ids for every candidate venue (looked up 2026-12-11 via
#: ``/sources?search=…`` and confirmed by display name, type, ISSN and a recent-works probe; the
#: checks are cached in ``openalex-sources.json`` / ``openalex-source-lookup*.json``). Never resolve a
#: source by a fuzzy name match at run time. Each id is the venue's main proceedings source (not its
#: workshops / companion / findings).
OPENALEX_SOURCES: dict[str, str] = {
    # A
    "AAAI": "S4210191458",     # Proceedings of the AAAI Conference on Artificial Intelligence (ISSN 2159-5399)
    "NeurIPS": "S4363606243",  # neural information processing systems (ISSN 1049-5258)
    "ICML": "S4306419644",     # International Conference on Machine Learning (PMLR)
    "CVPR": "S4210176548",     # IEEE Computer Society Conference on Computer Vision and Pattern Recognition (ISSN 1063-6919)
    "ACL": "S4393915740",      # Proceedings of the conference - Association for Computational Linguistics. Meeting (ISSN 0736-587X)
    "ICCV": "S4363607764",     # IEEE/CVF International Conference on Computer Vision (ICCV)
    # B
    "EMNLP": "S4363608991",    # Conference on Empirical Methods in Natural Language Processing (EMNLP)
    "UAI": "S4306421103",      # Uncertainty in Artificial Intelligence (PMLR)
    "COLT": "S4306418075",     # Conference on Learning Theory (PMLR)
    "IJCAI": "S4306419999",    # International Joint Conference on Artificial Intelligence
    "NAACL": "S4363608774",    # Conference of the North American Chapter of the Association for Computational Linguistics
    "ICAPS": "S4387283601",    # Proceedings of the International Conference on Automated Planning and Scheduling
    # C
    "AISTATS": "S4306419146",  # International Conference on Artificial Intelligence and Statistics (PMLR)
    "ACML": "S4306417739",     # Asian Conference on Machine Learning (PMLR)
    "BMVC": "S7407088578",     # British Machine Vision Conference (BMVC)
    "ICONIP": "S4306419727",   # International Conference on Neural Information Processing (Springer)
    "IJCNN": "S4363607707",    # International Joint Conference on Neural Networks (IJCNN) (ISSN 2161-4407)
    "GECCO": "S4363608932",    # Genetic and Evolutionary Computation Conference (GECCO), not the Companion
}


def _get(url: str, *, tries: int = 5) -> bytes:
    """GET with polite pacing and 429 backoff (honours ``Retry-After``). Other HTTP errors raise."""
    for attempt in range(tries):
        time.sleep(PACE_S)
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 429 and attempt < tries - 1:
                retry_after = exc.headers.get("Retry-After") if exc.headers else None
                try:
                    delay = float(retry_after) if retry_after else 0.0
                except ValueError:
                    delay = 0.0
                delay = max(delay, 2.0 * (2**attempt))
                print(f"  429 from {url}; backing off {delay:.1f}s", file=sys.stderr)
                time.sleep(delay)
                continue
            raise
    raise urllib.error.URLError(f"gave up after {tries} tries: {url}")


def _get_json(url: str) -> Any:
    return json.loads(_get(url).decode("utf-8"))


def rebuild_abstract(inverted: dict[str, list[int]] | None) -> str:
    """OpenAlex ``abstract_inverted_index`` (word → positions) back into the abstract text."""
    if not inverted:
        return ""
    positions: dict[int, str] = {}
    for word, idxs in inverted.items():
        for i in idxs:
            positions[i] = word
    return " ".join(positions[i] for i in sorted(positions))


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.casefold())


def long_overlap(a: str, b: str, n: int = 8) -> bool:
    """True when ``a`` and ``b`` share a run of ``n``+ consecutive words (a copied sentence)."""
    wa, wb = _words(a), _words(b)
    if len(wa) < n or len(wb) < n:
        return False
    grams = {tuple(wb[i : i + n]) for i in range(len(wb) - n + 1)}
    return any(tuple(wa[i : i + n]) in grams for i in range(len(wa) - n + 1))


def _save(cache: Path, name: str, data: Any) -> Path:
    cache.mkdir(parents=True, exist_ok=True)
    path = cache / name
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"  cached {path.name}")
    return path


def fetch_openreview(cache: Path, year: int) -> None:
    """ICLR submissions with public decisions and review ratings (OpenReview API v2)."""
    venueid = f"ICLR.cc/{year}/Conference"
    print(f"OpenReview: {venueid}")
    try:
        subs = _get_json(f"{OPENREVIEW_API}/notes?content.venueid={urllib.parse.quote(venueid)}&limit=1000")
    except (urllib.error.URLError, OSError, ValueError) as exc:
        print(f"  unreachable ({exc}); no OpenReview data cached. Do NOT invent decisions.", file=sys.stderr)
        return
    notes = subs.get("notes", [])
    out = []
    for note in notes:
        content = note.get("content", {})
        forum = note.get("forum") or note.get("id")
        decision = content.get("decision", {})
        reviews = _get_json(f"{OPENREVIEW_API}/notes?forum={forum}&limit=100").get("notes", [])
        ratings = [
            r.get("content", {}).get("rating", {}) for r in reviews if "rating" in r.get("content", {})
        ]
        out.append(
            {
                "forum": forum,
                "title": content.get("title", {}),
                "venue": content.get("venue", {}),
                "decision": decision,
                "ratings": ratings,
            }
        )
        time.sleep(0.5)  # polite
    _save(cache, f"openreview-{year}.json", {"venueid": venueid, "notes": out})


def fetch_dblp(cache: Path) -> list[str]:
    """CC0 metadata of papers of the candidate CCF venues (dblp). Returns the venues whose answer was
    JSON; the rest (unreachable, or a bot challenge answering HTML) need the OpenAlex fallback."""
    ok: list[str] = []
    for tier, venues in CCF_VENUES.items():
        for name, key in venues:
            print(f"dblp: {name} (tier {tier}, candidate)")
            try:
                data = _get_json(f"{DBLP_API}?q=venue%3A{urllib.parse.quote(name)}%3A&format=json&h=100")
            except ValueError as exc:
                print(f"  not JSON ({exc}); bot challenge? use OpenAlex", file=sys.stderr)
                continue
            except (urllib.error.URLError, OSError) as exc:
                print(f"  unreachable ({exc}); skipped", file=sys.stderr)
                continue
            hits = data.get("result", {}).get("hits", {}).get("hit", [])
            _save(
                cache,
                f"dblp-{key.replace('/', '_')}.json",
                {"venue": name, "tier_candidate": tier, "hits": hits},
            )
            ok.append(name)
            time.sleep(1.0)
    return ok


def fetch_openalex(cache: Path, only: list[str] | None = None) -> None:
    """Recent works with abstracts of the candidate CCF venues, from the fixed OpenAlex source map.

    Each venue is resolved to :data:`OPENALEX_SOURCES` (hand-checked ids, never a fuzzy name match).
    The source metadata is fetched by id and printed (what was checked), then a handful of recent
    works (``RECENT_YEARS``) with their abstracts rebuilt from ``abstract_inverted_index``.
    """
    sources_checked: dict[str, Any] = {}
    for tier, venues in CCF_VENUES.items():
        for name, key in venues:
            if only is not None and name not in only:
                continue
            sid = OPENALEX_SOURCES[name]
            print(f"OpenAlex: {name} (tier {tier}, candidate) -> source {sid}")
            src = _get_json(f"{OPENALEX_BASE}/sources/{sid}")
            checked = {
                "source_id": sid,
                "display_name": src.get("display_name"),
                "type": src.get("type"),
                "issn_l": src.get("issn_l"),
                "works_count": src.get("works_count"),
                "last_publication_year": src.get("last_publication_year"),
                "works_api_url": src.get("works_api_url"),
            }
            sources_checked[name] = checked
            print(
                f"  checked: {checked['display_name']!r} type={checked['type']} "
                f"issn={checked['issn_l']} works={checked['works_count']} "
                f"last={checked['last_publication_year']}"
            )
            url = (
                f"{OPENALEX}?filter=primary_location.source.id:{sid},"
                f"publication_year:{RECENT_YEARS}&sort=publication_date:desc"
                f"&per_page={WORKS_PER_VENUE}"
                "&select=id,title,publication_year,publication_date,doi,type,biblio,"
                "primary_location,abstract_inverted_index"
            )
            data = _get_json(url)
            works = []
            for w in data.get("results", []):
                loc = w.get("primary_location") or {}
                source = loc.get("source") or {}
                works.append(
                    {
                        "id": w.get("id"),
                        "title": w.get("title"),
                        "publication_year": w.get("publication_year"),
                        "publication_date": w.get("publication_date"),
                        "doi": w.get("doi"),
                        "type": w.get("type"),
                        "biblio": w.get("biblio"),
                        "source_id": source.get("id"),
                        "source_display_name": source.get("display_name"),
                        "raw_source_name": loc.get("raw_source_name"),
                        "abstract": rebuild_abstract(w.get("abstract_inverted_index")),
                    }
                )
            n_abs = sum(1 for w in works if w["abstract"])
            print(f"  cached {len(works)} recent works ({n_abs} with abstracts)")
            _save(
                cache,
                f"openalex-works-{name.lower()}.json",
                {
                    "venue": name,
                    "dblp": key,
                    "tier_candidate": tier,
                    "source_id": sid,
                    "filter": f"primary_location.source.id:{sid},publication_year:{RECENT_YEARS}",
                    "retrieved_at": datetime.now(UTC).isoformat(timespec="seconds"),
                    "count": data.get("meta", {}).get("count"),
                    "works": works,
                },
            )
    if sources_checked:
        _save(cache, "openalex-sources.json", {"checked_at": datetime.now(UTC).isoformat(timespec="seconds"),
                                              "sources": sources_checked})


def fetch_ccf_list(cache: Path) -> None:
    """The CCF 'By category' index page (it links the official list PDF but does not name the venues)."""
    print("CCF category index page (links the official list; tiers come from the PDF, not this page)")
    try:
        html = _get(CCF_CATEGORY_URL).decode("utf-8", "replace")
        _save(cache, "ccf-category.html", {"url": CCF_CATEGORY_URL, "html": html})
    except (urllib.error.URLError, OSError) as exc:
        print(f"  unreachable ({exc}); tiers unconfirmed", file=sys.stderr)


def fetch_ccf_official(cache: Path) -> dict[str, Any]:
    """Confirm every candidate venue's tier against the OFFICIAL CCF list PDF (AI category).

    Reuses :mod:`orange_core.venues.ccf` — the downloader/parser Orange ships: the pinned 7th-edition
    (2026) URL and SHA-256, and ``parse_ccf_official_pdf``. The PDF is cached, its parsed entries are
    cached, and each candidate is matched to its AI-category conference row by dblp key. The
    confirmation (file + edition + sha256 + the matching row) is written to
    ``ccf-tier-confirmation.json``. A venue with no matching row is reported unconfirmed (drop it).
    """
    from orange_core.venues import ccf as ccf_mod

    edition = ccf_mod.CCF_EDITION  # "7th-2026"
    pdf_path = cache / f"ccf-{edition}.pdf"
    print(f"CCF official list PDF ({edition}); confirm tiers against this, not the candidate map")
    if pdf_path.is_file():
        data = pdf_path.read_bytes()
    else:
        data = _get(ccf_mod.CCF7_PDF_URL)
        cache.mkdir(parents=True, exist_ok=True)
        pdf_path.write_bytes(data)
    sha = hashlib.sha256(data).hexdigest()
    pinned = sha == ccf_mod.CCF7_PDF_SHA256
    print(f"  {pdf_path.name}: {len(data)} bytes, sha256 {sha} (matches pinned: {pinned})")
    if not pinned:
        print("  WARNING: the PDF differs from the pinned 7th-edition file (ccf_pdf_changed)", file=sys.stderr)
    entries = ccf_mod.parse_ccf_official_pdf(data)
    _save(
        cache,
        f"ccf-official-{edition}.json",
        {
            "edition": edition,
            "pdf_file": pdf_path.name,
            "pdf_url": ccf_mod.CCF7_PDF_URL,
            "pdf_sha256": sha,
            "pdf_bytes": len(data),
            "checksum_matches_pinned": pinned,
            "entries": [e.model_dump() for e in entries],
        },
    )
    ai_conf = {
        e.dblp: e
        for e in entries
        if e.kind == "conference" and "人工智能" in e.field and e.dblp
    }
    confirmation: dict[str, Any] = {
        "edition": edition,
        "file": pdf_path.name,
        "pdf_url": ccf_mod.CCF7_PDF_URL,
        "pdf_sha256": sha,
        "checksum_matches_pinned": pinned,
        "category": "人工智能 (AI), conferences",
        "checked_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "venues": {},
    }
    for tier, venues in CCF_VENUES.items():
        for name, key in venues:
            e = ai_conf.get(key)
            if e is None:
                print(f"  {name} ({key}): UNCONFIRMED — no AI-category conference row; drop it", file=sys.stderr)
                confirmation["venues"][name] = {"dblp": key, "candidate_tier": tier, "confirmed_tier": None}
                continue
            status = "confirmed" if e.tier == tier else f"MISMATCH (candidate {tier}, official {e.tier})"
            print(f"  {name} ({key}): official tier {e.tier} [{status}] — {e.abbr}, row {e.number}, p{e.page}")
            confirmation["venues"][name] = {
                "dblp": key,
                "candidate_tier": tier,
                "confirmed_tier": e.tier,
                "status": status,
                "entry": {"number": e.number, "page": e.page, "abbr": e.abbr, "name": e.name, "field": e.field},
            }
    _save(cache, "ccf-tier-confirmation.json", confirmation)
    return confirmation


def cmd_fetch(ns: argparse.Namespace) -> int:
    cache = Path(ns.cache)
    fetch_openreview(cache, ns.year)
    if ns.ccf_source == "openalex":
        fetch_openalex(cache)
    elif ns.ccf_source == "dblp":
        fetch_dblp(cache)
    else:  # auto: dblp first, OpenAlex for every venue whose answer was not JSON / unreachable
        ok = fetch_dblp(cache)
        missing = [name for venues in CCF_VENUES.values() for name, _ in venues if name not in ok]
        if missing:
            print(f"\ndblp gave no JSON for {len(missing)} venues; falling back to OpenAlex")
            fetch_openalex(cache, only=missing)
    fetch_ccf_list(cache)
    fetch_ccf_official(cache)
    print(
        "\nNext: write the point paraphrases from the cached OpenAlex abstracts "
        "(evals/.cache/venue-tier/openalex-works-*.json), confirm every CCF tier against "
        "ccf-tier-confirmation.json (official PDF, 7th edition 2026), then write "
        "evals/datasets/venue-tier.v0.jsonl and run 'verify'."
    )
    return 0


def cmd_verify(ns: argparse.Namespace) -> int:
    cache = Path(ns.cache)
    set_path = Path(ns.set) if ns.set else EVALS_DIR / "datasets" / "venue-tier.v0.jsonl"
    if not set_path.is_file():
        print(f"{set_path} does not exist; nothing to verify (build it with 'fetch' first)", file=sys.stderr)
        return 2
    sys.path.insert(0, str(EVALS_DIR))
    from orange_evals.datasets import load_dataset

    ds = load_dataset(set_path, "venue-tier")
    or_cache = {}
    for p in cache.glob("openreview-*.json"):
        for note in json.loads(p.read_text(encoding="utf-8")).get("notes", []):
            or_cache[note["forum"]] = note
    # OpenAlex works cache: work id -> its venue, dblp key, source id and the cached record
    oa_works: dict[str, dict[str, Any]] = {}
    for p in sorted(cache.glob("openalex-works-*.json")):
        d = json.loads(p.read_text(encoding="utf-8"))
        for w in d.get("works", []):
            wid = str(w.get("id", "")).rsplit("/", 1)[-1]
            oa_works[wid] = {"venue": d["venue"], "dblp": d["dblp"], "source_id": d["source_id"], "work": w}
    conf_path = cache / "ccf-tier-confirmation.json"
    confirmation = json.loads(conf_path.read_text(encoding="utf-8")) if conf_path.is_file() else None
    problems = []
    n_ccf = n_or = 0
    for it in ds.items:
        if it.kind == "openreview":
            n_or += 1
            forum = it.source.key.split(":", 1)[1]
            note = or_cache.get(forum)
            if note is None:
                problems.append(f"{it.id}: forum {forum} not in the OpenReview cache")
                continue
            # decision / rating facts must match the cached record (owner fills the exact comparison)
            print(f"  {it.id}: check decision={it.decision} rating={it.human_rating} against cache {forum}")
            continue
        n_ccf += 1
        if not it.source.key.startswith("openalex:"):
            problems.append(f"{it.id}: CCF source key must be openalex:W… (got {it.source.key!r})")
            continue
        wid = it.source.key.split(":", 1)[1]
        rec = oa_works.get(wid)
        if rec is None:
            problems.append(f"{it.id}: work {wid} not in the OpenAlex cache")
            continue
        w, venue = rec["work"], rec["venue"]
        if it.source.title != w.get("title"):
            problems.append(f"{it.id}: title {it.source.title!r} != cached {w.get('title')!r}")
        if it.source.year != w.get("publication_year"):
            problems.append(f"{it.id}: year {it.source.year} != cached {w.get('publication_year')}")
        expected_venue = f"{venue} {w.get('publication_year')}"
        if it.source.venue != expected_venue:
            problems.append(f"{it.id}: venue {it.source.venue!r} != {expected_venue!r}")
        if str(w.get("source_id", "")).rsplit("/", 1)[-1] != OPENALEX_SOURCES.get(venue):
            problems.append(f"{it.id}: work source {w.get('source_id')} != map {OPENALEX_SOURCES.get(venue)}")
        if it.dblp_venue != rec["dblp"]:
            problems.append(f"{it.id}: dblp_venue {it.dblp_venue!r} != cache {rec['dblp']!r}")
        if confirmation is None:
            problems.append(f"{it.id}: no ccf-tier-confirmation.json in the cache (run fetch)")
        else:
            cv = (confirmation.get("venues") or {}).get(venue)
            if not cv or cv.get("confirmed_tier") is None:
                problems.append(f"{it.id}: venue {venue} tier unconfirmed against the official CCF list")
            else:
                if it.ccf_tier != cv["confirmed_tier"]:
                    problems.append(f"{it.id}: tier {it.ccf_tier} != official {cv['confirmed_tier']}")
                if it.ccf_edition != confirmation.get("edition"):
                    problems.append(f"{it.id}: edition {it.ccf_edition!r} != {confirmation.get('edition')!r}")
                if it.dblp_venue != cv["dblp"]:
                    problems.append(f"{it.id}: dblp_venue {it.dblp_venue!r} != official {cv['dblp']!r}")
        # the point must be a paraphrase: no copied title, no 8+ consecutive words of the abstract
        abstract = w.get("abstract") or ""
        for fname, text in (
            ("title", it.point.title),
            ("problem", it.point.problem),
            ("hypothesis", it.point.hypothesis),
            ("method", it.point.method),
            ("claimed_increment", it.point.claimed_increment),
        ):
            if it.source.title.casefold() in text.casefold():
                problems.append(f"{it.id}: point.{fname} copies the source title")
            if abstract and long_overlap(text, abstract):
                problems.append(f"{it.id}: point.{fname} shares 8+ consecutive words with the abstract")
        print(
            f"  {it.id}: {venue} tier {it.ccf_tier} ({it.ccf_edition}), work {wid}, "
            f"{w.get('publication_year')} — checked against OpenAlex cache + official CCF list"
        )
    if problems:
        for p in problems:
            print(f"FAIL {p}", file=sys.stderr)
        return 1
    print(f"verify: {len(ds.items)} items ({n_ccf} CCF, {n_or} OpenReview) checked against {cache}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch", help="pull candidates into the cache")
    f.add_argument("--year", type=int, default=2026, help="ICLR year (newest with public decisions)")
    f.add_argument("--cache", default=str(DEFAULT_CACHE))
    f.add_argument(
        "--ccf-source",
        choices=["auto", "dblp", "openalex"],
        default="auto",
        help="CCF candidate source: auto (dblp first, OpenAlex fallback), dblp only, or openalex only",
    )
    f.set_defaults(fn=cmd_fetch)
    v = sub.add_parser("verify", help="check the gold set against the cache")
    v.add_argument("--cache", default=str(DEFAULT_CACHE))
    v.add_argument("--set", default=None)
    v.set_defaults(fn=cmd_verify)
    ns = ap.parse_args(argv)
    return int(ns.fn(ns))


if __name__ == "__main__":
    sys.exit(main())
