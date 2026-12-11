import { useId, useState, type FormEvent } from 'react';
import type { DataManifestStatus, Dataset, DatasetFileStatus, DatasetKind, WorkspaceId } from '@orange/sdk';
import {
  useCheckDataFiles,
  useDatasets,
  useImportDataset,
  useRefreshDataManifest,
  useRegisterDataset,
  useRehashDataset,
  useRemoveDataset,
  useUpdateDataset,
} from '../api/resultsHooks';
import { useReadOnly } from '../api/useReadOnly';
import { useT, type Translator } from '../i18n/useT';
import { formatBytes, shortSha } from '../lib/bytes';
import { safeHttpUrl } from '../lib/safeUrl';
import { Badge, Dialog, EmptyState, ErrorState, Field, Loading, Section, TONE_CLASSES, isStaleConflict, useErrorText, type Tone } from './ui';

const STATUS_TONE: Record<DatasetFileStatus, Tone> = { ok: 'success', changed: 'warning', unchecked: 'info', missing: 'danger' };

/** Localized import / registration warning (`data.warning.<code>`, `code:path` for one file). */
export function dataWarningText(tr: Translator, warning: string): string {
  const cut = warning.indexOf(':');
  const code = cut >= 0 ? warning.slice(0, cut) : warning;
  const path = cut >= 0 ? warning.slice(cut + 1) : '';
  return tr.tryT(`data.warning.${code}`, { path }) ?? warning;
}

/** The edit dialog keeps only the id: it is shown the dataset as the list query has it now. */
type DialogState = { mode: 'import' } | { mode: 'register' } | { mode: 'edit'; id: string } | null;
type DialogMode = { mode: 'import' } | { mode: 'register' } | { mode: 'edit'; dataset: Dataset };

/** What happened after the last action (shown in a status region). */
interface Notice {
  text: string;
  warnings: string[];
}

/**
 * The dataset registry (`orange data …`): every dataset with source, licence, version, files, size,
 * fingerprint and whether its files changed; the state of `data/MANIFEST.sha256`; the runs that
 * recorded other data. Import / register / edit / rehash / unregister.
 */
