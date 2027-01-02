/**
 * The SSE allow-list must equal the event types core registers: frames are named
 * (`event: <type>`) and EventSource silently drops names without a listener, while listening for
 * types that never occur hides a stale contract.
 *
 * `KNOWN_EVENT_TYPES` is now the generated `EVENT_TYPES` (sdk/src/events.generated.ts, exported from
 * schemas/events/*.schema.json, which come from the core payload models). This test still scrapes the
 * core constants directly, so it cross-checks the generated list against the source of truth.
 */
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';
import { KNOWN_EVENT_TYPES } from '@orange/sdk';

const core = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../../../packages/orange-core/src/orange_core');
const TYPE = /^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$/;

/** Domain registries (`register_slice` modules, events/registry_modules.py) that declare types as constants. */
const REGISTRIES = [
  'points/events.py',
  'questions/events.py',
  'budget/events.py',
  'explore/events.py',
  'venues/events.py',
  'kb/events.py',
  'experiments/events.py',
  'plans/events.py',
  'papers/events.py',
  'references/events.py',
  'datasets/events.py',
];

/** Event types declared by core: module constants in the registries plus the foundation reducers. */
function coreEventTypes(): Set<string> {
  const found = new Set<string>();
  for (const rel of REGISTRIES) {
    const text = fs.readFileSync(path.join(core, rel), 'utf8');
    for (const m of text.matchAll(/^[A-Z][A-Z0-9_]* = "([^"]+)"$/gm)) if (TYPE.test(m[1]!)) found.add(m[1]!);
  }
  for (const rel of ['workspace.py', 'events/foundation.py']) {
    const text = fs.readFileSync(path.join(core, rel), 'utf8');
    for (const m of text.matchAll(/type="([a-z_]+\.[a-z_.]+)"/g)) found.add(m[1]!);
    for (const m of text.matchAll(/"([a-z_]+\.[a-z_]+)": _on_/g)) found.add(m[1]!);
  }
  return found;
}

describe.skipIf(!fs.existsSync(core))('KNOWN_EVENT_TYPES vs core', () => {
  it('reads every slice module core loads', () => {
    const modules = fs.readFileSync(path.join(core, 'events/registry_modules.py'), 'utf8');
    const listed = [...modules.matchAll(/"orange_core\.([a-z_]+)\.events"/g)].map((m) => `${m[1]}/events.py`);
    expect(listed.length).toBeGreaterThan(0);
    expect([...listed].sort()).toEqual([...REGISTRIES].sort());
  });

  it('lists every event type core emits', () => {
    const types = coreEventTypes();
    expect(types.has('approval.reviewed')).toBe(true);
    expect(types.size).toBeGreaterThan(35);
    const missing = [...types].filter((t) => !(KNOWN_EVENT_TYPES as readonly string[]).includes(t));
    expect(missing).toEqual([]);
  });

  it('lists no type core does not declare', () => {
    const types = coreEventTypes();
    const stale = KNOWN_EVENT_TYPES.filter((t) => !types.has(t));
    expect(stale).toEqual([]);
    expect(new Set(KNOWN_EVENT_TYPES).size).toBe(KNOWN_EVENT_TYPES.length);
  });
});
