# M0 P0-2: crash drill (`kill -9` × 10)

## 中文摘要

- **演练内容**：`scripts/m0_crash_drill.py` 启动一个真实的 orange-server 进程（演示运行时，不联网、不需要 API key），用临时的 `ORANGE_HOME`，工作区路径里有中文和空格。依次跑方向分析、一次 3 轮探索和一个验证作业。在 10 个按种子随机选定的时刻用 `kill -9` 杀掉服务器，每次立刻重启。这 10 个时刻分布在：模型调用中（5 次）、文献检索中（2 次）、等待阻塞提问的回答时（1 次）、第 3 轮里一个随机时刻（1 次）、写报告时（1 次）。
- **结果**：P0-2 的四条退出标准**全部达到**，15 项检查全部通过。
  - 10/10 次都恢复了，所有作业最终都是 `completed`。探索作业一直是同一次运行（`…:J0002:1`），没有被当成新作业重跑。
  - 恢复时间（从重启进程到作业重新有进展）最长 2.01 秒，平均 1.64 秒，上限是 30 秒。
  - 预算账本和服务商账单的误差是 **0.000 %**（上限 2 %）。
  - 杀进程前提出的阻塞提问，经过两次重启后还在，ID 不变；回答后探索继续跑完。
  - 事件没有重复（幂等键唯一，研究点不重复），和无崩溃基线的效果、DBOS 步骤序列完全一致。
- **“服务商账单”怎么来的**：演示模式没有真实服务商。账单用演示服务商自己的用量记录近似：每个模型请求一行，记的是运行时报告的 token 用量和价格（每千 token 0.002 美元）。计费按保守口径：请求一到就算钱，哪怕服务器在回复返回前就被杀掉了，真实服务商也会这样收费。
- **演练发现并修好了一个真实问题**：修复前的第一次演练（计划 10 次，实际杀了 8 次，原因见 4.2 节）里，账本比账单少了 **7.316 %**。原因是杀进程时正在进行的模型请求，服务商已经收了钱，恢复后这一步会重新调用一次，但账本只记了一次。现在 `MeteredRuntime` 会给每一次执行都记账：没拿到结果的那次标为 `interrupted`，金额按紧接着重做的那次估算，标为估算值。修复后误差是 0.000 %。另外用种子 1、2、3 各跑了一遍，也都全部通过。
- **复现**：`uv run python scripts/m0_crash_drill.py`，大约 40 秒；`--kills 3` 是简短版本，慢速测试里跑的就是它。

---

## 1. Exit criteria and verdict

Plan `docs/Orange-规划-v0.3.md` §6, M0 table, row P0-2.

| Criterion (plan) | Measured (seed 20261128, 10 kills) | Verdict |
|---|---|---|
| `kill -9` at random moments 10 times, 10/10 recover | 10 kills executed, 10 recovered; analyze, explore and verify jobs all `completed`; the exploration finished in its first run (`resumes=0`, workflow `…:J0002:1`) | **pass** |
| budget ledger vs provider bill error < 2 % | ledger 0.360666 USD, bill 0.360666 USD: **0.000 %** (129 entries, 129 billed requests) | **pass** |
| recovery time < 30 s | max **2.01 s**, mean 1.64 s (respawn of the process until the job makes progress again) | **pass** |
| after a restart the blocking question is still there and answering it continues the job | the scope question asked before kill 4 was still open, with the same id, after kill 4 and again after kill 5; answering it put the exploration back to `running` in 0.08 s, and it completed | **pass** |

Before the fix in §5, the first run of the drill (8 of the 10 planned kills fired, see §4.2)
measured a ledger **7.316 % below** the bill (0.332176 vs 0.358396 USD). That run failed the second
criterion; it is kept in §4.2 for the record.

## 2. What the drill does

`scripts/m0_crash_drill.py` (stdlib + httpx + dbos, all already locked dependencies):

* starts `python -m orange_server --port 0` with `ORANGE_RUNTIME=demo` on a temporary `ORANGE_HOME`
  (`ORANGE_SECRETS_BACKEND=memory`), so the deterministic offline demo runtime and literature are
  used: no network, no API keys, nothing under `~/.orange`;
