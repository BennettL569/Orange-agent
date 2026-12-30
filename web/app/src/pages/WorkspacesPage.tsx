import { useState, type FormEvent } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Link, useNavigate } from 'react-router';
import { isApiError, type RemoveWorkspaceResult, type WorkspaceRef } from '@orange/sdk';
import { useWorkspaces } from '../api/hooks';
import { qk } from '../api/keys';
import { useToast } from '../components/Toasts';
import { Badge, Dialog, EmptyState, ErrorState, Field, Loading, PageHeader, Section, useErrorText } from '../components/ui';
import { useLocale } from '../i18n/I18nProvider';
import { normalizeLocale } from '../i18n/catalogs';
import { useT } from '../i18n/useT';
import { usePageTitle } from '../lib/usePageTitle';
import { useClient } from '../services';

/** Workspace picker: registered workspaces + open-or-init a folder. */
export function WorkspacesPage() {
  const { t } = useT();
  const client = useClient();
  const qc = useQueryClient();
  const errorText = useErrorText();
  usePageTitle(t('web.workspaces.title'));
  const workspaces = useWorkspaces();
  const [removing, setRemoving] = useState<WorkspaceRef | null>(null);
  const [removedNotice, setRemovedNotice] = useState<RemoveWorkspaceResult | null>(null);

  const remove = useMutation({
    mutationFn: ({ id, path, cancelJobs }: { id: string; path: string; cancelJobs: boolean }) =>
      client.removeWorkspace(id, path, cancelJobs),
    onSuccess: (res) => {
      setRemoving(null);
      setRemovedNotice(res);
      qc.removeQueries({ queryKey: qk.ws(res.id) });
      void qc.invalidateQueries({ queryKey: qk.workspaces() });
      void qc.invalidateQueries({ queryKey: ['jobs-orphaned'] });
    },
    onError: (err, { id }) => {
      if (isApiError(err) && err.status === 404) {
        setRemoving(null);
        qc.removeQueries({ queryKey: qk.ws(id) });
        void qc.invalidateQueries({ queryKey: qk.workspaces() });
        void qc.invalidateQueries({ queryKey: ['jobs-orphaned'] });
      } else if (isApiError(err) && err.code === 'workspace.path_changed') {
        void qc.invalidateQueries({ queryKey: qk.workspaces() });
      } else if (isApiError(err) && err.code === 'workspace.remove_would_cancel_jobs') {
        setRemoving((cur) => (cur && cur.id === id ? { ...cur, missing: true } : cur));
        void qc.invalidateQueries({ queryKey: qk.workspaces() });
      }
    },
  });

  const openRemoveDialog = (w: WorkspaceRef) => {
    remove.reset();
    setRemoving(w);
  };
  const closeRemoveDialog = () => {
    if (remove.isPending) return;
    remove.reset();
    setRemoving(null);
  };

  return (
    <main id="main" tabIndex={-1} className="mx-auto w-full max-w-4xl flex-1 px-4 py-8 focus:outline-none">
      <PageHeader title={t('web.workspaces.title')} subtitle={t('web.workspaces.subtitle')} />
      <div className="grid grid-cols-1 gap-6">
        {removedNotice && (
          <div
            role="status"
            className="rounded-md border border-stone-200 bg-stone-50 px-4 py-3 text-sm dark:border-stone-800 dark:bg-stone-900"
          >
            <p>
              {t(
                removedNotice.missing ? 'web.workspaces.remove_notice.text_missing' : 'web.workspaces.remove_notice.text',
                { name: removedNotice.name, path: removedNotice.path },
              )}
            </p>
            {removedNotice.cancelled_jobs.length > 0 && (
              <p className="mt-1 text-xs text-amber-800 dark:text-amber-200">
                {t('web.workspaces.remove_notice.cancelled_jobs', {
                  count: removedNotice.cancelled_jobs.length,
                  ids: removedNotice.cancelled_jobs.join(', '),
                })}
              </p>
            )}
            {removedNotice.home_cache && (
              <p className="muted mt-1 font-mono text-xs">
                {t('web.workspaces.remove_notice.home_cache', { path: removedNotice.home_cache })}
              </p>
            )}
          </div>
        )}
        <Section title={t('web.workspaces.registered')}>
          {workspaces.isPending ? (
            <Loading />
          ) : workspaces.isError ? (
            <ErrorState error={workspaces.error} onRetry={() => void workspaces.refetch()} />
          ) : workspaces.data.length === 0 ? (
            <EmptyState>{t('web.workspaces.empty')}</EmptyState>
          ) : (
            <ul className="divide-y divide-stone-100 dark:divide-stone-800">
              {workspaces.data.map((w) => (
                <li key={w.id} className="flex flex-wrap items-center gap-3 py-3 first:pt-0 last:pb-0">
                  <div className="min-w-0 flex-1">
                    {w.missing ? (
                      <span className="font-medium">{w.name}</span>
                    ) : (
                      <Link to={`/w/${encodeURIComponent(w.id)}`} className="font-serif text-lg font-semibold">
                        {w.name}
                      </Link>
                    )}
                    <p className="muted truncate font-mono text-xs" data-truncate-ok>{w.path}</p>
                    {w.missing && <p className="muted mt-1 text-xs">{t('web.workspaces.missing_hint')}</p>}
                  </div>
                  {w.missing && <Badge tone="danger">{t('web.workspaces.missing')}</Badge>}
                  {w.read_only && <Badge tone="warning">{t('web.workspace.read_only')}</Badge>}
                  <button
                    type="button"
                    className="btn btn-sm btn-ghost"
                    aria-label={t('web.workspaces.remove_aria', { name: w.name })}
                    onClick={() => openRemoveDialog(w)}
                  >
                    {t('web.workspaces.remove')}
                  </button>
                </li>
              ))}
            </ul>
          )}
        </Section>
        <OrphanedJobs />
        <OpenWorkspaceForm />
      </div>
      <Dialog
        open={removing !== null}
        title={removing ? t('web.workspaces.remove_dialog.title', { name: removing.name }) : ''}
        onClose={closeRemoveDialog}
        footer={
          <>
            <button type="button" className="btn btn-sm" disabled={remove.isPending} onClick={closeRemoveDialog}>
              {t('common.cancel')}
            </button>
            <button
              type="button"
              className="btn btn-sm btn-danger"
              disabled={remove.isPending || !removing}
              onClick={() => {
                if (removing) remove.mutate({ id: removing.id, path: removing.path, cancelJobs: Boolean(removing.missing) });
              }}
            >
              {t('web.workspaces.remove_dialog.confirm')}
            </button>
          </>
        }
      >
        {removing && (
          <div className="space-y-3 text-sm">
            <p>{t(removing.missing ? 'web.workspaces.remove_dialog.body_missing' : 'web.workspaces.remove_dialog.body')}</p>
            <p className="muted break-all rounded bg-stone-100 px-2.5 py-1.5 font-mono text-xs dark:bg-stone-800">{removing.path}</p>
            {remove.isError && !(isApiError(remove.error) && remove.error.status === 404) && (
              <p role="alert" className="text-sm text-red-700 dark:text-red-300">
                {errorText(remove.error)}
              </p>
            )}
          </div>
        )}
      </Dialog>
    </main>
  );
}

