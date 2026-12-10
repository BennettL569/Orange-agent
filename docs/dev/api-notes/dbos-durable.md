# DBOS 3.7 (SQLite) + pydantic_ai DBOS durability: developer notes

Versions: `dbos==3.7.0`, `pydantic-ai-slim==2.76.0`, Python 3.12, macOS.
Orange pins `dbos==3.6.0`, unchanged by the slim 2.78.0 / harness 0.78.0 upgrade.
Everything below was checked against the installed source and, unless marked **UNVERIFIED**,
by running probe scripts in
`/private/tmp/claude-501/-Volumes-CF700-Work-CC-Orange-agent/9299bf71-95a7-4efc-b7eb-fa827b914b4a/scratchpad/recon/dbos/`
(`p01_basic.py` … `p17_client_enqueue.py`; the recovery probes are `p04_recovery_driver.py` + `recov_worker.py`
and `p08_pai_recovery.py` + `pai_recov_worker.py`).

---

## 0. Surprises: read these first

| # | Finding | Impact |
|---|---|---|
| 1 | **`DBOS.transaction` no longer exists** (`hasattr(DBOS, "transaction") is False`). DBOS 3.0 removed the application database. Transactions now go through `SQLAlchemyDatasource.create(url)` + `@ds.transaction()`. | Old tutorials are wrong. |
| 2 | **`Queue("name")` raises** `DBOSException: Queue objects cannot be constructed directly`. Use `DBOS.register_queue(...)` / `await DBOS.register_queue_async(...)`, and only **after** `DBOS.launch()` (it writes to the DB; calling it before launch raises `System database accessed before DBOS was launched`). | Module-level `queue = Queue(...)` no longer works. |
| 3 | **Sync DBOS APIs raise `RuntimeError` when called on a running event loop** (e.g. `DBOS.list_workflows()` → `list_workflows() was called while an event loop is running. Use await list_workflows_async(...)`). | In FastAPI/async code use the `*_async` variants. |
| 4 | **`DBOSAgent` is deprecated.** Use the `DBOSDurability` capability: `Agent(..., name=..., capabilities=[DBOSDurability()])`, then call `agent.run()` inside your own `@DBOS.workflow`. | |
| 5 | **Plain function tools are NOT steps** under `DBOSDurability`. Only model requests, MCP I/O, and event-handler calls become steps. A tool with side effects must be decorated `@DBOS.step()` itself, or it re-runs on recovery. | |
| 6 | **Recovery only picks up PENDING workflows whose `executor_id` AND `application_version` AND app `name` all match** the new process. The default `application_version` is an MD5 of the workflow function sources, the dbos version and the app name, so **editing any `@DBOS.workflow` body orphans in-flight workflows with no error** (they stay PENDING forever). | Pin `application_version`. |
| 7 | **A second live process with the same `executor_id` on the same SQLite file "recovers" the first process's in-flight workflows.** In the probe, a step that was still running executed **twice in parallel**. | Only one process may run workflows per `executor_id`. |
| 8 | **SQLite has no LISTEN/NOTIFY**: `recv`, `get_event` and `handle.get_result` poll every `notification_listener_polling_interval_sec` (**default 1.0 s**). Measured latency: 1.01 s by default, 0.06 s with `0.05`. Recovery and `resume_workflow` go through an internal queue that polls every 1 s, and that interval can't be configured. | Set `notification_listener_polling_interval_sec: 0.05`. |
| 9 | `DBOS(config=...)` is a **process-wide singleton**. A second `DBOS(config=other)` **silently returns the existing instance and ignores the new config**. | |
| 10 | The default serializer is **pickle** (`'py_pickle'`). Workflow args and outputs must be picklable. A `threading.Lock` in an argument raises `TypeError: cannot pickle '_thread.lock' object`. | Pass ids and plain data. Renaming a class breaks old records. |

---

## 1. Imports

