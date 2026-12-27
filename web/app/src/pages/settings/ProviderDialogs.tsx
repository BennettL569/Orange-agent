import { useEffect, useId, useMemo, useRef, useState, type FormEvent } from 'react';
import type { EditProviderRequest, ProviderInfo, ProviderKind, WorkspaceId } from '@orange/sdk';
import { useAddProvider, useEditProvider, useProviderUsage, useRemoveProvider } from '../../api/hooks';
import { useToast } from '../../components/Toasts';
import { Dialog, Field, Loading, TONE_CLASSES, useErrorText } from '../../components/ui';
import { useT } from '../../i18n/useT';
import { OneTimeSecret } from '../../lib/secret';
import {
  collectTakenProviderIds,
  deriveProviderId,
  formatMultiplierValue,
  hostOfUrl,
  isIdRefusalError,
} from './providerUtils';

const PROVIDER_KINDS: ProviderKind[] = ['openai-compatible', 'anthropic-compatible', 'gemini', 'local'];

const EMPTY_ADD = {
  label: '',
  base_url: '',
  api_key: '',
  price_multiplier: '',
  kind: 'openai-compatible' as ProviderKind,
  id: '',
  region: '' as '' | 'cn' | 'intl',
  self_hosted: false,
};

/**
 * Add a third-party relay or custom endpoint (`POST /providers`).
 * Main fields: Name, API URL, API key, Price multiplier (optional). Advanced (closed by default):
 * Protocol, auto-generated editable ID, Region, Self-hosted. API key travels in a OneTimeSecret.
 */
