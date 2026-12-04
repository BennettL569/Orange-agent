import { useState } from 'react';
import { useUpdates } from '../api/hooks';
import { useT } from '../i18n/useT';

const DISMISS_KEY = 'orange.update_banner_dismissed';

function dismissedVersion(): string | null {
  try {
    return typeof window !== 'undefined' ? window.localStorage.getItem(DISMISS_KEY) : null;
  } catch {
    return null;
  }
}

function saveDismissed(version: string): void {
  try {
    if (typeof window !== 'undefined') window.localStorage.setItem(DISMISS_KEY, version);
  } catch {
    /* localStorage may be blocked */
  }
}

/**
 * "Orange X is available" (plan §5.16: never update silently, remind). Shown from the cached result of the
 * last check (`GET /updates`, no network) when reminders are on; hidden for that version once dismissed.
 * Installing is `orange self update` in a terminal: it asks, backs up, installs and migrates.
 */
export function UpdateBanner() {
  const { t } = useT();
  const updates = useUpdates();
  const [hidden, setHidden] = useState<string | null>(() => dismissedVersion());
  const info = updates.data;
  const latest = info?.latest;
  if (!info || !latest || !info.update_available || !info.remind || hidden === latest.version) return null;

  const hide = () => {
    saveDismissed(latest.version);
    setHidden(latest.version);
  };

  return (
    <div className="mx-auto w-full max-w-7xl px-4 pt-4">
      <section
        aria-label={t('web.updates.banner_label')}
        data-testid="update-banner"
        className="rounded-lg border border-sky-300 bg-sky-50/90 px-4 py-3 text-sm text-sky-950 dark:border-sky-800/80 dark:bg-sky-950/50 dark:text-sky-100"
      >
        <div className="flex items-start justify-between gap-3">
          <div className="min-w-0 flex-1 space-y-1">
            <p className="font-medium">
              {t('web.updates.banner', { version: latest.version, current: info.current_version })}
            </p>
            <p>
              {t('web.updates.banner_how')}{' '}
              <code className="rounded bg-white/70 px-1 py-0.5 font-mono text-xs dark:bg-stone-900/70">{info.update_command}</code>
            </p>
            {latest.url && (
              <p className="text-xs">
                <a href={latest.url} target="_blank" rel="noopener noreferrer">
                  {t('web.updates.release_notes')}
                </a>
              </p>
            )}
          </div>
          <button
            type="button"
            className="btn btn-ghost btn-sm shrink-0 text-sky-900 hover:bg-sky-100/80 dark:text-sky-200 dark:hover:bg-sky-900/50"
            aria-label={t('web.updates.hide_label', { version: latest.version })}
            onClick={hide}
          >
            {t('web.updates.hide')}
          </button>
        </div>
      </section>
    </div>
  );
}