```python
from dbos import (
    DBOS, DBOSConfig, DBOSClient, SetWorkflowID, SetWorkflowTimeout, EnqueueOptions,
    Queue, WorkflowHandle, WorkflowHandleAsync, WorkflowStatus, SQLAlchemyDatasource,
)
from dbos import error as dbos_error            # dbos._error exceptions
from pydantic_ai.durable_exec.dbos import (
    DBOSDurability, StepConfig, ChildWorkflowConfig,   # current API
    DBOSAgent, DBOSModel,                              # deprecated wrapper / internals
)
```

---

## 2. Configuration for SQLite

`DBOSConfig` is a `TypedDict(total=False)`. These are the keys that matter for Orange (all verified):

```python
config: DBOSConfig = {
    "name": "orange",                                   # REQUIRED; 3-256 chars, [a-z0-9-_] only
    "system_database_url": "sqlite:////abs/path/dbos.sqlite",  # 4 slashes = absolute path
    "application_version": "orange-wf-1",               # PIN IT (see sec. 9)
    # "executor_id": "local",                           # default "local"; see sec. 9 before changing
    "log_level": "WARNING",                             # default INFO (chatty: migrations, banner)
    "notification_listener_polling_interval_sec": 0.05, # default 1.0; min 0.001; SQLite wait latency
    # "sys_db_pool_size": 20,                           # default 20
    # "run_migrations": True,                           # default True: creates/migrates the sqlite file
}
DBOS(config=config)
DBOS.launch()       # migrations, recovery scan, background threads; ~10-30 ms on SQLite
...
DBOS.destroy()      # classmethod; stops threads, disposes engine
```

- If `system_database_url` is omitted, DBOS uses `sqlite:///<name>.sqlite` relative to the **CWD**. Always pass an absolute path.
- The SQLite tables have no prefix (`workflow_status`, `notifications`, `streams`, `queues`, `operation_outputs`, …) and live in `main`. **Use a dedicated file** (e.g. `~/.orange/dbos.sqlite`). Don't share it with app tables.
- DBOS sets `isolation_level=IMMEDIATE`, `busy_timeout=30000` and `foreign_keys=ON` on every connection. It does **not** enable WAL (`PRAGMA journal_mode` → `delete`).
- `"database_url"` / `"application_database_url"` are rejected (removed in 3.0).
- Filtering `list_workflows(attributes=...)` raises on SQLite ("not supported on SQLite").

### Telemetry, Conductor and OTLP
- OTLP is **off by default** (`enable_otlp` unset ⇒ `disable_otlp=True`). Don't set `enable_otlp`/`otlp_*`.
- Conductor connects only if `conductor_key` is set (config or ctor). Don't set it, and don't set the `DBOS__CLOUD` env var.
- Verified with a socket guard (`p15_no_network.py`): DBOS launch + a workflow + a pydantic_ai `DBOSDurability` agent run made **0 outbound connections**. The line `To view and manage workflows, connect to DBOS Conductor at: https://console.dbos.dev/...` is only an INFO log.
- pydantic-ai prints a large ASCII banner on the first agent run. Set the env var `PYDANTIC_AI_NO_BANNER=1` to suppress it.

### Singleton and test reset
- `DBOS.__new__` keeps one global instance. `DBOS(config=B)` after `DBOS(config=A)` returns A (verified: `d2 is DBOS(config=config) -> True`).
- Decorators register into a global registry that **survives `DBOS.destroy()`**. `destroy()` followed by `DBOS(config=new_file)` and `launch()` works, and module-level workflows are still registered (verified).
- **Don't** use `DBOS.destroy(destroy_registry=True)` in tests. Afterwards, module-level workflows fail with `System database accessed before DBOS was launched`, even after a new launch (verified).
- After `destroy()`, calling a workflow raises `DBOSException: System database accessed before DBOS was launched`.

Verified pytest fixture (`p14_test_fixture.py`, 5 tests in 0.28 s):

```python
@pytest.fixture()
def dbos(tmp_path):
    DBOS.destroy()                     # in case a previous test leaked an instance
    DBOS(config={"name": "orange-test",
                 "system_database_url": f"sqlite:///{tmp_path / 'dbos.sqlite'}",
                 "log_level": "WARNING",
                 "notification_listener_polling_interval_sec": 0.01})
    DBOS.launch()
    yield DBOS
    DBOS.destroy()
```

