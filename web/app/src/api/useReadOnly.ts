import type { WorkspaceId } from '@orange/sdk';
import { useT } from '../i18n/useT';
import { useSummary } from './hooks';

/** Why a workspace is read-only (`Workspace.read_only_reason`): newer orange.toml or newer event log. */
export type ReadOnlyReason = 'schema' | 'events';

/**
 * Whether the workspace is read-only, why, and the hint to show on controls that would write to it.
 * Reads the same summary query the Layout already holds (`qk.summary(ws)`): no new request.
 */
export function useReadOnly(ws: WorkspaceId): { readOnly: boolean; reason: ReadOnlyReason | null; hint: string } {
  const summary = useSummary(ws);
  const { t } = useT();
  const readOnly = summary.data?.read_only ?? false;
  const reason = summary.data?.read_only_reason ?? null;
  return { readOnly, reason, hint: readOnly ? t('web.read_only.hint') : '' };
}