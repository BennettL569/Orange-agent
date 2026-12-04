import type { FromPointsItem, RetractionReport } from '@orange/sdk';
import { useT } from '../i18n/useT';
import { Badge, TONE_CLASSES } from './ui';

/** Parts of the reference library (docs/dev/REFERENCES.md) shared by the references page and the paper page. */

const OUTCOME_TONE = { added: 'success', already: 'neutral', not_verified: 'warning', error: 'danger' } as const;

export function FromPointsResult({ items }: { items: FromPointsItem[] }) {
  const { t, tryT } = useT();
  if (items.length === 0) return <p className="muted mt-3 text-sm">{t('web.references.points.nothing')}</p>;
  return (
    <ul className="mt-3 grid gap-1 text-sm" data-testid="from-points-result">
      {items.map((item) => (
        <li key={item.key} className="flex flex-wrap items-baseline gap-2">
          <Badge tone={OUTCOME_TONE[item.outcome] ?? 'neutral'}>{t(`web.references.outcome.${item.outcome}`)}</Badge>
          <span className="min-w-0">{item.title || item.key}</span>
          {item.citekey && <span className="font-mono text-xs">{item.citekey}</span>}
          {item.issues && item.issues.length > 0 && (
            <span className="muted text-xs">{item.issues.map((c) => tryT(`web.references.issue_short.${c}`) ?? c).join(', ')}</span>
          )}
          {item.error && <span className="muted text-xs">{tryT(`errors.${item.error}`) ?? item.error}</span>}
        </li>
      ))}
    </ul>
  );
}

/** One line about a retraction re-check (also shown under the paper's citation check). */
export function RetractionSummary({ report, error }: { report?: RetractionReport | null; error?: { code: string; message: string } | null }) {
  const { t, tryT } = useT();
  if (error) {
    return (
      <p className={`rounded-md border px-3 py-2 text-xs ${TONE_CLASSES.warning}`} data-testid="retraction-summary">
        {t('web.references.retractions.failed', { error: tryT(`errors.${error.code}`) ?? error.message })}
      </p>
    );
  }
  if (!report) return null;
  const tone = report.retracted.length > 0 ? 'danger' : report.errors.length > 0 ? 'warning' : 'success';
  return (
    <div className={`rounded-md border px-3 py-2 text-xs ${TONE_CLASSES[tone]}`} data-testid="retraction-summary" role="status">
      <p>
        {t('web.references.retractions.summary', {
          checked: report.checked.length,
          fresh: report.skipped_fresh.length,
          retracted: report.retracted.length,
          errors: report.errors.length,
        })}
      </p>
      {report.newly_retracted.length > 0 && (
        <p className="font-semibold">{t('web.references.retractions.newly', { keys: report.newly_retracted.join(', ') })}</p>
      )}
      {report.offline && <p>{t('web.references.retractions.offline')}</p>}
    </div>
  );
}