---

## 3. Workflows and steps

```python
@DBOS.step()                       # retries_allowed=False, interval_seconds=1.0, max_attempts=3,
async def fetch(x: int) -> int:    # backoff_rate=2.0, should_retry=None, preemptible=False,
    return x * 2                   # timeout_seconds=None (preemptible/timeout: async steps only)

@DBOS.workflow()                   # name=None (defaults to __qualname__), max_recovery_attempts=100
async def wf(x: int) -> int:
    return await fetch(x) + 1
```

- Sync and async both work. Calling a workflow directly runs it inline and returns the result.
- A step called **outside** a workflow is a plain function call (verified: `step_one(100) -> 101`).
- `DBOS.workflow_id` is the current id, or `None` outside a workflow. `DBOS.step_id` is `None` in workflow code and an int inside a step. Step ids (`function_id`) start at 1.
- **Workflow code re-executes on recovery and only steps are memoized.** Keep workflow code deterministic.
- **Gotcha:** a *sync* `@DBOS.step` called from an *async* workflow runs on the **MainThread**, so it blocks the event loop (verified). Use async steps in async workflows.
- Step retries are verified: `@DBOS.step(retries_allowed=True, max_attempts=3, interval_seconds=0.1)` succeeded on attempt 3.
- An exception in a step propagates with its **original type** (`ValueError('boom')`). The workflow status becomes `ERROR`, and a later `handle.get_result()` re-raises `ValueError`.
- `@DBOS.workflow(name="orange.research")` sets a stable name. That is useful when another process enqueues by name (sec. 11).

### Workflow IDs and idempotency
```python
with SetWorkflowID("wf-fixed-1"):
    r1 = sync_wf(5)
with SetWorkflowID("wf-fixed-1"):
    r2 = sync_wf(5)          # returns the recorded result; steps NOT re-run (verified)
```

### Starting in the background
```python
h = DBOS.start_workflow(sync_wf, 7)               # WorkflowHandle (sync)
h.get_workflow_id(); h.get_result(); h.get_status().status   # 'SUCCESS'

with SetWorkflowID("async-fixed"):
    h = await DBOS.start_workflow_async(async_wf, 4)   # WorkflowHandleAsync
await h.get_result(); (await h.get_status()).status
hh = await DBOS.retrieve_workflow_async("wf-fixed-1")  # handle by id
```
`start_workflow_async` requires a coroutine workflow.

### Timeouts
`with SetWorkflowTimeout(1.0): h = await DBOS.start_workflow_async(wf_sleepy)` set the status to `CANCELLED`, and `get_result` raised `DBOSAwaitedWorkflowCancelledError`. However, a running `DBOS.sleep_async(5)` was **not** interrupted: the error arrived after 5.0 s. Cancellation takes effect at step boundaries.

---

## 4. Messaging: send/recv, events, streams

```python
@DBOS.workflow()
async def waiter() -> str:
    await DBOS.set_event_async("phase", "waiting")
    msg = await DBOS.recv_async("approve", timeout_seconds=30)   # None on timeout
    await DBOS.set_event_async("phase", f"got:{msg}")
    return f"approved={msg}"

with SetWorkflowID("w1"):
    h = await DBOS.start_workflow_async(waiter)
await DBOS.get_event_async("w1", "phase", timeout_seconds=10)   # 'waiting'
await DBOS.send_async("w1", "yes", topic="approve")              # works from OUTSIDE any workflow
await h.get_result()                                             # 'approved=yes'
await DBOS.get_all_events_async("w1")                            # {'phase': 'got:yes'}
```
Signatures: `send(destination_id, message, topic=None, *, idempotency_key=None, ...)`, `recv(topic=None, timeout_seconds=60)`, `set_event(key, value)`, `get_event(workflow_id, key, timeout_seconds=60)`.

