import { Fragment, useCallback, useEffect, useId, useRef, useState, type FormEvent } from 'react';
import type { ConnectionTestResult, ProviderDataPolicy, ProviderInfo, WorkspaceId } from '@orange/sdk';
import {
  useEditProvider,
  useProviderModels,
  useProviders,
  useSetProviderKey,
  useSetProviderSelfHosted,
  useSetProviderZeroDataRetention,
  useTestProvider,
} from '../../api/hooks';
import { useToast } from '../../components/Toasts';
import { Badge, EmptyState, ErrorState, Field, Loading, NotCurrentNotice, Section, isPassingError, useErrorText } from '../../components/ui';
import { useT } from '../../i18n/useT';
import { safeHttpUrl } from '../../lib/safeUrl';
import { OneTimeSecret } from '../../lib/secret';
import { AddProviderDialog, DeleteProviderDialog, EditProviderDialog } from './ProviderDialogs';
import { ProviderModelsPanel } from './ProviderModelsPanel';
import { formatMultiplierValue, isCustomProvider, testErrorValues } from './providerUtils';

/**
 * Model providers (Settings → 模型服务商):
 * 1. Top group: third-party relays (`custom: true`) and configured non-preset endpoints, with the
 *    primary "Add relay" button (can be used any number of times).
 * 2. Bottom group: built-in vendors, as before.
 * Every configured provider can expand its Models & prices list.
 */
