import { useId, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router';
import { useIntl } from 'react-intl';
import { isApiError, type BrokenProfileFile, type OwnProfileLayer, type ProfileFieldError, type VenueProfile, type WorkspaceId } from '@orange/sdk';
import { useProfilesChanged, useVenues } from '../api/hooks';
import { useReadOnly } from '../api/useReadOnly';
import { Badge, Dialog, ErrorState, Loading, PageHeader, Section, TONE_CLASSES, useErrorText } from '../components/ui';
import { useT } from '../i18n/useT';
import { list } from '../lib/profileForm';
import { fieldLabel } from '../lib/profileLabels';
import { useClient } from '../services';

const fieldErrors = (error: unknown): ProfileFieldError[] =>
  isApiError(error) && error.code === 'venues.profile_invalid' ? (list(error.details.errors) as ProfileFieldError[]) : [];

function Errors({ errors }: { errors: ProfileFieldError[] }) {
  return (
    <ul className="list-disc pl-5">
      {errors.map((e, i) => (
        <li key={i}>
          {e.field && <span className="font-mono">{e.field}: </span>}
          {e.message}
        </li>
      ))}
    </ul>
  );
}

function Failure({ error }: { error: unknown }) {
  const text = useErrorText()(error);
  if (error === null) return null;
  return (
    <div role="alert" className={`rounded-md border px-3 py-2 ${TONE_CLASSES.danger}`}>
      <p>{text}</p>
      <Errors errors={fieldErrors(error)} />
    </div>
  );
}

function Broken({ ws, file }: { ws: WorkspaceId; file: BrokenProfileFile }) {
  const { t, label } = useT();
  const { locale } = useIntl();
  const client = useClient();
  const changed = useProfilesChanged(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const blocked = readOnly && file.layer === 'workspace';
  const [open, setOpen] = useState<{ text: string; revision: string; errors: ProfileFieldError[] } | null>(null);
  const [removing, setRemoving] = useState(false);
  const [failure, setFailure] = useState<unknown>(null);
  const textId = useId();
  const run = (work: () => Promise<void>) => {
    setFailure(null);
    work().catch((error: unknown) => setFailure(error));
  };
  const edit = () =>
    run(async () => {
      const got = await client.getProfileFile(file.layer, file.file, { workspace: ws, locale });
      setOpen({ text: got.yaml, revision: got.revision, errors: got.errors });
    });
  // the id is taken by another layer: the text stays, and the user may say "replace it"
  const taken =
    isApiError(failure) && failure.code === 'venues.profile_collision' && failure.details.reason !== 'same_folder'
      ? (list(failure.details.layers) as string[])
      : null;
  const save = (replace = false) =>
    run(async () => {
      if (!open) return;
      const body = { yaml: open.text, expected_revision: open.revision, ...(replace ? { replace } : {}) };
      await client.saveProfileFile(file.layer, file.file, body, { workspace: ws, locale });
      setOpen(null);
      await changed();
    });
  const remove = () =>
    run(async () => {
      await client.deleteProfileFile(file.layer, file.file, { workspace: ws });
      setRemoving(false);
      await changed();
    });
  return (
    <li data-testid={`broken-${file.file}`}>
      <p className="font-medium">
        <span className="font-mono">{file.file}</span> · {label(`web.venues.layer.${file.layer}`)}
      </p>
      <Errors errors={file.errors} />
      <div className="mt-1 flex gap-2">
        <button type="button" className="btn btn-sm" onClick={edit} disabled={blocked} title={blocked ? hint : undefined}>
          {t('web.venues.broken.edit')}
        </button>
        <button type="button" className="btn btn-sm" onClick={() => setRemoving(true)} disabled={blocked} title={blocked ? hint : undefined}>
          {t('common.delete')}
        </button>
      </div>
      {!open && !removing && <Failure error={failure} />}
      {open && (
        <Dialog
          open
          onClose={() => setOpen(null)}
          title={t('web.venues.broken.title', { file: file.file })}
          footer={
            <>
              <button type="button" className="btn" onClick={() => setOpen(null)}>
                {t('common.cancel')}
              </button>
              {taken && (
                <button type="button" className="btn" onClick={() => save(true)}>
                  {t('web.venues.collision.replace')}
                </button>
              )}
              <button type="button" className="btn btn-primary" onClick={() => save()}>
                {t('common.save')}
              </button>
            </>
          }
        >
          <div className="grid gap-2 text-sm">
            <Errors errors={open.errors} />
            <label className="label" htmlFor={textId}>
              {t('web.venues.broken.text')}
            </label>
            <textarea id={textId} className="input font-mono text-xs" rows={16} value={open.text} onChange={(e) => setOpen({ ...open, text: e.target.value })} />
            {!taken && <Failure error={failure} />}
            {taken && (
              <p role="alert">{t('web.venues.collision.body', { id: String(isApiError(failure) ? failure.details.id : ''), layers: taken.map((l) => label(`web.venues.layer.${l}`)).join(', ') })}</p>
            )}
          </div>
        </Dialog>
      )}
      {removing && (
        <Dialog
          open
          onClose={() => setRemoving(false)}
          title={t('web.venues.delete.title', { name: file.file })}
          footer={
            <>
              <button type="button" className="btn" onClick={() => setRemoving(false)}>
                {t('common.cancel')}
              </button>
              <button type="button" className="btn btn-primary" onClick={remove} data-testid="broken-delete-confirm">
                {t('common.delete')}
              </button>
            </>
          }
        >
          <p className="text-sm">{t('web.venues.broken.delete')}</p>
          <Failure error={failure} />
        </Dialog>
      )}
    </li>
  );
}

const readFile = (file: File) =>
  new Promise<string>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result));
    reader.onerror = () => reject(reader.error);
    reader.readAsText(file);
  });