/**
 * Jobs interrupted while their workspace folder could not be reached (`GET /jobs/orphaned`): the
 * workspace row is not a link while the folder is missing, so they are decided here. Resume needs
 * the folder back; abandon gives the job up.
 */
function OrphanedJobs() {
  const { t, label } = useT();
  const client = useClient();
  const qc = useQueryClient();
  const errorText = useErrorText();
  const orphans = useQuery({ queryKey: ['jobs-orphaned'], queryFn: () => client.listOrphanedJobs() });
  const workspaces = useWorkspaces();
  // resuming / abandoning writes to the job's workspace: refused when it is read-only
  const readOnlyOf = (id: string) => workspaces.data?.find((w) => w.id === id)?.read_only ?? false;
  const decide = useMutation({
    mutationFn: (v: { ws: string; jid: string; decision: 'resume' | 'abandon' }) => client.decideOrphanedJob(v.ws, v.jid, v.decision),
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: ['jobs-orphaned'] });
      void qc.invalidateQueries({ queryKey: qk.workspaces() });
    },
  });
  const pending = (orphans.data ?? []).filter((o) => !o.decision);
  if (pending.length === 0) return null;
  return (
    <Section title={t('web.workspaces.orphaned.title')}>
      <p className="muted mb-3 text-sm">{t('web.workspaces.orphaned.hint')}</p>
      <ul className="divide-y divide-stone-100 dark:divide-stone-800" data-testid="orphaned-jobs">
        {pending.map((o) => {
          const ro = readOnlyOf(o.workspace_id);
          return (
          <li key={`${o.workspace_id}:${o.job_id}`} className="flex flex-wrap items-center gap-3 py-3">
            <div className="min-w-0 flex-1">
              <p className="font-medium">
                {label([`jobs.kind.${o.kind}`, `web.jobs.kind.${o.kind}`])} <span className="muted font-mono text-sm">{o.job_id}</span>
              </p>
              <p className="muted truncate font-mono text-xs" data-truncate-ok>{o.workspace_path}</p>
            </div>
            <button
              type="button"
              className="btn btn-sm btn-primary"
              disabled={decide.isPending || ro}
              title={ro ? t('web.read_only.hint') : undefined}
              onClick={() => decide.mutate({ ws: o.workspace_id, jid: o.job_id, decision: 'resume' })}
            >
              {t('web.workspaces.orphaned.resume')}
            </button>
            <button
              type="button"
              className="btn btn-sm btn-danger"
              disabled={decide.isPending || ro}
              title={ro ? t('web.read_only.hint') : undefined}
              onClick={() => decide.mutate({ ws: o.workspace_id, jid: o.job_id, decision: 'abandon' })}
            >
              {t('web.workspaces.orphaned.abandon')}
            </button>
          </li>
          );
        })}
      </ul>
      {decide.isError && <p role="alert" className="mt-2 text-sm text-red-700 dark:text-red-300">{errorText(decide.error)}</p>}
    </Section>
  );
}

