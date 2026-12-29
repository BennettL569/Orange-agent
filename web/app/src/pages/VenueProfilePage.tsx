import { useState } from 'react';
import { Link, useNavigate, useParams, useSearchParams } from 'react-router';
import type { OwnProfileDetail, ProfileLayer, ProfileUse, WorkspaceId } from '@orange/sdk';
import { useProfilesChanged, useVenueProfile } from '../api/hooks';
import { useReadOnly } from '../api/useReadOnly';
import { Badge, Dialog, ErrorState, Loading, PageHeader, Section, TONE_CLASSES, useErrorText } from '../components/ui';
import { useT } from '../i18n/useT';
import { isObj, sourceOf, obj, type Obj } from '../lib/profileForm';
import { downloadText } from '../lib/files';
import { useClient } from '../services';

const SKIP = new Set(['id', 'schema_version', 'kind', 'profile_version', 'name', 'field_provenance']);
const WEB = /^https?:\/\//i;

export function SafeLink({ href }: { href: string }) {
  return WEB.test(href) ? (
    <a className="underline break-all" href={href} target="_blank" rel="noreferrer noopener">
      {href}
    </a>
  ) : (
    <span className="break-all">{href}</span>
  );
}

/** Any profile value as plain text (profile files are data: nothing is rendered as markup). */
function show(value: unknown): string {
  if (Array.isArray(value)) return value.map(show).join(isObj(value[0]) ? '\n' : ', ');
  if (isObj(value))
    return Object.entries(value)
      .filter(([, v]) => v !== null && v !== '' && !(Array.isArray(v) && v.length === 0))
      .map(([k, v]) => `${k}: ${show(v)}`)
      .join('; ');
  return String(value);
}

const empty = (v: unknown) => v === null || v === undefined || v === '' || (typeof v === 'object' && Object.keys(v).length === 0);

function Source({ entry, expiry }: { entry: Obj | undefined; expiry?: string }) {
  const { t } = useT();
  if (!entry) return null;
  return (
    <p className="muted text-xs">
      {entry.own_statement ? t('web.venues.source.own') : <SafeLink href={String(entry.source_url ?? '')} />}
      {entry.retrieved_at ? ` · ${t('web.venues.source.checked_on', { date: String(entry.retrieved_at) })}` : ''}
      {expiry ? ` · ${t('web.venues.source.expires_on', { date: expiry })}` : ''}
    </p>
  );
}

function Values({ detail }: { detail: OwnProfileDetail }) {
  const { t, label } = useT();
  const profile = detail.profile as Obj;
  const rows = Object.entries(profile).flatMap(([key, value]) => {
    if (SKIP.has(key) || empty(value)) return [];
    if (key === 'systems') return Object.entries(obj(value)).map(([id, rank]) => ({ key: `systems.${id}`, value: rank }));
    return [{ key, value }];
  });
  return (
    <dl className="grid gap-3 text-sm">
      {rows.map(({ key, value }) => {
        const system = key.startsWith('systems.') ? obj(value) : null;
        const entry =
          sourceOf(profile, key) ??
          (system?.source ? { source_url: system.source, retrieved_at: system.retrieved_at } : undefined);
        const unconfirmed = detail.unconfirmed_fields.includes(key);
        return (
          <div key={key} data-testid={`field-${key}`}>
            <dt className="flex flex-wrap items-center gap-2 font-medium">
              {system ? key : label(`web.venues.field.${key}`)}
              {unconfirmed && <Badge tone="warning">{t('web.venues.no_source')}</Badge>}
              {detail.stale_fields.includes(key) && <Badge tone="warning">{label('venues.stale')}</Badge>}
            </dt>
            <dd className="break-words whitespace-pre-wrap">{show(value)}</dd>
            <dd>
              <Source entry={entry} expiry={detail.expiry[key]} />
            </dd>
            {Object.entries(obj(profile.field_provenance))
              .filter(([k]) => k.startsWith(`${key}.`))
              .map(([k, sub]) => (
                <dd key={k} className="pl-3">
                  <span className="muted font-mono text-xs">{k}</span>
                  <Source entry={obj(sub)} expiry={detail.expiry[k]} />
                </dd>
              ))}
          </div>
        );
      })}
    </dl>
  );
}

function Uses({ title, uses }: { title: string; uses: ProfileUse[] }) {
  if (!uses.length) return null;
  return (
    <div>
      <p className="font-medium">{title}</p>
      <ul className="list-disc pl-5">
        {uses.map((u, i) => (
          <li key={i}>{[u.workspace_name, u.id, u.title, u.target].filter(Boolean).join(' · ')}</li>
        ))}
      </ul>
    </div>
  );
}