function ImportDialog({ ws, onClose }: { ws: WorkspaceId; onClose: () => void }) {
  const { t, label } = useT();
  const { locale } = useIntl();
  const client = useClient();
  const changed = useProfilesChanged(ws);
  const navigate = useNavigate();
  const { readOnly } = useReadOnly(ws);
  const [yaml, setYaml] = useState('');
  const [layer, setLayer] = useState<OwnProfileLayer>(readOnly ? 'user' : 'workspace');
  const [id, setId] = useState('');
  const [replace, setReplace] = useState(false);
  const [failure, setFailure] = useState<unknown>(null);
  const [dropped, setDropped] = useState<{ id: string; layer: string; fields: string[] } | null>(null);
  const ids = { file: useId(), text: useId(), layer: useId(), id: useId() };
  const submit = async () => {
    setFailure(null);
    try {
      const got = await client.importVenueProfile({ yaml, layer, workspace: ws, id: id || undefined, replace }, locale);
      await changed();
      const done = { id: got.summary.id, layer: got.layer, fields: got.dropped_statements ?? [] };
      if (done.fields.length) setDropped(done);
      else void navigate(`/w/${ws}/venues/${done.id}?layer=${done.layer}`);
    } catch (error) {
      setFailure(error);
    }
  };
  return (
    <Dialog
      open
      onClose={onClose}
      title={t('web.venues.import.title')}
      footer={
        dropped ? (
          <Link className="btn btn-primary" to={`${dropped.id}?layer=${dropped.layer}`}>
            {t('web.venues.import.open')}
          </Link>
        ) : (
          <>
            <button type="button" className="btn" onClick={onClose}>
              {t('common.cancel')}
            </button>
            <button type="button" className="btn btn-primary" onClick={() => void submit()} disabled={!yaml.trim()} data-testid="import-submit">
              {t('web.venues.import.submit')}
            </button>
          </>
        )
      }
    >
      {dropped ? (
        <p className="text-sm" data-testid="import-dropped">
          {t('web.venues.import.dropped', { fields: dropped.fields.join(', ') })}
        </p>
      ) : (
        <div className="grid gap-2 text-sm">
          <label className="label" htmlFor={ids.file}>
            {t('web.venues.import.file')}
          </label>
          <input
            id={ids.file}
            type="file"
            accept=".yaml,.yml"
            onChange={(e) => {
              const file = e.target.files?.[0];
              if (file) readFile(file).then(setYaml, (error: unknown) => setFailure(error));
            }}
          />
          <label className="label" htmlFor={ids.text}>
            {t('web.venues.broken.text')}
          </label>
          <textarea id={ids.text} className="input font-mono text-xs" rows={8} value={yaml} onChange={(e) => setYaml(e.target.value)} />
          <label className="label" htmlFor={ids.layer}>
            {t('web.venues.store')}
          </label>
          <select id={ids.layer} className="input" value={layer} onChange={(e) => setLayer(e.target.value as OwnProfileLayer)}>
            <option value="workspace" disabled={readOnly}>
              {t('web.venues.store_project')}
            </option>
            <option value="user">{t('web.venues.store_user')}</option>
          </select>
          <label className="label" htmlFor={ids.id}>
            {t('web.venues.import.id')}
          </label>
          <input id={ids.id} className="input font-mono" value={id} onChange={(e) => setId(e.target.value)} />
          <label className="flex items-center gap-2">
            <input type="checkbox" checked={replace} onChange={(e) => setReplace(e.target.checked)} />
            {t('web.venues.collision.replace')}
          </label>
          <Failure error={failure} />
          {isApiError(failure) && failure.code === 'venues.profile_collision' && list(failure.details.layers).includes(layer) && (
            <p>{t('web.venues.collision.body_overwrite', { id: String(failure.details.id), layer: label(`web.venues.layer.${layer}`) })}</p>
          )}
        </div>
      )}
    </Dialog>
  );
}

