import { useId, useMemo, useState } from 'react';
import { useParams } from 'react-router';
import type { RollbackFileStatus, SnapshotEntry, SnapshotReason, WorkspaceId } from '@orange/sdk';
import { useHistory, useRollback, useRollbackPreview } from '../api/hooks';
import { useReadOnly } from '../api/useReadOnly';
import { useToast } from '../components/Toasts';
import { Badge, Dialog, EmptyState, ErrorState, Loading, PageHeader, TONE_CLASSES, type Tone } from '../components/ui';
import { humanizeKey, useT, type Translator } from '../i18n/useT';
import { usePageTitle } from '../lib/usePageTitle';

function formatReason(tr: Translator, reason: SnapshotReason, hideGit: boolean): string {
  const subject = reason.subject ?? '';
  const raw = reason.value ?? '';
  switch (reason.kind) {
    case 'job': {
      const value = raw ? (tr.tryT(`jobs.state.${raw}`) ?? tr.tryT(`web.jobs.state.${raw}`) ?? raw) : '';
      return tr.t('web.history.reason.job', { subject, value });
    }
    case 'direction':
      return tr.t('web.history.reason.direction');
    case 'point':
      return tr.t('web.history.reason.point', { subject });
    case 'run_imported':
      return tr.t('web.history.reason.run_imported', { subject });
    case 'run_marked': {
      const value = raw && raw !== 'none' ? (tr.tryT(`compute.mark.${raw}`) ?? raw) : raw;
      return tr.t('web.history.reason.run_marked', { subject, value });
    }
    case 'paper_created':
      return tr.t('web.history.reason.paper_created', { subject });
    case 'paper_built':
      return tr.t('web.history.reason.paper_built', { subject });
    case 'paper_status': {
      const value = raw ? (tr.tryT(`web.paper.status.${raw}`) ?? tr.tryT(`papers.status.${raw}`) ?? raw) : '';
      return tr.t('web.history.reason.paper_status', { subject, value });
    }
    case 'references_imported': {
      const count = Number(raw);
      return tr.t('web.history.reason.references_imported', { count: Number.isFinite(count) ? count : 0 });
    }
    case 'references_verified': {
      const count = Number(raw);
      return tr.t('web.history.reason.references_verified', { count: Number.isFinite(count) ? count : 0 });
    }
    case 'reference':
      return tr.t('web.history.reason.reference', { subject, value: raw });
    case 'reference_retractions':
      return tr.t('web.history.reason.reference_retractions');
    case 'dataset':
      return tr.t('web.history.reason.dataset', { subject, value: raw });
    case 'venue_profile':
      return tr.t('web.history.reason.venue_profile', { subject, value: raw });
    case 'plan':
      return tr.t('web.history.reason.plan', { subject, value: raw });
    case 'venue_targets':
      return tr.t('web.history.reason.venue_targets');
    case 'imported':
      return tr.t('web.history.reason.imported', { subject });
    case 'before_rollback':
      return !hideGit && subject
        ? tr.t('web.history.reason.before_rollback_ref', { subject })
        : tr.t('web.history.reason.before_rollback');
    case 'rolled_back':
      if (!hideGit && subject) {
        return raw
          ? tr.t('web.history.reason.rolled_back_ref_date', { subject, date: raw })
          : tr.t('web.history.reason.rolled_back_ref', { subject });
      }
      return raw ? tr.t('web.history.reason.rolled_back_date', { date: raw }) : tr.t('web.history.reason.rolled_back');
    case 'changes': {
      const count = Number(raw);
      return tr.t('web.history.reason.changes', { count: Number.isFinite(count) ? count : 0 });
    }
    case 'more': {
      const count = Number(raw);
      return tr.t('web.history.reason.more', { count: Number.isFinite(count) ? count : 0 });
    }
    case 'other':
      return tr.t('web.history.reason.other', { value: raw });
    default:
      return raw || subject || humanizeKey(reason.kind);
  }
}