export function AddProviderDialog({
  open,
  providers,
  onClose,
  onAdded,
}: {
  open: boolean;
  providers: readonly ProviderInfo[];
  onClose: () => void;
  onAdded: (providerId: string) => void;
}) {
  const { t, label } = useT();
  const add = useAddProvider();
  const toast = useToast();
  const errorText = useErrorText();
  const idErrorId = useId();

  const [form, setForm] = useState(EMPTY_ADD);
  const [idTouched, setIdTouched] = useState(false);
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [idProblem, setIdProblem] = useState<string | null>(null);
  const busyRef = useRef(false);

  const takenIds = useMemo(() => collectTakenProviderIds(providers), [providers]);
  const derivedId = useMemo(
    () => deriveProviderId(form.label, form.base_url, takenIds),
    [form.label, form.base_url, takenIds],
  );
  const effectiveId = (idTouched ? form.id : derivedId).trim();

  const close = () => {
    setForm(EMPTY_ADD);
    setIdTouched(false);
    setAdvancedOpen(false);
    setProblem(null);
    setIdProblem(null);
    add.reset();
    onClose();
  };

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (busyRef.current || add.isPending) return;
    setProblem(null);
    setIdProblem(null);

    const rawMult = form.price_multiplier.trim();
    let multiplier: number | undefined;
    if (rawMult !== '') {
      const parsed = Number(rawMult);
      if (!Number.isFinite(parsed) || parsed < 0 || parsed > 1000) {
        setProblem(t('web.settings.providers.price_multiplier_invalid'));
        return;
      }
      multiplier = parsed;
    }

    const key = new OneTimeSecret(form.api_key);
    setForm((f) => ({ ...f, api_key: '' }));
    busyRef.current = true;
    add.mutate(
      {
        body: {
          id: effectiveId,
          label: form.label.trim() || undefined,
          kind: form.kind,
          base_url: form.base_url.trim() || undefined,
          region: form.region || undefined,
          price_multiplier: multiplier,
          self_hosted: form.self_hosted || undefined,
        },
        key: key.present ? key : undefined,
      },
      {
        onSuccess: (created) => {
          toast.push({ kind: 'success', message: t('web.settings.providers.added', { name: created.label || created.id }) });
          const createdId = created.id;
          close();
          onAdded(createdId);
        },
        onError: (err) => {
          if (isIdRefusalError(err)) {
            setAdvancedOpen(true);
            setIdProblem(errorText(err));
          } else {
            setProblem(errorText(err));
          }
        },
        onSettled: () => {
          busyRef.current = false;
        },
      },
    );
  };

  return (
    <Dialog
      open={open}
      onClose={close}
      title={t('web.settings.providers.add_title')}
      footer={
        <>
          <button type="button" className="btn" onClick={close}>
            {t('common.cancel')}
          </button>
          <button
            type="submit"
            form="add-provider"
            className="btn btn-primary"
            disabled={add.isPending || !effectiveId}
          >
            {t('web.settings.providers.add_submit')}
          </button>
        </>
      }
    >
      <form id="add-provider" onSubmit={submit} autoComplete="off">
        <p role="note" className={`mb-3 rounded-md border px-3 py-2 text-xs ${TONE_CLASSES.warning}`}>
          {t('web.settings.providers.relay_note')}
        </p>

        <Field label={t('web.settings.providers.display_name')} htmlFor="pv-label">
          <input
            id="pv-label"
            className="input"
            placeholder={t('web.settings.providers.display_name_placeholder')}
            value={form.label}
            onChange={(e) => setForm({ ...form, label: e.target.value })}
          />
        </Field>

        <Field
          label={t('web.settings.providers.base_url')}
          htmlFor="pv-url"
          hint={t('web.settings.providers.base_url_hint')}
        >
          <input
            id="pv-url"
            type="text"
            inputMode="url"
            spellCheck={false}
            className="input font-mono"
            placeholder="https://api.example.com/v1"
            value={form.base_url}
            onChange={(e) => setForm({ ...form, base_url: e.target.value })}
          />
        </Field>

        <Field
          label={t('web.settings.providers.api_key')}
          htmlFor="pv-key"
          hint={t('web.settings.providers.api_key_hint')}
        >
          <input
            id="pv-key"
            type="password"
            className="input font-mono"
            autoComplete="new-password"
            spellCheck={false}
            value={form.api_key}
            onChange={(e) => setForm({ ...form, api_key: e.target.value })}
          />
        </Field>

        <Field
          label={t('web.settings.providers.price_multiplier')}
          htmlFor="pv-multiplier"
          hint={t('web.settings.providers.price_multiplier_hint')}
        >
          <input
            id="pv-multiplier"
            type="number"
            min={0}
            max={1000}
            step="any"
            className="input font-mono"
            placeholder="1"
            value={form.price_multiplier}
            onChange={(e) => setForm({ ...form, price_multiplier: e.target.value })}
          />
        </Field>

        <div className="mt-3 border-t border-stone-200/80 pt-3 dark:border-stone-800">
          <button
            type="button"
            className="btn btn-ghost btn-sm -ml-2"
            aria-expanded={advancedOpen}
            aria-controls="pv-advanced"
            onClick={() => setAdvancedOpen((v) => !v)}
          >
            <span aria-hidden="true">{advancedOpen ? '▾' : '▸'}</span>
            {t('web.settings.providers.advanced')}
          </button>

          {advancedOpen && (
            <div id="pv-advanced" className="mt-3">
              <div className="grid gap-x-3 sm:grid-cols-2">
                <Field label={t('web.settings.providers.kind')} htmlFor="pv-kind">
                  <select
                    id="pv-kind"
                    className="input"
                    value={form.kind}
                    onChange={(e) => setForm({ ...form, kind: e.target.value as ProviderKind })}
                  >
                    {PROVIDER_KINDS.map((k) => (
                      <option key={k} value={k}>
                        {label(`models.kind.${k}`)}
                      </option>
                    ))}
                  </select>
                </Field>
                <Field label={t('web.settings.providers.region')} htmlFor="pv-region">
                  <select
                    id="pv-region"
                    className="input"
                    value={form.region}
                    onChange={(e) => setForm({ ...form, region: e.target.value as '' | 'cn' | 'intl' })}
                  >
                    <option value="">{t('web.settings.providers.region_unset')}</option>
                    <option value="cn">{label('models.region.cn')}</option>
                    <option value="intl">{label('models.region.intl')}</option>
                  </select>
                </Field>
              </div>

              <Field
                label={t('web.settings.providers.id')}
                htmlFor="pv-id"
                hint={t('web.settings.providers.id_auto_hint')}
              >
                <input
                  id="pv-id"
                  className="input font-mono"
                  spellCheck={false}
                  value={idTouched ? form.id : derivedId}
                  aria-invalid={Boolean(idProblem) || undefined}
                  aria-describedby={idProblem ? idErrorId : undefined}
                  onChange={(e) => {
                    setIdTouched(true);
                    setIdProblem(null);
                    setForm({ ...form, id: e.target.value });
                  }}
                />
              </Field>
              {idProblem && (
                <p id={idErrorId} role="alert" className="-mt-2 mb-3 text-xs text-red-700 dark:text-red-300">
                  {idProblem}
                </p>
              )}

              <div className="mb-2">
                <label className="flex items-start gap-2 text-sm" htmlFor="pv-self-hosted">
                  <input
                    id="pv-self-hosted"
                    type="checkbox"
                    className="mt-1"
                    checked={form.self_hosted}
                    aria-describedby="pv-self-hosted-hint"
                    onChange={(e) => setForm({ ...form, self_hosted: e.target.checked })}
                  />
                  <span>{t('web.settings.providers.self_hosted')}</span>
                </label>
                <p id="pv-self-hosted-hint" className="muted mt-1 text-xs">
                  {t('web.settings.providers.self_hosted_hint')}
                </p>
              </div>
            </div>
          )}
        </div>

        {problem && (
          <p role="alert" className="mt-2 text-sm text-red-700 dark:text-red-300">
            {problem}
          </p>
        )}
      </form>
    </Dialog>
  );
}

