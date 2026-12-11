import { useId, useState } from 'react';
import { isApiError, type ExternalReviewResult, type WorkspaceId } from '@orange/sdk';
import { useExternalReviewPlan, useReviewExternal } from '../api/runsHooks';
import { useReadOnly } from '../api/useReadOnly';
import { useT } from '../i18n/useT';
import { readAsBase64 } from '../lib/files';
import { ItemView } from './PaperReviews';
import { Dialog, Field, Loading, TONE_CLASSES, useErrorText } from './ui';

const MAX_UPLOAD = 10 * 1024 * 1024;

/**
 * Review someone else's manuscript from the web (plan §5.12). The publishers' warning is always shown
 * first and cannot be dismissed; remote reviewer models need an explicit per-run confirmation. The
 * manuscript is a PDF picked in the browser (sent as base64) or an absolute path on this computer. A
 * mutation (not a query) keeps nothing of the manuscript or its review in the cache after closing.
 */
export function ExternalReviewDialog({ ws, onClose }: { ws: WorkspaceId; onClose: () => void }) {
  const { t, label } = useT();
  const plan = useExternalReviewPlan(ws);
  const review = useReviewExternal(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const errorText = useErrorText();
  const [file, setFile] = useState<File | null>(null);
  const [fileError, setFileError] = useState<string | null>(null);
  const [path, setPath] = useState('');
  const [out, setOut] = useState('');
  const [confirmRemote, setConfirmRemote] = useState(false);
  const ids = { upload: useId(), path: useId(), out: useId() };
  const busy = review.isPending;
  const result = review.data;

  const models = plan.data?.models ?? [];
  const remotePrimary = models.filter((m) => m.primary && m.locality === 'remote');
  const remoteFallback = models.filter((m) => !m.primary && m.locality === 'remote');
  const needsConfirm = Boolean(plan.data?.needs_confirmation);
  const fallbackOnly = !needsConfirm && Boolean(plan.data?.remote_fallbacks);

  const pickFile = (f: File | null) => {
    setFileError(null);
    if (!f) {
      setFile(null);
      return;
    }
    if (!f.name.toLowerCase().endsWith('.pdf')) {
      setFileError(t('web.paper.external.not_pdf'));
      setFile(null);
      return;
    }
    if (f.size > MAX_UPLOAD) {
      setFileError(t('web.paper.external.too_large'));
      setFile(null);
      return;
    }
    setFile(f);
    setPath('');
  };

  const canStart =
    !busy &&
    !readOnly &&
    plan.isSuccess &&
    (file !== null || path.trim().length > 0) &&
    (!needsConfirm || confirmRemote) &&
    !fileError;

  const start = async () => {
    if (!canStart) return;
    const outValue = out.trim() || undefined;
    if (file) {
      const content_base64 = await readAsBase64(file);
      review.mutate({ name: file.name, content_base64, out: outValue, confirm_remote: confirmRemote });
    } else {
      review.mutate({ path: path.trim(), out: outValue, confirm_remote: confirmRemote });
    }
  };

  // a 409 external_review_remote names the models and asks for the confirmation
  const remoteError = isApiError(review.error) && review.error.code === 'papers.external_review_remote' ? review.error : null;

  return (
    <Dialog
      open
      onClose={() => {
        if (!busy) onClose();
      }}
      title={t('web.paper.external.title')}
      footer={
        <>
          <button type="button" className="btn" onClick={onClose} disabled={busy}>
            {t(result ? 'web.paper.external.close' : 'common.cancel')}
          </button>
          {!result && (
            <button type="button" className="btn btn-primary" onClick={() => void start()} disabled={!canStart} title={readOnly ? hint : undefined} aria-busy={busy}>
              {t('web.paper.external.start')}
            </button>
          )}
        </>
      }
    >
      <div role="note" className={`mb-3 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.warning}`} data-testid="external-warning">
        <p className="font-medium">{t('web.paper.external.warning_title')}</p>
        <p className="mt-1 text-xs leading-relaxed">{t('web.paper.external.warning')}</p>
        {plan.data?.warning && <p className="mt-1 text-xs leading-relaxed">{plan.data.warning}</p>}
      </div>

      {result ? (
        <ReviewResult result={result} />
      ) : (
        <>
          <p className="label mb-1">{t('web.paper.external.models_title')}</p>
          {plan.isPending ? (
            <Loading />
          ) : plan.isError ? (
            <p className={`mb-3 rounded-md border px-3 py-2 text-xs ${TONE_CLASSES.danger}`}>{errorText(plan.error)}</p>
          ) : (
            <ul className="mb-3 grid gap-1 text-xs" data-testid="external-models">
              {models.map((m, i) => (
                <li key={`${m.role}-${m.model}-${i}`} className="flex flex-wrap items-center gap-2">
                  <span className="font-medium">{label([`models.role.${m.role}.name`, m.role])}</span>
                  <code className="font-mono">{m.model}</code>
                  <span className="muted">{t(`web.paper.external.locality.${m.locality}`)}</span>
                  {!m.primary && <span className="muted">({t('web.paper.external.fallback_confirm')})</span>}
                </li>
              ))}
            </ul>
          )}

          {needsConfirm && (
            <label className={`mb-3 flex items-start gap-2 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.danger}`} data-testid="external-confirm">
              <input type="checkbox" className="mt-1" checked={confirmRemote} onChange={(e) => setConfirmRemote(e.target.checked)} />
              <span>
                {t('web.paper.external.confirm', { models: remotePrimary.map((m) => m.model).join(', ') })}
                <span className="muted block text-xs">{t('web.paper.external.confirm_hint')}</span>
              </span>
            </label>
          )}
          {fallbackOnly && (
            <div className={`mb-3 rounded-md border px-3 py-2 text-xs ${TONE_CLASSES.info}`} data-testid="external-fallback">
              <p>{t('web.paper.external.fallback_note', { models: remoteFallback.map((m) => m.model).join(', ') })}</p>
              <label className="mt-1 flex items-start gap-2">
                <input type="checkbox" className="mt-0.5" checked={confirmRemote} onChange={(e) => setConfirmRemote(e.target.checked)} />
                {t('web.paper.external.fallback_confirm')}
              </label>
            </div>
          )}
          {remoteError && (
            <div className={`mb-3 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.danger}`} data-testid="external-remote-error">
              <p>{t('web.paper.external.remote_needed')}</p>
              <label className="mt-2 flex items-start gap-2">
                <input type="checkbox" className="mt-1" checked={confirmRemote} onChange={(e) => setConfirmRemote(e.target.checked)} />
                {t('web.paper.external.confirm', { models: String(remoteError.details.models ?? '') })}
              </label>
            </div>
          )}

          <p className="label mb-1">{t('web.paper.external.manuscript_title')}</p>
          <Field label={t('web.paper.external.upload')} htmlFor={ids.upload} hint={t('web.paper.external.upload_hint')}>
            <input id={ids.upload} type="file" accept="application/pdf,.pdf" className="input" onChange={(e) => pickFile(e.target.files?.[0] ?? null)} disabled={busy} />
          </Field>
          {fileError && <p className={`mb-2 rounded-md border px-3 py-2 text-xs ${TONE_CLASSES.danger}`}>{fileError}</p>}
          {file && <p className="muted mb-2 text-xs">{file.name}</p>}
          <Field label={t('web.paper.external.path')} htmlFor={ids.path}>
            <input id={ids.path} className="input font-mono" value={path} onChange={(e) => { setPath(e.target.value); setFile(null); }} placeholder={t('web.paper.external.path_placeholder')} disabled={busy} />
          </Field>
          <details className="mb-3 text-sm">
            <summary className="cursor-pointer">{t('web.paper.external.advanced')}</summary>
            <Field label={t('web.paper.external.out')} htmlFor={ids.out} hint={plan.data ? t('web.paper.external.out_hint', { dir: plan.data.default_dir }) : undefined}>
              <input id={ids.out} className="input font-mono" value={out} onChange={(e) => setOut(e.target.value)} placeholder={plan.data?.default_dir} disabled={busy} />
            </Field>
          </details>

          {busy && (
            <p className={`rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.progress}`} data-testid="external-busy" aria-live="polite">
              {t(confirmRemote ? 'web.paper.external.busy_remote' : 'web.paper.external.busy')}
            </p>
          )}
          {review.isError && !remoteError && (
            <p className={`rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.danger}`} role="alert">
              {errorText(review.error)}
            </p>
          )}
          {!canStart && !busy && (needsConfirm && !confirmRemote ? <p className="muted text-xs">{t('web.paper.external.need_confirm')}</p> : !file && !path.trim() ? <p className="muted text-xs">{t('web.paper.external.need_manuscript')}</p> : null)}
        </>
      )}
    </Dialog>
  );
}

function ReviewResult({ result }: { result: ExternalReviewResult }) {
  const { t, label } = useT();
  const pieces = Object.values(result.hidden_text?.pieces ?? {}).reduce((a, b) => a + b, 0);
  return (
    <div className="grid gap-3 text-sm" data-testid="external-result">
      <p className="font-medium">{result.remote_confirmed ? t('web.paper.external.result_kind_remote') : label([`papers.review.kind.${result.kind}`, 'web.paper.external.result_kind'])}</p>
      <p>{t('web.paper.external.counts', { blockers: result.blockers, majors: result.majors, minors: result.minors })}</p>
      {pieces > 0 && <p className={`rounded-md border px-3 py-2 text-xs ${TONE_CLASSES.warning}`}>{t('web.paper.external.hidden', { pieces })}</p>}
      <p className="muted text-xs">{t('web.paper.external.language', { language: result.language })}</p>
      <div>
        <p className="label">{t('web.paper.external.models_used')}</p>
        <ul className="muted grid gap-0.5 text-xs">
          {result.models.map((m, i) => (
            <li key={`${m.model}-${i}`} className="font-mono">{m.model} · {t(`web.paper.external.locality.${m.locality}`)}</li>
          ))}
        </ul>
        {result.remote_confirmed && <p className="muted text-xs">{t('web.paper.external.remote_confirmed')}</p>}
      </div>
      <p className="muted text-xs">{t('web.paper.external.dir', { dir: result.dir })}</p>
      <div>
        <p className="label mb-1">{t('web.paper.external.items_title')}</p>
        <ul className="grid gap-2">
          {result.items.map((item) => (
            <li key={item.id}>
              <ItemView item={item} accepted={false} />
            </li>
          ))}
        </ul>
      </div>
    </div>
  );
}
