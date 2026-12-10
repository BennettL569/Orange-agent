# M0 P0-3: upgrade drill for pydantic-ai-slim and pydantic-ai-harness

## 中文摘要

Orange 已在 2026-12-10 的 2.78.0 / 0.78.0 升级中合入本次演练的适配，`m0-upgrade-drill.patch` 仅作历史记录，请勿再次应用。

- **演练内容**：在一次性 worktree 里把成对锁定的 `pydantic-ai-slim==2.71.0` / `pydantic-ai-harness==0.71.0` 升到 PyPI 上最新的一对 **2.77.0 / 0.77.0**（中间是 2.73 到 2.77 共 5 个版本，没有 2.72）。另外用 2.76.0 / 0.76.0 交叉验证了一次。主工作区的依赖没有改动。
- **升级后什么坏了**：契约测试 41 个全部通过。整个测试套件只挂了 1 个测试：`test_describe_reports_installed_versions`，它把版本号 `"2.71.0"` 写死了。server 测试 232 个全部通过，没有 deprecation 警告。
- **适配做了什么**：
  1. 把这个测试改成不依赖具体版本，同时检查两个包的小版本号一致。顺带修好了每周 upstream-canary：之前它对任何候选版本都会报失败。
  2. 审阅上游的兼容性说明时发现一处语义漂移，测试没覆盖到：2.75 以后，空响应和无法解析的响应会抛出新的异常类，它同时继承 `ModelAPIError` 和 `UnexpectedModelBehavior`；2.77 还会在请求发出之前就抛出 `ModelRequestRejectedError`。结果是 Orange 的错误映射和 `transient` 标记前后不一致：同一种错误，有没有备用模型会得到不同的结果；注定失败的请求也被标成可重试。已修正，并补了 12 个参数化测试和 2 条断言。
- **工作量**：让测试变绿只需要约 1 人时；连同仔细审阅上游说明和行为适配，约 5 人时（≈0.65 人日）。**达到 ≤ 1 人日的通过标准。**
- **`third_party/`**：**这次不需要拷入任何模块。** Orange 用到的约 45 个符号，6 个版本里只有新增、没有破坏；上游同期在 pydantic_ai 改了约 1.8 万行、在 harness 改了约 5 千行。需要盯住的：AG-UI 事件流子类用到了私有成员，harness Skills 改动频繁。
- **顺带发现的既有问题（与升级无关，在 orange-server）**：`jobs/context._is_transient` 读的是异常的 `transient` 属性，而 runtime 把这个标记放在 `details["transient"]` 里。所以 429/503 这类 `ModelUnavailable` 在 job step 里从来不会被重试（已验证）。
- **下次月度升级的建议**：用 `git apply docs/dev/m0-upgrade-drill.patch`，只改 pins 和 `exclude-newer`，然后按本文第 9 节的清单执行。2.76 可从 2026-12-04 起升级，2.77 可从 2026-12-05 起升级（7 天规则）。

---

## 1. Scope and setup

| Item | Value |
|---|---|
| Plan reference | `docs/Orange-规划-v0.3.md` §6 P0-3, D1 "known limits" #2 |
| Base commit | `5371c8d` (the drill worktree). `main` moved to `798c073` during the drill; the patch still applies there (`git apply --check` passes) |
| Worktree | `/private/tmp/claude-501/orange-drill/wt` (detached, own `.venv`), removed afterwards |
| From | `pydantic-ai-slim==2.71.0`, `pydantic-ai-harness==0.71.0`, `pydantic-graph==2.71.0` |
| To | `pydantic-ai-slim==2.77.0`, `pydantic-ai-harness==0.77.0`, `pydantic-graph==2.77.0` (newest on PyPI, uploaded 2026-11-28) |
| Cross-check | `2.76.0` / `0.76.0`, the version the API notes in `docs/dev/api-notes/` were written for |
| Upstream releases in between | 2.73 (11-24), 2.74 (11-25), 2.75 (11-25), 2.76 (11-27), 2.77 (11-28). There is no 2.72. That is 5 releases in 5 days |
| Other dependencies | unchanged. The lock diff touched only the 3 packages above; `truststore` was already locked |
| Python / uv | CPython 3.12.13, uv 0.10.9, macOS |

