import { useEffect, useSyncExternalStore } from 'react';
import type { WorkspaceId } from '@orange/sdk';

/**
 * Which research points this browser has shown together with Orange's score or conclusion, and when first: the
 * blind rating page ticks "I have already seen Orange's view" for them. Kept in this browser only. Another
 * browser, the command line and answers in the chat are not known here.
 */
const storageKey = (ws: WorkspaceId) => `orange.scores_seen.${ws}`;

function read(ws: WorkspaceId): Record<string, string> {
  try {
    const value: unknown = JSON.parse(localStorage.getItem(storageKey(ws)) ?? '{}');
    return value && typeof value === 'object' ? (value as Record<string, string>) : {};
  } catch {
    return {}; // blocked or damaged: nothing is ticked in advance
  }
}

export function markScoresSeen(ws: WorkspaceId, ids: readonly string[]): void {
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

/** Remember the research points that are on the screen with Orange's view. */
export function useMarkScoresSeen(ws: WorkspaceId, ids: readonly string[]): void {
  const shown = ids.join(' ');
  useEffect(() => {
    if (shown) markScoresSeen(ws, shown.split(' '));
  }, [ws, shown]);
}

const subscribe = (changed: () => void) => {
  window.addEventListener('storage', changed); // another tab of this browser
  return () => window.removeEventListener('storage', changed);
};

/** When this browser first showed the point with Orange's view; null: never. */
export const useScoreSeen = (ws: WorkspaceId, pid: string): string | null => useSyncExternalStore(subscribe, () => read(ws)[pid] ?? null);