export function DatasetsPanel({ ws }: { ws: WorkspaceId }) {
  const tr = useT();
  const { t } = tr;
  const datasets = useDatasets(ws);
  const rehash = useRehashDataset(ws);
  const remove = useRemoveDataset(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const errorText = useErrorText();
  const [dialog, setDialog] = useState<DialogState>(null);
  const [removing, setRemoving] = useState<Dataset | null>(null);
  const [notice, setNotice] = useState<Notice | null>(null);
  const [actionError, setActionError] = useState<unknown>(null);

  const items = datasets.data?.items ?? [];
  const differs = datasets.data?.runs_data_differs ?? [];
  const editing = dialog?.mode === 'edit' ? (items.find((d) => d.id === dialog.id) ?? null) : null;
  // a dataset unregistered elsewhere while its edit dialog was open: nothing left to edit
  const dialogMode: DialogMode | null = dialog?.mode === 'edit' ? (editing ? { mode: 'edit', dataset: editing } : null) : dialog;

  const doRehash = (d: Dataset) => {
    if (readOnly) return;
    setActionError(null);
    rehash.mutate(d.id, {
      onSuccess: (res) =>
        setNotice({ text: t(res.changed ? 'web.results.data.rehash_changed' : 'web.results.data.rehash_unchanged', { id: d.id }), warnings: [] }),
      onError: (err) => setActionError(err),
    });
  };
  const doRemove = (d: Dataset) => {
    if (readOnly) return;
    setActionError(null);
    remove.mutate(d.id, {
      onSuccess: () => {
        setRemoving(null);
        setNotice({ text: t('web.results.data.removed', { id: d.id, path: d.path }), warnings: [] });
      },
      onError: (err) => {
        setRemoving(null);
        setActionError(err);
      },
    });
  };

  return (
    <Section
      title={t('web.results.data.title')}
      id="datasets"
      actions={
        <div className="flex flex-wrap gap-2">
          <button type="button" className="btn btn-sm btn-primary" onClick={() => setDialog({ mode: 'import' })} disabled={readOnly} title={readOnly ? hint : undefined}>
            {t('web.results.data.import')}
          </button>
          <button type="button" className="btn btn-sm" onClick={() => setDialog({ mode: 'register' })} disabled={readOnly} title={readOnly ? hint : undefined}>
            {t('web.results.data.register')}
          </button>
        </div>
      }
    >
      <p className="muted mb-3 text-xs">{t('web.results.data.intro')}</p>
      {datasets.isPending ? (
        <Loading />
      ) : datasets.isError ? (
        <ErrorState error={datasets.error} onRetry={() => void datasets.refetch()} />
      ) : (
        <>
          <ManifestLine
            ws={ws}
            manifest={datasets.data.manifest}
            hasDatasets={items.length > 0}
            uncheckedDatasets={items.filter((d) => d.status === 'unchecked').length}
          />
          {differs.length > 0 && (
            <p className={`mb-3 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.warning}`} data-testid="runs-data-differs">
              {t('web.results.data.runs_differ', { count: differs.length, runs: differs.join(', ') })}
            </p>
          )}
          {items.length === 0 ? <EmptyState>{t('web.results.data.empty')}</EmptyState> : <DatasetTable items={items} onEdit={(d) => setDialog({ mode: 'edit', id: d.id })} onRehash={doRehash} onRemove={setRemoving} busy={rehash.isPending ? rehash.variables : null} readOnly={readOnly} hint={hint} />}
        </>
      )}
      {(notice || actionError != null) && (
        <div role="status" className="mt-3 grid gap-1 text-sm" data-testid="data-notice">
          {actionError != null ? (
            <p className={`rounded-md border px-3 py-2 ${TONE_CLASSES.danger}`}>{errorText(actionError)}</p>
          ) : (
            notice && (
              <>
                <p>{notice.text}</p>
                {notice.warnings.length > 0 && (
                  <ul className="grid gap-1 text-xs" aria-label={t('web.results.data.warnings')}>
                    {notice.warnings.map((w, i) => (
                      <li key={`${w}-${i}`} className={`rounded border px-2 py-1 ${TONE_CLASSES.warning}`}>
                        {dataWarningText(tr, w)}
                      </li>
                    ))}
                  </ul>
                )}
              </>
            )
          )}
        </div>
      )}
      {dialogMode && (
        <DatasetDialog
          ws={ws}
          state={dialogMode}
          onClose={() => setDialog(null)}
          onDone={(n) => {
            setDialog(null);
            setActionError(null);
            setNotice(n);
          }}
          onStale={() => void datasets.refetch()}
        />
      )}
      <Dialog
        open={removing !== null}
        title={t('web.results.data.remove_title', { id: removing?.id ?? '' })}
        onClose={() => setRemoving(null)}
        footer={
          <>
            <button type="button" className="btn" onClick={() => setRemoving(null)}>
              {t('common.cancel')}
            </button>
            <button type="button" className="btn btn-danger" disabled={remove.isPending || readOnly} title={readOnly ? hint : undefined} onClick={() => removing && doRemove(removing)}>
              {t('web.results.data.remove_confirm')}
            </button>
          </>
        }
      >
        <p className="text-sm">{t('web.results.data.remove_text', { name: removing?.name ?? '', path: removing?.path ?? '' })}</p>
      </Dialog>
    </Section>
  );
}

function ManifestLine({
  ws,
  manifest,
  hasDatasets,
  uncheckedDatasets,
}: {
  ws: WorkspaceId;
  manifest: DataManifestStatus | null;
  hasDatasets: boolean;
  /** Datasets whose files were never hashed on this computer (status `unchecked`). */
  uncheckedDatasets: number;
}) {
  const tr = useT();
  const { t } = tr;
  const refresh = useRefreshDataManifest(ws);
  const check = useCheckDataFiles(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const errorText = useErrorText();
  if (!manifest) return null;
  const canRefresh = manifest.stale || (!manifest.exists && (hasDatasets || manifest.files_on_disk > 0));
  const uncheckedFiles = manifest.counts.unchecked ?? 0;
  const unchecked = uncheckedFiles > 0 || uncheckedDatasets > 0;
  return (
    <div className="mb-3 grid gap-1 text-sm" data-testid="manifest-status">
      <p>
        <span className="font-mono text-xs">{manifest.path}</span>{' '}
        {manifest.exists ? (
          <span title={manifest.sha256 ?? undefined}>
            {t('web.results.data.manifest_line', {
              sha: shortSha(manifest.sha256),
              files: manifest.files,
              size: formatBytes(tr, manifest.bytes_on_disk),
            })}
          </span>
        ) : (
          <span className="muted">{t('web.results.data.manifest_none')}</span>
        )}{' '}
        {manifest.exists && !manifest.stale && !unchecked && <Badge tone="success">{t('web.results.data.manifest_current')}</Badge>}
      </p>
      {manifest.stale && manifest.exists && (
        <p className={`rounded-md border px-3 py-2 ${TONE_CLASSES.warning}`}>
          {t('web.results.data.manifest_stale', {
            added: manifest.counts.added,
            changed: manifest.counts.changed,
            removed: manifest.counts.removed,
          })}
        </p>
      )}
      {unchecked && (
        <div className={`grid gap-2 rounded-md border px-3 py-2 ${TONE_CLASSES.info}`} data-testid="data-unchecked">
          <p>
            {uncheckedFiles > 0
              ? t('web.results.data.unchecked', { count: uncheckedFiles })
              : t('web.results.data.unchecked_datasets', { count: uncheckedDatasets })}
          </p>
          <div>
            <button type="button" className="btn btn-sm" disabled={check.isPending} aria-busy={check.isPending} onClick={() => check.mutate()}>
              {check.isPending ? t('web.results.data.checking') : t('web.results.data.check_files')}
            </button>
          </div>
        </div>
      )}
      {canRefresh && (
        <div>
          <button type="button" className="btn btn-sm" disabled={refresh.isPending || readOnly} title={readOnly ? hint : undefined} aria-busy={refresh.isPending} onClick={() => refresh.mutate()}>
            {refresh.isPending ? t('web.results.data.manifest_refreshing') : t('web.results.data.manifest_refresh')}
          </button>
        </div>
      )}
      {(refresh.isError || check.isError) && (
        <p role="alert" className={`rounded-md border px-3 py-2 ${TONE_CLASSES.danger}`}>
          {errorText(refresh.isError ? refresh.error : check.error)}
        </p>
      )}
    </div>
  );
}

function DatasetTable({
  items,
  onEdit,
  onRehash,
  onRemove,
  busy,
  readOnly,
  hint,
}: {
  items: Dataset[];
  onEdit: (d: Dataset) => void;
  onRehash: (d: Dataset) => void;
  onRemove: (d: Dataset) => void;
  busy: string | null | undefined;
  readOnly?: boolean;
  hint?: string;
}) {
  const tr = useT();
  const { t, label } = tr;
  return (
    <div className="orange-scrollbar overflow-x-auto">
      <table className="data-table data-table-compact">
        <caption className="sr-only">{t('web.results.data.title')}</caption>
        <thead>
          <tr>
            <th scope="col">{t('web.results.data.col.id')}</th>
            <th scope="col">{t('web.results.data.col.name')}</th>
            <th scope="col">{t('web.results.data.col.kind')}</th>
            <th scope="col">{t('web.results.data.col.version')}</th>
            <th scope="col">{t('web.results.data.col.license')}</th>
            <th scope="col">{t('web.results.data.col.source')}</th>
            <th scope="col">{t('web.results.data.col.files')}</th>
            <th scope="col">{t('web.results.data.col.size')}</th>
            <th scope="col">{t('web.results.data.col.sha')}</th>
            <th scope="col">{t('web.results.data.col.status')}</th>
            <th scope="col">
              <span className="sr-only">{t('web.results.data.col.actions')}</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {items.map((d) => {
            const href = safeHttpUrl(d.source);
            const status = d.status ?? 'ok';
            return (
              <tr key={d.id} data-testid={`dataset-row-${d.id}`}>
                <th scope="row" className="font-mono text-xs">
                  {d.id}
                </th>
                <td>
                  <span className="font-medium">{d.name}</span>
                  <div className="muted font-mono text-xs">{d.path}</div>
                  {d.description && <div className="muted text-xs">{d.description}</div>}
                  {d.citation && <div className="muted text-xs">{t('web.results.data.citation', { citation: d.citation })}</div>}
                </td>
                <td>{label(`data.kind.${d.kind}`)}</td>
                <td className="whitespace-nowrap">{d.version || '—'}</td>
                <td className="whitespace-nowrap">{d.license_known ? d.license : <Badge tone="warning">{t('web.results.data.license_unknown')}</Badge>}</td>
                <td className="max-w-[13rem] text-xs break-all">
                  {href ? (
                    <a href={href} target="_blank" rel="noreferrer noopener">
                      {d.source}
                    </a>
                  ) : (
                    d.source || '—'
                  )}
                </td>
                <td className="text-right whitespace-nowrap tabular-nums">{tr.formatNumber(d.files)}</td>
                <td className="text-right whitespace-nowrap tabular-nums">{formatBytes(tr, d.bytes)}</td>
                <td className="font-mono text-xs whitespace-nowrap" title={d.sha256}>
                  {shortSha(d.sha256)}
                </td>
                <td>
                  <Badge tone={STATUS_TONE[status]}>{label(`data.status.${status}`)}</Badge>
                </td>
                <td>
                  <div className="flex min-w-[7rem] flex-wrap gap-1">
                    <button type="button" className="btn btn-sm" onClick={() => onEdit(d)} disabled={readOnly} title={readOnly ? hint : undefined} aria-label={t('web.results.data.edit_named', { id: d.id })}>
                      {t('web.results.data.edit')}
                    </button>
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => onRehash(d)}
                      disabled={busy === d.id || readOnly}
                      title={readOnly ? hint : undefined}
                      aria-busy={busy === d.id}
                      aria-label={t('web.results.data.rehash_named', { id: d.id })}
                    >
                      {t('web.results.data.rehash')}
                    </button>
                    <button type="button" className="btn btn-sm btn-danger" onClick={() => onRemove(d)} disabled={readOnly} title={readOnly ? hint : undefined} aria-label={t('web.results.data.remove_named', { id: d.id })}>
                      {t('web.results.data.remove')}
                    </button>
                  </div>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

const META_FIELDS = ['name', 'source', 'license', 'version', 'citation', 'description'] as const;
type MetaField = (typeof META_FIELDS)[number];

function DatasetDialog({
  ws,
  state,
  onClose,
  onDone,
  onStale,
}: {
  ws: WorkspaceId;
  state: DialogMode;
  onClose: () => void;
  onDone: (notice: Notice) => void;
  onStale: () => void;
}) {
  const { t } = useT();
  const errorText = useErrorText();
  const id = useId();
  const doImport = useImportDataset(ws);
  const doRegister = useRegisterDataset(ws);
  const doUpdate = useUpdateDataset(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const current = state.mode === 'edit' ? state.dataset : null;
  const initial = Object.fromEntries(META_FIELDS.map((f) => [f, current ? current[f] : ''])) as Record<MetaField, string>;
  const [meta, setMeta] = useState<Record<MetaField, string>>(initial);
  // The dataset the form was filled from: the user's changes are the fields that differ from it, and its
  // revision is the one sent. After a conflict (edited elsewhere) the refetched dataset becomes the base:
  // fields the user did not touch take the new values, edited fields keep the user's text, and the next
  // save sends the new revision. Never without a conflict: a refetch alone must not defeat the check.
  const [base, setBase] = useState<Dataset | null>(current);
  const [rebase, setRebase] = useState(false);
  if (rebase && current && base && current.revision !== base.revision) {
    setMeta(Object.fromEntries(META_FIELDS.map((f) => [f, meta[f] === base[f] ? current[f] : meta[f]])) as Record<MetaField, string>);
    setBase(current);
    setRebase(false);
  }
  const [path, setPath] = useState('');
  const [kind, setKind] = useState<DatasetKind>('raw');
  const [error, setError] = useState<unknown>(null);
  const pending = doImport.isPending || doRegister.isPending || doUpdate.isPending;

  const set = (f: MetaField) => (value: string) => setMeta((m) => ({ ...m, [f]: value }));
  const cleanMeta = () => Object.fromEntries(META_FIELDS.map((f) => [f, meta[f].trim()])) as Record<MetaField, string>;

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (readOnly) return;
    setError(null);
    const m = cleanMeta();
    const fail = (err: unknown) => {
      if (isStaleConflict(err)) {
        setRebase(true);
        onStale();
      }
      setError(err);
    };
    if (state.mode === 'edit') {
      const from = base ?? state.dataset;
      const changes = Object.fromEntries(META_FIELDS.filter((f) => m[f] !== from[f]).map((f) => [f, m[f]]));
      if (Object.keys(changes).length === 0) {
        onClose();
        return;
      }
      doUpdate.mutate(
        { id: from.id, body: { revision: from.revision, ...changes } },
        { onSuccess: (d) => onDone({ text: t('web.results.data.updated', { id: d.id }), warnings: [] }), onError: fail },
      );
    } else if (state.mode === 'import') {
      doImport.mutate(
        { path: path.trim(), kind, ...m },
        { onSuccess: (r) => onDone({ text: t('web.results.data.imported', { id: r.dataset.id, path: r.dataset.path }), warnings: r.warnings }), onError: fail },
      );
    } else {
      doRegister.mutate(
        { path: path.trim(), ...m },
        { onSuccess: (r) => onDone({ text: t('web.results.data.registered', { id: r.dataset.id, path: r.dataset.path }), warnings: r.warnings }), onError: fail },
      );
    }
  };

  const title =
    state.mode === 'edit'
      ? t('web.results.data.edit_title', { id: state.dataset.id })
      : state.mode === 'import'
        ? t('web.results.data.import_title')
        : t('web.results.data.register_title');
  const canSubmit = !readOnly && meta.name.trim() !== '' && (state.mode === 'edit' || path.trim() !== '');

  return (
    <Dialog open title={title} onClose={onClose}>
      <form onSubmit={submit} aria-label={title}>
        {state.mode === 'import' && <p className="muted mb-3 text-xs">{t('web.results.data.import_intro')}</p>}
        {state.mode !== 'edit' && (
          <Field
            label={state.mode === 'import' ? t('web.results.data.field.path_import') : t('web.results.data.field.path_register')}
            hint={state.mode === 'import' ? t('web.results.data.hint.path_import') : t('web.results.data.hint.path_register')}
            htmlFor={`${id}-path`}
          >
            <input
              id={`${id}-path`}
              className="input font-mono"
              value={path}
              onChange={(e) => setPath(e.target.value)}
              required
              autoComplete="off"
              spellCheck={false}
              placeholder={state.mode === 'import' ? '~/Downloads/mnist' : 'data/processed/features'}
            />
          </Field>
        )}
        {state.mode === 'import' && (
          <Field label={t('web.results.data.field.kind')} hint={t('web.results.data.hint.kind')} htmlFor={`${id}-kind`}>
            <select id={`${id}-kind`} className="input" value={kind} onChange={(e) => setKind(e.target.value as DatasetKind)}>
              <option value="raw">{t('web.results.data.kind_raw')}</option>
              <option value="processed">{t('web.results.data.kind_processed')}</option>
            </select>
          </Field>
        )}
        <Field label={t('web.results.data.field.name')} htmlFor={`${id}-name`}>
          <input id={`${id}-name`} className="input" value={meta.name} onChange={(e) => set('name')(e.target.value)} required maxLength={200} />
        </Field>
        <Field label={t('web.results.data.field.source')} hint={t('web.results.data.hint.source')} htmlFor={`${id}-source`}>
          <input id={`${id}-source`} className="input" value={meta.source} onChange={(e) => set('source')(e.target.value)} maxLength={2000} />
        </Field>
        <div className="grid grid-cols-1 gap-x-3 sm:grid-cols-2">
          <Field label={t('web.results.data.field.license')} hint={t('web.results.data.hint.license')} htmlFor={`${id}-license`}>
            <input id={`${id}-license`} className="input" value={meta.license} onChange={(e) => set('license')(e.target.value)} maxLength={200} />
          </Field>
          <Field label={t('web.results.data.field.version')} htmlFor={`${id}-version`}>
            <input id={`${id}-version`} className="input" value={meta.version} onChange={(e) => set('version')(e.target.value)} maxLength={100} />
          </Field>
        </div>
        <Field label={t('web.results.data.field.citation')} hint={t('web.results.data.hint.citation')} htmlFor={`${id}-citation`}>
          <input id={`${id}-citation`} className="input" value={meta.citation} onChange={(e) => set('citation')(e.target.value)} maxLength={500} />
        </Field>
        <Field label={t('web.results.data.field.description')} htmlFor={`${id}-description`}>
          <textarea id={`${id}-description`} className="input min-h-20" value={meta.description} onChange={(e) => set('description')(e.target.value)} maxLength={20000} />
        </Field>
        {state.mode === 'import' && pending && (
          <p role="status" className="muted text-xs">
            {t('web.results.data.importing')}
          </p>
        )}
        {error != null && (
          <p role="alert" className={`mb-2 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.danger}`}>
            {errorText(error)}
          </p>
        )}
        <div className="mt-4 flex justify-end gap-2">
          <button type="button" className="btn" onClick={onClose}>
            {t('common.cancel')}
          </button>
          <button type="submit" className="btn btn-primary" disabled={!canSubmit || pending} title={readOnly ? hint : undefined} aria-busy={pending}>
            {state.mode === 'edit' ? t('web.results.data.save') : state.mode === 'import' ? t('web.results.data.import_submit') : t('web.results.data.register_submit')}
          </button>
        </div>
      </form>
    </Dialog>
  );
}