The untracked `evals/` directory (committed later as `798c073`) was copied into the worktree, so "everything" means the same test set as `main`.

## 2. Commands

```bash
git -C /Volumes/CF700/Work/CC/Orange-agent worktree add --detach /private/tmp/claude-501/orange-drill/wt HEAD
cd /private/tmp/claude-501/orange-drill/wt
uv sync --all-packages --frozen                       # baseline env (2.71/0.71), then run the 3 test sets

# bump the pair (packages/orange-runtime/pyproject.toml), drill-only window override (root pyproject.toml):
#   exclude-newer-package = { pydantic-ai-slim = "2026-11-28T12:00:00Z", pydantic-ai-harness = "...", pydantic-graph = "..." }
uv lock                                               # 0.5 s: "Updated pydantic-ai-harness v0.71.0 -> v0.77.0" (+ slim, graph)
uv sync --all-packages

uv run pytest packages/orange-runtime/tests/contract -q
uv run pytest packages/orange-runtime -q
uv run pytest packages/orange-server/tests -q -m 'not slow'
uv run pytest -q -m 'not slow and not live'
uv run pytest -q -m 'slow and not live'
uv run pytest packages/orange-runtime packages/orange-server/tests -q -m 'not slow' \
    -W error::UserWarning -W error::DeprecationWarning -W 'ignore::DeprecationWarning:dbos'   # deprecation sweep
uv run ruff check packages && uv run ruff format --check packages/orange-runtime && uv run lint-imports

git -C /Volumes/CF700/Work/CC/Orange-agent worktree remove --force /private/tmp/claude-501/orange-drill/wt
```

The drill used `exclude-newer-package` so that the global `exclude-newer = 2026-11-20` stayed in force for everything else. This is **drill-only**: 2.77 is less than 7 days old. A real upgrade bumps `exclude-newer` instead (§9). Neither the override nor the lock is in the patch.

Supporting probes: an API-surface signature dump of about 45 symbols, a cross-version serialization load, an error-mapping probe over a patched HTTP transport, a banner probe, and a model-settings probe. They ran against reference venvs for 2.71 and 2.76 and against the drill venv for 2.77.

## 3. Test results

| Run | 2.71/0.71 baseline | 2.77/0.77 before adaptation | 2.77/0.77 after adaptation |
|---|---|---|---|
| runtime contract tests | 41 passed, 3 skipped (part of the 230 in the next row) | **41 passed, 3 skipped** | 41 passed, 3 skipped |
| `packages/orange-runtime` | 230 passed, 3 skipped | **1 failed**, 229 passed, 3 skipped | 242 passed, 3 skipped (12 new) |
| `orange-server/tests -m 'not slow'` | 232 passed | 232 passed | 232 passed |
| everything `-m 'not slow and not live'` | 1 failed\*, 4184 passed, 4 skipped, 1 xfailed | 2 failed (\* plus the version test), 4183 passed, 1 warning† | 1 failed\*, 4196 passed, 4 skipped, 1 xfailed |
| `-m 'slow and not live'` | not run | not run | 4 passed |
| warnings-as-errors sweep (runtime + server) | not run | only the version test failed | clean |
| ruff check / lint-imports (5 contracts) | OK | OK | OK |
| cross-check on 2.76/0.76 with the patch | n/a | n/a | runtime 242 passed, server 232 passed |

\* `evals/tests/test_httpfixtures.py::test_committed_fixtures_are_recordings[novelty-prior.keywords_only.jsonl]` fails on every version: hand-written fixture exchanges are not flagged as synthetic. It has nothing to do with the upgrade; it belongs to the evals work in progress.
† A `PytestUnraisableExceptionWarning` ("No DBOS context found") came from `orange-server/tests/jobs/test_context.py::test_wait_decision_is_recorded_and_replayed_after_a_restart`. That test imports neither pydantic-ai nor orange_runtime. One more warning, not identified, appeared in one 2.76 server run and was gone on the rerun. Over 9 server-only runs and 2 full-suite runs on 2.76 and 2.77, a warning appeared twice and nothing failed. This looks like a DBOS garbage-collection timing flake, not something the upgrade caused.

