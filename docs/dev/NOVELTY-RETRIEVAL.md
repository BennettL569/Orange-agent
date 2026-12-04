# Novelty-prior retrieval: diagnosis, changes and measurements (M0 P0-1 item 1)

Status of 2026-12-04 (orange-core 0.1.0 + this change and its review fixes, section 7, and the abstract
profiles that let the offline gate replay the live ranking, section 8; measured 2026-11-28/29; fixtures
completed and the first held-out result measured on 2026-12-04, section 9). Plan
references: §5.5 (novelty check),
§5.8 (保密模式: only keywords leave the machine), §5.14 (eval gates), M0 P0-1 ① (10 published ideas →
find ≥ 8 with the right paper).

**Question.** A research point that restates a published paper must retrieve that paper among the
first 10 works of the verify pipeline's literature lookup (novelty-prior `recall_at_10`, gate ≥ 0.8),
with `[literature] external_search = "keywords_only"` (the default): only short keyword queries and
public identifiers (DOI, OpenAlex / arXiv ids) may reach the literature APIs. The configured LLM
providers see the full card anyway (they are not literature APIs), and local computation over the
returned metadata is fine. No default was changed.

**Sets.**

| set | items | role here |
|---|---|---|
| gold `evals/datasets/novelty-prior.v0.jsonl` | 10 (5 CS/AI, 5 comp. sci./eng.) | the *development* set of `orange_core.literature.queries` (`evals/README.md`) |
| reviewer's held-out cards (outside the repository, sha256 `fb73cd8f…`) | 5 (Titans, Native Sparse Attention, DeepSeek-R1, Aardvark Weather, MatterGen) | diagnosed item by item (the task asked for it) and **used to choose between the design variants of section 3** — no longer held out |
| post-freeze check cards (outside the repository, sha256 `3979da3d…`) | 6 (Mamba, KAN, Chronos, Aurora, MatterSim, GINO) | written after the design was frozen and before any retrieval was run on them; not used for any decision. Written by the same agent that wrote the heuristics, so **not blind**. First measured without OpenAlex only (no credits left on 2026-11-29); measured with all services on 2026-12-04: **6/6** at rank 1 (section 9) |

The honest reading: gold and reviewer numbers after the change are development numbers; the
post-freeze set is the only one no decision looked at, and it is small and not blind. A frozen v1 written
by someone who has not seen the heuristics is still needed before recall@10 can inform a gate decision.

## 1. How it was measured

* **Tool**: `evals/diagnose_novelty.py` runs, on one literature service, the *baseline* retrieval of
  orange-core 0.1.0 (`verify_queries` + `cheap_novelty_candidates`, 10 works per query and source,
  OpenAlex for the first 2 searches with 30 works) and the *current* lookup
  (`pipelines.verify_literature`, the code path of the verify pipeline and of the evals). It logs every
  (query, source) answer list with the source paper's rank in it, the fused rank and the pool size, and
  with `--deep` sends every query again to Crossref and arXiv alone, 100 works deep, and reads the
  source's own arXiv title + abstract (looked up *after* the retrieval, for the diagnosis only) to tell
  which query terms the paper does not contain. Miss classes: `ranking` (in the pool, fused below 10),
  `pool depth` (only deeper in an answer than the pipeline reads), `vocabulary` (every all-terms query
  has a term the source does not contain), `engine / coverage` (some query's terms are all in the
  source, but no service returned it within 100).