/** A path the server can use: absolute (`/…`, `C:\…`) or in the home folder (`~/…`). */
export function isUsablePath(path: string): boolean {
  const p = path.trim();
  return p.startsWith('/') || p === '~' || p.startsWith('~/') || /^[A-Za-z]:[\\/]/.test(p) || p.startsWith('\\\\');
}

function OpenWorkspaceForm() {
  const { t, label } = useT();
  const client = useClient();
  const qc = useQueryClient();
  const navigate = useNavigate();
  const toast = useToast();
  const errorText = useErrorText();
  const { locale } = useLocale();
  const [path, setPath] = useState('');
  const [init, setInit] = useState(false);
  const [name, setName] = useState('');
  const open = useMutation({
    mutationFn: () => client.openWorkspace({ path: path.trim(), init, name: init && name.trim() ? name.trim() : undefined, locale: init ? normalizeLocale(locale) : undefined }),
    onSuccess: (w) => {
      if (w.storage_warnings?.length) {
        toast.push({ kind: 'warning', message: w.storage_warnings.map((code) => label(`workspace.${code}`)).join(' ') });
      }
      void qc.invalidateQueries({ queryKey: qk.workspaces() });
      void navigate(`/w/${encodeURIComponent(w.id)}`);
    },
  });
  const [relative, setRelative] = useState(false);
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!path.trim()) return;
    // the server would resolve a relative path against its own working directory
    if (!isUsablePath(path)) {
      setRelative(true);
      return;
    }
    setRelative(false);
    open.mutate();
  };
  return (
    <Section title={t('web.workspaces.open_title')}>
      <form onSubmit={submit} className="grid gap-1">
        <Field label={t('web.workspaces.path')} htmlFor="ws-path" hint={t('web.workspaces.path_hint')}>
          <input id="ws-path" className="input font-mono" value={path} onChange={(e) => setPath(e.target.value)} placeholder="~/research/my-project" required />
        </Field>
        <label className="mb-3 inline-flex items-center gap-2 text-sm">
          <input type="checkbox" checked={init} onChange={(e) => setInit(e.target.checked)} />
          {t('web.workspaces.init')}
        </label>
        {init && (
          <Field label={t('web.workspaces.name')} htmlFor="ws-name">
            <input id="ws-name" className="input" value={name} onChange={(e) => setName(e.target.value)} />
          </Field>
        )}
        {relative && (
          <p role="alert" className="text-sm text-red-700 dark:text-red-300" data-testid="path-not-absolute">
            {t('errors.workspace.path_not_absolute')}
          </p>
        )}
        {open.isError && <p role="alert" className="text-sm text-red-700 dark:text-red-300">{errorText(open.error)}</p>}
        <div>
          <button type="submit" className="btn btn-primary" disabled={open.isPending || !path.trim()}>
            {init ? t('web.workspaces.create') : t('web.workspaces.open')}
          </button>
        </div>
      </form>
    </Section>
  );
}
