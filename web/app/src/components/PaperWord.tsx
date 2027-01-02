import { useId, useState } from 'react';
import type { PaperDetail, WorkspaceId } from '@orange/sdk';
import { useExportPaperWord } from '../api/hooks';
import { useReadOnly } from '../api/useReadOnly';
import { useT } from '../i18n/useT';
import { useClient } from '../services';
import { IssueList } from './PaperPanels';
import { Badge, EmptyState, Section, TONE_CLASSES, useErrorText } from './ui';

const STYLES = ['gb7714-2015-numeric', 'gb7714-2015-author-date', 'chicago-author-date'] as const;

/** One-way LaTeX → DOCX export through local pandoc, with its complete diagnostic report. */
export function WordPanel({ ws, paper, canExport }: { ws: WorkspaceId; paper: PaperDetail; canExport: boolean }) {
  const { t, formatDate, formatNumber } = useT();
  const client = useClient();
  const exporter = useExportPaperWord(ws, paper.id);
  const { readOnly, hint } = useReadOnly(ws);
  const errorText = useErrorText();
  const [style, setStyle] = useState<(typeof STYLES)[number]>(
    paper.paper_language.startsWith('zh') ? 'gb7714-2015-numeric' : 'chicago-author-date',
  );
  const [cslPath, setCslPath] = useState('');
  const [referencePath, setReferencePath] = useState('');
  const ids = { style: useId(), csl: useId(), reference: useId() };
  const result = exporter.data;
  const last = paper.last_word;
  const errors = result?.errors ?? (last?.issues ?? []).filter((issue) => issue.severity === 'error');
  const warnings = result?.warnings ?? (last?.issues ?? []).filter((issue) => issue.severity === 'warning');
  const ok = result?.ok ?? last?.ok;
  const csl = result?.csl ?? last?.csl;
  const layout = result?.layout_ignored ?? last?.layout_ignored ?? 0;
  const duration = result?.duration_ms ?? last?.duration_ms;
  const errorCount = result ? result.errors.length : (last?.errors ?? 0);
  const warningCount = result ? result.warnings.length : (last?.warnings ?? 0);
  const run = () => {
    if (readOnly) return;
    exporter.mutate({
      csl: cslPath.trim() || style,
      reference_doc: referencePath.trim() || undefined,
      timeout_s: 120,
    });
  };
  return (
    <Section
      title={t('web.paper.word.title')}
      id="paper-word"
      actions={
        <button
          type="button"
          className="btn btn-primary btn-sm"
          disabled={!canExport || exporter.isPending || readOnly}
          title={readOnly ? hint : undefined}
          aria-busy={exporter.isPending}
          onClick={run}
        >
          {exporter.isPending ? t('web.paper.word.exporting') : t('web.paper.word.run')}
        </button>
      }
    >
      <p className={`mb-3 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.info}`} data-testid="word-one-way">
        {t('web.paper.word.one_way')}
      </p>
      {paper.author_names?.case.startsWith('omitted') && (
        <p className={`mb-3 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.warning}`}>{t('web.paper.word.names')}</p>
      )}
      <div className="grid min-w-0 gap-3 text-sm">
        <div>
          <label className="label" htmlFor={ids.style}>{t('web.paper.word.style_label')}</label>
          <select id={ids.style} className="input" value={style} disabled={exporter.isPending} onChange={(event) => setStyle(event.target.value as (typeof STYLES)[number])}>
            {STYLES.map((id) => <option key={id} value={id}>{t(`web.paper.word.style.${id}`)}</option>)}
          </select>
        </div>
        <details className="text-xs">
          <summary className="cursor-pointer">{t('web.paper.word.more_options')}</summary>
          <div className="mt-2 grid gap-3">
            <div>
              <label className="label" htmlFor={ids.csl}>{t('web.paper.word.csl_path')}</label>
              <input id={ids.csl} className="input font-mono text-xs" value={cslPath} maxLength={1024} onChange={(event) => setCslPath(event.target.value)} />
            </div>
            <div>
              <label className="label" htmlFor={ids.reference}>{t('web.paper.word.reference_path')}</label>
              <input id={ids.reference} className="input font-mono text-xs" value={referencePath} maxLength={1024} onChange={(event) => setReferencePath(event.target.value)} />
            </div>
            <p className="muted text-xs">{t('web.paper.word.paths_hint')}</p>
          </div>
        </details>
      </div>
      {exporter.isError && (
        <p role="alert" className={`mt-3 rounded-md border px-3 py-2 text-sm break-words ${TONE_CLASSES.danger}`}>
          {errorText(exporter.error)}
        </p>
      )}
      {!result && !last ? (
        <EmptyState>{t('web.paper.word.never')}</EmptyState>
      ) : (
        <div className="mt-3 grid min-w-0 grid-cols-1 gap-2 text-sm" data-testid="word-summary">
          <p className="flex flex-wrap items-center gap-2">
            {ok ? <Badge tone="success">{t('web.paper.word.ok')}</Badge> : <Badge tone="danger">{t('web.paper.word.failed')}</Badge>}
            {last?.at && <span className="muted text-xs">{formatDate(last.at)}</span>}
            {duration != null && <span className="muted text-xs">{t('web.paper.word.duration', { seconds: formatNumber(duration / 1000, { maximumFractionDigits: 1 }) })}</span>}
            {ok && (
              <a className="btn btn-sm" href={client.paperWordUrl(ws, paper.id)} download={`${paper.id}.docx`} data-testid="word-download">
                {t('web.paper.word.download')}
              </a>
            )}
          </p>
          {csl && <p className="muted break-words text-xs">{t('web.paper.word.style', { csl })}</p>}
          <p className="text-xs">
            {t('web.paper.word.counts', {
              figures: result?.figures ?? last?.figures ?? 0,
              tables: result?.tables ?? last?.tables ?? 0,
              equations: result?.equations ?? last?.equations ?? 0,
              errors: errorCount,
              warnings: warningCount,
            })}
          </p>
          {layout > 0 && <p className="muted text-xs">{t('web.paper.word.layout_ignored', { count: layout })}</p>}
          <IssueList issues={errors} label={t('web.paper.word.errors')} />
          <IssueList issues={warnings} label={t('web.paper.word.warnings')} />
        </div>
      )}
      <p className="muted mt-3 text-xs">{t('web.paper.word.hint')}</p>
    </Section>
  );
}