* **Recordings**: raw recordings (abstracts kept, as a live run sees them) through the evals' record /
  replay transports (`sanitize=False`); a 429, 5xx or timeout is not recorded, so a later run fetches
  it again. A replay of such a recording gives the live result exactly (checked: the numbers of
  section 4 reproduce offline from them with 0 fixture misses, except np-02 after the review fixes,
  section 4.1). The committed fixtures are sanitised copies (`FixtureStore.sanitized`, section 4.4;
  since section 8 each abstract is replaced by its profile, so their replay is the live ranking too).
  The raw recordings are kept outside the repository (they hold publisher abstracts), in
  `../Orange-agent-eval-recordings/novelty-2026-11-29/` next to the maintainer's checkout, with a
  `SHA256SUMS` file; anyone else can check the numbers only with a new live run (section 6):

  | file | sha256 |
  |---|---|
  | `raw/novelty-prior.keywords_only.jsonl` | `8f912b99587cc044f84ce44e7f404f42bc147e7d0b0ced26f9b72c9fd17e3c20` |
  | `raw/novelty-prior.full.jsonl` | `bdac783c4c5d51da966f113ce9affb852ca949d5582f4be614caed07dc29b640` |
  | `raw/heldout_ideas.keywords_only.jsonl` | `87b59290dfe1c594c7167e70b57b7693305709a5084110ebe20b24af0dd5c73e` |
  | `raw/heldout_ideas.full.jsonl` | `f8f939c176d446a0901a3fc581e41dba525e5ff51c3b3b2bf1932731a72a20a6` |
  | `raw/postfreeze_ideas.keywords_only.jsonl` (Crossref + arXiv only) | `a60fd9e1c628182632fd682820a5d2416dbf89bf16ecff220c049e04e6b0c9e9` |
  | `raw/novelty-fresh.keywords_only.jsonl` (Crossref + arXiv only) | `9e8fa8c82bfec093761342506b9cf2c2d1a02ed2aa1bd6d53ac24304ee163065` |
  | `heldout_ideas.json` (the reviewer's 5 cards) | `fb73cd8fd486851015bcd9e270758d17e44fa415d9d1d48d49e7306ef416576b` |
  | `postfreeze_ideas.json` (the 6 post-freeze cards) | `3979da3dd7e719a4ecc3b82f2857fff220bfe86f75b40a13c6875342ab39f141` |
* **No leakage**: the retrieval sees only the idea card (`evals/tests/test_no_leakage.py`: every item
  of both sets is retrieved twice from the same corpus, once with every gold field — title, ids,
  year, venue, note — replaced by a canary; identical requests and ranking, no canary in any
  request). The diagnosis uses the gold fields only to recognise the source in the results.
* **Conditions.** Crossref and arXiv answers were fetched live on 2026-11-28 between about 19:25 and 20:25
  UTC (arXiv throttled the shared IP twice; those requests were fetched again later). The keyless
  OpenAlex budget of this IP was used up on 2026-11-28, so OpenAlex was fetched live on 2026-11-29
  between 03:04 and 03:48 UTC, after the daily reset; the Crossref / arXiv requests of that run were
  the same requests and were answered from the 2026-11-28 recording. The full-mode run sends the
  same keyword queries as keywords_only (checked: all 94 queries of the 15 items are identical after
  both privacy reductions), so it reused those answers and added the semantic search. No contact
  address, no API key, no personal data in any request. Credits used on 2026-11-29: 988 of 1000 for
  the measurements, the last 12 for the novelty-fresh amendment of the review fixes (section 7).
* **A determinism bug found on the way**: the co-referenced list call
  (`LiteratureService.citation_neighbours`) ordered tied works by Python set order, which changes with
  the hash seed, so the same lookup sent a different URL in every process — never a cache hit, never
  replayable. Fixed (reference order breaks ties) and tested across hash seeds
  (`tests/literature/test_any_and_citations.py`); every number below was measured after the fix.

## 2. Diagnosis of the 0.1.0 retrieval

What 0.1.0 sends for an eval item (a user-added point: no explorer queries): `verify_queries(card)`,
4–6 all-terms queries of 4 key terms each (title; method × problem; central terms; method; problem;
claimed delta), plus a broadened retry (weakest term dropped) for a source that answered nothing;
Crossref and arXiv get every query (10 works), OpenAlex the first two (30 works); then reciprocal rank
fusion (k = 60) with first answers first. Live, all services (dblp is not keyword-searched by
default):

| item | all-terms queries sent by 0.1.0, broadened retries included (OpenAlex: the first 2) | source in an answer, pipeline depth | best rank, Crossref/arXiv at depth 100 | arXiv queries whose terms are all in the source | fused rank 0.1.0 | why missed |
|---|---|---|---|---|---|---|
| np-01 | `attention language subtractive cancel`; `attention language softmax decoder-only`; `attention noise two-map split`; `attention query projections groups` | arxiv 2 | arxiv 2 | 0/4 | 17 | ranking |
| np-02 | `autoregressive image token maps`; `autoregressive image token diffusion`; `autoregressive generation predicts coarse`; `image maps multi-scale vector-quantized`; `image maps multi-scale`; `autoregressive token diffusion generators` | openalex 22, arxiv 10 | arxiv 55, arxiv 10, crossref any 45, arxiv any 79 | 1/5 | 26 | ranking |
| np-03 | `transformers layernorm tanh replacing`; `transformers layers normalization indispensable`; `transformers learnable element-wise squashing`; `transformers learnable element-wise`; `transformers layernorm tanh input-output`; `transformers layernorm tanh`; `transformers layers computation role` | openalex 1, arxiv 1, arxiv 4 | crossref 12, arxiv 1, arxiv 4, arxiv any 2 | 1/5 | 1 | found |
| np-04 | `reasoning minimal fine-tuning decoding-time`; `reasoning minimal filter scaling`; `reasoning control length pool`; `reasoning questions difficulty diversity`; `reasoning minimal language-model reinforcement-learning` | – | arxiv 98 | 1/5 | – | pool depth |
| np-05 | `language masked diffusion scratch`; `language instruction pre-train assumed`; `language autoregression mask predictor`; `instruction tokens variable masking`; `language in-context depend left-to-right` | openalex 2 | arxiv 11 | 1/5 | 29 | ranking |
| np-06 | `end-to-end hybrid atmosphere differentiable`; `weather primitive circulation depend`; `end-to-end dynamical core subgrid`; `weather equations jax column-physics`; `weather equations jax`; `weather hand-tuned parameterizations unresolved`; `weather hand-tuned parameterizations` | – | – | 0/5 | – | vocabulary |
| np-07 | `ensemble forecasts conditional diffusion`; `ensemble forecasts score-based operational`; `ensemble spherical mesh global`; `ensemble denoiser era5 roll`; `ensemble denoiser era5`; `ensemble forecasts probabilistic weather` | arxiv 10 | arxiv 10 | 2/5 | 93 | ranking |
| np-08 | `attention mesh pde geometries`; `attention mesh pde layer`; `attention soft groupings neural`; `attention project features slice`; `pde mesh geometries transformer` | openalex 1, arxiv 3, arxiv 1 | arxiv 3, arxiv 1 | 2/5 | 1 | found |
| np-09 | `operator pdes transformer pre-training`; `operator pdes neural scratch`; `operator multiscale fluid dynamics`; `operator transformer pre-train fluid-dynamics`; `operator pdes simulations limits` | – | arxiv 77 | 2/5 | – | pool depth |
| np-10 | `potential dft interatomic equivariant`; `potential dft interatomic machine-learned`; `potential broad inorganic relaxation`; `dft materials project relaxation-trajectory`; `potential interatomic fitted chemical` | – | – | 0/5 | – | vocabulary |
| hn-01 | `memory attention contexts neural`; `memory attention contexts momentum`; `memory forgetting long-term inference`; `memory momentum forgetting mlp`; `attention contexts linear state`; `memory updates driven surprise` | – | – | 2/6 | – | engine / coverage |
| hn-02 | `blocks sparse attention trainable`; `blocks sparse attention kernels`; `blocks hierarchical mixes compressed`; `blocks kernels pre-train mixture-of-experts`; `attention sparse long-context language`; `blocks sparsity native differentiable`; `blocks sparsity native` | crossref 2 | crossref 2, crossref 66, arxiv 46, crossref any 35 | 1/6 | 29 | ranking |
| hn-03 | `reasoning reinforcement rewards base`; `reasoning rewards base language`; `reasoning rule-checked elicit step-by-step`; `reasoning rule-checked elicit`; `base grpo network mixture-of-experts`; `base grpo network`; `reasoning language supervised fine-tuning`; `reasoning reinforcement emerges pure` | arxiv 4 | arxiv 4 | 0/6 | 57 | ranking |
| hn-04 | `chain observations station forecasts`; `observations numerical weather operational`; `chain replacing prediction raw`; `observations forecasts station encoder`; `weather numerical forecasting assimilation`; `chain physics-based initial conditions` | – | arxiv 17, arxiv any 26 | 1/6 | – | pool depth |
| hn-05 | `crystal structures diffusion properties`; `crystal structures generative materials`; `crystal periodic steered target`; `structures space dft energy`; `crystal generative materials space`; `crystal properties base fine-tunable` | openalex 7 | arxiv 55 | 2/6 | 73 | ranking |

The source paper's rank columns: `source rank` in the answer list of that source; `any` marks an
any-term search; at depth 100 only Crossref and arXiv were read (OpenAlex is metered). The fourth
column counts the item's arXiv all-terms queries whose every term (stemmed, hyphen parts separately)
occurs in the source's own title + abstract.

Findings, by cause:

1. **Vocabulary (the main cause).** Only 16 of the 79 arXiv all-terms queries had every term in the
   source's title + abstract: four key terms picked from a paraphrase almost always include one that
   the paper does not use (np-01: `subtractive`; np-04: `minimal`, `fine-tuning`; np-06: `dynamical`,
   `core`, `subgrid`, `hybrid`; np-10: `interatomic`, `dft`, `equivariant`). OpenAlex
   `search.title_and_abstract` and arXiv `all:… AND …` require every term, so those queries cannot
   return the paper at any depth. np-06 and np-10 are pure cases: no query can match.
2. **Generic queries drown the source.** Where all four terms do occur in the source they are often
   generic (`memory attention contexts neural`, `crystal structures generative materials`): arXiv
   matches thousands of works and ranks the source 55th (hn-05) or not among the first 100 (hn-01).
3. **Pool depth.** Three sources are in an answer only beyond the depth the pipeline read (np-04 at
   98, np-09 at 77, hn-04 at 17).
4. **Ranking (the most frequent single cause).** Seven sources were retrieved but fused below 10
   (np-01 17, np-02 26, np-05 29, np-07 93, hn-02 29, hn-03 57, hn-05 73): a source that one query's
   answer ranks 2nd–10th loses to works several queries return. Reciprocal rank fusion of keyword
   answers rewards agreement among *queries*, which says little about closeness to the *idea*.
5. **Coverage.** Crossref holds no arXiv preprints and few abstracts; OpenAlex receives only 2 of the
   4–8 queries (credits). For most of these papers arXiv was the only service that could see them
   through every query.

## 3. What changed

All of it on the shared path `pipelines.verify_literature` → `pipelines.novelty_lookup` →
`literature.queries.cheap_novelty_candidates`, used by the quick verification (step `<tag>:lit`), the
explore card screen (`<tag>:lit:<i>`) and the novelty evals alike.

| change | addresses | what leaves the machine |
|---|---|---|
| **Any-term query** (`queries.any_query`, sent first): the card's 10 strongest terms *among those the normal queries send*, as one `match="any"` search — OpenAlex `t1 OR t2 …` (boolean search), arXiv `all:"t1" OR …`, Crossref (always relevance-ranked); 50 works per source | 1, 2: a paper that words one term differently still shares most of them; the services' relevance order ranks it | no new keyword (`test_the_any_term_query_only_uses_words_the_normal_queries_send`) |
| **Deeper lists**: 20 instead of 10 works per normal query and free source (`CARD_PER_QUERY`); OpenAlex keyword searches stay at 30 | 3 | nothing new (a request costs the same) |
| **Citation graph** (`LiteratureService.citation_neighbours`): for the first 5 works of the (locally ordered) ranking, their references (free singleton lookups); the records of works ≥ 2 of them cite (1 list call, at most 50, most shared first); works citing both of two of the first three (`cites:A,cites:B`, 2 list calls, most cited first) | 1, 2, 5: the earlier work the best hits build on, and later work on the same topic | public work ids (`W…`, DOI, arXiv id) of retrieved works; ≤ 3 credits (`test_citation_neighbours_send_identifiers_only`) |
| **Local ordering** (`literature.rerank`): Okapi BM25 (k1 1.2, b 0.75, not tuned) of each record's title (×2), abstract and topics against the whole card (title ×3, method and claimed delta ×2, problem and hypothesis ×1, adjacent-word phrases, generic research words ⅓, IDF from the pool); records with an abstract are ordered by it. The abstract is read only through its term profile (length, word count, term counts; section 8), so a fixture can store the profile instead of the text. A record without one keeps its retrieval place when its title contains every key term of one of the all-terms queries (`rerank.title_covers`, ≥ 3 terms: a precise title match); the others follow the readable records in retrieval order (section 7) | 4: the services saw ≤ 12 keywords, the card has ~200 words | nothing (on this machine) |
| **First answers** only of all-terms lists keep their priority in the retrieval fusion; any-term, semantic and citation lists add candidates | retrieval order (used offline and for records without abstract) | – |
| **Search-term expansion** (`literature_scout.search_terms`, verify step `<tag>:terms`): for a point without search queries, the literature-scout model proposes 2–4 keyword queries in the field's vocabulary (acronyms and their expansions, method and task names); each reduced to ≤ 5 keywords and used where an explorer's queries go, then kept as the point's `provenance.search_queries`. Demo stand-in in `explore/demo.py`; `[literature] query_expansion` (default on); skipped when the role has no model; decided in the `verify:settings` step, so older runs replay with their old step sequence | 1 (vocabulary): the model knows the field's terms | only the keywords (the model is a configured LLM provider and sees the card like every model call) |
| **`external_search = "full"` only**: one OpenAlex semantic search of the card's title, problem and method (50 works, 10 credits) | option A, for comparison | the card text — only in that non-default mode |

Not adopted (measured on the development and held-out items with Crossref + arXiv, 2026-11-28): a
pseudo-relevance-feedback round (a second any-term query of the words the best-matching records
share) — no gain on the held-out items (2/5 → 2/5) and noisy terms (`wall`, `clock`, `still`,
`fine`); fusing the retrieval order and the text order with equal weight (reciprocal rank fusion of
the two) — 6/15 against 8/15 for the text order; a title-only local ordering for records without an
abstract — 1/15 offline against 2/15 for the retrieval order. Review round (section 7, replay of the raw
recordings): placing each record without an abstract where its title's BM25 score ranks among the
readable records' titles — gold 6/10 (with 25 replay misses: other seeds), and figure captions,
reviews and other fields' papers that Crossref returns for their title words filled the top 10
(np-01: 8 of 10 without abstract, e.g. "Figure 7: Attention map visualization."); guaranteed places
for every first answer without an abstract — 52 of the 53 such first answers on the 15 items came from
Crossref's any-word ranking, nearly all off-topic.

## 4. Results

### 4.1 recall@10

Live (section 1), the verify pipeline's lookup of a user-added point without the search-term expansion (the
rule-based gate of novelty-prior; the expansion needs a real model and was not measured, section 4.6):