* creates a workspace at `<work>/drill/工作区 drill/项目 一` (Chinese characters and spaces);
* simulates the remote side with three demo-mode knobs, read by
  `orange_server.jobs.runtime_select`:
  * `ORANGE_DEMO_LATENCY_S=0.08`: every model call takes 80 ms;
  * `ORANGE_DEMO_LITERATURE_LATENCY_S=0.05`: every literature source search takes 50 ms;
  * `ORANGE_DEMO_TRACE=<work>/drill/provider-trace.jsonl`: `orange_core.explore.demo.DemoProvider`
    and the demo literature append one JSON line per request and per response (`kind`, `phase`,
    `id`, `pid`, `t`; model request lines add prompt id, role, model, job, idem, tokens, price). No
    prompt or query text is written. The drill reads this file live to aim its kills;
* runs this scenario:
  1. `PUT …/direction` starts the `analyze` job (one model call);
  2. `POST …/jobs {kind: explore, max_rounds: 3, depth: quick}`: domain scan (literature + model
     call), then the blocking scope question (`waiting_input`);
  3. while the exploration waits: a user point is added and verified (`POST …/points:verify`, a
     `verify` job: card completion, literature, novelty screen, a 3-judge panel, reasoning review);
  4. the scope question is answered; the exploration runs 3 rounds (3 explorers, literature for
     the novelty screen, judges, selection, quick verification of the selected candidates) and
     writes its report;
* SIGKILLs the server at the planned moments and restarts it at once; DBOS recovers the workflows
  by itself (nothing is resumed through the API);
* runs the same scenario again without kills (fresh home and workspace) as a baseline;
* stops the servers with SIGTERM and reads the recorded DBOS steps with `DBOSClient`.

### Kill slots

Each slot waits for its phase and then for a seeded-random offset (`random.Random(f"{seed}:drill")`):
for model and literature slots, a random number of matching in-flight requests is skipped and the
kill lands at 15–85 % of the chosen request's latency. If the request is answered first, the slot
aims at the next one, so a model or literature slot always kills with that request still in flight.

| Slot | Phase | Aims at | Seeded choice |
|---|---|---|---|
| A | model call | the analyze job's call | offset |
| B | literature | the domain scan's search | offset |
| C | model call | the scan synthesis | offset |
| D | waiting | the exploration waiting for the scope answer | 0.2–2.0 s after `waiting_input` |
| E | model call | the verify job (the exploration still waits) | skip 0–4, offset |
| F | literature | novelty-screen searches of round 1 | skip 0–6, offset |
| G | model call | round 2 (explorers, screening, judges) | skip 0–8, offset |
| H | model call | the quick verification of a candidate (round 2 or 3) | skip 0–5, offset |
| I | random | anything, 0–1.5 s after round 3 started | offset |
| J | report | report writing (the `reporting` progress event) | 0–10 ms |

`--kills N` uses the first N of `D E B J H A G F C I` (so the question and a verify-job kill are
always included).

### Checks

| Check | Meaning |
|---|---|
| `kills` | every planned slot killed (none missed its trigger) |
| `jobs_completed` | analyze, explore and verify end `completed` |
| `explore_recovered_in_place` | `resumes=0`, workflow id `…:1`, 3 rounds: DBOS recovered the same run every time |
| `recovery_time` | every recovery < 30 s |
| `events_contiguous`, `idem_unique`, `points_unique` | `seq` is 1..N, no idempotency key twice, no point title twice |
| `question_survives_restart` | the scope question is open with the same id while the exploration waits, after each restart; it ends `answered`, only one blocking question was ever created, and the exploration completed |
| `ledger_vs_provider_bill` | \|bill − ledger\| / bill < 2 % |
| `budget_api_matches_ledger` | `GET …/budget` `spent_usd` equals the sum of `budget.charged` |
| `git_snapshots_healthy` | no stale `.git/index.lock`, `git status` works |
| `effects_match_baseline` | same event types and counts as the crash-free run (`budget.charged` counted per model call, so the extra entries of interrupted calls do not count) |
| `points_match_baseline` | same candidate titles |
| `steps_match_baseline` | per job, the recorded DBOS steps equal the baseline's, and no named step is recorded twice |
| `baseline_ledger_equals_bill` | without crashes ledger and bill agree exactly (validates the measurement) |

