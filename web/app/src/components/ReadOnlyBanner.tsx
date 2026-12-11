import type { WorkspaceId } from '@orange/sdk';
import { useReadOnly } from '../api/useReadOnly';
import { useT } from '../i18n/useT';
import { TONE_CLASSES } from './ui';

/**
 * Why the workspace is read-only and what to do about it, shown above every workspace page
 * (the header keeps its small "Read-only" badge). Not urgent: a polite status, not an alert.
 */
export function ReadOnlyBanner({ ws }: { ws: WorkspaceId }) {
  const { t } = useT();
  const { readOnly, reason } = useReadOnly(ws);
  if (!readOnly) return null;
  const why =
    reason === 'schema'
      ? t('web.read_only.reason.schema')
      : reason === 'events'
        ? t('web.read_only.reason.events')
        : t('web.read_only.reason.generic');
  return (
    <section
      aria-label={t('web.read_only.banner_label')}
      data-testid="read-only-banner"
      className={`mb-5 rounded-lg border px-4 py-3 text-sm ${TONE_CLASSES.warning}`}
    >
      <div role="status" className="space-y-1">
        <p className="font-semibold">{t('web.read_only.banner_label')}</p>
        <p>{why}</p>
        <p>{t('web.read_only.action')}</p>
      </div>
    </section>
  );
}