| set | `keywords_only` 0.1.0 | `keywords_only` now | `full` now (comparison) |
|---|---|---|---|
| gold (10, development set) | **0.2** (2/10: np-03 rank 1, np-08 rank 1) | **1.0** (10/10) | 1.0 (10/10) |
| reviewer's cards (5, used for design choices) | **0/5** | **4/5** (hn-03 rank 34) | 4/5 (hn-03 rank 54) |
| post-freeze cards (6), Crossref + arXiv only (OpenAlex not measured: no credits left) | 1/6 | 5/6 (pf-03 not in the pool) | – |
| post-freeze cards (6), all services (2026-12-04, section 9) | 1/6 | **6/6** (all rank 1) | 6/6 |
| gold, Crossref + arXiv only | 3/10 | 6/10 | – |
| reviewer's cards, Crossref + arXiv only | 0/5 | 2/5 | – |

0.1.0 sends the same keyword queries in both privacy modes (it had no semantic search), so its `full`
numbers equal its `keywords_only` ones. All "now" numbers are of the code after the review fixes
(section 7), replayed from the raw recordings of section 1; they equal the numbers measured before the
fixes except hn-03 (33 → 34, `full` 52 → 54, Crossref + arXiv 25 → 28), which a record without an
abstract that keeps its place moved down by one or more. **np-02** is the one replay with misses: a
work without an abstract that now keeps its place (rank 3) became a citation seed, and its reference
lookup (free) and the co-referenced list call (1 credit) are not in the recording (no OpenAlex credits
were left on 2026-11-29); its rank 2 is measured without that list. (The free reference lookup was
added to the committed fixture on 2026-11-29 at 05:33 UTC, section 8; with it the seed counts, so the
complete lookup needs two list calls — the co-referenced list and one co-citing pair, 2 credits — which
are declared there as not recorded.) Per item (all services):

| item | any-term query (sent first) | rank now, keywords_only | found now by (rank in that list) | pool | rank now, Crossref + arXiv only | rank now, `full` |
|---|---|---|---|---|---|---|
| np-01 | `attention language subtractive cancel noise softmax decoder-only two-map split query` | 1 | arxiv 2 | 252 | 1 | 1 |
| np-02 | `autoregressive image token maps generation predicts coarse diffusion multi-scale vector-quantized` | 2 | crossref any 46, arxiv 10 | 266 (2 lists missing) | 2 | 2 |
| np-03 | `transformers layernorm tanh replacing learnable element-wise squashing layers input-output normalization` | 1 | openalex any 4, arxiv any 2, crossref 12, arxiv 1, arxiv 4 | 252 | 1 | 1 |
| np-04 | `reasoning minimal fine-tuning decoding-time control length filter pool questions difficulty` | 1 | co-referenced 1 | 327 | – | 1 |
| np-05 | `language masked diffusion scratch autoregression instruction pre-train mask predictor tokens` | 1 | openalex 2, arxiv 11 | 367 | 1 | 1 |
| np-06 | `end-to-end hybrid atmosphere differentiable dynamical core subgrid weather primitive equations` | 1 | co-referenced 9 | 262 | – | 1 |
| np-07 | `ensemble forecasts conditional diffusion spherical mesh global score-based denoiser era5` | 2 | arxiv 10 | 299 | 1 | 1 |
| np-08 | `attention mesh pde geometries soft groupings neural layer project features` | 2 | openalex any 14, openalex 1, arxiv 3, arxiv 1 | 338 | 1 | 2 |
| np-09 | `operator pdes transformer pre-training multiscale fluid dynamics pre-train fluid-dynamics neural` | 1 | co-referenced 44 | 296 | – | 1 |
| np-10 | `potential dft interatomic equivariant broad inorganic relaxation materials project relaxation-trajectory` | 2 | co-referenced 38 | 312 | – | 2 |
| hn-01 | `memory attention contexts momentum forgetting neural long-term inference linear state` | 1 | co-referenced 10 | 372 | – | 1 |
| hn-02 | `blocks sparse attention kernels trainable hierarchical mixes compressed pre-train mixture-of-experts` | 2 | openalex any 5, crossref any 35, arxiv any 12, crossref 2 | 336 | 1 | 2 |
| hn-03 | `reasoning reinforcement rewards base language rule-checked elicit step-by-step supervised fine-tuning` | 34 | arxiv 4, co-referenced 3 | 323 | 28 | 54 |
| hn-04 | `chain observations station forecasts numerical weather replacing prediction raw operational` | 2 | arxiv any 26, arxiv 17 | 329 | 2 | 2 |
| hn-05 | `crystal structures diffusion properties generative periodic steered target materials space` | 1 | openalex any 42 | 360 | – | 1 |