"Recovery time" is measured from the respawn of the process (not from the kill) until the first
model or literature request of the new process, or the first new event of the workspace. For the
kill while the job waits for an answer, nothing can run before the answer, so recovery is when the
restarted server reports the job `waiting_input` with its question open. The time from the answer
to the job running again is reported separately.

## 3. The "provider bill" is an approximation

There is no real provider in demo mode, so the plan's "Provider 账单" is approximated by the demo
provider's own usage records: the `llm` / `request` lines of the trace, each with the token usage
the runtime reports for the call (`FakeRuntime`: input = prompt length / 4, output = answer length /
4) and the price `usd_per_1k_tokens = 0.002` that `build_demo_runtime` gives every demo call. The
demo provider computes its answer at once, writes the request line (the bill), then waits for the
latency before it answers. So billing is **conservative**: a request is billed when it is received,
even if the server dies before the response arrives, as real providers do. The report also gives
"delivered usage" (requests whose response reached Orange), which is what a ledger that only counts
returned calls would match.

What this does not cover: real provider invoices (rounding, minimum charges, cached-token
discounts, partial billing of cancelled streams) and real network failures. With a real provider,
the interrupted entries (§5) are estimates; in demo mode the outputs are deterministic, so the
estimate equals the real cost and the error comes out at exactly 0.

## 4. Results

### 4.1 The 10-kill run (after the fix)

Machine: macOS 27.2.1 arm64, Python 3.12.13, orange-server 0.1.0, dbos 3.6.0, SQLite system
database; base commit `840e8ca` plus this change. Seed 20261128, model latency 0.08 s, literature
latency 0.05 s. Drill run 29.72 s, baseline 10.71 s.

| # | Slot | In flight at the kill | Jobs at the kill (phase) | Server up (s) | Progress again (s) | First events after the restart |
|---|---|---|---|---|---|---|
| 1 | A model | `direction_clarifier.analyze` | J0001 analyze running (clarifying) | 0.72 | 1.80 | `budget.charged` ×2 (interrupted + new), `direction.analyzed` |
| 2 | B literature | 1 search | J0002 explore running (scanning) | 0.48 | 1.55 | `budget.charged` ×2, `question.created` |
| 3 | C model | `direction_clarifier.scan_synthesis` | J0002 running (scanning) | 0.74 | 1.84 | `budget.charged` ×2, `question.created` |
| 4 | D waiting | nothing | J0002 waiting_input (waiting) | 0.46 | 0.48 | (none until the answer) |
| 5 | E model | 3 judges `judge.score_v1/v2/v3` | J0002 waiting_input, J0003 verify running (verifying) | 0.80 | 1.86 | `budget.charged` ×3 … |
| 6 | F literature | 18 searches | J0002 running (screening) | 0.74 | 1.79 | `budget.charged` ×3 … |
| 7 | G model | 6 × `novelty_critic.screen` | J0002 running (screening) | 0.59 | 1.72 | `budget.charged` ×3 … |
| 8 | H model | `novelty_critic.screen` | J0002 running (verifying) | 0.59 | 1.68 | `budget.charged` ×2, `job.progress` |
| 9 | I random | nothing (between steps) | J0002 running (selecting) | 0.48 | 1.67 | `point.transitioned` ×3 |
| 10 | J report | nothing | J0002 running (reporting) | 0.79 | 2.01 | `report.generated`, `job.progress`, `job.state_changed` |

The report kill landed after the `reporting` progress event and before `report.generated`: the
recovered run wrote the report, its final progress and the `completed` state.

All 15 checks passed:

