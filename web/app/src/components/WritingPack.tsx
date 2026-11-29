import type { PackResult, PackWarning, WorkspaceId } from '@orange/sdk';
import { useT, type Translator } from '../i18n/useT';
import { useClient } from '../services';
import { TONE_CLASSES } from './ui';

/** Statuses of points that passed verification (same set as `orange_core.papers.VERIFIED_STATUSES`). */
export const PACK_VERIFIED_STATUSES = new Set(['verified', 'selected', 'in_progress', 'completed']);

/** At most this many points per writing package (`orange_core.papers.MAX_POINTS`). */
export const PACK_MAX_POINTS = 20;

/** Localized writing-package warning (`papers.warning.<code>`; a status code in `detail` is labelled). */
export function packWarningText(tr: Translator, w: PackWarning): string {
  const detail = w.detail ?? '';
  const shown = w.code === 'point_not_verified' && detail ? tr.label(`points.status.${detail}`) : detail;
  return tr.tryT(`papers.warning.${w.code}`, { point_id: w.point_id ?? '', detail: shown }) ?? w.code;
}

/**
 * Result of `POST …/papers:pack`: where the package was written, a download link for a zip in the
 * workspace's `papers/packs/`, what it contains and its warnings.
 */
export function PackResultView({ ws, result }: { ws: WorkspaceId; result: PackResult }) {
  const tr = useT();
  const { t } = tr;
  const client = useClient();
  return (
    <div className="mt-3 grid gap-2 text-sm" role="status" data-testid="pack-result">
      <p>
        {t('web.point.pack.written', { path: result.relative_path ?? result.path })}{' '}
        {result.zip && result.in_workspace && (
          <a href={client.packDownloadUrl(ws, result.name)} download={result.name}>
            {t('web.point.pack.download')}
          </a>
        )}
      </p>
      <p className="muted text-xs">
        {t('web.point.pack.contents', {
          references: result.manifest.references.included.length,
          runs: result.manifest.runs.included.length,
        })}
      </p>
      {result.warnings.length > 0 && (
        <ul className="grid gap-1 text-xs" aria-label={t('web.point.pack.warnings')}>
          {result.warnings.map((w, i) => (
            <li key={`${w.code}-${w.point_id ?? ''}-${i}`} className={`rounded border px-2 py-1 ${TONE_CLASSES.warning}`}>
              {packWarningText(tr, w)}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