`found now by`: the lists that contained the source (`co-referenced`: cited by ≥ 2 of the first
five hits); `pool`: merged works before the cut to 15 (np-02: 295 before the review fixes, when its
replay had no misses; the table said 295 until 2026-11-29 although the replay after the fixes gives 266). Five of the 15 sources (np-04, np-06, np-09,
np-10, hn-01) were found **only** through the citation graph, and the local ordering then put them
first.

### 4.2 Which stage does what (ablation)

Replays of the same live recordings with one stage switched off (variants whose citation lookups
would start from other seeds, and so need requests the recording does not hold, are left out;
measured before the review fixes of section 7, which leave the "everything" row as it is):

| variant | gold `keywords_only` | reviewer's `keywords_only` | gold `full` | reviewer's `full` |
|---|---|---|---|---|
| everything (as shipped) | 10/10 | 4/5 | 10/10 | 4/5 |
| without the citation graph | 6/10 | 3/5 | 8/10 | 4/5 |
| without citation graph and any-term query | 6/10 | 2/5 | 8/10 | 4/5 |
| without citation graph and local ordering | 2/10 | 0/5 | 2/10 | 0/5 |

The local ordering is the precondition of everything else (the enlarged pool, 250–370 works, is
useless in retrieval order); the citation graph adds the vocabulary-gap items; the any-term query adds
hn-02 (and, without the citation graph, makes no difference on gold). In `full` mode the semantic search
alone has the source among its first 10 works for 8 of the 15 items (np-03, np-05, np-06, np-08,
np-09, hn-01, hn-02, hn-04); with the citation graph it adds nothing measurable on these sets.

### 4.3 What still fails, and how far these numbers carry

* **hn-03 (DeepSeek-R1)** is in the pool (arXiv answer rank 4, co-referenced rank 3) but the local
  ordering puts it at 34 (`full`: 54). The field is crowded: dozens of 2025–26 follow-ups describe the
  same recipe (GRPO on a base model, rule-based rewards, emerging long reasoning) in the card's own
  words, and their abstracts match the card better than the original's. A popularity or "earliest
  work" prior could fix this item, but it would be fitted to it; not adopted.
* **pf-03 (Chronos)**, measured without OpenAlex only: in no answer list of any query. (With all services,
  2026-12-04: rank 1, found by an OpenAlex all-terms search; section 9.)
* **The numbers are development numbers.** The heuristics of `build_queries` were developed on the
  gold set (two rounds, `evals/README.md`), and the reviewer's cards were used to choose between the
  variants of section 3. The post-freeze cards were looked at by no decision, but they are only six, were
  written by the agent that wrote the heuristics (not blind), and could only be measured without
  OpenAlex (5/6, against 6/10 and 2/5 on the other sets under the same condition).
* **Bias towards well-cited papers.** Every source here is a well-known 2024–25 paper, most of them
  with many citing works in OpenAlex. The citation graph finds a source because several of the first hits cite
  it; an idea whose closest prior work is little cited, very recent or outside OpenAlex gains less.
  The eval items are paraphrases of famous papers, which is the easy case for this stage.
* **Records without an abstract** (about a third of a pool: 1553 of 4691 pooled works of the 15 items,
  `keywords_only`; Crossref-only journal records, publishers whose abstracts OpenAlex lacks — common in
  computational engineering journals) cannot be judged against the card. One whose title contains every
  key term of an all-terms query keeps its retrieval place (4 such works reach a top 15 on these items,
  one each for np-02, np-07, np-10 and hn-03; before the review fix none did); every other one is ranked
  after all readable works and so never reaches the 15 the critic sees. **Prior work without an abstract
  whose title words differ from the queries is therefore not shown** — a false "novel" risk that the
  eval sets cannot measure (every source there is an arXiv preprint with an abstract). Option A does not
  change this; option B (a local index with abstracts) would.
* A frozen, blind v1 of the novelty sets (written by someone who has not seen the heuristics,
  including little-cited and non-arXiv, non-abstract sources) is still needed before recall@10 can
  inform a gate decision. Until then the honest summary is: the gate's 0.8 is reached on the development sets, not
  shown on unseen data.

### 4.4 Offline gate and committed fixtures

`evals/fixtures/http/novelty-prior.keywords_only.jsonl` and `novelty-fresh.keywords_only.jsonl` were
rebuilt on 2026-11-29 from the live raw recordings: `FixtureStore.sanitized` (abstracts and reference
lists stripped, the unchanged sanitising rules), then `evals/run.py <set> --record-missing` for what
the sanitised replay asks for in addition (its citation lookups start from other seeds: 69
exchanges for novelty-prior; for novelty-fresh the 2026-11-28 Crossref / arXiv recording plus 95
exchanges, the OpenAlex part, recorded sanitised on 2026-11-29 — its live order with abstracts was
never measured), then pruned to the exchanges an offline replay serves (222 and 162 exchanges; 11.8 MB
and 4.9 MB, 1.1 MB and 0.5 MB gzip-compressed). They now hold OpenAlex answers; the 2026-11-28
fixtures had none (budget). After the review fixes (section 7) the novelty-fresh fixture was amended
and pruned again (154 exchanges): its citation stage now starts from other seeds, and **6 of the
OpenAlex list calls its replay needs could not be recorded** (the keyless daily credits were used up
on 2026-11-29). They are declared in the fixture header (`not_recorded`, key → why), the replay
answers them as unavailable, and the report says so in a note; an undeclared miss still fails
`tests/test_runner.py`. Fill them after 00:00 UTC with `uv run python evals/run.py novelty-fresh
--record-missing` (6 credits), which also clears the declaration. The novelty-prior fixture is
unchanged by the review fixes (its replay has 0 misses).

**Superseded by section 8** (abstract profiles): the novelty-prior fixture was rebuilt from the raw
recording with each abstract replaced by its profile, and its offline replay now gives the live ranking
(recall@10 **1.0**, every rank as live). The table and the paragraph below describe the state before.

| offline (`evals/run.py all --runtime demo --offline`) | main (2026-11-28 fixtures, no OpenAlex) | review fixes (2026-11-29 fixtures, no profiles) | section 8 (abstract profiles) |
|---|---|---|---|
| novelty-prior `recall_at_10` | 0.3 (3/10, `evals/README.md`) → fail | 0.2 (2/10: np-03 rank 1, np-08 rank 4) → fail | **1.0** (10/10, the live ranks) → pass |
| novelty-fresh `false_refutation_rate` (demo critic, plumbing only) | 0.0 → info | 0.0 → info; undated share 0.014 (2 works; main 0.007) | unchanged (fixture without profiles, section 8.4) |