| Check | Detail |
|---|---|
| kills | 10 of 10 planned kills executed |
| jobs_completed | analyze, explore, verify: `completed` |
| explore_recovered_in_place | resumes=0, workflow `…:J0002:1`, rounds=3 |
| recovery_time | max 2.01 s (limit 30 s) |
| events_contiguous | 298 events |
| idem_unique | 283 keys, no duplicates |
| points_unique | 19 points |
| question_survives_restart | after kill 4: open, exploration `waiting_input`; after the verify job and kill 5: open, `waiting_input`; at the end: answered |
| ledger_vs_provider_bill | 0.360666 vs 0.360666 USD: 0.000 % |
| budget_api_matches_ledger | `spent_usd` 0.360666 |
| git_snapshots_healthy | 5 snapshot commits, no `index.lock`, `git status` OK |
| effects_match_baseline | no differences |
| points_match_baseline | 19 vs 19 |
| steps_match_baseline | same steps, none recorded twice |
| baseline_ledger_equals_bill | 117 charges / 117 requests, 0.332176 vs 0.332176 USD |

Budget:

| | Requests / entries | USD |
|---|---|---|
| provider bill (every request received) | 129 | 0.360666 |
| delivered usage (responses that reached Orange) | 117 | 0.332176 |
| ledger (`budget.charged`) | 129 | 0.360666 |
| of which interrupted entries | 12 | 0.028490 |
| crash-free baseline ledger = bill | 117 | 0.332176 |

The 12 requests in flight at kills 1, 3, 5, 7 and 8 (1 + 1 + 3 + 6 + 1) were billed, lost their
responses, and ran again after recovery. They cost 8.6 % on top of the crash-free run, and the
ledger now shows that cost.

Other seeds (same code, `--seed 1/2/3`): all 15 checks passed each time; error vs bill 0.000 %;
max recovery 1.61 s / 1.64 s / 1.62 s; 16 / 13 / 13 interrupted entries. A rerun of the default seed
after the last (cosmetic) edit of this change passed again with the same ledger and bill (0.360666
USD, 12 interrupted entries) and a max recovery of 2.12 s; the timings vary from run to run.

### 4.2 The same drill before the fix

The first run of the drill, with the ledger code as it was in `840e8ca`. Two slots (B, C) did not
fire because of a bug in the drill itself: it skipped the scan's only search. That bug is fixed.
Everything else matched the run above, except the budget:

| | USD |
|---|---|
| provider bill (128 requests) | 0.358396 |
| ledger (117 entries) | 0.332176, exactly the crash-free cost |
| error | **7.316 %** (limit 2 %): FAIL |

Recovery (max 1.60 s), idempotency, the question, the DBOS steps and the baseline comparison already
passed then. The 11 model requests in flight at the kills (A 1, E 3, G 6, H 1) were missing from the
ledger.

## 5. Bug found and fixed: the ledger missed requests that a crash made the provider bill twice

**Symptom.** After kills during model calls the ledger was lower than the bill: by 7.3 % in the drill
(each lost request is about 1 % of this small job).

**Cause.** A durable step whose result DBOS has not recorded runs again on recovery (steps are
at-least-once). Its model call reaches the provider a second time and is billed a second time.
`MeteredRuntime` charged every call under a key derived from the step's idem
(`budget.charged:<idem>:<role>:<model>`), and the event store skips an event whose key exists. That
gave two failure modes:

* killed **during** the call: the first request never got an entry (no result, no charge); only
  the re-executed one was charged;
* killed **after** the charge but before DBOS recorded the step: the re-executed request had the
  same key and was dropped as a duplicate.

The old docstring said "a replayed step re-runs the call with the same metadata and is not charged
twice". But a replayed DBOS step that *was* recorded never calls the runtime at all. So that
deduplication only ever applied to real second requests.

**Fix** (`orange_core/budget/metered.py`, "Executions"):

* before the inner call, an in-flight marker for the charge key is written to
  `.orange-cache/budget-inflight/<sha256>.json` (atomic replace; outside the event log, git-ignored);
  it is removed once the call is charged or has failed;
* the first execution is charged under the old key (old ledgers are unchanged); a later execution
  of the same call under `<key>#attempt<n>`, with `attempt: n` in the event data;
