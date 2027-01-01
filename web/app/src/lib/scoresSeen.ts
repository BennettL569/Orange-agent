import { useEffect, useSyncExternalStore } from 'react';
import type { WorkspaceId } from '@orange/sdk';
import { useClient } from '../services';

/**
 * Which research points were shown together with Orange's score or conclusion, and when first: the blind rating
 * page ticks "I have already seen Orange's view" for them. The server keeps it (`POST …/ratings:seen`, read with the
 * card), since a browser forgets it with the port of the server. What this browser keeps besides tells its other tabs
 * at once. The command line and answers in the chat are not known.
 */
const storageKey = (ws: WorkspaceId) => `orange.scores_seen.${ws}`;

function read(ws: WorkspaceId): Record<string, string> {
  try {
    const value: unknown = JSON.parse(localStorage.getItem(storageKey(ws)) ?? '{}');
    return value && typeof value === 'object' ? (value as Record<string, string>) : {};
  } catch {
    return {}; // blocked or damaged: the server still knows
  }
}

function markHere(ws: WorkspaceId, ids: readonly string[]): void {
  const seen = read(ws);
  const added = ids.filter((id) => !Object.hasOwn(seen, id));
  if (added.length === 0) return;
  const date = new Date().toISOString();
  for (const id of added) seen[id] = date;
  try {
    localStorage.setItem(storageKey(ws), JSON.stringify(seen));
  } catch {
    /* localStorage may be blocked */
  }
}

/** A card with these shows what Orange thinks; "not assessed" says nothing. */
export const showsOrangesView = (composite: number | null | undefined, conclusion: string | null | undefined): boolean =>
  composite != null || (conclusion != null && conclusion !== 'not_assessed');

/** What the server was told since this page was loaded. */
const told = new WeakMap<object, Set<string>>();

/** Remember the research points that are on the screen with Orange's view. */
export function useMarkScoresSeen(ws: WorkspaceId, ids: readonly string[]): void {
  const client = useClient();
  const shown = ids.join(' ');
  useEffect(() => {
    if (!shown) return;
    markHere(ws, shown.split(' '));
    const known = told.get(client) ?? new Set<string>();
    told.set(client, known);
    const added = [...new Set(shown.split(' '))].filter((id) => !known.has(`${ws} ${id}`));
    if (added.length === 0) return;
    for (const id of added) known.add(`${ws} ${id}`);
    client.markScoresSeen(ws, added).catch(() => {
      for (const id of added) known.delete(`${ws} ${id}`); // told again when they are shown again
    });
  }, [client, ws, shown]);
}

const subscribe = (changed: () => void) => {
  window.addEventListener('storage', changed); // another tab of this browser
  return () => window.removeEventListener('storage', changed);
};

/** When this browser, at the present address of the server, first showed the point with Orange's view; null: never. */
export const useScoreSeen = (ws: WorkspaceId, pid: string): string | null => useSyncExternalStore(subscribe, () => read(ws)[pid] ?? null);
