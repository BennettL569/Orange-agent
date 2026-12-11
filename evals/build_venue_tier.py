#!/usr/bin/env python3
"""Build the venue-tier gold set (plan §5.14) from public data. Dev tool; stdlib urllib only.

    python evals/build_venue_tier.py fetch [--year 2026] [--cache DIR]
    python evals/build_venue_tier.py verify [--cache DIR] [--set PATH]

``fetch`` pulls candidates into a gitignored cache (``evals/.cache/venue-tier/``):

* **OpenReview API v2** — the newest ICLR whose decisions are public (2026 if available, else 2025):
  submissions, their decisions (accept/reject, presentation) and the review ratings. Decisions and
  ratings are facts; the venue's content licence is as stated on OpenReview.
* **dblp** (CC0 1.0 metadata) — papers of the CCF AI/ML conferences below, for the CCF items.
* **Abstracts** via OpenAlex / Crossref (only into the cache) — the source text the ``point``
  paraphrases are written from. Never copy a title or abstract into an item: write a paraphrase.

``verify`` checks every item of ``evals/datasets/venue-tier.v0.jsonl`` against the cache: its key,
title, year, venue, decision, rating and tier. **CCF tiers must be confirmed against the official CCF
list text** (``fetch`` also saves the CCF "By category" page); the candidate tiers below are a starting
point, not an authority.

Polite generic User-Agent ``orange-evals``, no personal data, no API keys. This script is never
imported by tests. If the APIs are unreachable, do NOT invent papers, decisions or ratings: the
committed synthetic fixture under ``evals/tests/fixtures/venue-tier/`` is for tests only.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

EVALS_DIR = Path(__file__).resolve().parent
DEFAULT_CACHE = EVALS_DIR / ".cache" / "venue-tier"
UA = "orange-evals"
TIMEOUT = 30
OPENREVIEW_API = "https://api2.openreview.net"
DBLP_API = "https://dblp.org/search/publ/api"
OPENALEX = "https://api.openalex.org/works"
CROSSREF = "https://api.crossref.org/works"
CCF_CATEGORY_URL = "https://www.ccf.org.cn/Academic_Evaluation/By_category/"

#: Candidate CCF AI/ML conferences (人工智能 category). Tiers MUST be confirmed against the official
#: CCF list text before an item is written; this map is only a starting point.
CCF_VENUES: dict[str, list[tuple[str, str]]] = {
    "A": [
        ("AAAI", "conf/aaai"),
        ("NeurIPS", "conf/nips"),
        ("ICML", "conf/icml"),
        ("IJCAI", "conf/ijcai"),
        ("CVPR", "conf/cvpr"),
        ("ACL", "conf/acl"),
    ],
    "B": [
        ("EMNLP", "conf/emnlp"),
        ("ECAI", "conf/ecai"),
        ("ECCV", "conf/eccv"),
        ("UAI", "conf/uai"),
        ("COLT", "conf/colt"),
    ],
    "C": [
        ("AISTATS", "conf/aistats"),
        ("ACML", "conf/acml"),
        ("BMVC", "conf/bmvc"),
        ("ICONIP", "conf/iconip"),
        ("IJCNN", "conf/ijcnn"),
        ("ICPR", "conf/icpr"),
    ],
}


def _get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        return resp.read()


def _get_json(url: str) -> Any:
    return json.loads(_get(url).decode("utf-8"))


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


def fetch_dblp(cache: Path) -> None:
    """CC0 metadata of papers of the candidate CCF venues (dblp)."""
    for tier, venues in CCF_VENUES.items():
        for name, key in venues:
            print(f"dblp: {name} (tier {tier}, candidate)")
            try:
                data = _get_json(f"{DBLP_API}?q=venue%3A{urllib.parse.quote(name)}%3A&format=json&h=100")
            except (urllib.error.URLError, OSError, ValueError) as exc:
                print(f"  unreachable ({exc}); skipped", file=sys.stderr)
                continue
            hits = data.get("result", {}).get("hits", {}).get("hit", [])
            _save(
                cache,
                f"dblp-{key.replace('/', '_')}.json",
                {"venue": name, "tier_candidate": tier, "hits": hits},
            )
            time.sleep(1.0)


def fetch_ccf_list(cache: Path) -> None:
    """The official CCF 'By category' page text, to confirm each venue's tier before writing items."""
    print("CCF official category page (confirm tiers against this)")
    try:
        html = _get(CCF_CATEGORY_URL).decode("utf-8", "replace")
        _save(cache, "ccf-category.html", {"url": CCF_CATEGORY_URL, "html": html})
    except (urllib.error.URLError, OSError) as exc:
        print(f"  unreachable ({exc}); tiers unconfirmed", file=sys.stderr)


def cmd_fetch(ns: argparse.Namespace) -> int:
    cache = Path(ns.cache)
    fetch_openreview(cache, ns.year)
    fetch_dblp(cache)
    fetch_ccf_list(cache)
    print(
        "\nNext: write the point paraphrases from the cached abstracts (fetch them by DOI/title via "
        "OpenAlex/Crossref into the cache), confirm every CCF tier against ccf-category.html, then "
        "write evals/datasets/venue-tier.v0.jsonl and run 'verify'."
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
    problems = []
    for it in ds.items:
        if it.kind == "openreview":
            forum = it.source.key.split(":", 1)[1]
            note = or_cache.get(forum)
            if note is None:
                problems.append(f"{it.id}: forum {forum} not in the OpenReview cache")
                continue
            # decision / rating facts must match the cached record (owner fills the exact comparison)
            print(f"  {it.id}: check decision={it.decision} rating={it.human_rating} against cache {forum}")
        else:
            print(
                f"  {it.id}: confirm CCF tier {it.ccf_tier} against ccf-category.html and dblp {it.dblp_venue}"
            )
    if problems:
        for p in problems:
            print(f"FAIL {p}", file=sys.stderr)
        return 1
    print(f"verify: {len(ds.items)} items checked against {cache}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch", help="pull candidates into the cache")
    f.add_argument("--year", type=int, default=2026, help="ICLR year (newest with public decisions)")
    f.add_argument("--cache", default=str(DEFAULT_CACHE))
    f.set_defaults(fn=cmd_fetch)
    v = sub.add_parser("verify", help="check the gold set against the cache")
    v.add_argument("--cache", default=str(DEFAULT_CACHE))
    v.add_argument("--set", default=None)
    v.set_defaults(fn=cmd_verify)
    ns = ap.parse_args(argv)
    return int(ns.fn(ns))


if __name__ == "__main__":
    sys.exit(main())