* a marker without a charge means the earlier execution never returned. It is charged together with
  the next execution of the call, in one commit: `interrupted: true`, `cost_estimated: true`, the
  usage and cost of the execution that returned, `trace_id: null`;
* calls that raise are still not charged (their marker is removed); a cancelled call (shutdown)
  keeps its marker and is charged as interrupted when its step runs again.

`ChargeData` gained `attempt` / `interrupted`, written only when set; `BudgetService.record_charges`
commits several entries atomically. Tests: `packages/orange-core/tests/budget/test_budget_metered.py`
(re-execution, interrupted executions, kill after the charge, failure and cancellation, unreadable
marker, no marker without idem; the two tests that asserted the old deduplication were rewritten),
`packages/orange-core/tests/explore/test_explore_replay.py` (double execution: every domain event
once, each model call charged per execution). `packages/orange-server/tests/jobs/test_crash_recovery.py`
now counts model calls per charge key when it compares with its baseline, so a kill that happens to
land during a call (one more, interrupted, ledger entry) does not make it flaky.

**Known limits of the fix.**

* If the process dies after the marker is written but before the request leaves, one call is
  over-counted (conservative). In the drill this cannot happen: the kills are aimed at requests the
  provider already received.
* The marker is a plain file without `fsync`: it survives `kill -9`, which leaves the page cache
  intact, but not necessarily a power cut. Losing it under-counts by one call.
* A marker whose call is never executed again (its job was cancelled after the crash) is never
  charged. Nothing cleans up such markers yet; they are tiny.
* The estimate of an interrupted request is the cost of the execution that followed (same prompt,
  possibly a different answer length). A provider may bill an interrupted stream only partially.

## 6. Rerun

```bash
uv sync --frozen
uv run python scripts/m0_crash_drill.py                 # 10 kills, seed 20261128, ~40 s, exit 0 = pass
uv run python scripts/m0_crash_drill.py --seed 7 --kills 3 --out /tmp/drill-report
uv run python scripts/m0_crash_drill.py --no-baseline --keep --work-dir /tmp/drill   # keep homes, logs, trace
uv run pytest -q -m slow packages/orange-server/tests/jobs/test_crash_drill.py       # the 3-kill version
```

Options: `--kills 1..10`, `--seed`, `--latency` (model, s), `--literature-latency` (s),
`--work-dir` (default: a new temporary folder, removed afterwards unless `--keep`), `--out` (default
`<work-dir>/report`), `--no-baseline`, `--quiet`. Output: `m0-crash-drill.json` (config, versions,
checks, budget evidence, every kill with what was in flight, the job states and phases at the
kill, the recovery timings and the first events after the restart) and `m0-crash-drill.md` (the
same as tables). Server logs are `server-NN.log` in the work folder. POSIX only (`SIGKILL`): macOS,
Linux, WSL2.

Related tests:

* `packages/orange-server/tests/jobs/test_crash_recovery.py` (slow): 3 SIGKILLs of one exploration,
  compared with a crash-free run (events and DBOS steps);
* `packages/orange-server/tests/jobs/test_crash_drill.py` (slow, ~27 s): this script with 3 kills
  (slots B, D, E): the question across two restarts, a verify-job kill with model requests in flight,
  the ledger vs the bill;
* `packages/orange-core/tests/explore/test_demo_provider.py`,
  `packages/orange-server/tests/jobs/test_demo_trace.py`: the simulated provider, its trace and the
  environment knobs.

## 7. What this drill does not show

* Real providers and networks: latency and failures are simulated; the bill is the demo provider's
  usage record (§3).
* Concurrency: at most two workflows (the waiting exploration and the verify job) were in flight
  at one kill; one workspace per server.
* Other platforms: one macOS arm64 machine with the SQLite DBOS database. Postgres, Linux and WSL2
  were not run.
* Power loss: `kill -9` keeps the page cache. The event log is fsynced; the in-flight markers are not.
* Recovery time is mostly process start-up (0.46–0.80 s until the server is up, about 1 s more until
  the first request); a large workspace with a long event log would load more slowly.