- `recv` / `set_event` must be called **in workflow code**: `recv() must be called from within a workflow`.
- `recv` and `get_event` return **`None` on timeout**. They don't raise (verified).
- **Sending to a workflow id that doesn't exist yet raises `DBOSNonExistentWorkflowError`.** Messages sent after the workflow starts but before it reaches `recv` are buffered (verified).
- Sending twice with the same `idempotency_key` delivers only once (verified).
- `recv` takes **two** step ids (`DBOS.recv` + `DBOS.sleep`, visible in `list_workflow_steps`).
- Streams work from workflow code **and from inside steps**: `await DBOS.write_stream_async(key, value)`, `await DBOS.close_stream_async(key)`, and reading with `async for v in DBOS.read_stream_async(workflow_id, key)` (verified in `p09`). Reading ends when the stream is closed or the workflow terminates.

---

## 5. Queues

```python
# after DBOS.launch():
q = await DBOS.register_queue_async("research", worker_concurrency=2, polling_interval_sec=0.1)
with SetWorkflowID("q-0"):
    h = await q.enqueue_async(task_wf, 0)
h2 = await DBOS.enqueue_workflow_async("research", task_wf, 99)   # by queue name
await DBOS.retrieve_queue_async("research"); await DBOS.list_queues_async()
```
- `register_queue(name, *, worker_concurrency=None, global_concurrency=None, limiter={"limit": int, "period": float}, polling_interval_sec=1.0, on_conflict="update_if_latest_version", partition_*...)`. `concurrency=` is deprecated in favour of `global_concurrency=`.
- Queue config is **persisted in the system DB** and upserted on each register.
- Verified: 7 jobs of 0.2 s each with `worker_concurrency=2` reached a max concurrency of 2. `status.queue_name == "research"`.
- Names starting with `_dbos_` are reserved.

---

## 6. Child workflows

Calling a workflow from a workflow, or starting one with `DBOS.start_workflow_async` inside a workflow, makes it a **child**. Its id is `f"{parent_id}-{function_id}"`:

```python
@DBOS.workflow()
async def parent_wf(n: int) -> list[int]:
    a = await child_wf(n)                                   # child id parent-1-1
    hs = [await DBOS.start_workflow_async(child_wf, i) for i in range(3)]
    return [a, *[await h.get_result() for h in hs]]
# parent steps: (1,'child_wf','parent-1-1'), (2,'DBOS.getResult',...), (3,'child_wf','parent-1-3'), ...
await DBOS.list_workflows_async(parent_workflow_id="parent-1")
```

---

## 7. Inspect, cancel, resume, fork

```python
await DBOS.list_workflows_async(status="PENDING", name="research", limit=50, sort_desc=True,
                                load_input=False, load_output=False)  # also workflow_ids=, app_version=, executor_id=, queue_name=, parent_workflow_id=, workflow_id_prefix=
await DBOS.list_workflow_steps_async(wf_id)   # [{'function_id','function_name','output','error','child_workflow_id','started_at_epoch_ms','completed_at_epoch_ms',...}]
st = await DBOS.get_workflow_status_async(wf_id)   # WorkflowStatus or None
# st.status in PENDING|ENQUEUED|SUCCESS|ERROR|CANCELLED|MAX_RECOVERY_ATTEMPTS_EXCEEDED|DELAYED|SUSPENDED
# fields: workflow_id, name, status, input, output, error, app_version, executor_id, queue_name,
#         parent_workflow_id, recovery_attempts, created_at, updated_at, completed_at, ...
await DBOS.cancel_workflow_async(wf_id)       # cancel_children=False
h = await DBOS.resume_workflow_async(wf_id)   # -> handle; re-enqueued on internal queue
h = await DBOS.fork_workflow_async(wf_id, start_step, application_version=...)  # NEW workflow id
```
Verified cancel/resume flow (`p02`):
- After `cancel_workflow_async`, the status was `CANCELLED` and `get_result` raised `DBOSAwaitedWorkflowCancelledError`. The running execution also logs a noisy `ERROR ... Exception encountered in asynchronous workflow`, which is harmless.
- 3 of the 10 steps were done when it was cancelled. After `resume_workflow_async`, the workflow finished with only the remaining 7 executed (10 steps total), status `SUCCESS`.
- `fork_workflow(id, start_step)` copies the checkpoints **before** `start_step` and re-executes from it under a **new id**. With `start_step=1`, every step re-ran.

