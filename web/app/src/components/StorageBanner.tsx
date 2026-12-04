import { useState } from 'react';
import type { WorkspaceId, WorkspaceSummary } from '@orange/sdk';
import { useMoveCache } from '../api/hooks';
import { useT } from '../i18n/useT';
import { useToast } from './Toasts';
import { ErrorState } from './ui';

const DISMISS_PREFIX = 'orange.storage_banner_dismissed.';

function isDismissedInSession(ws: WorkspaceId): boolean {
  try {
    return typeof window !== 'undefined' && window.sessionStorage.getItem(`${DISMISS_PREFIX}${ws}`) === '1';
  } catch {
    return false;
  }
}

function saveDismissedInSession(ws: WorkspaceId): void {
  try {
    if (typeof window !== 'undefined') window.sessionStorage.setItem(`${DISMISS_PREFIX}${ws}`, '1');
  } catch {
    /* sessionStorage may be blocked */
  }
}

/**
 * Storage safety warning shown above workspace pages when the workspace sits on a sync, network
 * or removable drive (gap E). Offers to relocate `.orange-cache/` onto this computer unless the
 * workspace is read-only or the cache is already kept locally; dismissible for the current session.
 */
export function StorageBanner({ ws, summary }: { ws: WorkspaceId; summary: WorkspaceSummary }) {
  const { t, label } = useT();
  const toast = useToast();
  const move = useMoveCache(ws);
  const [hidden, setHidden] = useState(() => isDismissedInSession(ws));

  const warnings = summary.storage_warnings ?? [];
  if (warnings.length === 0 || hidden) return null;

  const hide = () => {
    saveDismissedInSession(ws);
    setHidden(true);
  };

  const moveCache = () => {
    move.mutate('home', {
      onSuccess: () => {
        toast.push({ kind: 'success', message: t('web.storage.move_done') });
      },
    });
  };

  const canMove = summary.cache_location === 'workspace' && !summary.read_only;

  return (
    <section
      aria-label={t('web.storage.banner_label')}
      data-testid="storage-banner"
      className="mb-5 rounded-lg border border-amber-300 bg-amber-50/90 px-4 py-3 text-sm text-amber-950 dark:border-amber-800/80 dark:bg-amber-950/50 dark:text-amber-100"
    >
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0 flex-1 space-y-2">
          {warnings.length === 1 ? (
            <p>{label(`workspace.${warnings[0]!}`)}</p>
          ) : (
            <ul className="list-disc space-y-1 pl-5">
              {warnings.map((code) => (
                <li key={code}>{label(`workspace.${code}`)}</li>
              ))}
            </ul>
          )}

          {summary.cache_location === 'home' && (
            <p role="status" data-testid="storage-cache-home" className="text-xs text-amber-900/90 dark:text-amber-200/90">
              {t('web.storage.cache_on_computer')}
            </p>
          )}

          {canMove && (
            <div className="flex flex-wrap items-center gap-2 pt-0.5">
              <button
                type="button"
                className="btn btn-primary btn-sm"
                disabled={move.isPending}
                aria-busy={move.isPending}
                onClick={moveCache}
              >
                {move.isPending ? t('web.storage.moving_cache') : t('web.storage.move_cache')}
              </button>
            </div>
          )}

          {move.isError && (
            <div className="pt-1">
              <ErrorState error={move.error} />
            </div>
          )}
        </div>

        <button
          type="button"
          className="btn btn-ghost btn-sm shrink-0 text-amber-900 hover:bg-amber-100/80 dark:text-amber-200 dark:hover:bg-amber-900/50"
          aria-label={t('web.storage.hide_label')}
          onClick={hide}
        >
          {t('web.storage.hide')}
        </button>
      </div>
    </section>
  );
}