/** Localized human description for a saved version from its structured `reasons`, falling back to `subject`. */
export function formatSnapshotDescription(
  tr: Translator,
  entry: Pick<SnapshotEntry, 'reasons' | 'subject'>,
  hideGit: boolean,
): string {
  if (!entry.reasons || entry.reasons.length === 0) return entry.subject;
  const parts = entry.reasons.map((r) => formatReason(tr, r, hideGit)).filter(Boolean);
  if (parts.length === 0) return entry.subject;
  return parts.join(tr.t('web.history.reason_sep'));
}

function formatBlocker(tr: Translator, code: string, jobsActive: readonly string[]): string {
  const values = code === 'workspace.jobs_active' ? { ids: jobsActive.join(', ') } : undefined;
  return tr.tryT(`errors.${code}`, values) ?? tr.tryT(`web.error.code.${code}`, values) ?? humanizeKey(code);
}

const FILE_STATUS_TONE: Record<RollbackFileStatus, Tone> = {
  revert: 'warning',
  restore: 'success',
  remove: 'danger',
};

const FILE_STATUS_KEY: Record<RollbackFileStatus, string> = {
  revert: 'web.history.rollback.file_status.revert',
  restore: 'web.history.rollback.file_status.restore',
  remove: 'web.history.rollback.file_status.remove',
};

/**
 * Version history of a workspace (`GET /workspaces/{ws}/history`) and rollback confirmation flow
 * (gap F4). Hides git commit ids, authors and jargon unless `[git] hide_in_gui` is false.
 */
export function HistoryPage() {
  const { ws = '' } = useParams();
  const tr = useT();
  const { t, formatDate } = tr;
  const history = useHistory(ws);
  const [selected, setSelected] = useState<SnapshotEntry | null>(null);
  usePageTitle(t('web.history.title'), ws);

  const firstPage = history.data?.pages[0];
  const status = firstPage?.status ?? 'ok';
  const hideGit = firstPage?.hide_git ?? true;
  const autoCommit = firstPage?.auto_commit ?? true;

  const items = useMemo(() => {
    const pages = history.data?.pages ?? [];
    const seen = new Set<string>();
    const out: SnapshotEntry[] = [];
    for (const page of pages) {
      for (const entry of page.items) {
        if (seen.has(entry.commit)) continue;
        seen.add(entry.commit);
        out.push(entry);
      }
    }
    return out;
  }, [history.data?.pages]);

  return (
    <>
      <PageHeader title={t('web.history.title')} subtitle={t('web.history.subtitle')} />

      {history.isPending ? (
        <Loading />
      ) : history.isError ? (
        <ErrorState error={history.error} onRetry={() => void history.refetch()} />
      ) : status === 'no_repo' ? (
        <div className="card px-5 py-8 text-center" data-testid="history-no-repo">
          <p className="text-base font-medium">{t('web.history.no_repo.title')}</p>
          <p className="muted mx-auto mt-2 max-w-xl text-sm">{t('web.history.no_repo.hint')}</p>
        </div>
      ) : status === 'unavailable' ? (
        <div className="card px-5 py-8 text-center" data-testid="history-unavailable">
          <p className="text-base font-medium">{t('web.history.unavailable.title')}</p>
          <p className="muted mx-auto mt-2 max-w-xl text-sm">{t('web.history.unavailable.hint')}</p>
        </div>
      ) : (
        <div className="space-y-4">
          {!autoCommit && (
            <p
              role="status"
              data-testid="history-auto-commit-off"
              className="rounded-md border border-stone-200 bg-stone-50 px-4 py-2.5 text-sm text-stone-700 dark:border-stone-800 dark:bg-stone-900 dark:text-stone-300"
            >
              {t('web.history.auto_commit_off')}
            </p>
          )}

          {items.length === 0 ? (
            <EmptyState>{t('web.history.empty')}</EmptyState>
          ) : (
            <div className="card p-4 sm:p-5">
              <ol
                aria-label={t('web.history.list_label')}
                className="relative space-y-5 before:absolute before:top-2 before:bottom-2 before:left-[7px] before:w-px before:bg-stone-200 dark:before:bg-stone-800"
              >
                {items.map((entry, index) => {
                  const isCurrent = index === 0;
                  const formattedDate = formatDate(entry.at);
                  const description = formatSnapshotDescription(tr, entry, hideGit);
                  return (
                    <li
                      key={entry.commit}
                      data-testid={`history-item-${index}`}
                      className="relative pl-6"
                    >
                      <span
                        aria-hidden="true"
                        className={`absolute top-1.5 left-[3px] h-2.5 w-2.5 rounded-full ${
                          isCurrent
                            ? 'bg-accent-500 ring-4 ring-accent-50 dark:ring-stone-900'
                            : 'bg-stone-300 dark:bg-stone-600'
                        }`}
                      />
                      <div className="flex flex-wrap items-start justify-between gap-3">
                        <div className="min-w-0 flex-1">
                          <div className="flex flex-wrap items-center gap-2">
                            <time dateTime={entry.at} className="text-sm font-medium text-ink dark:text-stone-100">
                              {formattedDate}
                            </time>
                            {isCurrent && <Badge tone="accent">{t('web.history.current')}</Badge>}
                          </div>
                          <p className="mt-1 break-words text-sm text-stone-800 [overflow-wrap:anywhere] dark:text-stone-200">{description}</p>
                          {!hideGit && (
                            <p className="muted mt-1 text-xs" data-testid={`history-meta-${index}`}>
                              <code className="font-mono">{entry.short}</code>
                              {entry.author_name && <> · {entry.author_name}</>}
                            </p>
                          )}
                        </div>
                        {!isCurrent && (
                          <button
                            type="button"
                            className="btn btn-sm shrink-0"
                            aria-label={t('web.history.rollback_to_aria', { date: formattedDate })}
                            onClick={() => setSelected(entry)}
                          >
                            {t('web.history.rollback_to')}
                          </button>
                        )}
                      </div>
                    </li>
                  );
                })}
              </ol>
            </div>
          )}

          {history.hasNextPage && (
            <div className="flex justify-center">
              <button
                type="button"
                className="btn"
                disabled={history.isFetchingNextPage}
                aria-busy={history.isFetchingNextPage}
                onClick={() => void history.fetchNextPage()}
              >
                {history.isFetchingNextPage ? t('web.common.loading') : t('web.history.load_more')}
              </button>
            </div>
          )}
        </div>
      )}

      {selected && (
        <RollbackDialog
          ws={ws}
          entry={selected}
          hideGit={hideGit}
          onClose={() => setSelected(null)}
        />
      )}
    </>
  );
}