---

## 8. Transactions on SQLite: `SQLAlchemyDatasource`

`@DBOS.transaction` is gone. A datasource is a separate DB with its own checkpoint table:

```python
ds = SQLAlchemyDatasource.create(f"sqlite:///{APPDB}")  # creates dbos_datasource_migrations + datasource_outputs tables

@ds.transaction()                    # isolation_level="SERIALIZABLE" default; sync functions only
def add_note(body: str) -> int:
    s = ds.sql_session()             # Session of the current transaction
    s.execute(sa.text("INSERT INTO notes (body) VALUES (:b)"), {"b": body})
    return s.execute(sa.text("SELECT count(*) FROM notes")).scalar_one()

@DBOS.workflow()
def note_wf(body: str) -> int:
    return add_note(body)
```
Verified on SQLite: re-running with the same `SetWorkflowID` returned the recorded value with **no double insert**. The step appears as `(1, 'add_note')`. There is an async variant, `AsyncSQLAlchemyDatasource`, which needs an async driver such as `aiosqlite`. **UNVERIFIED**: `aiosqlite` is not installed.

---

## 9. Recovery: verified with SIGKILL

### Probe (`p04_recovery_driver.py` + `recov_worker.py`)
Workflow: `step1 → step2 → set_event → recv("go") → step3`. The run went like this:
1. Process A starts it with id `recov-1`.
2. The driver SIGKILLs A.
3. A new process B launches DBOS on the same SQLite file and does nothing else.
4. A third process sends the message with `DBOSClient`.

| Scenario | Result |
|---|---|
| A: kill while waiting in `recv` | **Recovered automatically.** B's log: `Recovering 1 workflows from application version …`. The workflow body re-ran, `step1` and `step2` were **not** re-executed, and `recv` waited again. After `send` it finished: `'s1,s2,s3:approved'`, `recovery_attempts=2`. |
| B: kill in the middle of `step2` | `step1` was not re-run. **`step2` was re-executed** because it never checkpointed, so steps are at-least-once. Then the workflow completed. |
| C: `application_version` v1 → v2 | **Not recovered.** `No workflows to recover from application version v2`. The workflow stays `PENDING` forever with no error. |
| D: `executor_id` exec-A → exec-B | **Not recovered** (same silent PENDING). |
| E: pinned `application_version="v1"` in both | Recovered (same as A). |

Timing on SQLite (M-series Mac):
- Spawn to DBOS launched: about 0.2 s, mostly Python and imports. `launch()` itself takes about 10 ms.
- **Launched to workflow back at `recv`: about 1.0 s.** Recovery re-enqueues onto DBOS's internal queue, which polls every 1 s.
- Spawn to back at `recv`: about 1.2 s.
- `send` to result: about 0.06 s (with `polling_interval_sec=0.05`).

### Rescuing orphaned workflows (`p05_rescue.py`)
- **Version mismatch.** `resume_workflow` from a v2 process set the status to `ENQUEUED`, but the row keeps `app_version=v1`, so it **never ran** (timed out). `fork_workflow_async(id, start_step, application_version=DBOS.application_version)` did work: it created a new id that ran to completion.
- **Executor mismatch.** `await DBOS.recover_workflows_async(["exec-A"])` from exec-B adopted the workflow and it completed. Completed steps were not re-run.

### Non-determinism (`p11_nondeterminism.py`)
With a pinned version, I swapped the order of two steps between the crash and the recovery. The workflow went to **`ERROR`** with `DBOSUnexpectedStepError: ... function step1 was recorded when step2 was expected`. This is terminal.

### Two live processes on one SQLite file (`p10*.py`)
- **Same `executor_id`.** On launch, B "recovered" A's live workflow, and A's queue thread picked it up again. A step that was in progress in A ran **twice concurrently** (`STEP2 started` ×2, `STEP2 executed` ×2). Only one final result was recorded, because owner fencing kicked in: `Workflow … is no longer owned by this execution`.
- **Different `executor_id`.** B didn't touch A's workflow.