Before section 8 the offline number was **not** the live one: without abstracts the local ordering cannot act, so a
replay measures the retrieval order (and expands the citation graph from other seeds). It is a
regression check of the retrieval plumbing, not of recall. It went from 0.3 to 0.2 although live
recall went from 0.2 to 1.0, because the old fixtures lacked OpenAlex: the 0.1.0 code on a recording
with OpenAlex also gives 0.2 (section 4.1). `summary.json` carries each literature set's
`fixture_digest` (which recording a replay measured). The regression comparison still compares a
re-recorded set (plan §5.14: worse than main blocks the merge; every retrieval change needs new
exchanges, so exempting re-recordings would exempt exactly the changes the gate exists for), and a
summary without a digest — every summary of main today — is compared on the other fields. Only a
fixture whose header names the baseline's recording in `replaces` (digest → why) is a warning
(`baseline_not_compared`) instead. **This change's eval-gate in CI will therefore report novelty-prior
`recall_at_10` 0.3 → 0.2 as a regression**: it has to be accepted explicitly in the review of the pull
request (the cause is the recording, see above; live recall went from 0.2 to 1.0), not by the gate
logic. The citation-fake fixture is unchanged and its offline gate still passes (detection 1.0, false
reject 0.0).

### 4.5 novelty-fresh: false refutations

The gate (`false_refutation_rate` ≤ 0.2) needs the real `novelty_critic`; **no model provider is
configured on this machine, so it was not measured — neither for the 0.1.0 retrieval nor for this
one.** Task step 5 ("must not get worse") is therefore open.

**Information after the cutoff (review fix).** novelty-fresh retrieves before it applies the cutoff, and
the citation stage expands from the first hits — which, before the fix, included the source paper
itself (citation seed #1 for all 5 items in the replay) and works published later: their reference
lists and citing works reached the pool although they did not exist at the idea's date. Now the eval
passes a seed filter through the shared lookup (`verify_literature(…, seed_filter=…)` →
`novelty_lookup` → `cheap_novelty_candidates`; the pipeline never sets it): only works known to be
published before the cutoff (year, then the same dating as the cutoff, memoised) and never the source
seed the citation stage, the first 5 of at most 15 offered (`runners.novelty.FreshDating`;
`tests/test_novelty_fresh_seeds.py`, and `tests/test_runner.py` checks that no citation lookup of the
offline replay names a source id). In the replay 1–2 works per item are refused as seeds.

What was checked (offline replay, demo critic): all 5 items run with every source answering, 25–28
works per item survive the cutoff (11 dropped as published later, 2 as undated: undated share 0.014),
the demo critic's plumbing check stays at 0.0 — with 6 citation lists missing from the replay (section
4.4). The live order with abstracts was never measured for novelty-fresh (its raw recording has no
OpenAlex part). The risk to watch: the citation graph adds the earlier work the best hits cite, which
is legitimate prior art for a fresh idea but gives the critic more close neighbours to refute with.
Measure before relying on the change: `uv run python evals/run.py novelty-fresh --runtime real` (live
literature, a routed `novelty_critic`), and the same with the 0.1.0 retrieval (`diagnose_novelty.py`'s
`baseline` variant).

### 4.6 Search-term expansion (real runtime only)

Wired into the verify pipeline (step `<tag>:terms`) and into novelty-prior (`recall_at_10_expanded`,
information, `--runtime real` with a routed `literature_scout`). Not measured: no provider is
configured here. The demo stand-in (title and method words) only checks the plumbing.

### 4.7 Cost and exposure

| per lookup (measured, 2026-11-29) | 0.1.0 | now `keywords_only` | now `full` |
|---|---|---|---|
| OpenAlex requests | 2 searches | 2 searches, ≤ 5 singletons, 3 list calls | + 1 semantic search |
| OpenAlex credits (keyless budget 1000 / day) | 20 | ≤ 23 (novelty-fresh: 114 for 5 lookups) | ≤ 33 (≈ 12 more measured per item) |
| Crossref / arXiv requests (mean over the 15 items) | 5.3 / 5.9 | 6.3 / 6.9 | same |
| terms sent | 4–8 queries of ≤ 4 key terms | the same, plus one any-term query of ≤ 10 of those terms | plus the card's title, problem and method (semantic search) |

arXiv's rate limit (one request per 3 s) makes a cold lookup take about 21 s of arXiv time (0.1.0:
about 18 s). Every value that leaves the machine in `keywords_only` mode is a keyword of a
query the normal queries send or a public identifier of a retrieved work.

## 5. What option A and option B would add

* **Option A — `external_search = "full"`** (semantic search of the card text at OpenAlex; changes no
  default). On these sets it adds nothing on top of the shipped lookup (10/10 and 4/5 either way, hn-03
  even drops from 34 to 54), but it is the strongest single stage: alone it has 8 of the 15 sources in
  its first 10, and without the citation graph it lifts gold from 6/10 to 8/10 and the reviewer's
  cards from 3/5 to 4/5. Its value would show on ideas whose prior work the citation graph cannot
  reach (little cited, very recent). Cost: the card's title, problem and method leave the machine (to
  OpenAlex), and 10 more credits per lookup.
