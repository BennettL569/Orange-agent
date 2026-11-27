---
name: novelty-check
description: >-
  Decide whether a research idea is new by searching the literature systematically and arguing
  from works that were actually retrieved (DOI / arXiv / OpenAlex / DBLP keys from real lookups,
  never from memory). Use before scoring novelty (N) or when a point might be scooped.
  系统检索文献并判断研究想法是否新颖；论证只能引用真实检索到的文献（DOI、arXiv、OpenAlex、DBLP
  标识），绝不凭记忆引用。用于新颖性（N）评分之前，或怀疑研究点已被抢先发表时。
metadata:
  orange:
    stage: verify
    min-version: "0.1.0"
    version: "1"
---

# Novelty check

A novelty claim is a claim about the literature, so it needs the same evidence as any other
claim: concrete works, found by searches that someone else could repeat. This skill describes how
to collect that evidence and how to turn it into a verdict.

## Ground rules

1. **Cite only what a tool returned in this session.** Every work you mention must carry a canonical
   key that came from a literature lookup: `doi:…`, `arxiv:…`, `openalex:W…` or `dblp:…`. If you
   remember a paper but cannot find it with the tools, you may search for it by title; if it still
   does not turn up, do not cite it.
2. **Absence of evidence is reported as such.** "No close work found in sources X, Y, Z with these
   queries" is a valid result. "This is novel" without the search log is not.
3. **A single concrete prior work is enough to deny novelty** on the dimension it covers. Name it
   and quote the sentence or result that overlaps.
4. **Record every query.** The query log is part of the output; reviewers of the point will rerun it.

## Procedure

1. **Decompose the idea** into four dimensions and write one sentence for each:
   - *problem* — what question is answered, for whom;
   - *method* — the technique or design that is proposed;
   - *data* — datasets, benchmarks, simulations or experimental setups;
   - *finding* — the expected result or claim.
2. **Write queries per dimension.** For each dimension draft at least three phrasings: the author's
   own words, the standard field terminology, and a broader or adjacent formulation. Add a
   cross-language phrasing when the field publishes in more than one language (for example a Chinese
   query for work that appears in Chinese journals). Combine dimensions pairwise for the most
   specific queries (problem + method, method + data).
3. **Search at least three independent sources** (for example OpenAlex, Crossref, arXiv, DBLP,
   OpenReview). Include the last 12–18 months explicitly: sort or filter by date, because recent
   preprints are where collisions usually hide.
4. **Screen** titles and abstracts. Keep candidates that match two or more dimensions. Read the
   abstract and, when available, the introduction or contribution list of each kept candidate.
5. **Build the difference table** for the closest 3–7 works: one row per work, one column per
   dimension, each cell saying "same", "different: …" or "unclear". Mark which works were verified
   (metadata resolved through a lookup) and which are only search hits.
6. **Check citations of the closest work** (forward citations) when the tools allow it: follow-up
   papers often contain the idea you are about to claim.
7. **Decide** using the anchors below and state what would change the verdict.

## Verdict anchors (novelty score N, 0–5)

| N | Meaning | Evidence required |
|---|---|---|
| 0 | Denied: a specific work already does this | the work's key and the overlapping passage |
| 1 | Trivial variant of a known approach | the work it varies and what the variation is |
| 2 | Incremental: differs only on a minor dimension | the closest work and the minor difference |
| 3 | Clear difference on at least one major dimension | difference table showing it |
| 4 | Nothing close after ≥ 3 sources and several reformulations | the full query log |
| 5 | Opens a new direction | strong argument plus the query log; use rarely |

Scores of 4 and 5 are statements about your search, so they are only as strong as the query log.

## Output

- Verdict: N score, one-sentence justification.
- Difference table (closest works, verified keys only).
- Query log: source, query string, date filter, number of hits screened.
- Risks: collisions that could appear soon (active groups, very recent preprints, workshops).
- If evidence is insufficient, say which search would settle it instead of guessing.

## Common mistakes

- Treating a different dataset as novelty on its own when the method transfers trivially.
- Searching only with the author's wording; the same idea often has another name in a neighbouring field.
- Ignoring negative results and workshop papers.
- Inventing plausible-looking citations. If you notice a reference you cannot trace to a tool
  result, remove it and say so.
