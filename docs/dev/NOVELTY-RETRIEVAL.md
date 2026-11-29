# Novelty-prior retrieval: diagnosis, changes and measurements (M0 P0-1 item 1)

Status of 2026-11-28/29 (orange-core 0.1.0 + this change). Plan references: §5.5 (novelty check),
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
| reviewer's held-out cards (outside the repository) | 5 (Titans, Native Sparse Attention, DeepSeek-R1, Aardvark Weather, MatterGen) | diagnosed item by item (the task asked for it) and **used to choose between the design variants below** — no longer held out |
| post-freeze check cards (outside the repository, sha256 `3979da3d…`) | 6 (Mamba, KAN, Chronos, Aurora, MatterSim, GINO) | written after the design was frozen and before any retrieval was run on them; not used for any decision. Written by the same agent that wrote the heuristics, so **not blind** |

The honest reading: gold and reviewer numbers after the change are development numbers; the
post-freeze set is the only one no decision looked at, and it is small and not blind. A frozen v1 written
by someone who has not seen the heuristics is still needed before recall@10 can inform a gate decision.

PLACEHOLDER-REST
