import { useCallback } from 'react';
import type { WorkspaceId } from '@orange/sdk';
import { useVenues } from '../api/hooks';

/** Display name for a target / tier profile id (from GET /venues), falling back to the id. */
export function useVenueName(ws: WorkspaceId): (id: string) => string {
  const venues = useVenues(ws);
  const profiles = venues.data?.profiles;
  return useCallback((id: string) => profiles?.find((p) => p.id === id)?.name ?? id, [profiles]);
}