type EditFormState = {
  label: string;
  base_url: string;
  price_multiplier: string;
  kind: ProviderKind;
  region: '' | 'cn' | 'intl';
};

function initialEditState(p: ProviderInfo): EditFormState {
  return {
    label: p.label ?? '',
    base_url: p.base_url ?? '',
    price_multiplier: p.price_multiplier != null ? formatMultiplierValue(p.price_multiplier) : '',
    kind: p.kind,
    region: p.region ?? '',
  };
}

/**
 * Edit an existing custom provider (`PATCH /providers/{id}`), sending only fields that actually
 * changed. Warns when the host changes while an API key is stored.
 */
export function EditProviderDialog({
  provider,
  onClose,
}: {
  provider: ProviderInfo | null;
  onClose: () => void;
}) {
  const { t, label } = useT();
  const edit = useEditProvider();
  const toast = useToast();
  const errorText = useErrorText();
  const formId = useId();

  const [form, setForm] = useState<EditFormState>({
    label: '',
    base_url: '',
    price_multiplier: '',
    kind: 'openai-compatible',
    region: '',
  });
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const busyRef = useRef(false);

  useEffect(() => {
    if (!provider) return;
    setForm(initialEditState(provider));
    setAdvancedOpen(false);
    setProblem(null);
    edit.reset();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [provider]);

  const open = provider !== null;
  const oldHost = hostOfUrl(provider?.base_url);
  const newHost = hostOfUrl(form.base_url);
  const hostChangedWithKey = Boolean(provider?.key_present && newHost && newHost !== oldHost);

  const patch = useMemo<EditProviderRequest>(() => {
    if (!provider) return {};
    const init = initialEditState(provider);
    const out: EditProviderRequest = {};
    if (form.label.trim() !== init.label.trim()) {
      out.label = form.label.trim() === '' ? null : form.label.trim();
    }
    if (form.base_url.trim() !== init.base_url.trim()) {
      out.base_url = form.base_url.trim() === '' ? null : form.base_url.trim();
    }
    const rawMult = form.price_multiplier.trim();
    const nextMult = rawMult === '' ? null : Number(rawMult);
    const initMult = provider.price_multiplier ?? null;
    if (rawMult !== init.price_multiplier && nextMult !== initMult) {
      out.price_multiplier = nextMult;
    }
    if (form.kind !== init.kind) {
      out.kind = form.kind;
    }
    if (form.region !== init.region) {
      out.region = form.region === '' ? null : form.region;
    }
    return out;
  }, [provider, form]);

  const hasChanges = Object.keys(patch).length > 0;

  const close = () => {
    setProblem(null);
    edit.reset();
    onClose();
  };

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!provider || !hasChanges || busyRef.current || edit.isPending) return;
    setProblem(null);

    if ('price_multiplier' in patch && patch.price_multiplier !== null && patch.price_multiplier !== undefined) {
      const m = patch.price_multiplier;
      if (!Number.isFinite(m) || m < 0 || m > 1000) {
        setProblem(t('web.settings.providers.price_multiplier_invalid'));
        return;
      }
    }

    busyRef.current = true;
    edit.mutate(
      { id: provider.id, body: patch },
      {
        onSuccess: (updated) => {
          toast.push({ kind: 'success', message: t('web.settings.providers.edited', { name: updated.label || updated.id }) });
          close();
        },
        onError: (err) => setProblem(errorText(err)),
        onSettled: () => {
          busyRef.current = false;
        },
      },
    );
  };

  return (
    <Dialog
      open={open}
      onClose={close}
      title={provider ? t('web.settings.providers.edit_title', { name: provider.label || provider.id }) : ''}
      footer={
        <>
          <button type="button" className="btn" onClick={close}>
            {t('common.cancel')}
          </button>
          <button type="submit" form={formId} className="btn btn-primary" disabled={edit.isPending || !hasChanges}>
            {t('common.save')}
          </button>
        </>
      }
    >
      <form id={formId} onSubmit={submit} autoComplete="off">
        <Field label={t('web.settings.providers.display_name')} htmlFor="epv-label">
          <input
            id="epv-label"
            className="input"
            value={form.label}
            onChange={(e) => setForm({ ...form, label: e.target.value })}
          />
        </Field>

        <Field
          label={t('web.settings.providers.base_url')}
          htmlFor="epv-url"
          hint={t('web.settings.providers.base_url_hint')}
        >
          <input
            id="epv-url"
            type="text"
            inputMode="url"
            spellCheck={false}
            className="input font-mono"
            placeholder="https://api.example.com/v1"
            value={form.base_url}
            onChange={(e) => setForm({ ...form, base_url: e.target.value })}
          />
        </Field>

        {hostChangedWithKey && newHost && (
          <p
            role="status"
            className={`mb-3 rounded-md border px-3 py-2 text-xs ${TONE_CLASSES.warning}`}
            data-testid="host-change-warning"
          >
            {t('web.settings.providers.host_changed_key_note', { host: newHost })}
          </p>
        )}

        <Field
          label={t('web.settings.providers.price_multiplier')}
          htmlFor="epv-multiplier"
          hint={t('web.settings.providers.price_multiplier_hint')}
        >
          <input
            id="epv-multiplier"
            type="number"
            min={0}
            max={1000}
            step="any"
            className="input font-mono"
            placeholder="1"
            value={form.price_multiplier}
            onChange={(e) => setForm({ ...form, price_multiplier: e.target.value })}
          />
        </Field>

        <div className="mt-3 border-t border-stone-200/80 pt-3 dark:border-stone-800">
          <button
            type="button"
            className="btn btn-ghost btn-sm -ml-2"
            aria-expanded={advancedOpen}
            aria-controls="epv-advanced"
            onClick={() => setAdvancedOpen((v) => !v)}
          >
            <span aria-hidden="true">{advancedOpen ? '▾' : '▸'}</span>
            {t('web.settings.providers.advanced')}
          </button>

          {advancedOpen && (
            <div id="epv-advanced" className="mt-3 grid gap-x-3 sm:grid-cols-2">
              <Field label={t('web.settings.providers.kind')} htmlFor="epv-kind">
                <select
                  id="epv-kind"
                  className="input"
                  value={form.kind}
                  onChange={(e) => setForm({ ...form, kind: e.target.value as ProviderKind })}
                >
                  {PROVIDER_KINDS.map((k) => (
                    <option key={k} value={k}>
                      {label(`models.kind.${k}`)}
                    </option>
                  ))}
                </select>
              </Field>
              <Field label={t('web.settings.providers.region')} htmlFor="epv-region">
                <select
                  id="epv-region"
                  className="input"
                  value={form.region}
                  onChange={(e) => setForm({ ...form, region: e.target.value as '' | 'cn' | 'intl' })}
                >
                  <option value="">{t('web.settings.providers.region_unset')}</option>
                  <option value="cn">{label('models.region.cn')}</option>
                  <option value="intl">{label('models.region.intl')}</option>
                </select>
              </Field>
            </div>
          )}
        </div>

        {problem && (
          <p role="alert" className="mt-2 text-sm text-red-700 dark:text-red-300">
            {problem}
          </p>
        )}
      </form>
    </Dialog>
  );
}