* **Option B — a local paper index** (not built). A local corpus (an OpenAlex / arXiv metadata
  snapshot of the user's fields, the library and the knowledge base) searched with the full card on
  this machine: no text leaves it, no credits, no rate limits, and dense retrieval would bridge
  vocabulary gaps the way the semantic search does. Costs: a snapshot of one field's abstracts is
  gigabytes and must be kept current (most sources here are 2024–25 papers), an embedding model would
  have to ship (none does today; a usable one adds hundreds of MB to the install), and coverage ends
  where the snapshot ends. It would not fix hn-03 (a ranking problem, not a retrieval one). It would
  carry abstracts for the records the services return without one (section 4.3), so they could be
  ranked against the card instead of by their title alone.

## 6. Reproduce

The 2026-11-29 recordings are in `../Orange-agent-eval-recordings/novelty-2026-11-29/` (section 1;
check them with `shasum -a 256 -c SHA256SUMS` there). Replays read them in place:

```bash
R=../Orange-agent-eval-recordings/novelty-2026-11-29
uv run python evals/diagnose_novelty.py novelty-prior --raw-dir $R/raw                     # replay
uv run python evals/diagnose_novelty.py $R/heldout_ideas.json --raw-dir $R/raw
uv run python evals/diagnose_novelty.py $R/postfreeze_ideas.json --raw-dir $R/raw --sources crossref,arxiv
```

New live recordings (raw recordings keep abstracts: never inside the repository):

```bash
uv run python evals/diagnose_novelty.py novelty-prior --raw-dir /tmp/novelty-raw --live --deep
uv run python evals/diagnose_novelty.py path/to/cards.json --raw-dir /tmp/novelty-raw --live --deep
uv run python evals/diagnose_novelty.py novelty-prior --raw-dir /tmp/novelty-raw --live --privacy full --variants current
# replay (no network) and the offline gate
uv run python evals/diagnose_novelty.py novelty-prior --raw-dir /tmp/novelty-raw
uv run python evals/run.py novelty-prior novelty-fresh --offline
```

Abstract profiles (section 8): check that a sanitised copy of a raw recording replays its ranking, and
rebuild a committed fixture from a raw recording (both without network):

```bash
uv run python evals/replay_equivalence.py novelty-prior --raw-dir $R/raw              # exit 0: identical
uv run python evals/replay_equivalence.py novelty-prior --raw-dir $R/raw --no-profiles  # the old rules
uv run python evals/rebuild_fixture.py novelty-prior --raw-dir $R/raw
uv run python evals/rebuild_fixture.py citation-fake       # re-apply the current rules to a committed one
```

A live run of both variants with `--deep` costs about 43 OpenAlex credits per item (both variants'
searches and the deep phase's lookups); plan recordings for after 00:00 UTC, when the keyless budget
resets.

## 7. Review fixes (2026-11-29)

An independent review of this change found seven problems. What was done about each:

1. **Agent points kept the lookup's own queries as their search queries.** `NoveltyCandidates.sent` —
   what `_explore_round` stores as an agent point's `provenance.search_queries`, which every later
   verification reuses as all-terms queries — also listed the any-term query (10 terms; re-sent as an
   all-terms query it matches next to nothing, and the subset rule of `verify_queries` then drops
   every explorer query it contains) and, in `full` mode, the semantic search's card text. Fixed:
   `sent` holds the all-terms queries only (`semantic_query` keeps the semantic text, `any_queries`
   the any-term ones; `outgoing_queries`, the provenance log, still has everything). Tested at the
   pipeline level in both privacy modes (`tests/explore/test_verify_queries.py`).
2. **Records without an abstract were ranked behind every readable record**, so none could reach the
   15 the critic sees. Fixed as far as the record allows: a precise title match keeps its retrieval
   place (section 3); the rest stays a documented limit (section 4.3). The two alternatives that were
   measured and rejected are in section 3. Recall on the eval sets is unchanged (section 4.1).
   Tests: `tests/literature/test_rerank.py`, and an exact-title match without abstract among 20
   readable distractors stays in the `VERIFY_WORKS` (`tests/literature/test_novelty_lookup.py`).
3. **The regression gate skipped re-recorded fixtures.** Fixed (section 4.4): compared unless the
   fixture's header acknowledges the recording it replaces; a summary without a digest is compared.
   Consequence: this change's own offline drop (0.3 → 0.2) is reported as a regression and must be
   accepted in the pull request review.
4. **novelty-fresh expanded the citation graph from the source and from later work.** Fixed with a
   seed filter on the shared lookup (section 4.5). The false-refutation rate with a real critic is
   still not measured (no provider here), for either retrieval.
5. **The offline gate does not reflect the new retrieval** (the fixtures carry no abstracts, so the
   local ordering cannot act in a replay). *Solved later the same day for novelty-prior by abstract
   profiles (section 8), without fixture-specific code in the ranking: the ordering reads every abstract
   through its profile, live as in a replay.* At the time: not solved in the fixtures: keeping arXiv
   `<summary>` text (arXiv's metadata licence may allow it) is a maintainer decision, and a hashed term
   vector in place of the abstract would put fixture-specific code into the ranking. Instead
   `tests/literature/test_novelty_lookup_end_to_end.py` runs the verify lookup offline through the
   real service and OpenAlex connector over an invented corpus with abstracts (licence-clean): the
   any-term query, the citation stage, the local ordering and a precise title match without abstract
   each have an assertion, and switching any of the three stages off fails it (checked). It runs in
   the fast suite, so CI catches a regression of those stages; the offline recall@10 still does not.
6. **No held-out result for the shipped design.** Done on 2026-12-04 (section 9): 6/6 at rank 1 with all
   services; still six non-blind cards. The text below is the state of 2026-11-29. The post-freeze cards need a run with
   all services (about 6 × 43 credits for both variants with `--deep`, 6 × 23 for `--variants current`
   alone) after an OpenAlex credit reset;
   on 2026-11-29 the budget was used up (0 of 1000 left after the novelty-fresh amendment). Until then,
   and until a blind v1 exists, no further card set should be used for design choices.
7. **The raw recordings were in a session scratch directory.** Moved to a durable place outside the
   repository, with checksums (section 1).

Found on the way: `evals/run.py --record-missing` let the local OpenAlex credit gate (which refuses a
request whose cost exceeds the credits the last live response reported) refuse searches the fixture
itself holds, once a few live list calls had used the budget up — the 2026-11-29 amendment of the
novelty-fresh fixture ran its last three items without their OpenAlex searches and recorded list calls
for seeds a replay never picks (pruned again). Fixed: under `--record-missing` the fixture answers
first and only OpenAlex's own 429 stops a live request, and a 429 is never added to a fixture
(`tests/test_httpfixtures.py`).

## 8. Abstract profiles: the offline gate replays the live ranking (2026-11-29)

Follow-up of review item 5 (section 7): the committed fixtures carried no abstracts, so the local BM25
ordering, which does the work live, could not act in an offline replay (offline recall@10 0.2, live
1.0 on the gold set), and the citation stage of a replay expanded from other seeds than the live run.

### 8.1 What the ordering reads of an abstract

BM25 (`literature.rerank.score_works`) needs of a work's abstract only its length in terms (unigrams
plus adjacent pairs), how often each **card** term occurs in it (the card's unigrams and its own
adjacent-word pairs), and whether it has at least `MIN_ABSTRACT_WORDS` (20) words.
`orange_core.literature.terms.AbstractProfile` is exactly that, and the ordering now reads every abstract
only through it (`Work.text_profile`): built on this machine from `Work.abstract` when the record has
the text, or taken from `Work.abstract_profile` when the record carries a stored profile instead — which
no literature service sends; Orange's sanitised fixtures do. Because the connectors read the field from
every response (the replay goes through them), a live record could carry one, so a stored profile is
bounded like an abstract (`AbstractProfile.from_payload`, review of 2026-11-29): `length` ≤
`MAX_PROFILE_LENGTH` (50 000 terms), `words` ≤ `MAX_PROFILE_WORDS` (50 000), and no more counted
occurrences than `length` (the fixtures' largest: 391 terms, 292 words); anything else is refused and the
record counts as one without abstract. Unbounded, a `length` of 10^400 made `score_works` raise
`OverflowError` (not a `LiteratureError`, so the novelty lookup failed) and one of 10^15 switched off the
length normalisation of every other work in the pool. **One code path**: connectors → `Work` →
`score_works` / `has_abstract` / `merge_works` (the abstract, text or profile, of the first record by
source priority that has one) for the pipeline and the evals alike. The tokeniser moved to `terms.py`
(`text_terms`, `with_pairs`), and a score is the exactly rounded sum (`math.fsum`) of its terms'
contributions, so the order in which a document's terms are stored cannot change it. The refactor
changes no live ranking: the 56 item replays of the raw recordings below (15 863 ranked works) give the
same complete ranking with the code before and after it (compared against a dump made before the
change).

### 8.2 What a fixture stores, and why not more

In place of each abstract (OpenAlex `abstract_inverted_index` → `null`, Crossref `abstract` removed,
arXiv `<summary>` emptied) the sanitiser (`evals/orange_evals/httpfixtures.py`, `ProfileSpec`) writes
`orange_abstract_profile = {v, salt, words, length, counts}` (an `<orange:orange_abstract_profile>`
element in an Atom entry), computed from the text exactly as the connector would read it:

* `counts` keeps only the terms of the set's cards (`pipelines.idea_vocabulary`, the terms the
  ordering of those cards can match; novelty-prior: 1 304 terms), each key the first 48 bits of a
  BLAKE2b hash keyed with the fixture's salt (one random salt per fixture; the header holds it and the
  hashed vocabulary, so a replay can tell whether a card is covered);
* `words` and `length` are counts.

So a fixture holds no abstract text, no word of an abstract that is not a card term (the cards are in
the repository already), no word order, and no adjacent-word pair except the cards' own phrases. A
reader who knows a card term can tell how often an abstract contains it — what the ordering needs —
and nothing else of the abstract. The rebuilt novelty-prior fixture has 2 391 profiles with 28.5 keys on
average (at most 110).

The salt is public (it travels in the header), so the hashing does not hide a term from anyone who
guesses it: what protects the abstracts is the restriction to card terms alone. That restriction is
therefore enforced, not only followed (review of 2026-11-29): `tests/test_httpfixtures.py` checks that
every profile key is in the header vocabulary **and** that the header vocabulary holds the hashes of the
set's current card terms and nothing else, so a fixture built with a wider vocabulary (a dictionary
would store the bag of words of every abstract) fails the suite (a negative test shows it does), and a
`ProfileSpec` refuses to exist without a vocabulary. Re-sanitising a fixture (`evals/rebuild_fixture.py
<set>`) drops the keys of terms the cards no longer have and, under a new salt, re-hashes the kept
ones from the vocabulary (no text needed); it cannot add the counts of a term a card gained, so the
header then names only the terms every profile keeps and the replay reports the rest as uncovered.
An exchange recorded before its fixture had profiles carries `"no_abstract_profiles": true`, and the
header's `incomplete` is derived from those marks (set while such an exchange is in the fixture,
cleared when the last one is recorded again or pruned) instead of being written once and never cleared.

