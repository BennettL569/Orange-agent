# Monthly human blind-review records

One file per month: `<YYYY-MM>.jsonl`, written by `uv run python evals/blind_review.py score --dir
<packet-dir>` (plan §5.14 人工评测; the procedure is in `evals/README.md`, "Monthly human blind review").

Each file holds:

* **one line per rated point** — `{"blind_id", "point_id", "workspace", "plant", "worth_a_week", "N",
  "S", "already_done", "rater": "owner", "date"}`. The free-text `note` is included **only** with
  `--include-notes` (notes can reveal the idea, so they stay out of the record by default). No idea
  text (title, problem, hypothesis, method) ever goes into the record.
* **one summary line** — `{"record": "summary", "precision_at_5", "precision_at_5_pass",
  "top5_worth_a_week", "n_top5", "n_top5_rated", "spearman_composite", "spearman_N", "mean_abs_N_diff",
  "plants_caught", "plants_total", "month", "n_rated",
  "rater"}` (plus `"top_group_size"` when the top group has
  fewer than 5 points).

`precision_at_5` is the worth-a-week rate over Orange's top group fixed by `key.json` (all non-plant,
non-control entries sorted by primary-target composite, first `min(5, count)`): an unrated top-5 point
does not pull the 6th-ranked point in. It is `top5_worth_a_week / n_top5_rated` (`null` if none of the
group is rated). The P0-1 ② pass flag `precision_at_5_pass` is `true` once ≥ 2 are worth a week (even if
only part of the group is rated), `false` only when the whole group is rated and fewer than 2 are, else
`null` (incomplete). `spearman_composite` correlates Orange's composite with the human `(N+S)/2`,
`spearman_N` Orange's N with the human N (average ranks for ties, `null` below 3 rated points).
`plants_caught` counts the planted published ideas the reviewer flagged as already done. With zero rated
lines `score` writes nothing and exits 2.

The rating packet itself (`packet.md`, `ratings.jsonl`, `key.json`) is written **outside** the
repository (default `$ORANGE_HOME/evals/blind/<YYYY-MM>/`, directory `0700`, files `0600`): it holds
unpublished research ideas. `key.json` reveals the blind ids and stays private. These records are
committed; the packets are not.

`rater` says who rated: `owner` (default), or what `score --rater` was given. Ratings made by a model carry its
name (for example `codex:gpt-6.3-astra`): they are a stand-in the owner asked for, not a human review, and must
not be reported as one.
