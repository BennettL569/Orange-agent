import { useEffect, useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import type { FromPointsItem, RetractionReport, VerifyReferenceItem, WorkspaceId } from '@orange/sdk';
import { qk } from '../api/keys';
import { useReadOnly } from '../api/useReadOnly';
import { useT } from '../i18n/useT';
import { useClient } from '../services';
import { Badge, TONE_CLASSES, useErrorText } from './ui';

/** Parts of the reference library (docs/dev/REFERENCES.md) shared by the references page and the paper page. */

const OUTCOME_TONE = { added: 'success', already: 'neutral', not_verified: 'warning', error: 'danger' } as const;
const VERIFY_TONE = {
  verified: 'success',
  already: 'neutral',
  not_verified: 'warning',
  not_checked: 'warning',
  duplicate: 'warning',
  missing: 'warning',
  retracted: 'danger',
  error: 'danger',
} as const;
const VERIFY_BATCH_SIZE = 20;

export function formatBibLocator(volume?: string | null, issue?: string | null, pages?: string | null): string {
  const vi = volume ? (issue ? `${volume}(${issue})` : volume) : issue ? `(${issue})` : '';
  if (vi && pages) return `${vi}: ${pages}`;
  return vi || pages || '';
}

export function FromPointsResult({ items }: { items: FromPointsItem[] }) {
  const { t, tryT } = useT();
  if (items.length === 0) return <p className="muted mt-3 text-sm">{t('web.references.points.nothing')}</p>;
  return (
    <ul className="mt-3 grid gap-1 text-sm" data-testid="from-points-result">
      {items.map((item) => (
        <li key={item.key} className="flex min-w-0 flex-wrap items-baseline gap-2">
          <Badge tone={OUTCOME_TONE[item.outcome] ?? 'neutral'}>{t(`web.references.outcome.${item.outcome}`)}</Badge>
          <span className="min-w-0 break-words [overflow-wrap:anywhere]">{item.title || item.key}</span>
          {item.citekey && <span className="min-w-0 break-all font-mono text-xs">{item.citekey}</span>}
          {item.issues && item.issues.length > 0 && (
            <span className="muted min-w-0 break-all text-xs">{item.issues.map((c) => tryT(`web.references.issue_short.${c}`) ?? c).join(', ')}</span>
          )}
          {item.error && <span className="muted min-w-0 break-all text-xs">{tryT(`errors.${item.error}`) ?? item.error}</span>}
        </li>
      ))}
    </ul>
  );
}

/** Batch verification of unverified entries in slices of 20 with progress, cancel-after-batch and issue list. */
export function VerifyReferences({
  ws,
  citekeys,
  offlineReason,
  className,
}: {
  ws: WorkspaceId;
  citekeys: readonly string[];
  offlineReason?: 'demo' | 'external_search_off' | null;
  className?: string;
}) {
  const { t, tryT } = useT();
  const client = useClient();
  const qc = useQueryClient();
  const { readOnly, hint } = useReadOnly(ws);
  const errorText = useErrorText();

  const [running, setRunning] = useState(false);
  const [stopping, setStopping] = useState(false);
  const [progress, setProgress] = useState<{ done: number; end: number; total: number } | null>(null);
  const [results, setResults] = useState<VerifyReferenceItem[] | null>(null);
  const [offline, setOffline] = useState(false);
  const [stoppedAt, setStoppedAt] = useState<{ done: number; total: number } | null>(null);
  const [error, setError] = useState<unknown>(null);

  const stopRef = useRef(false);
  const runIdRef = useRef(0);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      runIdRef.current += 1;
    };
  }, []);

  const hasResults = (results !== null && results.length > 0) || error !== null || stoppedAt !== null;
  if (citekeys.length === 0 && !running && !hasResults) return null;

  const start = async () => {
    if (running || readOnly || citekeys.length === 0) return;
    const keys = [...new Set(citekeys)];
    const runId = ++runIdRef.current;
    stopRef.current = false;
    setRunning(true);
    setStopping(false);
    setError(null);
    setResults([]);
    setOffline(false);
    setStoppedAt(null);

    const collected: VerifyReferenceItem[] = [];
    let sawOffline = false;
    let processed = 0;

    try {
      for (let i = 0; i < keys.length; i += VERIFY_BATCH_SIZE) {
        if (stopRef.current) {
          if (mountedRef.current && runIdRef.current === runId) {
            setStoppedAt({ done: processed, total: keys.length });
          }
          break;
        }
        const batch = keys.slice(i, i + VERIFY_BATCH_SIZE);
        if (mountedRef.current && runIdRef.current === runId) {
          setProgress({ done: i + 1, end: Math.min(i + batch.length, keys.length), total: keys.length });
        }
        const res = await client.verifyReferences(ws, batch);
        if (!mountedRef.current || runIdRef.current !== runId) return;
        sawOffline = sawOffline || res.offline;
        collected.push(...res.items);
        processed += batch.length;
        setResults([...collected]);
        setOffline(sawOffline);
        void qc.invalidateQueries({ queryKey: qk.references(ws) });
        void qc.invalidateQueries({ queryKey: qk.papers(ws) });
      }
    } catch (err) {
      if (mountedRef.current && runIdRef.current === runId) {
        setError(err);
      }
    } finally {
      if (mountedRef.current && runIdRef.current === runId) {
        setRunning(false);
        setStopping(false);
        setProgress(null);
      }
    }
  };

  const requestStop = () => {
    stopRef.current = true;
    setStopping(true);
  };

  const unverifiedRows = (results ?? []).filter((r) => r.outcome !== 'verified' && r.outcome !== 'already');
  const verifiedCount = (results ?? []).filter((r) => r.outcome === 'verified').length;
  const notVerifiedCount = (results ?? []).filter((r) => r.outcome === 'not_verified').length;
  const notCheckedCount = (results ?? []).filter((r) => r.outcome === 'not_checked').length;

  const showControls = citekeys.length > 0 || running;
  const privacyKey =
    offlineReason === 'demo'
      ? 'web.ref_import.verify.privacy_demo'
      : offlineReason === 'external_search_off'
        ? 'web.ref_import.verify.privacy_off'
        : 'web.ref_import.verify.privacy';

  return (
    <div
      className={`rounded-md border border-stone-200 bg-stone-50/70 p-3 text-sm dark:border-stone-700 dark:bg-stone-900/40${className ? ` ${className}` : ''}`}
      data-testid="verify-references"
    >
      {showControls && (
        <>
          <p className="muted mb-2 text-xs leading-relaxed">{t(privacyKey)}</p>
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              className="btn btn-primary btn-sm"
              disabled={running || readOnly || citekeys.length === 0}
              title={readOnly ? hint : undefined}
              aria-busy={running}
              onClick={() => void start()}
            >
              {running ? t('web.ref_import.verify.running') : t('web.ref_import.verify.button', { count: citekeys.length })}
            </button>
            {running && (
              <button type="button" className="btn btn-sm" disabled={stopping} onClick={requestStop}>
                {stopping ? t('web.ref_import.verify.stopping') : t('web.ref_import.verify.stop')}
              </button>
            )}
          </div>
        </>
      )}

      <div aria-live="polite" className={showControls ? 'mt-2' : undefined}>
        {progress && (
          <p className={`rounded-md border px-3 py-1.5 text-xs ${TONE_CLASSES.progress}`} data-testid="verify-progress">
            {t('web.ref_import.verify.progress', progress)}
          </p>
        )}
      </div>

      {error !== null && (
        <p role="alert" className={`${showControls ? 'mt-2 ' : ''}rounded-md border px-3 py-2 text-xs ${TONE_CLASSES.danger}`}>
          {errorText(error)}
        </p>
      )}

      {results && results.length > 0 && (
        <div className={`${showControls || error !== null ? 'mt-2 ' : ''}grid gap-2 text-xs`} data-testid="verify-results">
          <p role="status">
            {t('web.ref_import.verify.summary', {
              verified: verifiedCount,
              not_verified: notVerifiedCount,
              not_checked: notCheckedCount,
              total: results.length,
            })}
          </p>
          {stoppedAt && <p className="muted">{t('web.ref_import.verify.stopped', stoppedAt)}</p>}
          {offline && <p className={`rounded-md border px-2 py-1 ${TONE_CLASSES.warning}`}>{t('web.ref_import.verify.offline')}</p>}
          {unverifiedRows.length > 0 && (
            <div>
              <p className="font-medium">{t('web.ref_import.verify.unverified_heading')}</p>
              <ul className="mt-1 grid gap-1">
                {unverifiedRows.map((item) => (
                  <li key={item.citekey} className="flex min-w-0 flex-wrap items-baseline gap-2">
                    <span className="min-w-0 break-all font-mono">{item.citekey}</span>
                    <Badge tone={VERIFY_TONE[item.outcome] ?? 'neutral'}>
                      {item.outcome === 'not_verified'
                        ? t('web.ref_import.verify.outcome_not_verified')
                        : (tryT(`references.verify.outcome.${item.outcome}`) ?? item.outcome)}
                    </Badge>
                    {item.duplicate_of && (
                      <span className="muted min-w-0 break-all">{t('web.ref_import.verify.duplicate_of', { citekey: item.duplicate_of })}</span>
                    )}
                    {item.error && <span className="muted min-w-0 break-all">{tryT(`errors.${item.error}`) ?? item.error}</span>}
                    {item.issues && item.issues.length > 0 && (
                      <span className="muted min-w-0 break-all">
                        {item.issues.map((c) => tryT(`web.references.issue_short.${c}`) ?? c).join(', ')}
                      </span>
                    )}
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
      )}
    </div>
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
        <p className="break-all font-semibold">{t('web.references.retractions.newly', { keys: report.newly_retracted.join(', ') })}</p>
      )}
      {report.offline && <p>{t('web.references.retractions.offline')}</p>}
    </div>
  );
}
