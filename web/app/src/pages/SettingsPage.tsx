import { useEffect, useId, useRef, useState, type FormEvent } from 'react';
import { useParams } from 'react-router';
import {
  TARGET_PRIORITIES,
  type ApiInfo,
  type AppConfig,
  type ConnectionTestResult,
  type ModelInfo,
  type ProjectConfig,
  type ProviderInfo,
  type ProviderKind,
  type RoleRouting,
  type RoutingScope,
  type TargetPriority,
  type VenueProfile,
  type VenueTarget,
  type WorkspaceId,
} from '@orange/sdk';
import {
  useAddProvider,
  useApis,
  useAppConfig,
  useBudget,
  useConfig,
  useModels,
  usePatchAppConfig,
  usePatchConfig,
  useProviders,
  usePutRouting,
  useRouting,
  useSaveApi,
  useSetProviderKey,
  useTestApi,
  useTestProvider,
  useVenues,
} from '../api/hooks';
import { useToast } from '../components/Toasts';
import { Badge, Dialog, EmptyState, ErrorState, Field, Loading, PageHeader, Section, TONE_CLASSES, useErrorText } from '../components/ui';
import { SUPPORTED_LOCALES, type Locale } from '../i18n/catalogs';
import { useLocale } from '../i18n/I18nProvider';
import { useT } from '../i18n/useT';
import { OneTimeSecret } from '../lib/secret';
import { usePageTitle } from '../lib/usePageTitle';

export function SettingsPage() {
  const { ws = '' } = useParams();
  const { t } = useT();
  usePageTitle(t('web.settings.title'), ws);
  const sections = ['language', 'venues', 'budget', 'routing', 'providers', 'apis', 'app'] as const;
  return (
    <>
      <PageHeader title={t('web.settings.title')} subtitle={t('web.settings.subtitle')} />
      <nav aria-label={t('web.settings.sections')} className="mb-5 flex flex-wrap gap-2 text-sm">
        {sections.map((s) => (
          <a key={s} href={`#settings-${s}`} className="rounded-full border border-stone-300 px-3 py-1 no-underline hover:bg-stone-100 dark:border-stone-700 dark:hover:bg-stone-800">
            {t(`web.settings.${s}.title`)}
          </a>
        ))}
      </nav>
      <div className="grid grid-cols-1 gap-5">
        <LanguageSettings ws={ws} />
        <VenueTargetSettings ws={ws} />
        <BudgetSettings ws={ws} />
        <RoutingSettings ws={ws} />
        <ProviderSettings />
        <ApiSettings />
        <AppSettings />
      </div>
    </>
  );
}

// -- language -------------------------------------------------------------------------------------

function LanguageSettings({ ws }: { ws: WorkspaceId }) {
  const { t } = useT();
  const { locale, setLocale } = useLocale();
  const config = useConfig(ws);
  const patch = usePatchConfig(ws);
  const toast = useToast();
  const errorText = useErrorText();
  const agentId = useId();
  const paperId = useId();
  const uiId = useId();
  // The success toast of a UI-language change must use the new language: read `t` at callback time.
  const tRef = useRef(t);
  useEffect(() => {
    tRef.current = t;
  }, [t]);

  const persisted = config.data?.locale.ui_locale;
  const savedUi = SUPPORTED_LOCALES.includes(persisted as Locale) ? (persisted as Locale) : undefined;

  const saveLocale = (field: 'ui_locale' | 'agent_language' | 'paper_language', value: string) =>
    patch.mutate(
      { locale: { [field]: value } as Partial<ProjectConfig['locale']> },
      {
        onSuccess: () => toast.push({ kind: 'success', message: tRef.current('web.settings.saved') }),
        onError: (err) => toast.push({ kind: 'error', message: errorText(err) }),
      },
    );

  return (
    <Section id="settings-language" title={t('web.settings.language.title')}>
      <div className="grid gap-4 sm:grid-cols-3">
        <Field label={t('workspace.locale.ui')} htmlFor={uiId} hint={t('web.settings.language.ui_hint')}>
          {/* the saved workspace value (the header switch changes only this browser's language) */}
          <select
            id={uiId}
            className="input"
            value={savedUi ?? locale}
            onChange={(e) => {
              const next = e.target.value as Locale;
              setLocale(next);
              saveLocale('ui_locale', next);
            }}
          >
            {SUPPORTED_LOCALES.map((l) => (
              <option key={l} value={l}>
                {t(`common.locale.${l}`)}
              </option>
            ))}
          </select>
        </Field>
        <Field label={t('workspace.locale.agent')} htmlFor={agentId} hint={t('web.settings.language.agent_hint')}>
          {config.isPending ? (
            <Loading />
          ) : (
            <select
              id={agentId}
              className="input"
              value={config.data?.locale.agent_language ?? 'en'}
              onChange={(e) => saveLocale('agent_language', e.target.value)}
              disabled={config.isError}
            >
              {SUPPORTED_LOCALES.map((l) => (
                <option key={l} value={l}>
                  {t(`common.locale.${l}`)}
                </option>
              ))}
            </select>
          )}
        </Field>
        <Field label={t('workspace.locale.paper')} htmlFor={paperId} hint={t('web.settings.language.paper_hint')}>
          {config.isPending ? (
            <Loading />
          ) : (
            <select
              id={paperId}
              className="input"
              value={config.data?.locale.paper_language ?? 'en'}
              onChange={(e) => saveLocale('paper_language', e.target.value)}
              disabled={config.isError}
            >
              {SUPPORTED_LOCALES.map((l) => (
                <option key={l} value={l}>
                  {t(`common.locale.${l}`)}
                </option>
              ))}
            </select>
          )}
        </Field>
      </div>
    </Section>
  );
}