function RollbackDialog({
  ws,
  entry,
  hideGit,
  onClose,
}: {
  ws: WorkspaceId;
  entry: SnapshotEntry;
  hideGit: boolean;
  onClose: () => void;
}) {
  const tr = useT();
  const { t, formatDate } = tr;
  const toast = useToast();
  const preview = useRollbackPreview(ws, entry.commit);
  const rollback = useRollback(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const [showFiles, setShowFiles] = useState(false);
  const filesId = useId();
  const blockersId = useId();

  const handleClose = () => {
    if (!rollback.isPending) onClose();
  };

  const canConfirm = preview.isSuccess && preview.data.can_rollback && !preview.data.current;
  const blockers = preview.data?.blockers ?? [];
  const changedFiles = preview.data?.changed_files ?? [];
  const changedTotal = preview.data?.changed_total ?? 0;
  const remainingFiles = Math.max(0, changedTotal - changedFiles.length);

  const confirm = () => {
    if (!canConfirm || rollback.isPending) return;
    rollback.mutate(entry.commit, {
      onSuccess: (result) => {
        const date = formatDate(result.at || entry.at);
        const message =
          !hideGit && result.before_short
            ? t('web.history.rollback.done_ref', { date, before: result.before_short })
            : t('web.history.rollback.done', { date });
        toast.push({ kind: 'success', message });
        onClose();
      },
    });
  };

  return (
    <Dialog
      open
      onClose={handleClose}
      title={t('web.history.rollback.title')}
      footer={
        <>
          <button type="button" className="btn" disabled={rollback.isPending} onClick={handleClose}>
            {t('common.cancel')}
          </button>
          <button
            type="button"
            className="btn btn-primary"
            disabled={!canConfirm || rollback.isPending || readOnly}
            title={readOnly ? hint : undefined}
            aria-busy={rollback.isPending}
            aria-describedby={blockers.length > 0 ? blockersId : undefined}
            onClick={confirm}
          >
            {rollback.isPending ? t('web.history.rollback.pending') : t('web.history.rollback.confirm')}
          </button>
        </>
      }
    >
      <div className="space-y-4 text-sm">
        <div className="rounded-md border border-stone-200 bg-stone-50 px-3 py-2.5 dark:border-stone-800 dark:bg-stone-950/60">
          <div className="flex flex-wrap items-center gap-2">
            <time dateTime={entry.at} className="font-medium">
              {formatDate(entry.at)}
            </time>
            {!hideGit && <code className="muted font-mono text-xs">{entry.short}</code>}
          </div>
          <p className="muted mt-0.5 break-words [overflow-wrap:anywhere]">{formatSnapshotDescription(tr, entry, hideGit)}</p>
        </div>

        {preview.isPending ? (
          <Loading label={t('web.history.rollback.loading_preview')} />
        ) : preview.isError ? (
          <ErrorState error={preview.error} onRetry={() => void preview.refetch()} />
        ) : (
          <>
            <div>
              <p className="label">{t('web.history.rollback.what_happens')}</p>
              <ul className="list-disc space-y-1 pl-5 text-stone-700 dark:text-stone-300">
                <li>{t('web.history.rollback.what_save_first')}</li>
                <li>{t('web.history.rollback.what_restore')}</li>
                <li>{t('web.history.rollback.what_jobs_then')}</li>
                <li>{t('web.history.rollback.what_jobs_running')}</li>
              </ul>
            </div>

            <div className="space-y-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <p className="font-medium" data-testid="rollback-changed-count">
                  {t('web.history.rollback.changed_count', { count: changedTotal })}
                </p>
                {changedFiles.length > 0 && (
                  <button
                    type="button"
                    className="btn btn-ghost btn-sm"
                    aria-expanded={showFiles}
                    aria-controls={filesId}
                    onClick={() => setShowFiles((v) => !v)}
                  >
                    {showFiles
                      ? t('web.history.rollback.hide_files')
                      : t('web.history.rollback.show_files', { count: changedTotal })}
                  </button>
                )}
              </div>

              {showFiles && changedFiles.length > 0 && (
                <div
                  id={filesId}
                  data-testid="rollback-file-list"
                  className="max-h-56 overflow-y-auto rounded-md border border-stone-200 bg-stone-50 p-2.5 dark:border-stone-800 dark:bg-stone-950/60"
                >
                  <ul className="space-y-1.5">
                    {changedFiles.map((file) => (
                      <li key={`${file.status}:${file.path}`} className="flex flex-wrap items-baseline gap-2 text-xs">
                        <Badge tone={FILE_STATUS_TONE[file.status] ?? 'neutral'}>
                          {t(FILE_STATUS_KEY[file.status] ?? 'web.history.rollback.file_status.revert')}
                        </Badge>
                        <code className="font-mono break-all text-stone-800 dark:text-stone-200">{file.path}</code>
                      </li>
                    ))}
                  </ul>
                  {remainingFiles > 0 && (
                    <p className="muted mt-2 text-xs" data-testid="rollback-more-files">
                      {t('web.history.rollback.more_files', { count: remainingFiles })}
                    </p>
                  )}
                </div>
              )}
            </div>

            {blockers.length > 0 && (
              <div
                id={blockersId}
                role="alert"
                data-testid="rollback-blockers"
                className={`rounded-md border px-3 py-2.5 text-sm ${TONE_CLASSES.danger}`}
              >
                <p className="font-medium">{t('web.history.rollback.blockers_heading')}</p>
                <ul className="mt-1 list-disc space-y-1 pl-5">
                  {blockers.map((code) => (
                    <li key={code}>{formatBlocker(tr, code, preview.data.jobs_active)}</li>
                  ))}
                </ul>
              </div>
            )}
          </>
        )}

        {rollback.isError && <ErrorState error={rollback.error} />}
      </div>
    </Dialog>
  );
}