### Rules for Orange
1. Pin `application_version` explicitly, e.g. `"orange-wf-<N>"`, and bump it only on a deliberate breaking change to a workflow's step sequence.
   - The auto version hashes only `@DBOS.workflow` sources (from source: `compute_app_version`). Changing a step body, the agent's tools or the prompt doesn't change the hash, but it can still change the step sequence. So the auto version gives no real protection, and it silently orphans in-flight work on every edit of a workflow body.
2. Keep `name` stable. Recovery also filters on application name.
3. Exactly **one** process per `executor_id` executes workflows: the local server. The CLI and other tools talk to it through HTTP or `DBOSClient` (sec. 11).
   - If two kinds of worker must coexist, give each a **stable**, distinct `executor_id`. A random id per process means nothing ever recovers.
4. Side-effecting steps must be idempotent: a step that was interrupted re-runs.
5. `max_recovery_attempts` defaults to 100, after which the status becomes `MAX_RECOVERY_ATTEMPTS_EXCEEDED`. **UNVERIFIED** by running.

---

## 10. Latency and polling knobs on SQLite

| What | Knob | Default | Measured |
|---|---|---|---|
| `recv`, `get_event`, in-process `handle.get_result` | `notification_listener_polling_interval_sec` (config) | 1.0 s | 1.013 s default; 0.057 s at 0.05 |
| `DBOSClient` handle `get_result` | `get_result(polling_interval_sec=...)` | 1.0 s | 1.016 s default; 0.064 s at 0.05 |
| User queue dequeue | `register_queue(..., polling_interval_sec=)` | 1.0 s | – |
| Recovery at launch, `resume_workflow` | internal queue (fixed) | 1.0 s | about 1.0 s |
| `read_stream` | `read_stream(..., polling_interval_sec=)`, else config value | config | – |
| Scheduler | `scheduler_polling_interval_sec` | 30 s | – |

`use_listen_notify` only matters for Postgres.

---

## 11. `DBOSClient`: out-of-process control (CLI side)

`DBOSClient` talks only to the system DB. It doesn't call `DBOS.launch()` and doesn't run workflow code.

```python
from dbos import DBOSClient, EnqueueOptions
client = DBOSClient(system_database_url=f"sqlite:///{db}")        # application_name=... optional
client.send("recov-1", "approved", topic="go")
h = client.retrieve_workflow("recov-1"); h.get_result(polling_interval_sec=0.05); h.get_status()
client.list_workflows(...); client.list_workflow_steps(id); client.cancel_workflow(id); client.resume_workflow(id)
opts: EnqueueOptions = {"workflow_name": "orange.research", "queue_name": "orange", "workflow_id": "cli-job-1"}
h = client.enqueue(opts, "perovskites")     # executed by the server process listening on queue "orange"
client.destroy()
```
Verified (`p17_client_enqueue.py`):
- A CLI process enqueued `orange.research` into a live server process's queue and got the result in about 1.2 s.
- It worked both with and without `application_name=`.
- When `app_version` is unset, the job is dequeued only by an executor running the **latest** registered version.

All client methods have `*_async` twins.

---

## 12. pydantic_ai DBOS integration (`pydantic_ai.durable_exec.dbos`)