Not adopted: **unigram counts of every word of the abstract** under a salted hash (the example the
task gave). (1) They are not sufficient: the ordering also scores the card's phrases in the abstract,
and dropping abstract pairs changes the live ranking — replaying the raw recordings that way gave gold
7/10 and the reviewer's cards 3/5, but with 35 and 13 fixture misses (the citation stage expands from
other seeds whose lookups were never recorded), so that ranker could not even be measured without new
live recordings. (2) A replay must hash the card's terms, so the salt travels with the fixture; hashing
a dictionary under it would recover the bag of words of every publisher abstract. Restricting the
profile to the cards' terms removes both problems.

**Contact data.** The 2026-11-29 fixtures held e-mail addresses in free-text affiliations — strings with
an address: novelty-prior 137, novelty-fresh 51, citation-fake 44 (OpenAlex `raw_affiliation_strings`
and `affiliations`, Crossref `author.affiliation`, and one Crossref author `name`). The sanitiser now
drops free-text affiliations (no connector reads them; arXiv `<arxiv:affiliation>` too) and replaces any
e-mail address left in a body with `[e-mail removed]`. `tests/test_httpfixtures.py` checks every
committed fixture: no e-mail address anywhere, no affiliation field, no abstract text, every profile
valid, under the fixture's salt and with keys only from its vocabulary, and the vocabulary covering the
set's current cards.

### 8.3 The replayed rankings equal the live rankings

`evals/replay_equivalence.py` replays every item of a raw recording (abstracts kept: its replay is the
live ranking) and of a copy sanitised like a committed fixture, through the verify pipeline's lookup
(limit 1000: the whole merged pool), and compares the complete ranking and the sequence of requests.
On every recorded run of 2026-11-28/29 (no network):

| raw recording | sources | items | identical complete rankings | identical requests | works compared | recall@10 live / replay |
|---|---|---|---|---|---|---|
| gold, `keywords_only` | all | 10 | **10/10** | 10/10 | 2 971 | 10/10 / 10/10 |
| gold, `full` | all | 10 | **10/10** | 10/10 | 3 348 | 10/10 / 10/10 |
| gold, `keywords_only` | Crossref + arXiv | 10 | **10/10** | 10/10 | 2 158 | 6/10 / 6/10 |
| reviewer's cards, `keywords_only` | all | 5 | **5/5** | 5/5 | 1 720 | 4/5 / 4/5 |
| reviewer's cards, `full` | all | 5 | **5/5** | 5/5 | 1 897 | 4/5 / 4/5 |
| reviewer's cards, `keywords_only` | Crossref + arXiv | 5 | **5/5** | 5/5 | 1 285 | 2/5 / 2/5 |
| post-freeze cards, `keywords_only` | Crossref + arXiv | 6 | **6/6** | 6/6 | 1 510 | 5/6 / 5/6 |
| novelty-fresh (diagnosis lookup, no cutoff) | Crossref + arXiv | 5 | **5/5** | 5/5 | 974 | – |
| **total** | | **56** | **56/56** | 56/56 | 15 863 | |
| gold, `keywords_only`, `--no-profiles` (the old rules) | all | 10 | 0/10 | 0/10 | 2 971 | 10/10 / 2/10 |
| gold, `full`, `--no-profiles` | all | 10 | 0/10 | 0/10 | 3 348 | 10/10 / 2/10 |
| reviewer's cards, `keywords_only`, `--no-profiles` | all | 5 | 0/5 | 0/5 | 1 720 | 4/5 / 0/5 |

Misses of the raw recordings are the same on both sides (np-02's 2; 7 arXiv requests of the
novelty-fresh recording, made before the review fixes changed its queries). `tests/test_replay_check.py`
repeats the check on an invented corpus in the fast suite (identical with profiles, different without),
and `tests/test_httpfixtures.py` checks per connector that a profile ranks exactly like its text.

Checked again by the independent review of 2026-11-29 (all offline, with the code of this branch):

* the table above, rerun: the same 56/56 and 0/10 rows, every source rank as in section 4.1;
* **the committed fixture itself** (not a fresh sanitised copy) against the raw recording, gold
  `keywords_only`: 10/10 identical complete rankings. np-02 is identical too although the two replays
  miss different requests (the raw one: the free reference lookup of W7128428101 and the co-referenced
  list; the committed one: the co-referenced list and the co-citing pair with W7128428101); the
  co-citing pair the raw run sent instead returned 0 works (`meta.count` 0), so neither side's
  missing lists changed anything measurable here, and neither is the complete live lookup of np-02;
* **the code before and after the refactor of section 8.1**: the main branch's `orange_core` and
  `orange_evals` (exported with `git archive`) and this branch's, on the 56 raw-recording replays:
  56/56 identical complete rankings (15 863 works) and identical request sets — so the refactor
  changed no live ranking, checked independently of the dump made before the change.

### 8.4 Fixtures and offline numbers