function DeleteDialog({ ws, detail, onClose }: { ws: WorkspaceId; detail: OwnProfileDetail; onClose: () => void }) {
  const { t, label } = useT();
  const client = useClient();
  const changed = useProfilesChanged(ws);
  const navigate = useNavigate();
  const errorText = useErrorText();
  const [failure, setFailure] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const usage = detail.usage;
  const used = usage.targets.length + usage.points.length + usage.papers.length > 0;
  const remove = async () => {
    if (detail.layer === 'builtin') return;
    setBusy(true);
    try {
      await client.deleteVenueProfile(detail.summary.id, { layer: detail.layer, workspace: ws, force: used });
      onClose();
      void navigate(`/w/${ws}/venues`);
      await changed();
    } catch (error) {
      setFailure(error);
      setBusy(false);
    }
  };
  return (
    <Dialog
      open
      onClose={onClose}
      title={t('web.venues.delete.title', { name: detail.summary.name })}
      footer={
        <>
          <button type="button" className="btn" onClick={onClose}>
            {t('common.cancel')}
          </button>
          <button type="button" className="btn btn-primary" onClick={() => void remove()} disabled={busy} data-testid="delete-confirm">
            {t(used ? 'web.venues.delete.anyway' : 'common.delete')}
          </button>
        </>
      }
    >
      <div className="grid gap-2 text-sm">
        <p>
          {usage.falls_back_to
            ? t('web.venues.delete.falls_back', { layer: label(`web.venues.layer.${usage.falls_back_to}`) })
            : t('web.venues.delete.gone')}
        </p>
        <Uses title={t('web.venues.delete.targets')} uses={usage.targets} />
        <Uses title={t('web.venues.delete.points')} uses={usage.points} />
        <Uses title={t('web.venues.delete.papers')} uses={usage.papers} />
        {usage.verdicts > 0 && <p>{t('web.venues.delete.verdicts', { count: usage.verdicts })}</p>}
        <Uses title={t('web.venues.delete.unchecked')} uses={usage.unchecked} />
        {failure !== null && (
          <p role="alert" className={`rounded-md border px-3 py-2 ${TONE_CLASSES.danger}`}>
            {errorText(failure)}
          </p>
        )}
      </div>
    </Dialog>
  );
}

export function VenueProfilePage() {
  const { ws, kind, slug } = useParams() as { ws: WorkspaceId; kind: string; slug: string };
  const [params] = useSearchParams();
  const layer = (params.get('layer') as ProfileLayer | null) ?? undefined;
  const id = `${kind}/${slug}`;
  const { t, label } = useT();
  const client = useClient();
  const errorText = useErrorText();
  const profile = useVenueProfile(ws, id, layer);
  const { readOnly, hint } = useReadOnly(ws);
  const [deleting, setDeleting] = useState(false);
  const [failure, setFailure] = useState<unknown>(null);
  if (profile.isPending) return <Loading />;
  if (profile.isError) return <ErrorState error={profile.error} onRetry={() => void profile.refetch()} />;
  const detail = profile.data;
  const own = detail.layer !== 'builtin';
  const blocked = readOnly && detail.layer === 'workspace';
  const original = own ? detail.layers.find((l) => l.layer !== detail.layer && l.layer === 'builtin') : undefined;
  const exportFile = () => {
    setFailure(null);
    client.exportVenueProfile(id, { workspace: ws, layer: detail.layer }).then(
      (file) => downloadText(file.filename, file.yaml),
      (error: unknown) => setFailure(error),
    );
  };
  return (
    <>
      <PageHeader
        title={detail.summary.name}
        subtitle={
          <>
            <span className="font-mono">{id}</span> · {label(`web.venues.layer.${detail.layer}`)} · {detail.summary.profile_version}
          </>
        }
        actions={
          <>
            {own &&
              (blocked || detail.shared_file ? (
                <span className="muted text-xs">{blocked ? hint : t('web.venues.shared_file')}</span>
              ) : (
                <>
                  <Link className="btn btn-sm" to={`edit?layer=${detail.layer}`} relative="path">
                    {t('web.venues.edit')}
                  </Link>
                  <button type="button" className="btn btn-sm" onClick={() => setDeleting(true)} data-testid="profile-delete">
                    {t('common.delete')}
                  </button>
                </>
              ))}
            <Link className="btn btn-sm" to={`/w/${ws}/venues/new?from=${id}&layer=${detail.layer}`}>
              {t('web.venues.copy')}
            </Link>
            <button type="button" className="btn btn-sm" onClick={exportFile}>
              {t('web.venues.export')}
            </button>
            <Link className="btn btn-ghost btn-sm" to={`/w/${ws}/venues`}>
              {t('web.venues.all')}
            </Link>
          </>
        }
      />
      {failure !== null && <p role="alert">{errorText(failure)}</p>}
      {original && (
        <p className="mb-3 text-sm">
          {t('web.venues.replaces')}{' '}
          <Link className="underline" to={`?layer=builtin`}>
            {t('web.venues.view_original')}
          </Link>
        </p>
      )}
      {own && <p className="muted mb-3 text-sm">{t('web.venues.own_note')}</p>}
      <Section title={t('web.venues.profile')}>
        <Values detail={detail} />
      </Section>
      {deleting && <DeleteDialog ws={ws} detail={detail} onClose={() => setDeleting(false)} />}
    </>
  );
}