### Current API: the `DBOSDurability` capability
```python
DBOSDurability(
    *, models: Mapping[str, Model] | None = None,      # extra models for run-time switching (keyed)
    event_stream_handler=None,                          # runs inside steps (see below)
    name: str | None = None,                            # default: agent.name; prefixes step names
    model_step_config: StepConfig | None = None,        # {'retries_allowed','interval_seconds','max_attempts','backoff_rate'}
    event_stream_handler_step_config: StepConfig | None = None,
    mcp_step_config: StepConfig | None = None,
    parallel_execution_mode: Literal['sequential','parallel_ordered_events'] = 'parallel_ordered_events',
    register_legacy_workflows: bool = False,            # only for migrating in-flight DBOSAgent runs
)
```
Requirements:
- The agent needs a `name` (or pass `DBOSDurability(name=...)`). Otherwise you get `UserError: An agent needs to have a unique name in order to be used with DBOS…` (verified).
- The model is set at construction time. A run-time `model=` must be a key or instance registered in `models=` (from source).
- `MCPToolset`s need an explicit unique `id=`. MCP and dynamic toolsets **can't be passed at run time** (`agent.run(toolsets=[mcp])`) and must be on the agent (from source: `unsupported_runtime_toolset_kinds={'mcp','dynamic'}`). **UNVERIFIED** by running.
- Construct agents at import time, **before `DBOS.launch()`**. An agent built after launch did work for new runs (verified in `p13`), but recovery may dequeue a workflow before the agent's steps are registered.
- Outside a workflow the capability is transparent, so `await agent.run(...)` is a normal run (verified).

### What becomes a step (verified via `list_workflow_steps`)
| Operation | Step name |
|---|---|
| model request (`run`) | `{name}__model.request` |
| model request (streaming / with handler / `run_stream`) | `{name}__model.request_stream` |
| each tool event when `event_stream_handler` is set | `{name}__event_stream_handler` |
| MCP calls | `{name}__mcp_server__{id}.call_tool` / `.get_tools` (from source) |
| function tool with `dbos` child-workflow metadata | child workflow `{name}__function_toolset__{toolset_id}.call_tool__child_workflow` |
| **plain function tool** | **nothing: it runs in workflow code** |
| function tool decorated `@DBOS.step()` | the step's own name (e.g. `step_tool`) |

Step names are persisted compatibility data. Renaming the agent or a toolset `id` breaks recovery of in-flight runs.

### Minimal verified example (`p07_pai_basic.py`)
```python
import os; os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")
from dbos import DBOS, SetWorkflowID
from pydantic_ai import Agent
from pydantic_ai.models.test import TestModel
from pydantic_ai.durable_exec.dbos import DBOSDurability

agent = Agent(TestModel(), name="research_agent",
              instructions="You are a research assistant.",
              capabilities=[DBOSDurability()])

@agent.tool_plain
def plain_tool(q: str) -> str:            # NOT a step: re-runs on recovery
    return f"plain:{q}"

@agent.tool_plain
@DBOS.step()                               # decorator order: tool_plain OUTSIDE, DBOS.step INSIDE
async def step_tool(q: str) -> str:       # checkpointed
    return f"step:{q}"

@DBOS.workflow()
async def run_agent(prompt: str) -> str:
    result = await agent.run(prompt)
    return result.output

DBOS(config={"name": "orange-probe", "system_database_url": f"sqlite:///{DB}",
             "log_level": "WARNING", "notification_listener_polling_interval_sec": 0.05})
DBOS.launch()
with SetWorkflowID("agent-1"):
    out = await run_agent("find papers")
# steps: 1 research_agent__model.request | 2 step_tool | 3 research_agent__model.request
```
- Returning the whole `AgentRunResult` from a workflow also works, because it pickles. Prefer returning `result.output` or ids.
- Structured `output_type=PydanticModel` works.
- Non-picklable `deps` (e.g. one holding a `threading.Lock`) are fine **as long as they are created inside the workflow** and not passed as workflow args. DBOS steps run in-process, and pydantic-ai uses `IDENTITY_CODEC`, so nothing is serialized across steps (verified in `p13`).

### Agent recovery and human-in-the-loop inside a tool (`p08_pai_recovery.py`)
A plain (non-step) tool runs in workflow code, so it can block durably on `DBOS.recv_async`:

