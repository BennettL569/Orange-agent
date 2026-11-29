# REST/SSE expectations of the web UI (from the web build, 2026-11-27)

The server must match this exactly (it extends docs/dev/ARCHITECTURE.md §7). The UI tolerates both `{items:[...]}` and bare arrays for lists, but the server should return `{items:[...]}`.

## Endpoints (base `/api`; mutating requests send header `X-Orange-Client: web`; errors as `{error:{code,message,details}}`)
| Endpoint | Request → response |
|---|---|
| `GET /version` | `{name, version, api_version: 1}` |
| `POST /auth/session` | `{code}` → 204 + cookie |
| `GET/POST /workspaces` | `{items}` / `{path, init, name?, locale?}` |
| `GET /workspaces/{ws}` | summary with `counts_by_status`, `open_questions`, `running_jobs[]`, `budget`, **`last_seq`** (the stream resumes from it) |
| `GET/PATCH …/config` | orange.toml; the UI reads `budget.{currency, usd_to_cny, …}`, `venues.targets`, `explore`, `points` |
| `GET/PUT …/direction` | PUT `{text, revision}`, where `revision` is the one the edit was based on; a stale one gets 409 `conflict`. GET may include **`subdirections: [{id, title, summary?, heat?, competition?, compute?, venue_match?, selected}]`** |
| **`POST …/direction/subdirections`** | `{selected: [ids], revision}` → Direction (new) |
| `POST …/direction/scan` | `{}` → Job |
| `GET …/points?archived=&status=&origin=` | `{items: [core PointSummary]}`; please add **`needs_human_review: bool`** |
| `GET …/points/{pid}` | core ResearchPoint plus computed **`composite`, `primary_target`, `legacy_scores`** |
| `POST …/points` | **`{idea, title?, hypothesis?, papers?[], venue?}`** → ResearchPoint |
| `POST …/points/{pid}/{verify\|select\|archive\|restore\|pin\|unpin\|pause\|resume}` | `{revision, reason?}`; **select also sends `direction_confirmed: true, primary_venue`**. `verify` maps to core `enqueue` / `request_verify` / `retry` depending on status. 409 code `conflict` only for a stale revision; refusals are `point.invalid_transition` with `details.reason` |
| `GET …/questions?status=open\|answered\|all`, `POST …/questions/{qid}/answer` | `{answer, option_index?}` (answer may be "option — note") |
| `GET/POST …/jobs`, `GET …/jobs/{jid}`, `POST …/jobs/{jid}/{pause\|resume\|cancel}`, `GET …/jobs/{jid}/report` | explore params `{hours, budget, max_rounds, depth, gpu_hours?, prevent_sleep}`; `job.progress` data `{progress, state?}`; report is `text/markdown` or `{markdown}`. Please use code `job.already_running` for a second exploration |
| `GET …/venues`, `GET …/budget` | `{profiles, targets: [{id, priority}]}` / `{currency, limit, spent, by_role, by_stage, by_point}` |
| `GET /models`, `GET/PUT /models/routing` | PUT `{scope, workspace?, roles: {role: model\|null}}` |
| `GET/POST /providers`, **`PUT /providers/{id}/key`**, `POST /providers/{id}/test` | key upsert `{api_key}` → ProviderInfo with `key_present: true`; works for presets; key never echoed |
| `GET/POST /apis`, `POST /apis/{id}/test` | `{id, kind, api_key?, mailto?}` |
| `POST /providers` `{…, self_hosted?}`, `PUT /providers/{id}/self_hosted` | ProviderInfo also carries `locality` (`this_machine` / `own_server` / `remote`), `self_hosted`, `self_hosted_issue` (`stale` / `vendor_host` / `plain_http_public`: a flag that does not count), `can_self_host` (show the "Mark as my server" button; also for preset-based providers), `server_host` (Settings → providers shows "Your server <host>") |
| `GET /compute/backends?workspace=`, `PUT/DELETE /compute/backends/{id}`, `POST /compute/backends/{id}/test` | Settings → Compute servers: `{items: [ComputeBackend], kinds, default?}`; PUT `{kind, host, user?, port?, identity_file?, jump_host?, remote_workdir?, label?, notes?, replace}` (no password field; unknown fields → 422); test → CheckReport `{ok, latency_ms, os, arch, python, cpus, memory_gb, gpus, code?, details, warnings}` (failures are `ok: false`, rendered with `errors.<code>` + `details`) |
| `GET …/runs?point=` | point detail → Runs (read-only): `{items: [RunSummary]}` with `mark`, `provenance`, `missing_provenance`, `metrics`, `citable` (see docs/dev/COMPUTE.md) |
| `GET …/budget/report` | Settings → Budget → cost baseline: `{currency, target: {target, p50, verifications, status: pass\|fail\|no_data}, per_point, per_point_all_in, per_verification: {units, cost, tokens, literature: {p50, p90, …}}, sources, totals.literature, notes}` (docs/dev/COST-BASELINE.md) |
| `POST …/papers:pack`, `GET …/papers/packs/{name}` | point detail → Writing package, board → List view → ticked points: body `{points, zip: true}` → 201 `{name, path, relative_path?, zip, in_workspace, manifest: {references.included, runs.included, …}, warnings: [{code, point_id?, detail?}]}`; the download link is `GET …/papers/packs/{name}` (docs/dev/WRITING-PACK.md) |
| `GET …/events?since=` | named frames `id: <seq>` / `event: <type>`. Seq must be contiguous: any gap makes the UI refetch everything. Please also send the type inside the data (or unnamed frames) so new types aren't silently dropped |
| `POST …/chat` (AG-UI) | must return HTTP 401 when the session expires; approvals as interrupts with ids `int-<toolCallId>` and payload `{approved, reason?}` |

See also web/sdk/src/types.ts, web/sdk/src/normalize.ts and web/app/src/mocks/backend.ts (the mock backend is an executable reference of these shapes).