// -- target venues -----------------------------------------------------------------------------------

/**
 * Short rank of a profile in its first rating system, e.g. `CCF A`, `JCR Q1`, `CAS2025 Q2`; `null`
 * for non-ranking listings (`openalex listed`, `ei indexed`), which say nothing about the bar.
 */
function rankText(profile: VenueProfile): string | null {
  const { system, tier } = profile;
  if (!system || !tier || !/^(A\*?|[B-C]|Q[1-4]|[1-4])$/i.test(tier)) return null;
  return `${system.toUpperCase()} ${tier}`;
}

/**
 * `[venues]` of orange.toml: target venues / tiers with priorities (plan §5.4). Every change is one
 * `PATCH …/config {venues: {targets}}` (lists replace); the server recomputes card conclusions.
 * Profiles (names, kind, rating system) come from `GET …/venues`.
 */
function VenueTargetSettings({ ws }: { ws: WorkspaceId }) {
  const { t, label } = useT();
  const config = useConfig(ws);
  const venues = useVenues(ws);
  const patch = usePatchConfig(ws);
  const toast = useToast();
  const errorText = useErrorText();
  const pickId = useId();
  const priorityId = useId();
  const thresholdId = useId();
  const [pick, setPick] = useState('');
  const [priority, setPriority] = useState<TargetPriority>('primary');

  const title = t('web.settings.venues.title');
  if (config.isPending || venues.isPending) return <Section id="settings-venues" title={title}><Loading /></Section>;
  if (config.isError || venues.isError)
    return (
      <Section id="settings-venues" title={title}>
        <ErrorState
          error={config.error ?? venues.error}
          onRetry={() => {
            void config.refetch();
            void venues.refetch();
          }}
        />
      </Section>
    );

  const targets: VenueTarget[] = config.data.venues?.targets ?? [];
  const profiles = venues.data.profiles ?? [];
  const byId = new Map(profiles.map((p) => [p.id, p]));
  const resolved = new Map((venues.data.targets ?? []).map((x) => [x.id, x.profile_id]));
  const profileOf = (id: string): VenueProfile | undefined => byId.get(resolved.get(id) ?? id) ?? byId.get(id);
  const nameOf = (id: string) => profileOf(id)?.name ?? id;
  const available = profiles.filter((p) => !targets.some((x) => x.id === p.id || resolved.get(x.id) === p.id));
  const groups = (['tier', 'venue'] as const)
    .map((kind) => [kind, available.filter((p) => p.kind === kind).sort((a, b) => a.name.localeCompare(b.name))] as const)
    .filter(([, list]) => list.length > 0);

  const save = (next: VenueTarget[], message: string) =>
    patch.mutate(
      { venues: { targets: next } },
      {
        onSuccess: () => toast.push({ kind: 'success', message }),
        onError: (err) => toast.push({ kind: 'error', message: errorText(err) }),
      },
    );
  const move = (index: number, delta: -1 | 1) => {
    const next = [...targets];
    const [item] = next.splice(index, 1);
    next.splice(index + delta, 0, item!);
    save(next, t('web.settings.saved'));
  };
  const add = (e: FormEvent) => {
    e.preventDefault();
    if (!pick) return;
    save([...targets, { id: pick, priority }], t('web.settings.venues.added', { name: nameOf(pick) }));
    setPick('');
  };

  return (
    <Section id="settings-venues" title={title}>
      <p className="muted mb-3 text-sm">{t('web.settings.venues.intro')}</p>
      {targets.length === 0 ? (
        <EmptyState>{t('web.settings.venues.empty')}</EmptyState>
      ) : (
        <div className="overflow-x-auto">
          <table className="data-table min-w-[560px]" data-testid="venue-targets">
            <thead>
              <tr>
                <th scope="col">{t('web.settings.venues.col.target')}</th>
                <th scope="col">{t('web.settings.venues.col.priority')}</th>
                <th scope="col">
                  <span className="sr-only">{t('web.settings.venues.col.actions')}</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {targets.map((target, i) => {
                const profile = profileOf(target.id);
                const name = nameOf(target.id);
                return (
                  <tr key={target.id} data-testid={`target-${target.id}`}>
                    <th scope="row" className="font-medium">
                      {name}
                      <div className="muted flex flex-wrap items-center gap-2 font-mono text-xs font-normal">
                        <span>{target.id}</span>
                        {profile ? (
                          <>
                            <Badge>{label(`venues.kind.${profile.kind}`)}</Badge>
                            {rankText(profile) && <span>{rankText(profile)}</span>}
                          </>
                        ) : (
                          <Badge tone="warning">{t('web.settings.venues.unknown')}</Badge>
                        )}
                      </div>
                    </th>
                    <td>
                      <select
                        className="input"
                        aria-label={t('web.settings.venues.priority_aria', { name })}
                        value={target.priority}
                        disabled={patch.isPending}
                        onChange={(e) =>
                          save(
                            targets.map((x) => (x.id === target.id ? { ...x, priority: e.target.value as TargetPriority } : x)),
                            t('web.settings.saved'),
                          )
                        }
                      >
                        {TARGET_PRIORITIES.map((p) => (
                          <option key={p} value={p}>
                            {label(`venues.priority.${p}`)}
                          </option>
                        ))}
                      </select>
                    </td>
                    <td className="whitespace-nowrap text-right">
                      <button
                        type="button"
                        className="btn btn-ghost btn-sm"
                        aria-label={t('web.settings.venues.up_aria', { name })}
                        disabled={patch.isPending || i === 0}
                        onClick={() => move(i, -1)}
                      >
                        <span aria-hidden="true">↑</span>
                      </button>
                      <button
                        type="button"
                        className="btn btn-ghost btn-sm"
                        aria-label={t('web.settings.venues.down_aria', { name })}
                        disabled={patch.isPending || i === targets.length - 1}
                        onClick={() => move(i, 1)}
                      >
                        <span aria-hidden="true">↓</span>
                      </button>
                      <button
                        type="button"
                        className="btn btn-sm ml-1"
                        aria-label={t('web.settings.venues.remove_aria', { name })}
                        disabled={patch.isPending}
                        onClick={() =>
                          save(
                            targets.filter((x) => x.id !== target.id),
                            t('web.settings.venues.removed', { name }),
                          )
                        }
                      >
                        {t('web.settings.venues.remove')}
                      </button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      <form onSubmit={add} className="mt-4 flex flex-wrap items-end gap-3" aria-label={t('web.settings.venues.add')}>
        <Field label={t('web.settings.venues.add_label')} htmlFor={pickId}>
          <select id={pickId} className="input min-w-64" value={pick} onChange={(e) => setPick(e.target.value)}>
            <option value="">{t('web.settings.venues.add_placeholder')}</option>
            {groups.map(([kind, list]) => (
              <optgroup key={kind} label={t(`web.settings.venues.group.${kind}`)}>
                {list.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}
                    {p.kind === 'venue' && rankText(p) ? ` · ${rankText(p)}` : ''}
                  </option>
                ))}
              </optgroup>
            ))}
          </select>
        </Field>
        <Field label={t('web.settings.venues.priority_label')} htmlFor={priorityId}>
          <select id={priorityId} className="input" value={priority} onChange={(e) => setPriority(e.target.value as TargetPriority)}>
            {TARGET_PRIORITIES.map((p) => (
              <option key={p} value={p}>
                {label(`venues.priority.${p}`)}
              </option>
            ))}
          </select>
        </Field>
        <div className="mb-4">
          <button type="submit" className="btn btn-primary" disabled={!pick || patch.isPending}>
            {t('web.settings.venues.add')}
          </button>
        </div>
      </form>

      <Field label={t('web.settings.venues.threshold')} htmlFor={thresholdId}>
        <select
          id={thresholdId}
          className="input max-w-md"
          value={config.data.venues?.save_threshold ?? 'borderline'}
          disabled={patch.isPending}
          onChange={(e) =>
            patch.mutate(
              { venues: { save_threshold: e.target.value as 'borderline' | 'meets' } },
              {
                onSuccess: () => toast.push({ kind: 'success', message: t('web.settings.saved') }),
                onError: (err) => toast.push({ kind: 'error', message: errorText(err) }),
              },
            )
          }
        >
          {(['borderline', 'meets'] as const).map((v) => (
            <option key={v} value={v}>
              {label(`venues.save.threshold.${v}`)}
            </option>
          ))}
        </select>
      </Field>
    </Section>
  );
}

// -- budget -----------------------------------------------------------------------------------------

type BudgetForm = Record<'project_limit' | 'explore_window' | 'per_point_verify' | 'contract_approval_over', string> & {
  currency: 'CNY' | 'USD';
};

function BudgetSettings({ ws }: { ws: WorkspaceId }) {
  const { t, formatMoney } = useT();
  const config = useConfig(ws);
  const budget = useBudget(ws);
  const patch = usePatchConfig(ws);
  const toast = useToast();
  const errorText = useErrorText();
  const [form, setForm] = useState<BudgetForm | null>(null);

  useEffect(() => {
    const b = config.data?.budget;
    if (b && form === null) {
      setForm({
        currency: b.currency,
        project_limit: b.project_limit === null ? '' : String(b.project_limit),
        explore_window: String(b.explore_window),
        per_point_verify: String(b.per_point_verify),
        contract_approval_over: String(b.contract_approval_over),
      });
    }
  }, [config.data, form]);

  if (config.isPending) return <Section id="settings-budget" title={t('web.settings.budget.title')}><Loading /></Section>;
  if (config.isError || !form)
    return (
      <Section id="settings-budget" title={t('web.settings.budget.title')}>
        <ErrorState error={config.error} onRetry={() => void config.refetch()} />
      </Section>
    );

  const submit = (e: FormEvent) => {
    e.preventDefault();
    patch.mutate(
      {
        budget: {
          currency: form.currency,
          project_limit: form.project_limit.trim() === '' ? null : Number(form.project_limit),
          explore_window: Number(form.explore_window),
          per_point_verify: Number(form.per_point_verify),
          contract_approval_over: Number(form.contract_approval_over),
        },
      },
      {
        onSuccess: () => toast.push({ kind: 'success', message: t('web.settings.saved') }),
        onError: (err) => toast.push({ kind: 'error', message: errorText(err) }),
      },
    );
  };
  const num = (key: keyof Omit<BudgetForm, 'currency'>, hint?: string) => (
    <Field label={t(`web.settings.budget.${key}`, { currency: form.currency })} htmlFor={`b-${key}`} hint={hint}>
      <input
        id={`b-${key}`}
        type="number"
        min={0}
        step="any"
        className="input"
        value={form[key]}
        onChange={(e) => setForm({ ...form, [key]: e.target.value })}
        required={key !== 'project_limit'}
      />
    </Field>
  );

  return (
    <Section id="settings-budget" title={t('web.settings.budget.title')}>
      {budget.data && (
        <p className="muted mb-3 text-sm">
          {t('web.settings.budget.spent', {
            spent: formatMoney(budget.data.spent, budget.data.currency),
          })}
        </p>
      )}
      <form onSubmit={submit}>
        <div className="grid gap-x-4 sm:grid-cols-2 lg:grid-cols-3">
          <Field label={t('web.settings.budget.currency')} htmlFor="b-currency">
            <select id="b-currency" className="input" value={form.currency} onChange={(e) => setForm({ ...form, currency: e.target.value as 'CNY' | 'USD' })}>
              <option value="CNY">CNY (¥)</option>
              <option value="USD">USD ($)</option>
            </select>
          </Field>
          {num('project_limit', t('web.settings.budget.project_limit_hint'))}
          {num('explore_window')}
          {num('per_point_verify')}
          {num('contract_approval_over')}
        </div>
        <button type="submit" className="btn btn-primary" disabled={patch.isPending}>
          {t('common.save')}
        </button>
      </form>
    </Section>
  );
}

// -- model routing ----------------------------------------------------------------------------------

function RoutingSettings({ ws }: { ws: WorkspaceId }) {
  const { t, label, roleLabel } = useT();
  const [scope, setScope] = useState<RoutingScope>('project');
  const routing = useRouting(ws);
  const models = useModels();
  const put = usePutRouting(ws);
  const toast = useToast();
  const errorText = useErrorText();

  const valueAt = (r: RoleRouting): string => {
    const scoped = scope === 'app' ? r.app : r.project;
    if (scoped !== undefined) return scoped ?? '';
    return r.source === scope ? (r.model ?? '') : '';
  };

  const change = (role: string, model: string) =>
    put.mutate(
      { scope, workspace: scope === 'project' ? ws : undefined, roles: { [role]: model || null } },
      {
        onSuccess: () => toast.push({ kind: 'success', message: t('web.settings.routing.saved', { role: roleLabel(role) }) }),
        onError: (err) => toast.push({ kind: 'error', message: errorText(err) }),
      },
    );

  return (
    <Section
      id="settings-routing"
      title={t('web.settings.routing.title')}
      actions={
        <div className="inline-flex rounded-md border border-stone-300 p-0.5 text-sm dark:border-stone-700" role="radiogroup" aria-label={t('web.settings.routing.scope')}>
          {(['project', 'app'] as RoutingScope[]).map((s) => (
            <button
              key={s}
              type="button"
              role="radio"
              aria-checked={scope === s}
              className={`rounded px-3 py-1 ${scope === s ? 'bg-stone-800 text-white dark:bg-stone-200 dark:text-stone-900' : ''}`}
              onClick={() => setScope(s)}
            >
              {t(`web.settings.routing.scope_${s}`)}
            </button>
          ))}
        </div>
      }
    >
      <p className="muted mb-3 text-sm">{t(`web.settings.routing.scope_${scope}_hint`)}</p>
      {routing.data?.demo && (
        <p role="note" className={`mb-3 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.info}`} data-testid="routing-demo">
          {t('web.settings.routing.demo_notice')}
        </p>
      )}
      {routing.isPending ? (
        <Loading />
      ) : routing.isError ? (
        <ErrorState error={routing.error} onRetry={() => void routing.refetch()} />
      ) : (
        <div className="overflow-x-auto">
          <table className="data-table min-w-[720px]">
            <thead>
              <tr>
                <th scope="col">{t('web.settings.routing.role')}</th>
                <th scope="col">{t('web.settings.routing.model_at', { scope: t(`web.settings.routing.scope_${scope}`) })}</th>
                <th scope="col">{t('web.settings.routing.effective')}</th>
                <th scope="col">{t('web.settings.routing.fallbacks')}</th>
              </tr>
            </thead>
            <tbody>
              {routing.data.roles.map((r) => (
                <tr key={r.role}>
                  <th scope="row" className="font-medium">
                    {roleLabel(r.role)}
                    <div className="muted font-mono text-xs font-normal">{r.role}</div>
                  </th>
                  <td>
                    <ModelSelect
                      id={`route-${r.role}`}
                      label={t('web.settings.routing.select_aria', { role: roleLabel(r.role) })}
                      value={valueAt(r)}
                      models={models.data ?? []}
                      providers={routing.data.providers.filter((p) => p.enabled).map((p) => p.id)}
                      disabled={put.isPending}
                      onChange={(m) => change(r.role, m)}
                      inheritLabel={scope === 'project' ? t('web.settings.routing.inherit_app') : t('web.settings.routing.unset')}
                    />
                  </td>
                  <td className="text-xs">
                    {r.model ? <span className="font-mono">{r.model}</span> : <span className="muted">—</span>}
                    <div>
                      <Badge tone={r.source === 'unset' ? 'warning' : 'neutral'}>{label(`models.source.${r.source}`)}</Badge>
                    </div>
                  </td>
                  <td className="font-mono text-xs">{r.fallbacks.length ? r.fallbacks.join(', ') : <span className="muted">—</span>}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Section>
  );
}

function ModelSelect({
  id,
  label,
  value,
  models,
  providers,
  disabled,
  onChange,
  inheritLabel,
}: {
  id: string;
  label: string;
  value: string;
  models: ModelInfo[];
  providers: string[];
  disabled?: boolean;
  onChange: (model: string) => void;
  inheritLabel: string;
}) {
  const groups = new Map<string, ModelInfo[]>();
  for (const m of models) groups.set(m.provider, [...(groups.get(m.provider) ?? []), m]);
  const known = models.some((m) => m.id === value);
  return (
    <select id={id} aria-label={label} className="input font-mono text-xs" value={value} disabled={disabled} onChange={(e) => onChange(e.target.value)}>
      <option value="">{inheritLabel}</option>
      {value && !known && <option value={value}>{value}</option>}
      {[...groups.entries()].map(([provider, list]) => (
        <optgroup key={provider} label={providers.includes(provider) ? provider : `${provider} ✕`}>
          {list.map((m) => (
            <option key={m.id} value={m.id}>
              {m.id}
            </option>
          ))}
        </optgroup>
      ))}
    </select>
  );
}

// -- providers -----------------------------------------------------------------------------------------

const PROVIDER_KINDS: ProviderKind[] = ['openai-compatible', 'anthropic-compatible', 'gemini', 'local'];

function TestResult({ result }: { result: ConnectionTestResult | undefined }) {
  const { t, tryT } = useT();
  if (!result) return null;
  return (
    <span role="status" className={`text-xs ${result.ok ? 'text-emerald-700 dark:text-emerald-300' : 'text-red-700 dark:text-red-300'}`}>
      {result.ok
        ? t('web.settings.test.ok', { ms: result.latency_ms ?? 0 })
        : t('web.settings.test.failed', { message: (result.code ? tryT(`errors.${result.code}`) : null) ?? result.message ?? '' })}
    </span>
  );
}

function ProviderSettings() {
  const { t, label } = useT();
  const providers = useProviders();
  const test = useTestProvider();
  const [results, setResults] = useState<Record<string, ConnectionTestResult>>({});
  const [adding, setAdding] = useState(false);
  const [keyFor, setKeyFor] = useState<string | null>(null);
  const errorText = useErrorText();

  const runTest = (id: string) =>
    test.mutate(id, {
      onSuccess: (r) => setResults((prev) => ({ ...prev, [id]: r })),
      onError: (err) => setResults((prev) => ({ ...prev, [id]: { ok: false, message: errorText(err) } })),
    });

  return (
    <Section
      id="settings-providers"
      title={t('web.settings.providers.title')}
      actions={
        <button type="button" className="btn btn-sm btn-primary" onClick={() => setAdding(true)}>
          {t('web.settings.providers.add')}
        </button>
      }
    >
      <p className="muted mb-3 text-sm">{t('web.settings.providers.keys_note')}</p>
      {providers.isPending ? (
        <Loading />
      ) : providers.isError ? (
        <ErrorState error={providers.error} onRetry={() => void providers.refetch()} />
      ) : providers.data.length === 0 ? (
        <EmptyState>{t('web.settings.providers.empty')}</EmptyState>
      ) : (
        <div className="overflow-x-auto">
          <table className="data-table min-w-[720px]">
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
              {providers.data.map((p) => (
                <tr key={p.id}>
                  <th scope="row" className="font-medium">
                    {p.label}
                    <div className="muted font-mono text-xs font-normal">{p.base_url ?? p.id}</div>
                  </th>
                  <td className="text-xs">{label(`models.kind.${p.kind}`)}</td>
                  <td className="text-xs">{label(`models.region.${p.region ?? (p.kind === 'local' ? 'local' : 'intl')}`)}</td>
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
                          disabled={test.isPending && test.variables === p.id}
                          aria-label={t('web.settings.test.aria', { name: p.label })}
                        >
                          {t('web.settings.test.button')}
                        </button>
                        {p.kind !== 'local' && (
                          <button
                            type="button"
                            className="btn btn-sm"
                            aria-expanded={keyFor === p.id}
                            aria-label={t(p.key_present ? 'web.settings.providers.replace_key_aria' : 'web.settings.providers.set_key_aria', { name: p.label })}
                            onClick={() => setKeyFor((cur) => (cur === p.id ? null : p.id))}
                          >
                            {t(p.key_present ? 'web.settings.providers.replace_key' : 'web.settings.providers.set_key')}
                          </button>
                        )}
                      </div>
                      <TestResult result={results[p.id]} />
                      {keyFor === p.id && <ProviderKeyForm provider={p} onDone={() => setKeyFor(null)} />}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <AddProviderDialog open={adding} onClose={() => setAdding(false)} />
    </Section>
  );
}

/**
 * Set or replace the key of an existing provider (incl. built-in presets such as DashScope):
 * `PUT /providers/{id}/key {api_key}`. The field is cleared as soon as the request is sent.
 */
function ProviderKeyForm({ provider, onDone }: { provider: ProviderInfo; onDone: () => void }) {
  const { t } = useT();
  const setKey = useSetProviderKey();
  const toast = useToast();
  const errorText = useErrorText();
  const [value, setValue] = useState('');
  const id = useId();

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!value) return;
    const key = new OneTimeSecret(value);
    setValue('');
    setKey.mutate(
      { id: provider.id, key },
      {
        onSuccess: () => {
          toast.push({ kind: 'success', message: t('web.settings.providers.key_saved', { name: provider.label }) });
          onDone();
        },
      },
    );
  };

  return (
    <form onSubmit={submit} className="mt-1 grid w-full max-w-sm gap-1" autoComplete="off" data-testid={`key-form-${provider.id}`}>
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

const EMPTY_PROVIDER = { id: '', label: '', kind: 'openai-compatible' as ProviderKind, base_url: '', region: 'intl' as 'cn' | 'intl', api_key: '' };

/**
 * The key lives only in this component's state until it is POSTed once (then the field is cleared);
 * it travels in a {@link OneTimeSecret}, so it is not kept in the mutation cache either.
 */
function AddProviderDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { t, label } = useT();
  const add = useAddProvider();
  const toast = useToast();
  const errorText = useErrorText();
  const [form, setForm] = useState(EMPTY_PROVIDER);

  const close = () => {
    setForm(EMPTY_PROVIDER);
    add.reset();
    onClose();
  };

  const submit = (e: FormEvent) => {
    e.preventDefault();
    const key = new OneTimeSecret(form.api_key);
    setForm((f) => ({ ...f, api_key: '' }));
    add.mutate(
      {
        body: {
          id: form.id.trim(),
          label: form.label.trim() || undefined,
          kind: form.kind,
          base_url: form.base_url.trim() || undefined,
          region: form.region,
        },
        key: key.present ? key : undefined,
      },
      {
        onSuccess: (p) => {
          toast.push({ kind: 'success', message: t('web.settings.providers.added', { name: p.label || p.id }) });
          close();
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
          <button type="submit" form="add-provider" className="btn btn-primary" disabled={add.isPending || !form.id.trim()}>
            {t('web.settings.providers.add_submit')}
          </button>
        </>
      }
    >
      <form id="add-provider" onSubmit={submit} autoComplete="off">
        <div className="grid gap-x-3 sm:grid-cols-2">
          <Field label={t('web.settings.providers.id')} htmlFor="pv-id" hint={t('web.settings.providers.id_hint')}>
            <input id="pv-id" className="input font-mono" value={form.id} pattern="[a-z0-9][a-z0-9_-]*" onChange={(e) => setForm({ ...form, id: e.target.value })} required />
          </Field>
          <Field label={t('web.settings.providers.label')} htmlFor="pv-label">
            <input id="pv-label" className="input" value={form.label} onChange={(e) => setForm({ ...form, label: e.target.value })} />
          </Field>
          <Field label={t('web.settings.providers.kind')} htmlFor="pv-kind">
            <select id="pv-kind" className="input" value={form.kind} onChange={(e) => setForm({ ...form, kind: e.target.value as ProviderKind })}>
              {PROVIDER_KINDS.map((k) => (
                <option key={k} value={k}>
                  {label(`models.kind.${k}`)}
                </option>
              ))}
            </select>
          </Field>
          <Field label={t('web.settings.providers.region')} htmlFor="pv-region">
            <select id="pv-region" className="input" value={form.region} onChange={(e) => setForm({ ...form, region: e.target.value as 'cn' | 'intl' })}>
              <option value="intl">{label('models.region.intl')}</option>
              <option value="cn">{label('models.region.cn')}</option>
            </select>
          </Field>
        </div>
        <Field label={t('web.settings.providers.base_url')} htmlFor="pv-url">
          <input id="pv-url" type="url" className="input font-mono" placeholder="https://api.example.com/v1" value={form.base_url} onChange={(e) => setForm({ ...form, base_url: e.target.value })} />
        </Field>
        <Field label={t('web.settings.providers.api_key')} htmlFor="pv-key" hint={t('web.settings.providers.api_key_hint')}>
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
        {add.isError && (
          <p role="alert" className="text-sm text-red-700 dark:text-red-300">
            {errorText(add.error)}
          </p>
        )}
      </form>
    </Dialog>
  );
}

// -- non-model APIs ----------------------------------------------------------------------------------

/** Known non-model APIs (proper names are not translated) and which credential each takes. */
const KNOWN_APIS: { kind: string; name: string; key: boolean; mailto: boolean }[] = [
  { kind: 'openalex', name: 'OpenAlex', key: true, mailto: true },
  { kind: 'semantic_scholar', name: 'Semantic Scholar', key: true, mailto: false },
  { kind: 'crossref', name: 'Crossref', key: false, mailto: true },
  { kind: 'unpaywall', name: 'Unpaywall', key: false, mailto: true },
  { kind: 'zotero', name: 'Zotero', key: true, mailto: false },
];

function ApiSettings() {
  const { t } = useT();
  const apis = useApis();
  const rows: (ApiInfo & { name: string; needsKey: boolean; needsMailto: boolean })[] = [];
  const list = apis.data ?? [];
  for (const k of KNOWN_APIS) {
    const found = list.find((a) => a.kind === k.kind || a.id === k.kind);
    rows.push({
      ...(found ?? { id: k.kind, kind: k.kind, configured: false, key_present: false, enabled: true }),
      name: found?.label ?? k.name,
      needsKey: k.key,
      needsMailto: k.mailto,
    });
  }
  for (const a of list) {
    if (!KNOWN_APIS.some((k) => k.kind === a.kind || k.kind === a.id)) rows.push({ ...a, name: a.label ?? a.id, needsKey: true, needsMailto: false });
  }

  return (
    <Section id="settings-apis" title={t('web.settings.apis.title')}>
      <p className="muted mb-3 text-sm">{t('web.settings.apis.intro')}</p>
      {apis.isPending ? (
        <Loading />
      ) : apis.isError ? (
        <ErrorState error={apis.error} onRetry={() => void apis.refetch()} />
      ) : (
        <ul className="divide-y divide-stone-100 dark:divide-stone-800">
          {rows.map((a) => (
            <li key={a.id} className="py-3">
              <ApiRow api={a} />
            </li>
          ))}
        </ul>
      )}
    </Section>
  );
}

function ApiRow({ api }: { api: ApiInfo & { name: string; needsKey: boolean; needsMailto: boolean } }) {
  const { t, label } = useT();
  const save = useSaveApi();
  const test = useTestApi();
  const toast = useToast();
  const errorText = useErrorText();
  const [editing, setEditing] = useState(false);
  const [key, setKey] = useState('');
  const [mailto, setMailto] = useState(api.mailto ?? '');
  const [result, setResult] = useState<ConnectionTestResult>();

  const submit = (e: FormEvent) => {
    e.preventDefault();
    const secret = new OneTimeSecret(key);
    setKey('');
    save.mutate(
      {
        body: { id: api.id, kind: api.kind, mailto: api.needsMailto ? mailto.trim() || undefined : undefined },
        key: secret.present ? secret : undefined,
      },
      {
        onSuccess: () => {
          setEditing(false);
          toast.push({ kind: 'success', message: t('web.settings.saved') });
        },
        onError: (err) => toast.push({ kind: 'error', message: errorText(err) }),
      },
    );
  };

  return (
    <div>
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-medium">{api.name}</span>
        {api.configured ? <Badge tone="success">{t('web.settings.apis.configured')}</Badge> : <Badge>{t('web.settings.apis.not_configured')}</Badge>}
        {api.needsKey && api.key_present && <Badge tone="success">{label('models.status.key_present')}</Badge>}
        {api.mailto && <span className="muted font-mono text-xs">{api.mailto}</span>}
        {typeof api.usage_today === 'number' && (
          <span className="muted text-xs">
            {t('web.settings.apis.usage', { used: api.usage_today, limit: api.daily_limit ?? '∞' })}
          </span>
        )}
        <span className="ml-auto flex items-center gap-2">
          <TestResult result={result} />
          <button
            type="button"
            className="btn btn-sm"
            disabled={test.isPending}
            onClick={() =>
              test.mutate(api.id, {
                onSuccess: setResult,
                onError: (err) => setResult({ ok: false, message: errorText(err) }),
              })
            }
            aria-label={t('web.settings.test.aria', { name: api.name })}
          >
            {t('web.settings.test.button')}
          </button>
          <button type="button" className="btn btn-sm" aria-expanded={editing} onClick={() => setEditing((v) => !v)}>
            {t('web.settings.apis.configure')}
          </button>
        </span>
      </div>
      {editing && (
        <form onSubmit={submit} className="mt-3 grid gap-x-3 sm:grid-cols-[1fr_1fr_auto] sm:items-end" autoComplete="off">
          {api.needsKey && (
            <Field label={t('web.settings.apis.key')} htmlFor={`api-key-${api.id}`} hint={t('web.settings.providers.api_key_hint')}>
              <input id={`api-key-${api.id}`} type="password" autoComplete="new-password" className="input font-mono" value={key} onChange={(e) => setKey(e.target.value)} />
            </Field>
          )}
          {api.needsMailto && (
            <Field label={t('web.settings.apis.mailto')} htmlFor={`api-mail-${api.id}`} hint={t('web.settings.apis.mailto_hint')}>
              <input id={`api-mail-${api.id}`} type="email" className="input" value={mailto} onChange={(e) => setMailto(e.target.value)} />
            </Field>
          )}
          <div className="mb-3">
            <button type="submit" className="btn btn-primary" disabled={save.isPending}>
              {t('common.save')}
            </button>
          </div>
        </form>
      )}
    </div>
  );
}

// -- app defaults ------------------------------------------------------------------------------------

type AppForm = {
  ui_locale: Locale;
  agent_language: string;
  paper_language: string;
  crash_reports: boolean;
  port: string;
};

function appForm(cfg: AppConfig): AppForm {
  return {
    ui_locale: SUPPORTED_LOCALES.includes(cfg.locale?.ui_locale as Locale) ? (cfg.locale.ui_locale as Locale) : 'en',
    agent_language: cfg.locale?.agent_language ?? 'en',
    paper_language: cfg.locale?.paper_language ?? 'en',
    crash_reports: cfg.telemetry?.crash_reports === true,
    port: String(cfg.server?.port ?? 0),
  };
}

/**
 * Machine-wide defaults (`~/.orange/config.toml`) through `GET/PATCH /config`: languages for new
 * workspaces and the UI outside a workspace, the server port, telemetry opt-ins. Model routing at
 * app scope, providers and API keys have their own sections; the endpoint never returns secrets.
 */
function AppSettings() {
  const { t } = useT();
  const config = useAppConfig();
  const patch = usePatchAppConfig();
  const toast = useToast();
  const errorText = useErrorText();
  const [form, setForm] = useState<AppForm | null>(null);
  const title = t('web.settings.app.title');

  useEffect(() => {
    if (config.data && form === null) setForm(appForm(config.data));
  }, [config.data, form]);

  if (config.isPending) return <Section id="settings-app" title={title}><Loading /></Section>;
  if (config.isError || !form)
    return (
      <Section id="settings-app" title={title}>
        <ErrorState error={config.error} onRetry={() => void config.refetch()} />
      </Section>
    );

  const submit = (e: FormEvent) => {
    e.preventDefault();
    patch.mutate(
      {
        locale: { ui_locale: form.ui_locale, agent_language: form.agent_language, paper_language: form.paper_language },
        telemetry: { crash_reports: form.crash_reports },
        server: { port: Number(form.port) || 0 },
      },
      {
        onSuccess: (cfg) => {
          setForm(appForm(cfg));
          toast.push({ kind: 'success', message: t('web.settings.app.saved') });
        },
        onError: (err) => toast.push({ kind: 'error', message: errorText(err) }),
      },
    );
  };
  const localeSelect = (key: 'ui_locale' | 'agent_language' | 'paper_language') => (
    <Field label={t(`web.settings.app.${key}`)} htmlFor={`app-${key}`}>
      <select id={`app-${key}`} className="input" value={form[key]} onChange={(e) => setForm({ ...form, [key]: e.target.value })}>
        {SUPPORTED_LOCALES.map((l) => (
          <option key={l} value={l}>
            {t(`common.locale.${l}`)}
          </option>
        ))}
      </select>
    </Field>
  );

  return (
    <Section id="settings-app" title={title}>
      <p className="muted mb-3 text-sm">{t('web.settings.app.intro')}</p>
      <form onSubmit={submit} data-testid="app-settings">
        <div className="grid gap-x-4 sm:grid-cols-3">
          {localeSelect('ui_locale')}
          {localeSelect('agent_language')}
          {localeSelect('paper_language')}
        </div>
        <div className="grid gap-x-4 sm:grid-cols-3">
          <Field label={t('web.settings.app.port')} htmlFor="app-port" hint={t('web.settings.app.port_hint')}>
            <input
              id="app-port"
              type="number"
              min={0}
              max={65535}
              step={1}
              className="input"
              value={form.port}
              onChange={(e) => setForm({ ...form, port: e.target.value })}
            />
          </Field>
          <div className="sm:col-span-2">
            <label className="mt-6 flex items-start gap-2 text-sm" htmlFor="app-crash">
              <input
                id="app-crash"
                type="checkbox"
                className="mt-0.5"
                checked={form.crash_reports}
                onChange={(e) => setForm({ ...form, crash_reports: e.target.checked })}
              />
              <span>
                {t('web.settings.app.crash_reports')}
                <span className="muted block text-xs">{t('web.settings.app.crash_reports_hint')}</span>
              </span>
            </label>
          </div>
        </div>
        <button type="submit" className="btn btn-primary mt-2" disabled={patch.isPending}>
          {t('common.save')}
        </button>
      </form>
    </Section>
  );
}