* **novelty-prior** — rebuilt from the raw recording (`evals/rebuild_fixture.py novelty-prior --raw-dir
  …`: 484 raw exchanges, pruned to the 222 an offline run serves; 15.2 MB, 11.8 MB before). The free
  reference lookup of np-02's third seed (W7128428101) was then recorded live with `evals/run.py
  novelty-prior --record-missing` (2026-11-29 05:33 UTC; OpenAlex answered it, and answered the
  1-credit co-referenced list call with 429, which is not recorded). With that seed resolved, the
  complete lookup of np-02 needs two list calls (the co-referenced list and one co-citing pair with
  that seed, 2 credits); both are declared `not_recorded`, and the co-citing list of the pair the raw
  run used instead is no longer asked for (pruned: 222 exchanges, 221 of them from the raw recording).
  Offline: recall@10 **1.0**, every rank equal to the live one, and the complete ranking of every item
  equal to the replay of the raw recording (section 8.3). np-02's rank 2 is a rank without its
  co-referenced list on both sides; the live run missed it too (and the free reference lookup that the
  fixture now has), so its complete live lookup has never been measured.
* **novelty-fresh** — **not** given profiles. Its OpenAlex searches and list calls were recorded
  sanitised on 2026-11-29 (its raw recording holds only Crossref, arXiv and free OpenAlex singletons), so
  their abstracts were never kept; only the Crossref / arXiv part could get profiles from the raw
  recording. Tried: such a mixed fixture orders works neither like the live run nor like before, its
  citation stage expands from other seeds, and its replay then misses 23 requests (12 free OpenAlex
  singletons, 10 OpenAlex list calls, 1 Crossref lookup). So it was only re-sanitised for contact data
  (154 exchanges, 6 declared misses as before; every item of its offline report identical), and its
  report notes that this replay cannot order by abstracts. It needs a new recording after a credit
  reset: `uv run python evals/run.py novelty-fresh --record` (about 115 credits) writes profiles at
  recording time.
* **citation-fake** — re-sanitised for contact data (no cards, so no profiles; 253 exchanges, every one
  of the 95 items of its offline report identical).

**OpenAlex credits** (task step 2): checked on 2026-11-29 at 05:10 and 05:30 UTC with a free singleton
request (no contact address, no key): `x-ratelimit-remaining: 0` of 1 000, `x-ratelimit-reset: 67804`
s, i.e. 00:00 UTC on 2026-11-30 — the day's credits had been used for the measurements of sections 4
and 7. So no list call could be recorded: novelty-fresh's 6 and np-02's 2 stay declared. Checked once
more by the review at 05:53 UTC (same request, no contact data): `x-ratelimit-remaining: 0`,
`x-ratelimit-credits-used: 0`, `x-ratelimit-reset: 65183` s — still none. After the
reset: `uv run python evals/run.py novelty-prior --record-missing` (2 credits) and
`uv run python evals/run.py novelty-fresh --record` (about 115 credits; or `--record-missing`, 6
credits, which profiles only the 6 new exchanges: every older one is marked `no_abstract_profiles`, so
the report keeps saying that the profiles are incomplete). After a `--record`, prune the exchanges the
new run no longer asks for with `uv run python evals/rebuild_fixture.py novelty-fresh`; the
`incomplete` mark goes away once no unprofiled exchange is left.

| offline (`evals/run.py all --runtime demo --offline`) | before (2026-11-29 fixtures, no profiles) | after (this section) |
|---|---|---|
| novelty-prior `recall_at_10` | 0.2 (2/10) → fail | **1.0** (10/10; ranks 1, 2, 1, 1, 1, 1, 2, 2, 1, 2 = live) → pass |
| novelty-prior fixture misses | 0 | 2, both declared (np-02's list calls, no credits) |
| novelty-fresh `false_refutation_rate` (demo critic) | 0.0 → info; 11 dropped after the cutoff, 2 undated (0.0138) | identical; 6 declared misses; note: no profiles |
| citation-fake detection / false reject | 1.0 / 0.0 → pass | identical (all 95 items) |

The regression comparison against the summary before this change (`--baseline`) finds no regression;
in CI the comparison with main shows novelty-prior 0.2 → 1.0.

What this does not change: the critic still sees no abstract offline (titles and venues), so offline
LLM runs of the novelty sets stay unrepresentative (`OFFLINE_CRITIC_NOTE`); a profile is exact only for
the cards it was built for (a changed card shows as `abstract_profile_uncovered_terms` > 0 in the
report, with a note, and fails the fixture test); a change of the tokeniser must bump
`terms.PROFILE_VERSION` (stored profiles of another version are ignored, so their works count as records
without abstract until the fixture is rebuilt). No privacy default changed: profiles exist only in eval
fixtures; the pipeline builds them from the text on this machine and never stores or sends one.

## 9. Recordings after the credit reset, and the first held-out result (2026-12-04)

The OpenAlex keyless budget was full again on 2026-12-04 (`x-ratelimit-remaining: 1000` at 02:55 UTC,
free singleton request, no contact data, no key). Everything that sections 4.4, 7 (item 6) and 8.4 left
for "after the reset" was done that day; no Orange code changed.

**Fixtures.**

* **novelty-prior** — `uv run python evals/run.py novelty-prior --record-missing` recorded np-02's two
  declared OpenAlex list calls (the co-referenced list and the co-citing pair, 2 credits; profiles written
  at recording time, abstracts `null`) and removed the `not_recorded` declaration: 224 exchanges, 0
  misses, 0 declared. Offline recall@10 stays **1.0** with the same ranks (1, 2, 1, 1, 1, 1, 2, 2, 1, 2);
  np-02 stays at rank 2, now measured with its complete lookup.
* **novelty-fresh** — re-recorded with `uv run python evals/run.py novelty-fresh --record` (about 115 credits;
  every abstract replaced by its profile at recording time), then pruned with
  `uv run python evals/rebuild_fixture.py novelty-fresh` (215 → 144 exchanges). The header has no
  `incomplete` and no `not_recorded` mark any more, and both notes of its report (6 unrecorded list calls,
  no profiles) are gone. Its offline replay equals the live recording run item by item (every field of
  `novelty-fresh.json` except timings) — the live order with abstracts is now what the offline gate
  replays. Demo-critic numbers: `false_refutation_rate` 0.0 (info), 23 works dropped after the cutoff
  (11 before: the abstract-aware order and the new seeds pull in more post-cutoff work, which the cutoff
  then removes), 2 undated (share 0.014).
* **citation-fake** — unchanged (all 95 items identical).

| offline (`evals/run.py novelty-prior novelty-fresh citation-fake --offline`) | before (section 8.4) | 2026-12-04 |
|---|---|---|
| novelty-prior `recall_at_10` | 1.0, 2 declared misses | **1.0**, 0 misses (fixture digest `dea9ff342e680a97`) |
| novelty-fresh | 6 declared misses; no profiles | 0 misses; profiles; replay = live (digest `9c568fec2347c17d`) |
| citation-fake detection / false reject | 1.0 / 0.0 | identical (digest `1728ad6d16996bb7`) |

`evals/tests` (146 tests, including the undeclared-miss and profile-vocabulary checks) pass on the new
fixtures; the regression comparison with the summary of the old fixtures (`--baseline`) reports nothing.

**Held-out result of the shipped design (section 7, item 6).** The six post-freeze cards (sha256
`3979da3d…`, section "Sets") were run live with all services:
`uv run python evals/diagnose_novelty.py postfreeze_ideas.json --raw-dir … --live --deep` (both variants;
257 credits) and, for comparison, `--privacy full --variants current` (198 credits). The raw recording
(abstracts kept) is outside the repository in `../Orange-agent-eval-recordings/novelty-2026-12-04/`
(a copy of the 2026-11-29 `raw/` plus the new exchanges; `SHA256SUMS`, `README.md` and the three
diagnosis outputs there).

| item | source (field) | 0.1.0 baseline | **now, `keywords_only`, all services** | found now by (rank in that list) | pool | now, Crossref + arXiv only (replay) | now, `full` |
|---|---|---|---|---|---|---|---|
| pf-01 | Mamba (cs_ai) | 20 | **1** | openalex any 6, arxiv 17, arxiv 9 | 344 | 1 | 1 |
| pf-02 | KAN (cs_ai) | 23 | **1** | arxiv 12, arxiv 7 | 352 | 2 | 1 |
| pf-03 | Chronos (cs_ai) | not in pool | **1** | openalex 20 | 276 | not in pool | 1 |
| pf-04 | Aurora (comp_sci_eng) | 14 | **1** | arxiv 3, arxiv 5, arxiv 5 | 296 | 1 | 1 |
| pf-05 | MatterSim (comp_sci_eng) | 1 | **1** | openalex any 1, arxiv any 1, openalex 1, arxiv 1 | 356 | 1 | 1 |
| pf-06 | GINO (comp_sci_eng) | 14 | **1** | openalex any 1, arxiv any 17, openalex 2, arxiv 12, arxiv 3 | 359 | 1 | 1 |
| recall@10 | | **1/6** | **6/6** | | | 5/6 | 6/6 |

(The baseline column is 0.1.0 with all services; section 4.1's "1/6" was 0.1.0 on Crossref + arXiv only,
which this replay gives as 1/6 too.) pf-03 (Chronos), which no Crossref or arXiv answer contained, is
found by an OpenAlex all-terms search (rank 20 there) and ordered first by the local ranking.

How far this carries: it is the first result on cards that no design decision looked at, and every
source is at rank 1. It is still **six** cards, written by the agent that wrote the heuristics (not
blind), all paraphrases of well-known, well-cited 2024 papers with arXiv abstracts — the easy case
(section 4.3). The citation stage found none of the six alone this time. A frozen, blind v1 with
little-cited, non-arXiv and abstract-less sources remains the condition for using recall@10 in a gate
decision (needs a person who has not seen the heuristics).

Credits used on 2026-12-04, from the `x-ratelimit-remaining` readings (1000 → 883 → 626 → 428): about
117 for both fixtures (2 for novelty-prior, the rest for novelty-fresh), 257 for the held-out run (both
variants, `--deep`) and 198 for its `full` comparison — 572 of 1000.