The only failure the upgrade caused was:

```
packages/orange-runtime/tests/runtime/test_pydantic_runtime.py:85
    assert info["version"] == pydantic_ai.__version__ == "2.71.0"
AssertionError: assert '2.77.0' == '2.71.0'
```

## 4. Changes made (each with cause, API-note link and effort)

The full patch is in [`m0-upgrade-drill.patch`](m0-upgrade-drill.patch): 9 files, +94/−19, `packages/` only; apply it with `git apply`. Root `pyproject.toml` and `uv.lock` are not in it (see §2).

| # | Change | Cause | API notes | Needed for green? | Effort |
|---|---|---|---|---|---|
| 1 | Pins `==2.77.0` / `==0.77.0` in `packages/orange-runtime/pyproject.toml` | the upgrade itself | [pydantic-ai-core.md](api-notes/pydantic-ai-core.md) header; plan D1 #2 | yes | 0.25 h |
| 2 | `test_describe_reports_installed_versions` now compares `describe()` with `importlib.metadata`, asserts the pair rule (harness `0.N` ↔ slim `2.N`), and no longer hard-codes a version | hard-coded `"2.71.0"` / `"0.71.0"`. This also made the weekly `upstream-canary.yml` (in `main`'s `.github/`) fail for **every** candidate, a false alarm built into the job | [harness.md §0](api-notes/harness.md) (pair pinning) | **yes** | 0.25 h |
| 3 | `errors.is_transient_api_error`: `ModelRequestRejectedError` (with its subclasses: context window, auth, not found, schema too complex), `ModelQuotaExceededError` and `ModelInvalidResponseError` are **not** transient unless an HTTP status says otherwise | 2.77 #14887 raises `ModelRequestRejectedError` **before sending** (GPT-5.4/5.6 with tools plus reasoning; Orange always sends an output tool). That used to be a non-transient HTTP 400, but as a non-HTTP `ModelAPIError` Orange reported `details.transient=True` for a request that can never succeed. Callers are meant to retry on this flag (see the `errors.py` docstring), but today no server code reads it (pre-existing gap, §9). 2.75 #12108 added `ModelInvalidResponseError` ("sending the same request again often gets the same response"). 2.76 added `ModelSchemaTooComplexError` | [pydantic-ai-core.md §11 Exceptions](api-notes/pydantic-ai-core.md) (lists `ModelRequestRejectedError`; **misses** the 2.75 response errors) | no (found by review) | 0.5 h |
| 4 | `PydanticAIRuntime._map_error` and `agui._framework_code` check `ModelAPIError` **before** `UnexpectedModelBehavior` | 2.75 #12108: `ModelEmptyResponseError` / `ModelInvalidResponseError` subclass **both**. Without the change, an empty response became `OutputValidationFailed` (non-transient) with one model but `ModelUnavailable(transient=True)` behind a `FallbackModel`. In 2.71 the two classes were disjoint, so the order did not matter; the new order restores the old intent | [pydantic-ai-core.md §11, §13 FallbackModel](api-notes/pydantic-ai-core.md) | no (found by review) | 0.25 h |
| 5 | 12 parametrized tests (6 non-HTTP error types × single/fallback) plus 2 `public_error` assertions | lock in changes 3 and 4. Without the source change, 9 of the 12 new cases and the extended `public_error` test fail on 2.77 | none | no | 0.25 h |
| 6 | Stale version mentions: the `conversations.py` docstring (it also notes that harness 0.77 has its own SQLite store); "checked against 0.71.0" in `orange_core/skills/loader.py`; a comment in `test_models_presets.py` | docs only. The loader parity tests (`test_agrees_with_harness_parser`, `test_overlong_description_layering_matches_harness`) pass on 0.77 | [harness.md §3](api-notes/harness.md), [agui-and-web-stack.md](api-notes/agui-and-web-stack.md) | no | 0.1 h |

The adaptation code needs `pydantic-ai-slim >= 2.75` because it imports `ModelInvalidResponseError`, so it has to go in together with the pin bump.

Core diff (source only; tests and comments are in the patch file):

```diff
--- a/packages/orange-runtime/src/orange_runtime/errors.py
+++ b/packages/orange-runtime/src/orange_runtime/errors.py
-from pydantic_ai import ModelAPIError, ModelHTTPError
+from pydantic_ai import (
+    ModelAPIError,
+    ModelHTTPError,
+    ModelInvalidResponseError,
+    ModelQuotaExceededError,
+    ModelRequestRejectedError,
+)
+_PERMANENT_API_ERRORS = (ModelRequestRejectedError, ModelQuotaExceededError, ModelInvalidResponseError)
 def is_transient_api_error(exc: BaseException) -> bool:
     if isinstance(exc, ModelHTTPError):
         return exc.status_code in TRANSIENT_HTTP_STATUS
-    return isinstance(exc, ModelAPIError)  # connection errors, timeouts
+    if isinstance(exc, _PERMANENT_API_ERRORS):
+        return False
+    return isinstance(exc, ModelAPIError)  # connection errors, timeouts, empty responses
--- a/packages/orange-runtime/src/orange_runtime/runtime.py   (_map_error: block moved)
-        if isinstance(exc, UnexpectedModelBehavior):  ... return OutputValidationFailed(...)
         if isinstance(exc, FallbackExceptionGroup):   ... return ModelUnavailable(...)
         if isinstance(exc, ModelAPIError):            ... return ModelUnavailable(...)
+        if isinstance(exc, UnexpectedModelBehavior):  ... return OutputValidationFailed(...)
--- a/packages/orange-runtime/src/orange_runtime/agui.py      (_framework_code: same reorder)
+    if isinstance(error, ModelAPIError | FallbackExceptionGroup):  # first: empty responses are both (2.75+)
+        return ModelUnavailable.code
     if isinstance(error, UnexpectedModelBehavior):
         return OutputValidationFailed.code
-    if isinstance(error, ModelAPIError | FallbackExceptionGroup):
-        return ModelUnavailable.code
```

Error-mapping probe: OpenAI-compatible provider, real `build_model`, HTTP transport patched.

| Provider answer | 2.71 | 2.77 unadapted | 2.77 adapted |
|---|---|---|---|
| `choices: []`, one model | `RuntimeFailure` (IndexError, logged as "unexpected") | `OutputValidationFailed` | `ModelUnavailable(transient=True)` |
| `choices: []`, with fallback | `RuntimeFailure` (IndexError, no fallback) | `ModelUnavailable(transient=True)` after falling back | same |
| HTTP 400 | `ModelUnavailable(transient=False)` | same | same |
| HTTP 503 | `ModelUnavailable(transient=True)` | same | same |
| pre-send `ModelRequestRejectedError` (unit test) | (was HTTP 400 → non-transient) | `transient=True` | `transient=False` |

## 5. Deprecations, warnings and behaviour changes

All of the following were checked against the installed packages, not taken from the release notes alone.

| Topic | 2.71/0.71 | 2.77/0.77 | Effect on Orange |
|---|---|---|---|
| Deprecation warnings from Orange code | none | **none** (the warnings-as-errors sweep was clean) | none |
| `ModelRetry` in history | `ToolReturnPart(outcome='retried')`; `RetryPromptPart` deprecated | identical | none. The contract test asserts `outcome == "retried"`, as [pydantic-ai-core.md §0 #3](api-notes/pydantic-ai-core.md) and [harness.md §0](api-notes/harness.md) say |
| `run_stream_events` | async context manager | identical; new optional `compact=` kwarg (also on `run`/`iter`/`run_sync`) | none. Orange only reaches it through `AGUIAdapter` |
| First-run banner | 9 lines on **stderr**; `import orange_runtime` suppresses it | identical | none. [harness.md §0](api-notes/harness.md) and [agui-and-web-stack.md](api-notes/agui-and-web-stack.md) say "stdout"; that is wrong in both versions |
| Persisted chat (`ConversationRecord`, `ConversationEntry`, `ModelMessagesTypeAdapter`, `DeferredToolRequests`) | n/a | data written by 2.71 loads in 2.77, and **data written by 2.77 loads in 2.71** (rollback is safe) | the only new key is `ui_visibility: null` (ignored by 2.71) |
| DBOS step payloads | Orange-owned JSON (`durable.dump_agent_result`) | same | the durable-run compatibility notes in 2.75 and 2.77 (extra `realpath` journal calls, "let in-flight runs finish") **do not apply**: Orange uses no `DBOSDurability`, and no pydantic-ai types end up in checkpoints |
| Anthropic `temperature` with `anthropic==2.11` (API version 2026-10-21) | **sent** (that API version rejects it; latent bug) | dropped, with `UserWarning: Sampling parameters ['temperature'] are rejected...` (2.73 #12426, 2.76 #14420) | latent only: no Orange caller sets `AgentCall.temperature` today |
| Deprecated models (e.g. `claude-sonnet-4-5`, `claude-opus-4-5`) | none | `DeprecatedModelWarning` (a `UserWarning`) on requests (2.73 #14038) | server stderr noise if a user routes a role to such a model. Follow-up: send to logs or show in the Models page |
| Skills `missing_directories` default | `'error'` | `'skip'`; unreadable skills become `SkipReason='unreadable'` (0.77 #10524) | none: Orange passes `'skip'` explicitly, and its own loader already skipped unreadable skills (the harness now agrees). [harness.md §3](api-notes/harness.md) still shows `'error'` |
| Skills authority (0.75 #11837) | n/a | below-`'operator'` skills go through `list_skills`/`load_skill` | none: `LocalWorkspaceBackend` is `'operator'` |
| AG-UI `default_ui_visibility` (2.76 #14645) | n/a | new adapter and stream field | none: the base `UIAdapter` sets it on the stream after `build_event_stream()`, so Orange's override needs no change |
| AG-UI stream internals Orange touches (`_error`, `_get_timestamp`, `on_error`) | | unchanged (9 changed lines in `ag_ui/_event_stream.py`) | watch item (§6) |
| `ConversationStore` base | | one-line fix in the save logic (2.77 #14710); harness adds `pydantic_ai_harness.conversation_store.SqliteConversationStore` | none; adopting it is an option (§9). [agui-and-web-stack.md](api-notes/agui-and-web-stack.md) ("only InMemory ships") is now out of date for the harness |
| Usage counting | | Gemini through `OpenAIChatModel`: thinking tokens count as output (2.75), streamed totals are no longer summed (2.74) | budget numbers change for Gemini on OpenAI-compatible routes |

## 6. Vendoring into `third_party/` (plan rule: copy a module that changes too often)

**Nothing to vendor this time.**

- The surface Orange touches is about 45 public symbols (`Agent`, models, providers, exceptions, `ConversationStore`, `AGUIAdapter`/`AGUIEventStream`, `AskUser`, `Skills`, embeddings). Over 6 releases it changed **only additively**. The exception is the error hierarchy (§4), and that is core exception semantics, which cannot be vendored anyway because core raises them.
- Upstream churn over the same period: `pydantic_ai` changed 17.9k of 231k lines and `pydantic_ai_harness` 5.0k of 107k. The parts Orange uses changed much less: `ask_user` 27 lines, internal only; `ui/ag_ui/_event_stream.py` 9; `conversation_store.py` 2; `models/function.py` 0.
- Watch list. Vendor a module into `third_party/pydantic-ai-harness/<module>/` if it forces an Orange change in two monthly upgrades in a row:
  1. `OrangeAGUIEventStream` / `OrangeAGUIAdapter.build_event_stream`. These use private members (`_error`, `_get_timestamp`) and copy the base class's constructor arguments, which makes them the most fragile coupling. The AG-UI tests cover it.
  2. Harness `skills` (247 of 710 lines in `_capability.py` and 161 in `_loader.py` changed; authority logic and an untrusted-skills toolset were added). Orange passes every option explicitly. `orange-core/tests/skills/test_loader.py` imports the private `pydantic_ai_harness.skills._loader`.

## 7. Effort against the pass criterion (≤ 1 person-day)

| Step | Person-hours |
|---|---|
| Bump pins and the window, lock, sync | 0.25 |
| Run the suites and triage (1 real failure, 1 unrelated failure, 1 flake) | 0.5 |
| Fix the version test (**minimum needed for green**) | 0.25 |
| Read the compatibility notes of 5 releases (about 60 entries) and map them to Orange's surface | 2.0 |
| API-surface diff, persistence, banner, settings and error probes (first time; about 0.25 h next time with the scripts) | 1.0 |
| Error-classification adaptation, tests and docstrings | 1.0 |
| Re-run everything, lint, 2.76 cross-check | 0.25 |
| **Total** | **≈ 5.25 h ≈ 0.65 person-day: PASS** (green-only path ≈ 1 h) |

Writing this report is not included (about 1 h).

## 8. Notes for `docs/dev/api-notes/` (deltas found; files not edited by the drill)

- `pydantic-ai-core.md` §11: add `ModelEmptyResponseError` / `ModelInvalidResponseError` (2.75+, subclasses of both `ModelAPIError` and `UnexpectedModelBehavior`) and `ModelSchemaTooComplexError` (2.76+). Also add that `ModelRequestRejectedError` can be raised before a request is sent (2.77).
- `harness.md` §0 and `agui-and-web-stack.md`: the banner goes to **stderr**, not stdout.
- `harness.md` §3: the `missing_directories` default is `'skip'` from 0.77; `SkipReason` gains `'unreadable'`; `SkillCatalog.advice` is new.
- `agui-and-web-stack.md`: harness 0.77 ships SQLite, Postgres and MongoDB `ConversationStore` backends.

## 9. Recommendation for the next monthly upgrade

Orange merged the drill's adaptation in the 2.78.0 / 0.78.0 upgrade on 2026-12-10.
The checklist below records the original recommendation. The `m0-upgrade-drill.patch` file is historical
and must not be applied again.

1. **Target**: the newest pair that is at least 7 days old on the bump date. 2.76/0.76 qualifies from 2026-12-04 and 2.77/0.77 from 2026-12-05; this drill shows both pass with the patch. Move both packages together.
2. **Procedure** (about 1 to 2 h with this report as the checklist):
   1. `git apply docs/dev/m0-upgrade-drill.patch`, and edit the two pins if the chosen pair is not 2.77/0.77. The patch needs slim 2.75 or newer.
   2. Set the root `exclude-newer` to the bump date minus 7 days. Do **not** use `exclude-newer-package`.
   3. Run `uv lock --upgrade-package pydantic-ai-slim --upgrade-package pydantic-ai-harness` so that other dependencies stay put (upgrade those separately), then `uv sync --all-packages`.
   4. Run the commands in §2, including the warnings-as-errors sweep.
   5. Read the "Compatibility Notes" of every release since the last pin, looking for exceptions, `FallbackModel`, `UIAdapter`/AG-UI, `ConversationStore`, `Skills`, `AskUser` and `ModelSettings`. Update `docs/dev/api-notes/` (§8).
3. **In-flight work is safe across the upgrade**: DBOS checkpoints hold only Orange JSON, and stored chats load in both directions. No DBOS app-version bump or job drain is needed for this pair.
4. **Follow-ups (not needed for the upgrade)**:
   - **Pre-existing gap the drill found (orange-server, not caused by the upgrade).** `orange_server.jobs.context._is_transient` reads an *attribute*, `getattr(exc, "transient", False)`. The runtime puts the flag in `details["transient"]` instead. As a result, `ModelUnavailable` for a 429 or 503 is **never** retried inside a job step: `_is_transient(ModelUnavailable(details={"transient": True}))` returns `False`, verified. Only `AgentTimeout` is retried. Fix: read `exc.details.get("transient") is True` for `OrangeError`s, and add a server test that uses a runtime `ModelUnavailable`.
   - Commit `.github/` (still untracked) now that the canary can actually pass.
   - Add a golden-file test that loads a conversation record serialized by the previous pinned version, to automate the rollback check in §5.
   - Send `DeprecatedModelWarning` / `UnsupportedSettingWarning` to the server log or the Models page instead of stderr.
   - Consider letting HTTP-429 `ModelQuotaExceededError` count as non-transient as well. Today the HTTP status check wins, so it is retried.
   - Evaluate the harness `SqliteConversationStore` against Orange's own store at a later milestone. Orange's store has workspace layout, title and metadata columns, and WAL mode, so a switch needs a data migration and is not justified yet.