```python
@agent.tool_plain
async def ask_human(question: str) -> str:
    return str(await DBOS.recv_async("approval", timeout_seconds=600))
```
The run used a `FunctionModel` doing `fetch_paper` (a `@DBOS.step`), then `ask_human`, then the final text. It was SIGKILLed while waiting in `ask_human`. A new process recovered automatically and was back waiting about 1.5 s after spawn. Then a `DBOSClient.send(..., topic="approval")` finished it: `done: paper-about-graphene / yes, include`.
- Log: `MODEL call #1`, `MODEL call #2` and `FETCH executed` happened **once** in the first process. After recovery only `ASK waiting` (workflow code re-runs), `MODEL call #3` and `WF done` appeared.
- Steps: `model.request`, `fetch_paper`, `model.request`, `DBOS.recv`, `DBOS.sleep`, `model.request`.
- Caveat: with the default `parallel_execution_mode='parallel_ordered_events'`, tool calls in one model response run concurrently. Tools that start steps or `recv` in parallel could get step ids in a different order on replay. For HITL tools prefer `parallel_execution_mode='sequential'`, or make sure only one such tool runs per response. **UNVERIFIED** for parallel replay.

### Streaming events to the UI (`p09_pai_stream.py`)
```python
async def handler(ctx, events):
    async for ev in events:
        await DBOS.write_stream_async("events", type(ev).__name__)   # allowed inside steps
agent = Agent(TestModel(), name="streamer",
              capabilities=[DBOSDurability(event_stream_handler=handler,
                  model_step_config=StepConfig(retries_allowed=True, max_attempts=3, interval_seconds=1.0))])
# outside: async for v in DBOS.read_stream_async(wf_id, "events"): ...
```
Verified output: `PartStartEvent, PartEndEvent, FunctionToolCallEvent, FunctionToolResultEvent, PartStartEvent, FinalResultEvent, PartDeltaEvent…`.
- Model events are handled **live inside** the `model.request_stream` step, and tool events in `__event_stream_handler` steps.
- If a step re-executes after a crash, its stream writes may be duplicated. Consumers should tolerate duplicates.
- `async with agent.run_stream(prompt) as s: await s.get_output()` inside a workflow also works.

### Tool as a DBOS child workflow (`p16_pai_child_wf.py`)
```python
tools = FunctionToolset(
    [Tool(deep_search, metadata={"dbos": {"child_workflow": {"workflow_timeout_sec": 60}}})],
    id="research_tools")                       # id REQUIRED; tool must be async
agent = Agent(TestModel(), name="cw_agent", toolsets=[tools], capabilities=[DBOSDurability()])
```
This creates child workflow `cw-1-2`. Its own steps (`fetch`, `fetch`) checkpoint inside it. Use it for long multi-step tools.

### Deprecated `DBOSAgent`
`DBOSAgent(Agent(TestModel(), name="legacy_agent"))` emits a `PydanticAIDeprecationWarning`. `await legacy.run("hello")` is itself a workflow named `legacy_agent.run`, with steps `legacy_agent__model.request` (verified). Don't use it in new code.

---

## 13. Recommended Orange setup (summary)

```python
DBOS_CONFIG: DBOSConfig = {
    "name": "orange",
    "system_database_url": f"sqlite:///{ORANGE_HOME}/dbos.sqlite",   # separate file, absolute path
    "application_version": "orange-wf-1",                            # bump manually
    "log_level": "WARNING",
    "notification_listener_polling_interval_sec": 0.05,
}
```
- Only the FastAPI server process calls `DBOS(config)` + `launch()` (in the lifespan) and `destroy()` on shutdown. The CLI uses HTTP or `DBOSClient`.
- In async code, call only `*_async` DBOS APIs.
- Make every side-effecting tool a `@DBOS.step()` or child workflow. HITL goes through `recv_async` in workflow-level tools, and progress through `set_event_async` / `write_stream_async`.
- Pass only picklable, stable data across workflow boundaries (ids, pydantic models), and keep class paths stable.

## 14. UNVERIFIED items
- `AsyncSQLAlchemyDatasource` on SQLite (needs `aiosqlite`).
- Reaching `MAX_RECOVERY_ATTEMPTS_EXCEEDED`.
- Determinism of parallel tool calls that start steps, on replay.
- MCP toolsets under `DBOSDurability` (naming and the run-time rejection are from source only).
- `run_sync` inside a sync workflow.
- `DBOS.patch` / `deprecate_patch` for in-place workflow migrations.
- WAL mode via a custom `system_database_engine`.
