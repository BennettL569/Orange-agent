import { useCallback } from 'react';
import type { VenueProfile, WorkspaceId } from '@orange/sdk';
import { useVenues } from '../api/hooks';
import { useT } from '../i18n/useT';

/** Display name for a target / tier profile id (from GET /venues), falling back to the id. */
export function useVenueName(ws: WorkspaceId): (id: string) => string {
  const venues = useVenues(ws);
  const profiles = venues.data?.profiles;
  return useCallback((id: string) => profiles?.find((p) => p.id === id)?.name ?? id, [profiles]);
}

/** A profile's name in a select: the user's own ones are marked. */
export function useOwnMark(): (profile: VenueProfile) => string {
  const { t } = useT();
  return useCallback((p: VenueProfile) => (p.editable ? t('web.venues.yours', { name: p.name }) : p.name), [t]);
}