export function ProviderSettings({
  ws,
  focusProvider,
}: {
  ws: WorkspaceId;
  focusProvider?: { id: string; seq: number } | null;
}) {
  const { t, label } = useT();
  const providers = useProviders();
  const test = useTestProvider();
  const edit = useEditProvider();
  const errorText = useErrorText();
  const toast = useToast();

  const [results, setResults] = useState<Record<string, ConnectionTestResult>>({});
  const [testingIds, setTestingIds] = useState<Set<string>>(() => new Set());
  const [updatingUrlIds, setUpdatingUrlIds] = useState<Set<string>>(() => new Set());
  const [expandedModels, setExpandedModels] = useState<Set<string>>(() => new Set());
  const [adding, setAdding] = useState(false);
  const [editing, setEditing] = useState<ProviderInfo | null>(null);
  const [deleting, setDeleting] = useState<ProviderInfo | null>(null);
  const [keyFor, setKeyFor] = useState<string | null>(null);

  const testingRef = useRef<Set<string>>(new Set());
  const updatingUrlRef = useRef<Set<string>>(new Set());

  const runTest = useCallback(
    (id: string) => {
      if (testingRef.current.has(id)) return;
      testingRef.current.add(id);
      setTestingIds(new Set(testingRef.current));
      test.mutate(id, {
        onSuccess: (r) => setResults((prev) => ({ ...prev, [id]: r })),
        onError: (err) => setResults((prev) => ({ ...prev, [id]: { ok: false, message: errorText(err) } })),
        onSettled: () => {
          testingRef.current.delete(id);
          setTestingIds(new Set(testingRef.current));
        },
      });
    },
    [test, errorText],
  );

  const applySuggestedUrl = useCallback(
    (id: string, suggestedUrl: string) => {
      if (updatingUrlRef.current.has(id) || testingRef.current.has(id)) return;
      updatingUrlRef.current.add(id);
      setUpdatingUrlIds(new Set(updatingUrlRef.current));
      edit.mutate(
        { id, body: { base_url: suggestedUrl } },
        {
          onSuccess: () => {
            updatingUrlRef.current.delete(id);
            setUpdatingUrlIds(new Set(updatingUrlRef.current));
            runTest(id);
          },
          onError: (err) => {
            updatingUrlRef.current.delete(id);
            setUpdatingUrlIds(new Set(updatingUrlRef.current));
            toast.push({ kind: 'error', message: errorText(err) });
          },
        },
      );
    },
    [edit, runTest, toast, errorText],
  );

  const toggleModels = (id: string) => {
    setExpandedModels((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  useEffect(() => {
    if (!focusProvider?.id) return;
    setExpandedModels((prev) => {
      const next = new Set(prev);
      next.add(focusProvider.id);
      return next;
    });
    const el = document.getElementById(`provider-${focusProvider.id}`);
    el?.scrollIntoView?.({ behavior: 'smooth', block: 'nearest' });
  }, [focusProvider]);

  const list = providers.data ?? [];
  const customProviders = list.filter(isCustomProvider);
  const builtinProviders = list.filter((p) => !isCustomProvider(p));
  const providersStale = providers.isError && Boolean(providers.data) && isPassingError(providers.error);

  return (
    <Section id="settings-providers" title={t('web.settings.providers.title')}>
      <p className="muted mb-4 text-sm">{t('web.settings.providers.keys_note')}</p>
      {providers.isPending ? (
        <Loading />
      ) : providers.isError && !providersStale ? (
        <ErrorState error={providers.error} onRetry={() => void providers.refetch()} />
      ) : (
        <>
          {providersStale && <NotCurrentNotice error={providers.error} onRetry={() => void providers.refetch()} className="mb-3" />}
          {/* Group 1: Relays and custom endpoints */}
          <div className="mb-6" data-testid="custom-providers-group">
            <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
              <div className="min-w-0">
                <h3 className="font-sans text-sm font-semibold">{t('web.settings.providers.custom_group')}</h3>
                {customProviders.length > 0 && (
                  <p className="muted text-xs">{t('web.settings.providers.custom_hint')}</p>
                )}
              </div>
              {customProviders.length > 0 && (
                <button type="button" className="btn btn-sm btn-primary" data-testid="add-relay-btn" onClick={() => setAdding(true)}>
                  {t('web.settings.providers.add')}
                </button>
              )}
            </div>

            {customProviders.length === 0 ? (
              <div className="flex flex-col items-start justify-between gap-3 rounded-md border border-dashed border-stone-300 bg-stone-50/50 px-4 py-4 sm:flex-row sm:items-center dark:border-stone-700 dark:bg-stone-950/30">
                <p className="muted text-sm">{t('web.settings.providers.custom_empty')}</p>
                <button type="button" className="btn btn-sm btn-primary shrink-0" data-testid="add-relay-btn" onClick={() => setAdding(true)}>
                  {t('web.settings.providers.add')}
                </button>
              </div>
            ) : (
              <ul className="grid gap-3" data-testid="custom-providers">
                {customProviders.map((p) => (
                  <CustomProviderCard
                    key={p.id}
                    provider={p}
                    result={results[p.id]}
                    testing={testingIds.has(p.id)}
                    updatingUrl={updatingUrlIds.has(p.id)}
                    keyOpen={keyFor === p.id}
                    modelsOpen={expandedModels.has(p.id)}
                    onTest={() => runTest(p.id)}
                    onUseSuggestedUrl={(url) => applySuggestedUrl(p.id, url)}
                    onToggleKey={() => setKeyFor((cur) => (cur === p.id ? null : p.id))}
                    onCloseKey={() => setKeyFor(null)}
                    onToggleModels={() => toggleModels(p.id)}
                    onEdit={() => setEditing(p)}
                    onDelete={() => setDeleting(p)}
                  />
                ))}
              </ul>
            )}
          </div>

          {/* Group 2: Built-in providers */}
          <div className="border-t border-stone-200/80 pt-4 dark:border-stone-800" data-testid="builtin-providers-group">
            <h3 className="mb-1 font-sans text-sm font-semibold">{t('web.settings.providers.builtin_group')}</h3>
            <p className="muted mb-2 text-xs" data-testid="builtin-policy-note">{t('web.settings.providers.builtin_policy_note')}</p>
            {builtinProviders.length === 0 ? (
              <EmptyState>{t('web.settings.providers.empty')}</EmptyState>
            ) : (
              <div className="orange-scrollbar overflow-x-auto">
                <table className="data-table min-w-[700px]">
                  <thead>
                    <tr>
                      <th scope="col">{t('web.settings.providers.name')}</th>
                      <th scope="col">{t('web.settings.providers.kind')}</th>
                      <th scope="col">{t('web.settings.providers.region')}</th>
                      <th scope="col">{t('web.settings.providers.status')}</th>
                      <th scope="col">{t('web.settings.providers.test')}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {builtinProviders.map((p) => {
                      const isExpanded = expandedModels.has(p.id);
                      const isTesting = testingIds.has(p.id);
                      const isUpdating = updatingUrlIds.has(p.id);
                      return (
                        <Fragment key={p.id}>
                          <tr id={`provider-${p.id}`} data-testid={`provider-${p.id}`}>
                            <th scope="row" className="font-medium">
                              {p.label}
                              <div className="muted font-mono text-xs font-normal break-all">{p.base_url ?? p.id}</div>
                            </th>
                            <td className="min-w-28 text-xs">{label(`models.kind.${p.kind}`)}</td>
                            <td className="min-w-24 text-xs">
                              <ProviderWhere provider={p} />
                              <ProviderDataPolicyNote provider={p} />
                            </td>
                            <td>
                              <span className="flex flex-wrap gap-1">
                                {!p.enabled && <Badge>{label('models.status.disabled')}</Badge>}
                                {p.kind === 'local' ? null : p.key_present ? (
                                  <Badge tone="success">{label('models.status.key_present')}</Badge>
                                ) : (
                                  <Badge tone="warning">{label('models.status.key_missing')}</Badge>
                                )}
                              </span>
                            </td>
                            <td>
                              <div className="flex flex-col items-start gap-1">
                                <div className="flex flex-wrap gap-1.5">
                                  <button
                                    type="button"
                                    className="btn btn-sm"
                                    onClick={() => runTest(p.id)}
                                    disabled={isTesting || isUpdating}
                                    aria-label={t('web.settings.test.aria', { name: p.label })}
                                  >
                                    {isTesting ? t('web.settings.providers.testing') : t('web.settings.test.button')}
                                  </button>
                                  {selfHostedAction(p) && <SelfHostedToggle provider={p} action={selfHostedAction(p)!} />}
                                  {p.configured && p.locality === 'remote' && <ZdrToggle provider={p} />}
                                  {p.kind !== 'local' && (
                                    <button
                                      type="button"
                                      className="btn btn-sm"
                                      aria-expanded={keyFor === p.id}
                                      aria-label={t(
                                        p.key_present ? 'web.settings.providers.replace_key_aria' : 'web.settings.providers.set_key_aria',
                                        { name: p.label },
                                      )}
                                      onClick={() => setKeyFor((cur) => (cur === p.id ? null : p.id))}
                                    >
                                      {t(p.key_present ? 'web.settings.providers.replace_key' : 'web.settings.providers.set_key')}
                                    </button>
                                  )}
                                  {p.configured && (
                                    <button
                                      type="button"
                                      className="btn btn-sm"
                                      aria-expanded={isExpanded}
                                      aria-label={t('web.settings.providers.models_toggle_aria', { name: p.label })}
                                      onClick={() => toggleModels(p.id)}
                                    >
                                      {t('web.settings.providers.models_toggle')}
                                    </button>
                                  )}
                                </div>
                                <ProviderTestStatus
                                  result={results[p.id]}
                                  testing={isTesting}
                                  updatingUrl={isUpdating}
                                  onUseSuggestedUrl={(url) => applySuggestedUrl(p.id, url)}
                                />
                                {keyFor === p.id && <ProviderKeyForm provider={p} onDone={() => setKeyFor(null)} />}
                              </div>
                            </td>
                          </tr>
                          {isExpanded && p.configured && (
                            <tr>
                              <td colSpan={5} className="pt-0">
                                <ProviderModelsPanel provider={p} />
                              </td>
                            </tr>
                          )}
                        </Fragment>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </>
      )}

      <AddProviderDialog
        open={adding}
        providers={list}
        onClose={() => setAdding(false)}
        onAdded={(id) => runTest(id)}
      />
      <EditProviderDialog provider={editing} onClose={() => setEditing(null)} />
      <DeleteProviderDialog provider={deleting} ws={ws} onClose={() => setDeleting(null)} />
    </Section>
  );
}

/** Card for one third-party relay or custom endpoint (works cleanly down to 390px). */
function CustomProviderCard({
  provider: p,
  result,
  testing,
  updatingUrl,
  keyOpen,
  modelsOpen,
  onTest,
  onUseSuggestedUrl,
  onToggleKey,
  onCloseKey,
  onToggleModels,
  onEdit,
  onDelete,
}: {
  provider: ProviderInfo;
  result: ConnectionTestResult | undefined;
  testing: boolean;
  updatingUrl: boolean;
  keyOpen: boolean;
  modelsOpen: boolean;
  onTest: () => void;
  onUseSuggestedUrl: (url: string) => void;
  onToggleKey: () => void;
  onCloseKey: () => void;
  onToggleModels: () => void;
  onEdit: () => void;
  onDelete: () => void;
}) {
  const { t, label } = useT();
  // Offline cache read (`refresh=false`) so the entry always shows how many models are known.
  const modelsQuery = useProviderModels(p.id, p.configured);
  const discovered = modelsQuery.data?.items ?? [];
  const discoveredIds = new Set(discovered.map((m) => m.model));
  const modelPrices = modelsQuery.data?.model_prices ?? p.model_prices ?? {};
  const extraCount = Object.keys(modelPrices).filter((mid) => !discoveredIds.has(mid)).length;
  const knownCount = discovered.length + extraCount;
  const unknownCount = discovered.filter(
    (m) =>
      !modelPrices[m.model] &&
      !m.price_pending &&
      (m.price.source === 'unknown' || m.price.input === null || m.price.output === null),
  ).length;

  const multiplierText =
    p.local || p.price_multiplier === 0
      ? t('web.settings.providers.multiplier_free')
      : p.price_multiplier != null && p.price_multiplier !== 1
        ? t('web.settings.providers.multiplier_scaled', { multiplier: formatMultiplierValue(p.price_multiplier) })
        : t('web.settings.providers.multiplier_list');

  const name = p.label || p.id;

  return (
    <li
      id={`provider-${p.id}`}
      data-testid={`provider-${p.id}`}
      className="rounded-lg border border-stone-200/90 bg-white p-3.5 dark:border-stone-800 dark:bg-stone-900"
    >
      <div className="flex flex-col gap-2 sm:flex-row sm:items-start sm:justify-between">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="font-medium break-words">{name}</span>
            {p.label && p.label !== p.id && <span className="muted font-mono text-xs">{p.id}</span>}
            {!p.enabled && <Badge>{label('models.status.disabled')}</Badge>}
            {p.kind === 'local' ? (
              <Badge>{label('models.status.keyless')}</Badge>
            ) : p.key_present ? (
              <Badge tone="success">{label('models.status.key_present')}</Badge>
            ) : (
              <Badge tone="warning">{label('models.status.key_missing')}</Badge>
            )}
            <Badge>{multiplierText}</Badge>
            <Badge>{t('web.settings.providers.models_count', { count: knownCount })}</Badge>
            {unknownCount > 0 && (
              <Badge tone="warning">{t('web.settings.providers.models_unknown_count', { count: unknownCount })}</Badge>
            )}
          </div>

          <div className="muted mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-xs">
            {p.base_url && (
              <>
                <span className="font-mono break-all">{p.base_url}</span>
                <span aria-hidden="true">·</span>
              </>
            )}
            <span>{label(`models.kind.${p.kind}`)}</span>
            <span aria-hidden="true">·</span>
            <span>
              <ProviderWhere provider={p} />
            </span>
          </div>
          <ProviderDataPolicyNote provider={p} />
        </div>
      </div>

      <div className="mt-3 flex flex-wrap items-center gap-1.5">
        <button
          type="button"
          className="btn btn-sm"
          disabled={testing || updatingUrl}
          aria-label={t('web.settings.test.aria', { name })}
          onClick={onTest}
        >
          {testing ? t('web.settings.providers.testing') : t('web.settings.test.button')}
        </button>
        {p.kind !== 'local' && (
          <button
            type="button"
            className="btn btn-sm"
            aria-expanded={keyOpen}
            aria-label={t(p.key_present ? 'web.settings.providers.replace_key_aria' : 'web.settings.providers.set_key_aria', { name })}
            onClick={onToggleKey}
          >
            {t(p.key_present ? 'web.settings.providers.replace_key' : 'web.settings.providers.set_key')}
          </button>
        )}
        <button
          type="button"
          className="btn btn-sm"
          aria-expanded={modelsOpen}
          aria-label={t('web.settings.providers.models_toggle_aria', { name })}
          data-testid={`models-toggle-${p.id}`}
          onClick={onToggleModels}
        >
          {t('web.settings.providers.models_toggle')}
        </button>
        <button
          type="button"
          className="btn btn-sm"
          aria-label={t('web.settings.providers.edit_aria', { name })}
          data-testid={`edit-provider-${p.id}`}
          onClick={onEdit}
        >
          {t('web.settings.providers.edit')}
        </button>
        <button
          type="button"
          className="btn btn-sm btn-danger"
          aria-label={t('web.settings.providers.delete_aria', { name })}
          data-testid={`delete-provider-${p.id}`}
          onClick={onDelete}
        >
          {t('web.settings.providers.delete')}
        </button>
        {selfHostedAction(p) && <SelfHostedToggle provider={p} action={selfHostedAction(p)!} />}
        {p.configured && p.locality === 'remote' && <ZdrToggle provider={p} />}
      </div>

      {/* Reserved status line so showing a test result does not shift the layout below. */}
      <div className="mt-2 flex min-h-6 flex-wrap items-center gap-2">
        <ProviderTestStatus
          result={result}
          testing={testing}
          updatingUrl={updatingUrl}
          onUseSuggestedUrl={onUseSuggestedUrl}
        />
      </div>

      {keyOpen && <ProviderKeyForm provider={p} onDone={onCloseKey} />}
      {modelsOpen && <ProviderModelsPanel provider={p} />}
    </li>
  );
}

/** Connection test status + optional "Use {suggested_base_url}" action on `base_url_needs_version`. */
function ProviderTestStatus({
  result,
  testing,
  updatingUrl,
  onUseSuggestedUrl,
}: {
  result: ConnectionTestResult | undefined;
  testing: boolean;
  updatingUrl: boolean;
  onUseSuggestedUrl: (url: string) => void;
}) {
  const { t, tryT } = useT();
  if (testing) {
    return (
      <span role="status" className="muted text-xs">
        {t('web.settings.providers.testing')}
      </span>
    );
  }
  if (!result) return null;
  if (result.ok) {
    return (
      <span role="status" className="text-xs text-emerald-700 dark:text-emerald-300">
        {typeof result.model_count === 'number'
          ? t('web.settings.providers.test_ok_models', { ms: result.latency_ms ?? 0, count: result.model_count })
          : t('web.settings.test.ok', { ms: result.latency_ms ?? 0 })}
      </span>
    );
  }
  const message = (result.code ? tryT(`errors.${result.code}`, testErrorValues(result)) : null) ?? result.message ?? '';
  const showSuggestion = result.code === 'connection.base_url_needs_version' && Boolean(result.suggested_base_url);

  return (
    <div className="flex flex-wrap items-center gap-2">
      <span role="alert" className="text-xs break-words text-red-700 dark:text-red-300">
        {t('web.settings.test.failed', { message })}
      </span>
      {showSuggestion && result.suggested_base_url && (
        <button
          type="button"
          className="btn btn-sm btn-primary max-w-full break-all"
          disabled={updatingUrl || testing}
          onClick={() => onUseSuggestedUrl(result.suggested_base_url!)}
        >
          {updatingUrl
            ? t('web.settings.providers.using_suggested_url')
            : t('web.settings.providers.use_suggested_url', { url: result.suggested_base_url })}
        </button>
      )}
    </div>
  );
}

/**
 * Data-flow info: where prompts go. A server on the network counts as the user's own only when they
 * marked it so (`self_hosted`) for its current address.
 */
function ProviderWhere({ provider: p }: { provider: ProviderInfo }) {
  const { t, label } = useT();
  let where;
  if (p.locality === 'this_machine') where = label('models.locality.this_machine');
  else if (p.locality === 'own_server') where = t('models.locality.own_server', { host: p.server_host ?? '' });
  else if ((p.kind === 'local' && p.base_url) || p.can_self_host) where = label('models.locality.network_unflagged');
  else where = label(`models.region.${p.region ?? (p.kind === 'local' ? 'local' : 'intl')}`);
  return (
    <>
      {where}
      {p.self_hosted_issue && (
        <span className="mt-0.5 block text-amber-700 dark:text-amber-300">
          {label(`models.self_hosted_issue.${p.self_hosted_issue}`)}
        </span>
      )}
    </>
  );
}

function trainingUseKey(policy: ProviderDataPolicy): string {
  if (policy.training_use === 'unknown' && policy.checked_at) return 'models.training_use.not_stated';
  return `models.training_use.${policy.training_use}`;
}

/** The vendor's data-retention statement and the user's ZDR attestation badge. */
function ProviderDataPolicyNote({ provider: p }: { provider: ProviderInfo }) {
  const { t, label } = useT();
  const policy = p.data_policy;
  const source = safeHttpUrl(policy?.source_url);
  if (!policy && !p.zero_data_retention) return null;
  return (
    <div className="muted mt-0.5 text-xs" data-testid={`data-policy-${p.id}`}>
      {policy && policy.basis === 'local_inference' && p.local ? (
        <span className="block">{label('models.data_policy.local_inference')}</span>
      ) : policy ? (
        <>
          <span className="block">{label(trainingUseKey(policy))}</span>
          {policy.retention && <span className="block">{t('models.data_policy.retention_stated')}</span>}
          {source && (
            <a className="block break-all underline" href={source} target="_blank" rel="noreferrer">
              {policy.checked_at
                ? t('models.data_policy.checked', { date: policy.checked_at, source: policy.source_url })
                : t('models.data_policy.unchecked', { source: policy.source_url })}
            </a>
          )}
        </>
      ) : null}
      {p.zero_data_retention && <Badge tone="info">{t('web.settings.providers.zdr_badge')}</Badge>}
    </div>
  );
}

function ZdrToggle({ provider }: { provider: ProviderInfo }) {
  const { t } = useT();
  const set = useSetProviderZeroDataRetention();
  const toast = useToast();
  const errorText = useErrorText();
  const on = provider.zero_data_retention === true;
  return (
    <button
      type="button"
      className="btn btn-sm"
      aria-pressed={on}
      disabled={set.isPending}
      title={t('web.settings.providers.zdr_hint')}
      onClick={() =>
        set.mutate({ id: provider.id, zdr: !on }, { onError: (err) => toast.push({ kind: 'error', message: errorText(err) }) })
      }
    >
      {t(on ? 'web.settings.providers.zdr_off' : 'web.settings.providers.zdr_on')}
    </button>
  );
}

function selfHostedAction(p: ProviderInfo): 'on' | 'off' | null {
  if (!p.configured) return null;
  if (p.locality === 'own_server') return 'off';
  if (p.can_self_host) return 'on';
  if (p.self_hosted) return 'off';
  return null;
}

function SelfHostedToggle({ provider, action }: { provider: ProviderInfo; action: 'on' | 'off' }) {
  const { t } = useT();
  const set = useSetProviderSelfHosted();
  const toast = useToast();
  const errorText = useErrorText();
  return (
    <button
      type="button"
      className="btn btn-sm"
      aria-pressed={provider.locality === 'own_server'}
      disabled={set.isPending}
      title={t('web.settings.providers.self_hosted_hint')}
      onClick={() =>
        set.mutate(
          { id: provider.id, selfHosted: action === 'on' },
          { onError: (err) => toast.push({ kind: 'error', message: errorText(err) }) },
        )
      }
    >
      {t(action === 'off' ? 'web.settings.providers.self_hosted_off' : 'web.settings.providers.self_hosted_on')}
    </button>
  );
}

/**
 * Set or replace the key of an existing provider (incl. built-in presets):
 * `PUT /providers/{id}/key {api_key}`. The field is cleared as soon as the request is sent.
 */
function ProviderKeyForm({ provider, onDone }: { provider: ProviderInfo; onDone: () => void }) {
  const { t } = useT();
  const setKey = useSetProviderKey();
  const toast = useToast();
  const errorText = useErrorText();
  const [value, setValue] = useState('');
  const busyRef = useRef(false);
  const id = useId();

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!value || busyRef.current || setKey.isPending) return;
    const key = new OneTimeSecret(value);
    setValue('');
    busyRef.current = true;
    setKey.mutate(
      { id: provider.id, key },
      {
        onSuccess: () => {
          toast.push({ kind: 'success', message: t('web.settings.providers.key_saved', { name: provider.label }) });
          onDone();
        },
        onSettled: () => {
          busyRef.current = false;
        },
      },
    );
  };

  return (
    <form onSubmit={submit} className="mt-2 grid w-full max-w-sm gap-1" autoComplete="off" data-testid={`key-form-${provider.id}`}>
      <Field label={t('web.settings.providers.api_key')} htmlFor={id} hint={t('web.settings.providers.api_key_hint')}>
        <input
          id={id}
          type="password"
          className="input font-mono"
          autoComplete="new-password"
          spellCheck={false}
          value={value}
          onChange={(e) => setValue(e.target.value)}
          required
        />
      </Field>
      {setKey.isError && (
        <p role="alert" className="text-xs text-red-700 dark:text-red-300">
          {errorText(setKey.error)}
        </p>
      )}
      <div className="flex gap-1.5">
        <button type="submit" className="btn btn-sm btn-primary" disabled={!value || setKey.isPending}>
          {t('web.settings.providers.save_key')}
        </button>
        <button type="button" className="btn btn-sm" onClick={onDone}>
          {t('common.cancel')}
        </button>
      </div>
    </form>
  );
}
