import { useState, type FormEvent } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { Link, useNavigate } from 'react-router';
import { useWorkspaces } from '../api/hooks';
import { qk } from '../api/keys';
import { Badge, EmptyState, ErrorState, Field, Loading, PageHeader, Section, useErrorText } from '../components/ui';
import { useLocale } from '../i18n/I18nProvider';
import { useT } from '../i18n/useT';
import { usePageTitle } from '../lib/usePageTitle';
import { useClient } from '../services';

/** Workspace picker: registered workspaces + open-or-init a folder. */
export function WorkspacesPage() {
  const { t } = useT();
  usePageTitle(t('web.workspaces.title'));
  const workspaces = useWorkspaces();
  return (
    <main id="main" tabIndex={-1} className="mx-auto w-full max-w-4xl flex-1 px-4 py-8 focus:outline-none">
      <PageHeader title={t('web.workspaces.title')} subtitle={t('web.workspaces.subtitle')} />
      <div className="grid grid-cols-1 gap-6">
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
                <li key={w.id} className="flex flex-wrap items-center gap-3 py-3">
                  <div className="min-w-0 flex-1">
                    {w.missing ? (
                      <span className="font-medium">{w.name}</span>
                    ) : (
                      <Link to={`/w/${encodeURIComponent(w.id)}`} className="font-serif text-lg font-semibold">
                        {w.name}
                      </Link>
                    )}
                    <p className="muted truncate font-mono text-xs">{w.path}</p>
                  </div>
                  {w.missing && <Badge tone="danger">{t('web.workspaces.missing')}</Badge>}
                  {w.read_only && <Badge tone="warning">{t('web.workspace.read_only')}</Badge>}
                </li>
              ))}
            </ul>
          )}
        </Section>
        <OpenWorkspaceForm />
      </div>
    </main>
  );
}

function OpenWorkspaceForm() {
  const { t } = useT();
  const client = useClient();
  const qc = useQueryClient();
  const navigate = useNavigate();
  const errorText = useErrorText();
  const { locale } = useLocale();
  const [path, setPath] = useState('');
  const [init, setInit] = useState(false);
  const [name, setName] = useState('');
  const open = useMutation({
    mutationFn: () => client.openWorkspace({ path: path.trim(), init, name: init && name.trim() ? name.trim() : undefined, locale: init ? locale : undefined }),
    onSuccess: (w) => {
      void qc.invalidateQueries({ queryKey: qk.workspaces() });
      void navigate(`/w/${encodeURIComponent(w.id)}`);
    },
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (path.trim()) open.mutate();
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
