/**
 * The SSE allow-list must cover every event type core emits: frames are named (`event: <type>`)
 * and EventSource silently drops names without a listener.
 */
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';
import { KNOWN_EVENT_TYPES } from '@orange/sdk';

const core = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../../../packages/orange-core/src/orange_core');
const TYPE = /^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$/;

/** Event types declared by core: module constants in the `events.py` files plus literal `type="…"` / reducer keys. */
function coreEventTypes(): Set<string> {
  const found = new Set<string>();
  const files = ['points/events.py', 'questions/events.py', 'budget/events.py', 'venues/events.py', 'kb/events.py'];
  for (const rel of files) {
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
  it('lists every event type core emits', () => {
    const types = coreEventTypes();
    expect(types.size).toBeGreaterThan(25);
    const missing = [...types].filter((t) => !(KNOWN_EVENT_TYPES as readonly string[]).includes(t));
    expect(missing).toEqual([]);
  });

  it('lists no stale types for aggregates core owns', () => {
    const types = coreEventTypes();
    const owned = new Set(['point', 'question', 'assumption', 'budget', 'venue', 'kb', 'workspace', 'config']);
    const stale = KNOWN_EVENT_TYPES.filter((t) => owned.has(t.split('.')[0]!) && !types.has(t));
    expect(stale).toEqual([]);
  });
});
