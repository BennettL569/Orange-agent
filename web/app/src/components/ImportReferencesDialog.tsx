import { useEffect, useId, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router';
import type {
  ReferenceImportItem,
  ReferenceImportPreview,
  ReferenceImportProblem,
  ReferenceImportResult,
  WorkspaceId,
} from '@orange/sdk';
import { useImportReferences, usePreviewReferenceImport } from '../api/hooks';
import { useReadOnly } from '../api/useReadOnly';
import { useT, type Translator } from '../i18n/useT';
import { readAsBase64 } from '../lib/files';
import { VerifyReferences, formatBibLocator } from './ReferenceParts';
import { Badge, Dialog, Field, Loading, TONE_CLASSES, useErrorText } from './ui';

const MAX_IMPORT_BYTES = 10 * 1024 * 1024;
const PAGE_SIZE = 100;
const ACCEPT = '.ris,.enw,.xml,.net,.txt,.bib,.bibtex';

function formatProblem(tr: Translator, problem: ReferenceImportProblem): string {
  const params: Record<string, string | number> = { ...problem.params };
  if (problem.code === 'broken_record' && typeof params.reason === 'string') {
    params.reason = tr.tryT(`references.import.reason.${params.reason}`) ?? params.reason;
  }
  const text = tr.tryT(`references.import.problem.${problem.code}`, params) ?? problem.code;
  return problem.line !== null ? tr.t('web.ref_import.line', { line: problem.line, problem: text }) : text;
}

function formatDuplicate(tr: Translator, item: ReferenceImportItem): string | null {
  const dup = item.duplicate;
  if (!dup) return null;
  const by = tr.tryT(`references.import.duplicate.by.${dup.by}`) ?? dup.by;
  if (dup.in === 'library' && dup.citekey) {
    return tr.t('references.import.duplicate.library', { citekey: dup.citekey, by });
  }
  if (dup.in === 'file' && dup.index !== null) {
    return tr.t('references.import.duplicate.file', { index: dup.index, by });
  }
  return by;
}

/**
 * Import reference lists exported from CNKI, Wanfang, EndNote, NoteExpress and Zotero (docs/dev/REFERENCES.md).
 * Preview and import run locally without contacting external literature services; imported works enter as
 * unverified until verified or confirmed by hand.
 */
export function ImportReferencesDialog({
  ws,
  offlineReason,
  onClose,
}: {
  ws: WorkspaceId;
  offlineReason?: 'demo' | 'external_search_off' | null;
  onClose: () => void;
}) {
  const tr = useT();
  const { t, tryT } = tr;
  const previewMut = usePreviewReferenceImport(ws);
  const importMut = useImportReferences(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const errorText = useErrorText();
  const inputId = useId();

  const [fileName, setFileName] = useState<string | null>(null);
  const [contentBase64, setContentBase64] = useState<string | null>(null);
  const [fileError, setFileError] = useState<string | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewError, setPreviewError] = useState<unknown>(null);
  const [preview, setPreview] = useState<ReferenceImportPreview | null>(null);
  const [selected, setSelected] = useState<Set<number>>(() => new Set());
  const [visibleCount, setVisibleCount] = useState(PAGE_SIZE);
  const [result, setResult] = useState<ReferenceImportResult | null>(null);

  const requestIdRef = useRef(0);
  const fileInputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    return () => {
      requestIdRef.current += 1;
    };
  }, []);

  const resetAll = () => {
    requestIdRef.current += 1;
    setFileName(null);
    setContentBase64(null);
    setFileError(null);
    setPreviewLoading(false);
    setPreviewError(null);
    setPreview(null);
    setSelected(new Set());
    setVisibleCount(PAGE_SIZE);
    setResult(null);
    previewMut.reset();
    importMut.reset();
    if (fileInputRef.current) fileInputRef.current.value = '';
  };

  const handleFile = async (file: File | null) => {
    const reqId = ++requestIdRef.current;
    setFileError(null);
    setPreviewError(null);
    setPreview(null);
    setSelected(new Set());
    setVisibleCount(PAGE_SIZE);
    setResult(null);
    setContentBase64(null);
    previewMut.reset();
    importMut.reset();

    if (!file) {
      setFileName(null);
      setPreviewLoading(false);
      return;
    }

    setFileName(file.name);
    if (file.size === 0) {
      setPreviewLoading(false);
      setFileError(
        t('errors.references.import_unreadable', {
          reason: t('errors.references.import_unreadable.reason.empty'),
        }),
      );
      return;
    }
    if (file.size > MAX_IMPORT_BYTES) {
      setPreviewLoading(false);
      setFileError(t('errors.references.import_too_large', { limit_mb: MAX_IMPORT_BYTES / (1024 * 1024) }));
      return;
    }

    setPreviewLoading(true);
    try {
      const b64 = await readAsBase64(file);
      if (requestIdRef.current !== reqId) return;
      setContentBase64(b64);
      const data = await previewMut.mutateAsync(b64);
      if (requestIdRef.current !== reqId) return;
      setPreview(data);
      setSelected(new Set(data.items.filter((i) => i.status === 'new').map((i) => i.index)));
      setVisibleCount(PAGE_SIZE);
    } catch (err) {
      if (requestIdRef.current !== reqId) return;
      setPreviewError(err);
    } finally {
      if (requestIdRef.current === reqId) {
        setPreviewLoading(false);
      }
    }
  };

  const newIndices = useMemo(
    () => (preview ? preview.items.filter((i) => i.status === 'new').map((i) => i.index) : []),
    [preview],
  );

  const toggleItem = (index: number) => {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(index)) next.delete(index);
      else next.add(index);
      return next;
    });
  };

  const selectAll = () => setSelected(new Set(newIndices));
  const selectNone = () => setSelected(new Set());

  const runImport = () => {
    if (!preview || !contentBase64 || selected.size === 0 || readOnly || importMut.isPending) return;
    const entries = [...selected].sort((a, b) => a - b);
    importMut.mutate(
      { content_base64: contentBase64, sha256: preview.sha256, entries },
      {
        onSuccess: (res) => setResult(res),
      },
    );
  };

  const addedCitekeys = useMemo(
    () =>
      (result?.items ?? [])
        .filter((i) => i.outcome === 'added' && typeof i.citekey === 'string' && i.citekey.length > 0)
        .map((i) => i.citekey as string),
    [result],
  );

  const alreadyCount = useMemo(
    () => (result?.items ?? []).filter((i) => i.outcome === 'already').length,
    [result],
  );
  const invalidCount = useMemo(
    () => (result?.items ?? []).filter((i) => i.outcome === 'invalid').length,
    [result],
  );

  const busy = previewLoading || importMut.isPending;
  const visibleItems = preview ? preview.items.slice(0, visibleCount) : [];
  const remaining = preview ? Math.max(0, preview.items.length - visibleCount) : 0;

  return (
    <Dialog
      open
      onClose={() => {
        if (!importMut.isPending) onClose();
      }}
      title={t('web.ref_import.title')}
      footer={
        <>
          <button type="button" className="btn" onClick={onClose} disabled={importMut.isPending}>
            {t(result ? 'common.close' : 'common.cancel')}
          </button>
          {result ? (
            <button type="button" className="btn" onClick={resetAll}>
              {t('web.ref_import.choose_another')}
            </button>
          ) : (
            <button
              type="button"
              className="btn btn-primary"
              disabled={!preview || selected.size === 0 || busy || readOnly}
              title={readOnly ? hint : undefined}
              aria-busy={importMut.isPending}
              onClick={runImport}
            >
              {importMut.isPending ? t('web.ref_import.importing') : t('web.ref_import.submit', { count: selected.size })}
            </button>
          )}
        </>
      }
    >
      <div className="grid min-w-0 gap-3 text-sm">
        <Field label={t('web.ref_import.file_label')} hint={t('web.ref_import.help')} htmlFor={inputId}>
          <input
            ref={fileInputRef}
            id={inputId}
            type="file"
            accept={ACCEPT}
            className="input w-full"
            disabled={importMut.isPending || readOnly}
            onChange={(e) => void handleFile(e.target.files?.[0] ?? null)}
          />
        </Field>
        {fileName && !result && <p className="muted break-all text-xs">{fileName}</p>}

        {fileError && (
          <p role="alert" className={`rounded-md border px-3 py-2 text-xs ${TONE_CLASSES.danger}`} data-testid="import-file-error">
            {fileError}
          </p>
        )}

        <div aria-live="polite">
          {previewLoading && (
            <div data-testid="import-preview-loading">
              <Loading label={t('web.ref_import.loading')} />
            </div>
          )}
        </div>

        {previewError !== null && (
          <p role="alert" className={`rounded-md border px-3 py-2 text-xs ${TONE_CLASSES.danger}`} data-testid="import-preview-error">
            {errorText(previewError)}
          </p>
        )}

        {importMut.isError && (
          <p role="alert" className={`rounded-md border px-3 py-2 text-xs ${TONE_CLASSES.danger}`} data-testid="import-submit-error">
            {errorText(importMut.error)}
          </p>
        )}

        {result ? (
          <div className="grid min-w-0 gap-3" data-testid="import-result">
            <p className="font-medium" role="status">
              {t('web.ref_import.result.summary', {
                added: result.added,
                already: alreadyCount,
                invalid: invalidCount,
              })}
            </p>
            {result.added > 0 && (
              <>
                <div role="note" className={`rounded-md border px-3 py-2 text-xs leading-relaxed ${TONE_CLASSES.warning}`}>
                  {t('web.ref_import.result.unverified_notice')}
                </div>
                <VerifyReferences ws={ws} citekeys={addedCitekeys} offlineReason={result.offline_reason ?? offlineReason} />
                <p className="muted text-xs leading-relaxed">
                  {t('web.ref_import.result.undo')}{' '}
                  <Link className="underline" to={`/w/${encodeURIComponent(ws)}/history`} onClick={onClose}>
                    {t('web.ref_import.result.history_link')}
                  </Link>
                  {t('web.ref_import.result.history_end')}
                </p>
              </>
            )}
          </div>
        ) : (
          preview && (
            <div className="grid min-w-0 gap-3" data-testid="import-preview">
              <div className="rounded-md border border-stone-200 px-3 py-2 text-xs dark:border-stone-700">
                <p className="font-medium">
                  {t('web.ref_import.meta', {
                    format: tryT(`references.import.format.${preview.format}`) ?? preview.format,
                    encoding: preview.encoding,
                  })}
                </p>
                <p className="mt-1" data-testid="import-preview-counts">
                  {t('web.ref_import.counts', preview.counts)}
                </p>
                {(preview.ignored.notes > 0 || preview.ignored.attachments > 0) && (
                  <p className="muted mt-1">{t('web.ref_import.ignored', preview.ignored)}</p>
                )}
              </div>

              {preview.problems.length > 0 && (
                <div className={`rounded-md border px-3 py-2 text-xs ${TONE_CLASSES.warning}`} data-testid="import-file-problems">
                  <p className="font-medium">{t('web.ref_import.file_problems')}</p>
                  <ul className="mt-1 list-disc pl-5">
                    {preview.problems.map((p, idx) => (
                      <li key={`${p.code}-${idx}`} className="break-words">
                        {formatProblem(tr, p)}
                      </li>
                    ))}
                  </ul>
                </div>
              )}

              {newIndices.length > 0 && (
                <div className="flex flex-wrap items-center gap-2 text-xs">
                  <button type="button" className="btn btn-sm" onClick={selectAll}>
                    {t('web.ref_import.select_all')}
                  </button>
                  <button type="button" className="btn btn-sm" onClick={selectNone}>
                    {t('web.ref_import.select_none')}
                  </button>
                  <span className="muted ml-auto" data-testid="import-selected-count">
                    {t('web.ref_import.selected_count', { selected: selected.size, available: newIndices.length })}
                  </span>
                </div>
              )}

              <ul className="grid max-h-[45vh] gap-2 overflow-y-auto pr-1" data-testid="import-preview-list">
                {visibleItems.map((item) => {
                  const isNew = item.status === 'new';
                  const dupText = formatDuplicate(tr, item);
                  const authorText =
                    item.authors.length > 0
                      ? item.authors_incomplete
                        ? t('web.ref_import.authors_et_al', { authors: item.authors.slice(0, 6).join(', ') })
                        : item.authors.slice(0, 6).join(', ')
                      : '';
                  const locator = formatBibLocator(item.volume, item.issue, item.pages);
                  const meta = [authorText, item.venue, item.year, locator].filter(Boolean).join(' · ');

                  return (
                    <li
                      key={item.index}
                      className="min-w-0 rounded-md border border-stone-200 px-3 py-2 text-xs dark:border-stone-700"
                      data-testid={`import-item-${item.index}`}
                    >
                      <label className="flex min-w-0 items-start gap-2">
                        <input
                          type="checkbox"
                          className="mt-0.5 shrink-0"
                          checked={isNew && selected.has(item.index)}
                          disabled={!isNew || importMut.isPending}
                          onChange={() => toggleItem(item.index)}
                        />
                        <div className="min-w-0 flex-1">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <span className="font-mono text-[11px] text-stone-500">#{item.index}</span>
                            <Badge tone={isNew ? 'success' : item.status === 'invalid' ? 'danger' : 'neutral'}>
                              {tryT(`references.import.status.${item.status}`) ?? item.status}
                            </Badge>
                            {item.doi && <span className="muted break-all font-mono text-[11px]">{item.doi}</span>}
                          </div>
                          <p className="mt-0.5 break-words font-medium text-sm">
                            {item.title || t('web.ref_import.untitled')}
                          </p>
                          {meta && <p className="muted break-words">{meta}</p>}
                          {dupText && <p className="muted mt-0.5 break-words">{dupText}</p>}
                          {item.problems.length > 0 && (
                            <ul className="mt-1 list-disc pl-4 text-amber-800 dark:text-amber-300">
                              {item.problems.map((p, pidx) => (
                                <li key={`${p.code}-${pidx}`} className="break-words">
                                  {formatProblem(tr, p)}
                                </li>
                              ))}
                            </ul>
                          )}
                        </div>
                      </label>
                    </li>
                  );
                })}
              </ul>

              {remaining > 0 && (
                <button
                  type="button"
                  className="btn btn-sm self-start"
                  onClick={() => setVisibleCount((c) => c + PAGE_SIZE)}
                >
                  {t('web.ref_import.show_more', { remaining })}
                </button>
              )}
            </div>
          )
        )}
      </div>
    </Dialog>
  );
}