/**
 * Confirmation dialog for deleting a provider (`DELETE /providers/{id}`).
 * Calls `GET /providers/{id}/usage?workspace=…` to name affected app and project roles, and always
 * warns that the stored API key is deleted too.
 */
export function DeleteProviderDialog({
  provider,
  ws,
  onClose,
}: {
  provider: ProviderInfo | null;
  ws: WorkspaceId;
  onClose: () => void;
}) {
  const { t, roleLabel } = useT();
  const usage = useProviderUsage(provider?.id ?? null, ws);
  const remove = useRemoveProvider();
  const toast = useToast();
  const errorText = useErrorText();
  const busyRef = useRef(false);

  const open = provider !== null;
  const name = provider ? provider.label || provider.id : '';
  const appRoles = usage.data?.app ?? [];
  const projectRoles = usage.data?.project ?? [];
  const hasUsage = appRoles.length > 0 || projectRoles.length > 0;

  const close = () => {
    remove.reset();
    onClose();
  };

  const confirmDelete = () => {
    if (!provider || busyRef.current || remove.isPending) return;
    busyRef.current = true;
    remove.mutate(provider.id, {
      onSuccess: () => {
        toast.push({ kind: 'success', message: t('web.settings.providers.deleted', { name }) });
        close();
      },
      onSettled: () => {
        busyRef.current = false;
      },
    });
  };

  return (
    <Dialog
      open={open}
      onClose={close}
      title={t('web.settings.providers.delete_title', { name })}
      footer={
        <>
          <button type="button" className="btn" onClick={close}>
            {t('common.cancel')}
          </button>
          <button
            type="button"
            className="btn btn-danger"
            disabled={remove.isPending || usage.isPending}
            onClick={confirmDelete}
          >
            {t('web.settings.providers.delete')}
          </button>
        </>
      }
    >
      <div className="grid gap-3 text-sm">
        <p>{t('web.settings.providers.delete_key_note', { name })}</p>
        {usage.isPending ? (
          <Loading />
        ) : usage.isError ? (
          <p role="alert" className="text-xs text-red-700 dark:text-red-300">
            {errorText(usage.error)}
          </p>
        ) : hasUsage ? (
          <div className={`rounded-md border px-3 py-2 text-xs ${TONE_CLASSES.warning}`} data-testid="delete-provider-usage">
            {projectRoles.length > 0 && (
              <p>{t('web.settings.providers.delete_usage_project', { roles: projectRoles.map(roleLabel).join(', ') })}</p>
            )}
            {appRoles.length > 0 && (
              <p className={projectRoles.length > 0 ? 'mt-1' : ''}>
                {t('web.settings.providers.delete_usage_app', { roles: appRoles.map(roleLabel).join(', ') })}
              </p>
            )}
            <p className="mt-1">{t('web.settings.providers.delete_usage_reassign')}</p>
          </div>
        ) : (
          <p className="muted text-xs">{t('web.settings.providers.delete_no_usage')}</p>
        )}
        {remove.isError && (
          <p role="alert" className="text-xs text-red-700 dark:text-red-300">
            {errorText(remove.error)}
          </p>
        )}
      </div>
    </Dialog>
  );
}
