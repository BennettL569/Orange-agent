# Orange event log schemas

JSON Schemas (draft 2020-12) of the authoritative event log (`.orange/events/YYYY-MM.jsonl`) and the
SSE stream (ARCHITECTURE.md §4, §7; plan §5.19). They are **generated** by
`uv run python scripts/export_schemas.py`; do not edit them by hand.
`uv run python scripts/export_schemas.py --check` fails when they are stale.

## Source of truth (a deliberate design decision)

The **Pydantic payload models are the Python types and the single source of truth**. Each event type's
`data` is described by a model registered in `orange_core.events.payloads`:

* foundation (`workspace.*`, `config.changed`) — `orange_core/events/foundation_payloads.py`;
* each domain — `<domain>/event_payloads.py`, registered when `<domain>/events.py` is imported by
  `load_all_slices()` (the budget models live in `budget/events.py` itself).

The JSON Schemas here are **exported from those models**, and the web SDK's TypeScript types
(`web/sdk/src/events.generated.ts`) are **generated from these exported schema files** — not from the
models directly. `export_schemas.py --check` fails when any of the three drift apart. This is the same
model-first approach the repo uses for every other schema. Nobody should hand-edit the JSON files or
the generated TS.

## Files

| File | Describes |
|---|---|
| `envelope.schema.json` | the envelope as persisted and streamed: `seq`, `v`, `id`, `ts`, `type`, `actor`, optional `subject`, `data`, optional `idem`, plus extra envelope keys such as `bend` (the batch-end marker). `v` is the event log's format version (`ENVELOPE_VERSION`) — the event log's `schema_version` in the sense of plan §5.19. A log whose `v` is newer than this Orange opens read-only. |
| `<type>.schema.json` | one complete event of that type (e.g. `point.created.schema.json`): `allOf` the envelope, plus `type` fixed to the event type and `data` validated by the payload model. |

Every payload model uses `extra="allow"` (a newer Orange may add fields; reducers ignore unknown keys)
and `use_attribute_docstrings=True` (the attribute docstrings become the schema and TS descriptions).
A field is required only when every emitter always writes it; nullable fields default to `None`.

## Strict test mode

`ORANGE_STRICT_EVENT_PAYLOADS=1` (also `true` / `yes`) makes `EventStore.append` validate every event's
`data` against its model before writing, raising `EventPayloadError` on a mismatch. The autouse
`_orange_isolation` fixture sets it, so the suite checks that the models accept what the code really
writes — except for tests that opt out explicitly with `monkeypatch.delenv` (store-mechanics and
reducer-robustness tests whose synthetic or deliberately malformed payloads are the point;
`grep ORANGE_STRICT_EVENT_PAYLOADS` lists them). It is off by default: production behaviour and
performance do not change.

## TypeScript

`web/sdk/src/events.generated.ts` is generated from these schema files: `EventEnvelope`,
`EventEnvelopeActor`, one interface (or type alias) per payload named after the model title, the nested
`$defs`, an `EventDataByType` map, `EventType`, `EVENT_TYPES` and `TypedOrangeEvent`. `KNOWN_EVENT_TYPES`
in the SDK's `types.ts` is the generated `EVENT_TYPES`; `contract.ts` (`EventContract`) checks the
generated envelope and `job.progress` payload against the hand-written `OrangeEvent` /
`JobProgressEventData`.

## Adding an event type

1. Declare the event-type constant in the owning `<domain>/events.py` (keep the `NAME = "agg.verb"`
   form; the web test scrapes it) and add the reducer.
2. Write a payload model in `<domain>/event_payloads.py` (derive it from the reducers **and** every
   emitter; accept every shape ever written, including the frozen sample workspaces), give its
   attributes short docstrings, and register it in `register_payloads()`.
3. Run `uv run python scripts/export_schemas.py` to regenerate the schemas, the index and the TS.
4. Run the test suite with strict payload mode (the default in tests) and `pnpm --dir web typecheck`.