export function VenuesPage() {
  const ws = useParams().ws as WorkspaceId;
  const { t, label, tryT } = useT();
  const venues = useVenues(ws);
  const [importing, setImporting] = useState(false);
  const rank = (p: VenueProfile) =>
    Object.entries(p.systems ?? {})
      .map(([system, tier]) => `${fieldLabel(tryT, `systems.${system}`)} ${tryT(`venues.tier.${tier}`) ?? tier}`)
      .join(', ');
  const profiles = [...(venues.data?.profiles ?? [])].sort(
    (a, b) => Number(b.editable ?? false) - Number(a.editable ?? false) || a.name.localeCompare(b.name),
  );
  const broken = venues.data?.broken ?? [];
  return (
    <>
      <PageHeader
        title={t('web.venues.title')}
        subtitle={t('web.venues.subtitle')}
        actions={
          <>
            <Link className="btn btn-primary btn-sm" to="new">
              {t('web.venues.new')}
            </Link>
            <button type="button" className="btn btn-sm" onClick={() => setImporting(true)}>
              {t('web.venues.import.button')}
            </button>
          </>
        }
      />
      {broken.length > 0 && (
        <div className={`mb-4 rounded-md border px-4 py-3 text-sm ${TONE_CLASSES.warning}`} data-testid="broken-files">
          <p className="font-medium">{t('web.venues.broken.heading', { count: broken.length })}</p>
          <p className="mt-1">{t('web.venues.broken.fallback')}</p>
          <ul className="mt-2 grid gap-3">
            {broken.map((file) => (
              <Broken key={`${file.layer}/${file.file}`} ws={ws} file={file} />
            ))}
          </ul>
        </div>
      )}
      <Section title={t('web.venues.title')}>
        {venues.isPending ? (
          <Loading />
        ) : venues.isError ? (
          <ErrorState error={venues.error} onRetry={() => void venues.refetch()} />
        ) : (
          <div className="orange-scrollbar overflow-x-auto">
            <table className="data-table data-table-compact" data-testid="venue-list">
              <thead>
                <tr>
                  {(['name', 'kind', 'ranks', 'layer', 'version', 'marks'] as const).map((c) => (
                    <th key={c} scope="col">
                      {t(`web.venues.col.${c}`)}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {profiles.map((p) => (
                  <tr key={p.id} data-testid={`profile-${p.id}`}>
                    <th scope="row" className="font-medium break-words">
                      <Link className="underline" to={p.id}>
                        {p.name}
                      </Link>
                      <span className="muted block font-mono text-xs font-normal">{p.id}</span>
                    </th>
                    <td>{label(`venues.kind.${p.kind}`)}</td>
                    <td>{rank(p)}</td>
                    <td>{p.layer ? label(`web.venues.layer.${p.layer}`) : ''}</td>
                    <td>{p.profile_version}</td>
                    <td>
                      <span className="flex flex-wrap gap-1">
                        {(p.unconfirmed_fields?.length ?? 0) > 0 && <Badge tone="warning">{t('web.venues.no_source')}</Badge>}
                        {(p.stale_fields?.length ?? 0) > 0 && <Badge tone="warning">{label('venues.stale')}</Badge>}
                        {(p.replaces?.length ?? 0) > 0 && <Badge>{t('web.venues.replaces_mark')}</Badge>}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Section>
      {importing && <ImportDialog ws={ws} onClose={() => setImporting(false)} />}
    </>
  );
}
