import { useEffect, useId, useRef, useState, type FormEvent } from 'react';
import { useParams } from 'react-router';
import {
  TARGET_PRIORITIES,
  isApiError,
  type ApiInfo,
  type ApiRateState,
  type ApiRateStatus,
  type AppConfig,
  type ComputeBackend,
  type ComputeCheckReport,
  type ConnectionTestResult,
  type ProjectConfig,
  type ProviderInfo,
  type ProviderKind,
  type RankDownloadResponse,
  type RankImportResponse,
  type RankImportWarning,
  type RankList,
  type TargetPriority,
  type UpdateChannel,
  type VenueProfile,
  type VenueTarget,
  type WorkspaceId,
} from '@orange/sdk';
import {
  useAddProvider,
  useApis,
  useAppConfig,
  useBudget,
  useBudgetReport,
  useCheckUpdates,
  useComputeBackends,
  useConfig,
  useDownloadRankList,
  useImportCcfFile,
  useImportRankList,
  usePatchAppConfig,
  usePatchConfig,
  useProviders,
  useRankLists,
  useRemoveComputeBackend,
  useRemoveRankList,
  useSaveApi,
  useSaveComputeBackend,
  useSetProviderKey,
  useSetProviderSelfHosted,
  useSetProviderZeroDataRetention,
  useTestApi,
  useTestComputeBackend,
  useTestProvider,
  useUpdates,
  useVenues,
} from '../api/hooks';
import { useReadOnly } from '../api/useReadOnly';
import { useToast } from '../components/Toasts';
import { Badge, Dialog, EmptyState, ErrorState, Field, Loading, PageHeader, Section, TONE_CLASSES, useErrorText, type Tone } from '../components/ui';
import { SUPPORTED_LOCALES, type Locale } from '../i18n/catalogs';
import { useLocale } from '../i18n/I18nProvider';
import { useT } from '../i18n/useT';
import { safeHttpUrl } from '../lib/safeUrl';
import { OneTimeSecret } from '../lib/secret';
import { usePageTitle } from '../lib/usePageTitle';
import { PermissionsSettings } from './settings/PermissionsSettings';
import { PrivacySettings } from './settings/PrivacySettings';
import { ResearchSettings } from './settings/ResearchSettings';
import { RoutingSettings } from './settings/RoutingSettings';
import { SkillsSettings } from './settings/SkillsSettings';

const SETTINGS_SECTIONS = [
  'language',
  'venues',
  'ranking',
  'budget',
  'research',
  'routing',
  'providers',
  'apis',
  'literature',
  'compute',
  'privacy',
  'permissions',
  'skills',
  'updates',
  'app',
] as const;

type SettingsSectionId = (typeof SETTINGS_SECTIONS)[number];

/** Tracks which settings section is nearest the top of the viewport for the sticky index. */
function useActiveSettingsSection(): [SettingsSectionId, (id: SettingsSectionId) => void] {
  const [active, setActive] = useState<SettingsSectionId>('language');
  useEffect(() => {
    if (typeof IntersectionObserver === 'undefined') return;
    const nodes = SETTINGS_SECTIONS.map((id) => document.getElementById(`settings-${id}`)).filter((el): el is HTMLElement => el !== null);
    if (nodes.length === 0) return;
    const visible = new Set<string>();
    const observer = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          if (entry.isIntersecting) visible.add(entry.target.id);
          else visible.delete(entry.target.id);
        }
        const first = SETTINGS_SECTIONS.find((id) => visible.has(`settings-${id}`));
        if (first) setActive(first);
      },
      { rootMargin: '-10% 0px -70% 0px' },
    );
    for (const node of nodes) observer.observe(node);
    return () => observer.disconnect();
  }, []);
  return [active, setActive];
}

export function SettingsPage() {
  const { ws = '' } = useParams();
  const { t } = useT();
  usePageTitle(t('web.settings.title'), ws);
  const [active, setActive] = useActiveSettingsSection();
  return (
    <>
      <PageHeader title={t('web.settings.title')} subtitle={t('web.settings.subtitle')} />
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-[13.5rem_minmax(0,1fr)] lg:items-start">
        <nav
          aria-label={t('web.settings.sections')}
          className="card p-3 lg:sticky lg:top-4 lg:max-h-[calc(100vh-2rem)] lg:overflow-y-auto"
        >
          <p className="label mb-2 hidden px-2.5 lg:block">{t('web.settings.sections')}</p>
          <ul className="flex flex-wrap gap-1.5 text-sm lg:flex-col lg:gap-0.5">
            {SETTINGS_SECTIONS.map((s) => {
              const current = active === s;
              return (
                <li key={s}>
                  <a
                    href={`#settings-${s}`}
                    aria-current={current ? 'location' : undefined}
                    onClick={() => setActive(s)}
                    className={`inline-block rounded-full border px-3 py-1 no-underline transition-colors hover:no-underline lg:block lg:rounded-md lg:border-0 lg:border-l-2 lg:px-2.5 lg:py-1.5 ${
                      current
                        ? 'border-accent-300 bg-accent-50 font-medium text-accent-700 dark:border-accent-500/60 dark:bg-accent-700/20 dark:text-accent-100 lg:border-l-accent-500 dark:lg:border-l-accent-500'
                        : 'border-stone-200 text-stone-700 hover:bg-stone-100 dark:border-stone-700 dark:text-stone-300 dark:hover:bg-stone-800 lg:border-l-transparent dark:lg:border-l-transparent'
                    }`}
                  >
                    {t(`web.settings.${s}.title`)}
                  </a>
                </li>
              );
            })}
          </ul>
        </nav>
        <div className="grid min-w-0 grid-cols-1 gap-6">
          <LanguageSettings ws={ws} />
          <VenueTargetSettings ws={ws} />
          <RankingListSettings ws={ws} />
          <BudgetSettings ws={ws} />
          <ResearchSettings ws={ws} />
          <RoutingSettings ws={ws} />
          <ProviderSettings />
          <ApiSettings />
          <LiteratureSettings ws={ws} />
          <ComputeSettings ws={ws} />
          <PrivacySettings ws={ws} />
          <PermissionsSettings ws={ws} />
          <SkillsSettings ws={ws} />
          <UpdateSettings />
          <AppSettings />
        </div>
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
  const { readOnly, hint } = useReadOnly(ws);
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

  const saveLocale = (field: 'ui_locale' | 'agent_language' | 'paper_language', value: string) => {
    if (readOnly) return;
    patch.mutate(
      { locale: { [field]: value } as Partial<ProjectConfig['locale']> },
      {
        onSuccess: () => toast.push({ kind: 'success', message: tRef.current('web.settings.saved') }),
        onError: (err) => toast.push({ kind: 'error', message: errorText(err) }),
      },
    );
  };

  return (
    <Section id="settings-language" title={t('web.settings.language.title')}>
      <div className="grid gap-4 sm:grid-cols-3">
        <Field label={t('workspace.locale.ui')} htmlFor={uiId} hint={t('web.settings.language.ui_hint')}>
          {/* the saved workspace value (the header switch changes only this browser's language) */}
          <select
            id={uiId}
            className="input"
            value={savedUi ?? locale}
            disabled={readOnly}
            title={readOnly ? hint : undefined}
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
        <Field
          label={t('workspace.locale.agent')}
          htmlFor={agentId}
          hint={
            <>
              {t('web.settings.language.agent_hint')}
              <span className="mt-1 block">{t('web.settings.language.retrieval_hint')}</span>
            </>
          }
        >
          {config.isPending ? (
            <Loading />
          ) : (
            <select
              id={agentId}
              className="input"
              value={config.data?.locale.agent_language ?? 'en'}
              onChange={(e) => saveLocale('agent_language', e.target.value)}
              disabled={config.isError || readOnly}
              title={readOnly ? hint : undefined}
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
              disabled={config.isError || readOnly}
              title={readOnly ? hint : undefined}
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

/** Ranks from the user's imported lists for systems the profile itself has no rank in (`JCR Q1 · SJR Q1`). */
function importedRankText(profile: VenueProfile): string | null {
  const own = new Set(Object.keys(profile.systems ?? {}));
  const seen = new Set<string>();
  const parts: string[] = [];
  for (const r of profile.imported_ranks ?? []) {
    if (own.has(r.system) || seen.has(r.system)) continue;
    seen.add(r.system);
    parts.push(`${r.system.toUpperCase()} ${r.tier}`);
  }
  return parts.length > 0 ? parts.join(' · ') : null;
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
  const { readOnly, hint } = useReadOnly(ws);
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
  const targetInfo = new Map((venues.data.targets ?? []).map((x) => [x.id, x]));
  const profileOf = (id: string): VenueProfile | undefined => byId.get(resolved.get(id) ?? id) ?? byId.get(id);
  const nameOf = (id: string) => profileOf(id)?.name ?? id;
  const available = profiles.filter((p) => !targets.some((x) => x.id === p.id || resolved.get(x.id) === p.id));
  const groups = (['tier', 'venue'] as const)
    .map((kind) => [kind, available.filter((p) => p.kind === kind).sort((a, b) => a.name.localeCompare(b.name))] as const)
    .filter(([, list]) => list.length > 0);

  const save = (next: VenueTarget[], message: string) => {
    if (readOnly) return;
    patch.mutate(
      { venues: { targets: next } },
      {
        onSuccess: () => toast.push({ kind: 'success', message }),
        onError: (err) => toast.push({ kind: 'error', message: errorText(err) }),
      },
    );
  };
  const move = (index: number, delta: -1 | 1) => {
    const next = [...targets];
    const [item] = next.splice(index, 1);
    next.splice(index + delta, 0, item!);
    save(next, t('web.settings.saved'));
  };
  const add = (e: FormEvent) => {
    e.preventDefault();
    if (readOnly || !pick) return;
    save([...targets, { id: pick, priority }], t('web.settings.venues.added', { name: nameOf(pick) }));
    setPick('');
  };
  // evaluation basis (`[venues] systems`, canonical ids from GET …/venues)
  const basis = venues.data.systems ?? config.data.venues?.systems ?? [];
  const systems = venues.data.available_systems ?? [];
  const toggleSystem = (id: string, on: boolean) => {
    if (readOnly) return;
    patch.mutate(
      { venues: { systems: on ? [...basis.filter((x) => x !== id), id] : basis.filter((x) => x !== id) } },
      {
        onSuccess: () => toast.push({ kind: 'success', message: t('web.settings.saved') }),
        onError: (err) => toast.push({ kind: 'error', message: errorText(err) }),
      },
    );
  };

  return (
    <Section id="settings-venues" title={title}>
      <p className="muted mb-3 text-sm">{t('web.settings.venues.intro')}</p>
      {targets.length === 0 ? (
        <EmptyState>{t('web.settings.venues.empty')}</EmptyState>
      ) : (
        <div className="orange-scrollbar overflow-x-auto">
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
                const info = targetInfo.get(target.id);
                const stale = info?.stale_fields ?? profile?.stale_fields ?? [];
                const lowOnly = info?.low_confidence_only ?? profile?.low_confidence_only ?? false;
                const imported = profile ? importedRankText(profile) : null;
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
                            {imported && <span title={t('web.settings.venues.imported_title')}>{imported}</span>}
                          </>
                        ) : (
                          <Badge tone="warning">{t('web.settings.venues.unknown')}</Badge>
                        )}
                        {stale.length > 0 && (
                          <Badge tone="warning" title={t('web.settings.venues.stale_title', { fields: stale.join(', ') })}>
                            {label('venues.stale')}
                          </Badge>
                        )}
                        {lowOnly && <Badge title={label('venues.confidence.low_estimate')}>{t('web.settings.venues.low_estimate')}</Badge>}
                        {profile?.verified === false && (
                          <Badge tone="danger" title={label('venues.verified.no')}>
                            {t('web.settings.venues.modified')}
                          </Badge>
                        )}
                      </div>
                    </th>
                    <td>
                      <select
                        className="input"
                        aria-label={t('web.settings.venues.priority_aria', { name })}
                        value={target.priority}
                        disabled={patch.isPending || readOnly}
                        title={readOnly ? hint : undefined}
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
                        disabled={patch.isPending || i === 0 || readOnly}
                        title={readOnly ? hint : undefined}
                        onClick={() => move(i, -1)}
                      >
                        <span aria-hidden="true">↑</span>
                      </button>
                      <button
                        type="button"
                        className="btn btn-ghost btn-sm"
                        aria-label={t('web.settings.venues.down_aria', { name })}
                        disabled={patch.isPending || i === targets.length - 1 || readOnly}
                        title={readOnly ? hint : undefined}
                        onClick={() => move(i, 1)}
                      >
                        <span aria-hidden="true">↓</span>
                      </button>
                      <button
                        type="button"
                        className="btn btn-sm ml-1"
                        aria-label={t('web.settings.venues.remove_aria', { name })}
                        disabled={patch.isPending || readOnly}
                        title={readOnly ? hint : undefined}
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
        <div className="mb-3">
          <button type="submit" className="btn btn-primary" disabled={!pick || patch.isPending || readOnly} title={readOnly ? hint : undefined}>
            {t('web.settings.venues.add')}
          </button>
        </div>
      </form>

      <fieldset className="mb-4" data-testid="evaluation-basis">
        <legend className="label">{t('web.settings.basis.title')}</legend>
        <p className="muted mb-2 text-xs">{t('web.settings.basis.intro')}</p>
        <div className="flex flex-wrap gap-x-5 gap-y-2 text-sm">
          {systems.map((s) => (
            <label key={s.id} className="inline-flex items-center gap-2" data-testid={`basis-${s.id}`}>
              <input
                type="checkbox"
                checked={basis.includes(s.id)}
                // a system whose list was removed can only be taken out of the basis
                disabled={patch.isPending || readOnly || (!!s.missing && !basis.includes(s.id))}
                title={readOnly ? hint : undefined}
                onChange={(e) => toggleSystem(s.id, e.target.checked)}
              />
              <span>{s.label}</span>
              {s.missing ? (
                <Badge tone="warning" title={t('web.settings.basis.missing_title')}>
                  {t('web.settings.basis.missing')}
                </Badge>
              ) : (
                (s.custom || (s.imported ?? 0) > 0) && (
                  <span className="muted text-xs">
                    {[s.custom && t('web.settings.basis.custom'), (s.imported ?? 0) > 0 && t('web.settings.basis.imported', { count: s.imported })]
                      .filter(Boolean)
                      .join(' · ')}
                  </span>
                )
              )}
            </label>
          ))}
        </div>
      </fieldset>

      <Field label={t('web.settings.venues.threshold')} htmlFor={thresholdId}>
        <select
          id={thresholdId}
          className="input max-w-md"
          value={config.data.venues?.save_threshold ?? 'borderline'}
          disabled={patch.isPending || readOnly}
          title={readOnly ? hint : undefined}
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
      <label className="mt-3 flex items-start gap-2 text-sm" data-testid="assess-on-select">
        <input
          type="checkbox"
          className="mt-0.5"
          checked={config.data.venues?.assess_on_select ?? true}
          disabled={patch.isPending || readOnly}
          title={readOnly ? hint : undefined}
          onChange={(e) =>
            patch.mutate(
              { venues: { assess_on_select: e.target.checked } },
              {
                onSuccess: () => toast.push({ kind: 'success', message: t('web.settings.saved') }),
                onError: (err) => toast.push({ kind: 'error', message: errorText(err) }),
              },
            )
          }
        />
        <span>
          {t('web.settings.venues.assess_on_select')}
          <span className="muted block text-xs">{t('web.settings.venues.assess_on_select_hint')}</span>
        </span>
      </label>
    </Section>
  );
}

// -- ranking lists ----------------------------------------------------------------------------------

/** Largest CSV the server takes as an upload (`MAX_UPLOAD_BYTES` in routes/venues.py). */
const MAX_UPLOAD_MB = 11;
/** Largest PDF the server takes as the CCF list (`MAX_PDF_BYTES` in orange_core.venues.ccf). */
const MAX_PDF_MB = 10;
/** Row warnings shown after an import; the rest are summarised by the count of skipped rows. */
const MAX_WARNINGS = 15;

function fileToBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).replace(/^data:[^,]*,/, ''));
    reader.onerror = () => reject(reader.error ?? new Error('read failed'));
    reader.readAsDataURL(file);
  });
}

/** What an import or download wrote, with its warnings (the JCR edition warning stands apart). */
function RankResults({
  response,
  done,
}: {
  response: RankImportResponse | RankDownloadResponse;
  done: 'web.settings.ranking.import.done' | 'web.settings.ranking.download.done';
}) {
  const { t, tryT } = useT();
  const listLabel = (system: string) => response.items.find((i) => i.system === system)?.label ?? system;
  // the warning in the UI's own language: venues.import.<code> with the server's params, the
  // server-localized message only as the fallback
  const warningText = (w: RankImportWarning) => tryT(`venues.import.${w.code}`, w.params) ?? w.message;
  // one warning per finding, even when an import wrote several lists
  const seen = new Set<string>();
  const warnings = response.results
    .flatMap((r) => r.warnings)
    .filter((w) => {
      const key = `${w.code}\u0000${w.row ?? ''}\u0000${w.message}`;
      if (seen.has(key)) return false;
      seen.add(key);
      return true;
    });
  // warnings the user must see without expanding anything: the JCR data-year note, and the CCF
  // official list not used / kept (their text holds the two steps and a URL)
  const standout = new Set(['jcr_year_warning', 'ccf_official_unavailable', 'ccf_official_kept']);
  const notes = warnings.filter((w) => standout.has(w.code));
  const others = warnings.filter((w) => !standout.has(w.code));
  const report = 'report' in response ? response.report : undefined;
  // every attribution the written lists need (a CCF list mixes the official PDF and ccf-deadlines), once
  const written = response.items.filter((i) => response.results.some((r) => r.system === i.system && r.edition === i.edition));
  const attributions = [
    ...new Set(
      [
        'attribution_text' in response ? response.attribution_text : null,
        ...written.flatMap((i) => i.attribution_texts ?? []),
      ].filter((x): x is string => !!x),
    ),
  ];
  return (
    <div className="mt-3 text-sm" data-testid="ranking-result">
      {response.results.map((r) =>
        r.count === 0 && r.total > 0 ? null : ( // a kept list was not written again: only its warnings
          <p key={`${r.system}-${r.edition}`}>
            {t(done, { count: r.count, system: listLabel(r.system), edition: r.edition })}
            {(r.skipped ?? 0) > 0 && ` ${t('web.settings.ranking.import.skipped', { count: r.skipped })}`}
          </p>
        ),
      )}
      {report && (
        <p className="muted text-xs" data-testid="ccf-report">
          {t('web.settings.ranking.download.report', {
            official: report.official ? 'yes' : 'no',
            entries: Object.values(report.counts ?? {}).reduce((a, b) => a + b, 0),
            matched: report.matched,
            conflicts: report.tier_conflicts?.length ?? 0,
            unconfirmed: report.unconfirmed?.length ?? 0,
          })}
        </p>
      )}
      {notes.map((w, i) => (
        <p key={`${w.code}-${i}`} role="note" className={`mt-2 break-words rounded-md border px-3 py-2 text-xs ${TONE_CLASSES.warning}`}>
          {warningText(w)}
        </p>
      ))}
      {others.length > 0 && (
        <details className="mt-2 text-xs">
          <summary>
            {t('web.settings.ranking.import.warnings')} ({others.length})
          </summary>
          <ul className="muted mt-1 list-disc pl-5">
            {others.slice(0, MAX_WARNINGS).map((w, i) => (
              <li key={`${w.code}-${w.row ?? ''}-${i}`}>{warningText(w)}</li>
            ))}
            {others.length > MAX_WARNINGS && <li>…</li>}
          </ul>
        </details>
      )}
      {attributions.map((text, i) => (
        <p key={i} className="muted mt-1 text-xs" data-testid="ranking-attribution">
          {text}
        </p>
      ))}
    </div>
  );
}

/**
 * Ranking lists in `~/.orange/venues/imports` (plan D9): the lists the user imported (JCR / CAS / SJR
 * exports, a university list) or downloaded (CCF, DOAJ). App-level, shared by every project; an upload
 * or a download is recorded in this workspace. Downloads are explicit and name the hosts they contact.
 */
function RankingListSettings({ ws }: { ws: WorkspaceId }) {
  const { t, label, formatDate } = useT();
  const lists = useRankLists();
  const remove = useRemoveRankList(ws);
  const toast = useToast();
  const errorText = useErrorText();
  const [confirm, setConfirm] = useState<RankList | null>(null);
  const nameOf = (l: RankList) => `${l.label} (${l.edition})`;

  const doRemove = () => {
    if (!confirm) return;
    const name = nameOf(confirm);
    remove.mutate(confirm.key, {
      onSuccess: () => toast.push({ kind: 'success', message: t('web.settings.ranking.removed', { name }) }),
      onError: (err) => toast.push({ kind: 'error', message: errorText(err) }),
      onSettled: () => setConfirm(null),
    });
  };

  return (
    <Section id="settings-ranking" title={t('web.settings.ranking.title')}>
      <p className="muted mb-3 text-sm">{t('web.settings.ranking.intro')}</p>
      {lists.isPending ? (
        <Loading />
      ) : lists.isError ? (
        <ErrorState error={lists.error} onRetry={() => void lists.refetch()} />
      ) : lists.data.items.length === 0 ? (
        <EmptyState>{t('web.settings.ranking.empty')}</EmptyState>
      ) : (
        <div className="orange-scrollbar overflow-x-auto">
          <table className="data-table min-w-[640px]" data-testid="rank-lists">
            <thead>
              <tr>
                <th scope="col">{t('web.settings.ranking.col.system')}</th>
                <th scope="col">{t('web.settings.ranking.col.edition')}</th>
                <th scope="col">{t('web.settings.ranking.col.count')}</th>
                <th scope="col">{t('web.settings.ranking.col.retrieved')}</th>
                <th scope="col">{t('web.settings.ranking.col.licence')}</th>
                <th scope="col">
                  <span className="sr-only">{t('web.settings.ranking.col.actions')}</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {lists.data.items.map((l) => (
                <tr key={l.key} data-testid={`rank-list-${l.key}`}>
                  <th scope="row" className="font-medium">
                    {l.label}
                    {l.custom && <span className="muted ml-2 text-xs font-normal">{t('web.settings.basis.custom')}</span>}
                  </th>
                  <td>{l.edition}</td>
                  <td className="tabular-nums">
                    {l.count}
                    {(l.unconfirmed ?? 0) > 0 && (
                      <span className="muted block text-xs">{label('venues.data.unconfirmed', { count: l.unconfirmed ?? 0 })}</span>
                    )}
                  </td>
                  <td className="whitespace-nowrap">{l.retrieved_at ? formatDate(l.retrieved_at, { year: 'numeric', month: 'short', day: 'numeric' }) : '—'}</td>
                  <td className="text-xs">
                    {l.licenses.length > 0 ? l.licenses.join(', ') : '—'}
                    {(l.attribution_texts ?? []).map((text, i) =>
                      text ? (
                        <span key={i} className="muted block" data-testid="rank-list-attribution">
                          {text}
                        </span>
                      ) : null,
                    )}
                  </td>
                  <td className="text-right">
                    <button
                      type="button"
                      className="btn btn-sm"
                      aria-label={t('web.settings.ranking.remove_aria', { name: nameOf(l) })}
                      disabled={remove.isPending}
                      onClick={() => setConfirm(l)}
                    >
                      {t('web.settings.ranking.remove')}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <RankImportForm ws={ws} />
      <RankDownloads ws={ws} hosts={lists.data?.downloads} officialPage={lists.data?.official_pages?.ccf} />
      <Dialog
        open={confirm !== null}
        onClose={() => setConfirm(null)}
        title={t('web.settings.ranking.remove_title')}
        footer={
          <>
            <button type="button" className="btn" onClick={() => setConfirm(null)}>
              {t('common.cancel')}
            </button>
            <button type="button" className="btn btn-primary" disabled={remove.isPending} onClick={doRemove}>
              {t('web.settings.ranking.remove')}
            </button>
          </>
        }
      >
        <p className="text-sm">{confirm ? t('web.settings.ranking.remove_confirm', { name: nameOf(confirm) }) : null}</p>
      </Dialog>
    </Section>
  );
}

/** Upload a CSV list (base64 in JSON); the server parses it and keeps it in `~/.orange/venues/imports`. */
function RankImportForm({ ws }: { ws: WorkspaceId }) {
  const { t } = useT();
  const venues = useVenues(ws);
  const importList = useImportRankList(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const errorText = useErrorText();
  const fileId = useId();
  const systemId = useId();
  const editionId = useId();
  const tierId = useId();
  const licenseId = useId();
  const fileRef = useRef<HTMLInputElement>(null);
  const [file, setFile] = useState<File | null>(null);
  const [system, setSystem] = useState('');
  const [edition, setEdition] = useState('');
  const [tier, setTier] = useState('');
  const [license, setLicense] = useState('');
  const [problem, setProblem] = useState<string | null>(null);
  const systems = venues.data?.available_systems ?? [];

  const importError = (err: unknown): string => {
    if (isApiError(err) && err.code === 'venues.import_failed') {
      if (err.details.hint === 'edition') return t('web.settings.ranking.import.need_edition');
      if (err.details.hint_system) return t('web.settings.ranking.import.need_system');
      if (err.details.hint_tier) return t('web.settings.ranking.import.need_tier');
    }
    return errorText(err);
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setProblem(null);
    if (readOnly || !file) return;
    if (file.size > MAX_UPLOAD_MB * 1024 * 1024) {
      setProblem(t('web.settings.ranking.import.too_big', { size: MAX_UPLOAD_MB }));
      return;
    }
    let content: string;
    try {
      content = await fileToBase64(file);
    } catch (err) {
      setProblem(errorText(err));
      return;
    }
    importList.mutate(
      {
        content_base64: content,
        filename: file.name,
        system: system || undefined,
        edition: edition.trim() || undefined,
        tier: tier.trim() || undefined,
        license: license.trim() || undefined,
      },
      {
        onSuccess: () => {
          setFile(null);
          if (fileRef.current) fileRef.current.value = '';
        },
      },
    );
  };

  return (
    <form onSubmit={(e) => void submit(e)} className="mt-6 border-t border-stone-200/80 pt-4 dark:border-stone-800" aria-label={t('web.settings.ranking.import.title')} data-testid="rank-import">
      <h3 className="mb-1 font-sans text-sm font-semibold">{t('web.settings.ranking.import.title')}</h3>
      <p className="muted mb-3 text-xs">{t('web.settings.ranking.import.hint')}</p>
      <div className="grid items-start gap-x-3 sm:grid-cols-2 xl:grid-cols-3">
        <Field label={t('web.settings.ranking.import.file')} htmlFor={fileId}>
          <input
            id={fileId}
            ref={fileRef}
            type="file"
            accept=".csv,.tsv,.txt,text/csv"
            className="input"
            onChange={(e) => setFile(e.target.files?.[0] ?? null)}
          />
        </Field>
        <Field label={t('web.settings.ranking.import.system')} htmlFor={systemId}>
          <select id={systemId} className="input" value={system} onChange={(e) => setSystem(e.target.value)}>
            <option value="">{t('web.settings.ranking.import.system_from_file')}</option>
            {systems.map((s) => (
              <option key={s.id} value={s.id}>
                {s.label}
              </option>
            ))}
          </select>
        </Field>
        <Field label={t('web.settings.ranking.import.edition')} hint={t('web.settings.ranking.import.edition_hint')} htmlFor={editionId}>
          <input id={editionId} className="input" value={edition} onChange={(e) => setEdition(e.target.value)} />
        </Field>
        <Field label={t('web.settings.ranking.import.tier')} hint={t('web.settings.ranking.import.tier_hint')} htmlFor={tierId}>
          <input id={tierId} className="input" value={tier} onChange={(e) => setTier(e.target.value)} />
        </Field>
        <Field label={t('web.settings.ranking.import.license')} htmlFor={licenseId}>
          <input id={licenseId} className="input" value={license} onChange={(e) => setLicense(e.target.value)} />
        </Field>
      </div>
      <div className="mb-2">
        <button type="submit" className="btn btn-primary" disabled={!file || importList.isPending || readOnly} title={readOnly ? hint : undefined}>
          {t('web.settings.ranking.import.submit')}
        </button>
      </div>
      <p className="muted text-xs">{t('web.settings.ranking.import.licence_note')}</p>
      {(problem || importList.isError) && (
        <p role="alert" className="mt-2 text-sm text-red-700 dark:text-red-300">
          {problem ?? importError(importList.error)}
        </p>
      )}
      <div aria-live="polite">{importList.isSuccess && !problem && <RankResults response={importList.data} done="web.settings.ranking.import.done" />}</div>
    </form>
  );
}

/**
 * Explicit downloads of the open lists (never automatic); each button names the hosts it contacts, as the
 * server lists them (`GET /venues/imports` → `downloads`). Until they are known, nothing can be downloaded.
 * Under the CCF button: import the official list from a PDF the user saved from the CCF site (the site
 * often refuses automatic downloads); the PDF is read on this machine and works without network.
 */
function RankDownloads({
  ws,
  hosts,
  officialPage,
}: {
  ws: WorkspaceId;
  hosts?: Partial<Record<'ccf' | 'doaj', string[]>>;
  officialPage?: string;
}) {
  const { t } = useT();
  const download = useDownloadRankList(ws);
  const importFile = useImportCcfFile(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const errorText = useErrorText();
  const fileRef = useRef<HTMLInputElement>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const sources = [
    { id: 'ccf', button: 'web.settings.ranking.download.ccf', hosts: 'web.settings.ranking.download.ccf_hosts' },
    { id: 'doaj', button: 'web.settings.ranking.download.doaj', hosts: 'web.settings.ranking.download.doaj_hosts' },
  ] as const;
  const running = download.isPending ? download.variables : null;
  const busy = download.isPending || importFile.isPending;

  // one result area: starting one of the two clears the other's result and the problem text
  const startDownload = (which: 'ccf' | 'doaj') => {
    setProblem(null);
    importFile.reset();
    download.mutate(which);
  };

  const onFile = async (file: File | null) => {
    if (!file || readOnly) return;
    setProblem(null);
    download.reset();
    if (file.size > MAX_PDF_MB * 1024 * 1024) {
      setProblem(t('web.settings.ranking.download.ccf_file_too_big', { size: MAX_PDF_MB }));
      return;
    }
    let content: string;
    try {
      content = await fileToBase64(file);
    } catch (err) {
      setProblem(errorText(err));
      return;
    }
    importFile.mutate(content);
  };

  return (
    <div className="mt-6 border-t border-stone-200/80 pt-4 dark:border-stone-800" data-testid="rank-downloads">
      <h3 className="mb-2 font-sans text-sm font-semibold">{t('web.settings.ranking.download.title')}</h3>
      <div className="grid gap-3 sm:grid-cols-2">
        {sources.map((s) => {
          const named = hosts?.[s.id] ?? [];
          return (
            <div key={s.id}>
              <button type="button" className="btn" disabled={busy || named.length === 0 || readOnly} title={readOnly ? hint : undefined} onClick={() => startDownload(s.id)}>
                {running === s.id ? t('web.settings.ranking.download.running') : t(s.button)}
              </button>
              {named.length > 0 && <p className="muted mt-1 text-xs">{t(s.hosts, { hosts: named.join(', ') })}</p>}
              {s.id === 'ccf' && (
                <div className="mt-2">
                  <button
                    type="button"
                    className="btn"
                    disabled={busy || readOnly}
                    title={readOnly ? hint : undefined}
                    onClick={() => fileRef.current?.click()}
                  >
                    {importFile.isPending
                      ? t('web.settings.ranking.download.ccf_file_running')
                      : t('web.settings.ranking.download.ccf_file')}
                  </button>
                  <input
                    ref={fileRef}
                    type="file"
                    accept=".pdf,application/pdf"
                    className="sr-only"
                    tabIndex={-1}
                    aria-hidden="true"
                    data-testid="ccf-file"
                    onChange={(e) => {
                      const file = e.target.files?.[0] ?? null;
                      e.target.value = ''; // the same file can be chosen again
                      void onFile(file);
                    }}
                  />
                  <p className="muted mt-1 text-xs">{t('web.settings.ranking.download.ccf_file_hint')}</p>
                  {named.filter((h) => h !== 'www.ccf.org.cn').length > 0 && (
                    <p className="muted mt-1 text-xs">
                      {t('web.settings.ranking.download.ccf_file_hosts', {
                        hosts: named.filter((h) => h !== 'www.ccf.org.cn').join(', '),
                      })}
                    </p>
                  )}
                  {officialPage?.startsWith('https://') && (
                    <a href={officialPage} target="_blank" rel="noopener noreferrer" className="text-xs underline">
                      {t('web.settings.ranking.download.ccf_open_page')}
                    </a>
                  )}
                </div>
              )}
            </div>
          );
        })}
      </div>
      {(problem || download.isError || importFile.isError) && (
        <p role="alert" className="mt-2 text-sm text-red-700 dark:text-red-300">
          {problem ?? errorText(download.isError ? download.error : importFile.error)}
        </p>
      )}
      <div aria-live="polite">
        {download.isSuccess && <RankResults response={download.data} done="web.settings.ranking.download.done" />}
        {importFile.isSuccess && <RankResults response={importFile.data} done="web.settings.ranking.download.done" />}
      </div>
    </div>
  );
}

// -- budget -----------------------------------------------------------------------------------------

type BudgetForm = Record<'project_limit' | 'explore_window' | 'per_point_verify' | 'verify_cost_target' | 'contract_approval_over', string> & {
  currency: 'CNY' | 'USD';
};

function BudgetSettings({ ws }: { ws: WorkspaceId }) {
  const { t, formatMoney } = useT();
  const config = useConfig(ws);
  const budget = useBudget(ws);
  const patch = usePatchConfig(ws);
  const { readOnly, hint } = useReadOnly(ws);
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
        verify_cost_target: String(b.verify_cost_target ?? 5),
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
    if (readOnly) return;
    patch.mutate(
      {
        budget: {
          currency: form.currency,
          project_limit: form.project_limit.trim() === '' ? null : Number(form.project_limit),
          explore_window: Number(form.explore_window),
          per_point_verify: Number(form.per_point_verify),
          verify_cost_target: Number(form.verify_cost_target),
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
              <option value="CNY">{t('web.settings.budget.currency.cny')}</option>
              <option value="USD">{t('web.settings.budget.currency.usd')}</option>
            </select>
          </Field>
          {num('project_limit', t('web.settings.budget.project_limit_hint'))}
          {num('explore_window')}
          {num('per_point_verify')}
          {num('verify_cost_target', t('web.settings.budget.verify_cost_target_hint'))}
          {num('contract_approval_over')}
        </div>
        <button type="submit" className="btn btn-primary" disabled={patch.isPending || readOnly} title={readOnly ? hint : undefined}>
          {t('common.save')}
        </button>
      </form>
      <CostBaseline ws={ws} />
    </Section>
  );
}

/**
 * Cost baseline (`GET …/budget/report`, `orange budget report`): P50 / P90 per point, per point
 * including its share of the exploration, and per verification, plus the check of the median
 * verification cost against `[budget] verify_cost_target`.
 */
function CostBaseline({ ws }: { ws: WorkspaceId }) {
  const { t, label, formatMoney, formatNumber } = useT();
  const report = useBudgetReport(ws);
  if (report.isPending) return <Loading />;
  if (report.isError) return <ErrorState error={report.error} onRetry={() => void report.refetch()} />;
  const r = report.data;
  const money = (v: number | null | undefined) => (v === null || v === undefined ? '—' : formatMoney(v, r.currency));
  const count = (v: number | null | undefined) => (v === null || v === undefined ? '—' : formatNumber(v, { maximumFractionDigits: 1 }));
  const target = r.target;
  const tone = target.status === 'pass' ? 'success' : target.status === 'fail' ? 'danger' : 'neutral';
  const groups = ['per_point', 'per_point_all_in', 'per_verification'] as const;
  return (
    <div className="mt-6 border-t border-stone-200/80 pt-4 dark:border-stone-800" data-testid="cost-baseline">
      <h3 className="mb-2 font-sans text-sm font-semibold">{t('web.settings.budget.baseline.title')}</h3>
      <p className={`mb-3 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES[tone]}`} data-testid="cost-target">
        {t(`web.settings.budget.baseline.target_${target.status}`, {
          p50: money(target.p50),
          target: money(target.target),
          count: target.verifications,
        })}
      </p>
      <div className="orange-scrollbar overflow-x-auto">
        <table className="data-table tabular-nums">
          <caption className="sr-only">{t('web.settings.budget.baseline.title')}</caption>
          <thead>
            <tr>
              <th scope="col">{t('web.settings.budget.baseline.col.per')}</th>
              <th scope="col" className="text-right">{t('web.settings.budget.baseline.col.count')}</th>
              <th scope="col" className="text-right">{t('web.settings.budget.baseline.col.cost', { q: 'P50' })}</th>
              <th scope="col" className="text-right">{t('web.settings.budget.baseline.col.cost', { q: 'P90' })}</th>
              <th scope="col" className="text-right">{t('web.settings.budget.baseline.col.tokens', { q: 'P50' })}</th>
              <th scope="col" className="text-right">{t('web.settings.budget.baseline.col.literature', { q: 'P50' })}</th>
            </tr>
          </thead>
          <tbody>
            {groups.map((g) => {
              const m = r[g];
              return (
                <tr key={g}>
                  <th scope="row" className="font-normal">{t(`web.settings.budget.baseline.group.${g}`)}</th>
                  <td className="text-right">{m.units}</td>
                  <td className="text-right">{money(m.cost.p50)}</td>
                  <td className="text-right">{money(m.cost.p90)}</td>
                  <td className="text-right">{count(m.tokens.p50)}</td>
                  <td className="text-right">{count(m.literature.p50)}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {r.sources.length > 0 && (
        <p className="muted mt-2 text-xs">
          {t('web.settings.budget.baseline.sources', {
            list: r.sources
              .map((src) => `${label(`literature.source.${src}`)} ${r.totals.literature[src] ?? 0}`)
              .join(' · '),
          })}
        </p>
      )}
      {r.notes.map((note) => (
        <p key={note} className="muted mt-1 text-xs">
          {label(`budget.report.note.${note}`)}
        </p>
      ))}
      <p className="muted mt-2 text-xs">{t('web.settings.budget.baseline.hint')}</p>
    </div>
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
              {providers.data.map((p) => (
                <tr key={p.id}>
                  <th scope="row" className="font-medium">
                    {p.label}
                    <div className="muted font-mono text-xs font-normal">{p.base_url ?? p.id}</div>
                  </th>
                  <td className="text-xs">{label(`models.kind.${p.kind}`)}</td>
                  <td className="text-xs">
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
                          disabled={test.isPending && test.variables === p.id}
                          aria-label={t('web.settings.test.aria', { name: p.label })}
                        >
                          {t('web.settings.test.button')}
                        </button>
                        {selfHostedAction(p) && <SelfHostedToggle provider={p} action={selfHostedAction(p)!} />}
                        {p.configured && p.locality === 'remote' && <ZdrToggle provider={p} />}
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
 * Data-flow column: where prompts go. A server on the network counts as the user's own only when they
 * marked it so (`self_hosted`) for its current address; only then does a "local models only" project
 * accept it. A flag that does not count (`self_hosted_issue`) is explained below the place.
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
      {p.self_hosted_issue && <div className="mt-0.5 text-amber-700 dark:text-amber-300">{label(`models.self_hosted_issue.${p.self_hosted_issue}`)}</div>}
    </>
  );
}

/**
 * The vendor's data-retention statement (with its source and date) and whether a "zero-data-retention
 * providers only" project accepts the provider. A local runtime's statement is derived from running
 * locally, not from a vendor page, and is shown only while the provider stays local.
 */
function ProviderDataPolicyNote({ provider: p }: { provider: ProviderInfo }) {
  const { t, label } = useT();
  const policy = p.data_policy;
  const source = safeHttpUrl(policy?.source_url);
  return (
    <div className="muted mt-0.5" data-testid={`data-policy-${p.id}`}>
      {policy && policy.basis === 'local_inference' && p.local ? (
        <span className="block">{label('models.data_policy.local_inference')}</span>
      ) : policy ? (
        <>
          <span className="block">{label(`models.training_use.${policy.training_use}`)}</span>
          {policy.retention && <span className="block">{t('models.data_policy.retention_stated')}</span>}
          {source && (
            <a className="block underline" href={source} target="_blank" rel="noreferrer">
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

/** "My account with this provider has a zero-data-retention agreement" — the user's statement; Orange cannot verify it. */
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

/**
 * What the self-hosted button does for a provider, from the server's rule (`can_self_host`): turn the
 * flag off while it counts, turn it on (or confirm it again for a changed address) when it may be set,
 * and offer to clear a flag that can never count (a vendor address, public plain http).
 */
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

const EMPTY_PROVIDER = {
  id: '',
  label: '',
  kind: 'openai-compatible' as ProviderKind,
  base_url: '',
  region: 'intl' as 'cn' | 'intl',
  api_key: '',
  self_hosted: false,
};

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
          self_hosted: form.self_hosted || undefined,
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
        <div className="mb-3">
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

/** APIs the server lists only once configured (proper names are not translated). */
const EXTRA_APIS: ApiInfo[] = [
  { id: 'zotero', kind: 'zotero', label: 'Zotero', configured: false, key_present: false, enabled: true, accepts_key: true, accepts_mailto: false },
];

const API_GROUPS = ['source', 'helper', 'other'] as const;

/** Literature services (search sources and identifier helpers) and other APIs, each with today's usage,
 * its rate-limit / back-off status, an on/off switch and a test button (`GET /apis`, refreshed every 30 s). */
function ApiSettings() {
  const { t } = useT();
  const apis = useApis();
  const rows = [...(apis.data ?? [])];
  for (const extra of EXTRA_APIS) if (!rows.some((a) => a.kind === extra.kind || a.id === extra.id)) rows.push(extra);

  return (
    <Section id="settings-apis" title={t('web.settings.apis.title')}>
      <p className="muted mb-3 text-sm">{t('web.settings.apis.intro')}</p>
      {apis.isPending ? (
        <Loading />
      ) : apis.isError ? (
        <ErrorState error={apis.error} onRetry={() => void apis.refetch()} />
      ) : (
        API_GROUPS.map((group) => {
          const items = rows.filter((a) => (a.role ?? 'other') === group);
          if (items.length === 0) return null;
          return (
            <div key={group} className="mb-4 last:mb-0" data-testid={`api-group-${group}`}>
              <h3 className="mb-1 font-sans text-sm font-semibold">{t(`web.settings.apis.group.${group}`)}</h3>
              <ul className="divide-y divide-stone-100 dark:divide-stone-800">
                {items.map((a) => (
                  <li key={a.id} className="py-3" data-testid={`api-${a.id}`}>
                    <ApiRow api={a} />
                  </li>
                ))}
              </ul>
            </div>
          );
        })
      )}
    </Section>
  );
}

const STATUS_TONES: Record<ApiRateState, Tone> = {
  ok: 'success',
  idle: 'neutral',
  off: 'neutral',
  backing_off: 'warning',
  rate_limited: 'warning',
  exhausted: 'danger',
  auth_failed: 'danger',
  blocked: 'danger',
  unavailable: 'danger',
};

/** Status badge plus today's requests, OpenAlex credits, Orange's pacing and the service's own window. */
function ApiStatusLine({ api, status }: { api: ApiInfo; status: ApiRateStatus }) {
  const { t, label, tryT, formatDate, formatNumber } = useT();
  const seconds = Math.max(1, Math.round(status.retry_after_s ?? 0));
  const hint = tryT(`literature.api_status.hint.${status.state}`, { until: status.until ? formatDate(status.until) : '—' });
  const credits = api.credits;
  const facts: string[] = [];
  facts.push(
    typeof api.daily_limit === 'number'
      ? t('web.settings.apis.usage', { used: formatNumber(status.requests_today), limit: formatNumber(api.daily_limit) })
      : label('literature.api_status.requests_today', { count: status.requests_today }),
  );
  if (credits && typeof credits.limit === 'number' && typeof credits.remaining === 'number')
    facts.push(t('web.settings.apis.credits', { remaining: formatNumber(credits.remaining), limit: formatNumber(credits.limit) }));
  if (typeof status.interval_s === 'number' && status.interval_s > 0) facts.push(label('literature.api_status.pacing', { seconds: formatNumber(status.interval_s) }));
  if (typeof status.remaining === 'number' && typeof status.limit === 'number')
    facts.push(label('literature.api_status.window', { remaining: formatNumber(status.remaining), limit: formatNumber(status.limit) }));
  return (
    <div className="mt-1 text-xs">
      <div className="flex flex-wrap items-center gap-2">
        <Badge tone={STATUS_TONES[status.state] ?? 'neutral'} title={hint ?? undefined}>
          {label(`literature.api_status.${status.state}`, { seconds })}
        </Badge>
        <span className="muted">{facts.join(' · ')}</span>
      </div>
      {hint && <p className="muted mt-1">{hint}</p>}
    </div>
  );
}

function ApiRow({ api }: { api: ApiInfo }) {
  const { t, label } = useT();
  const save = useSaveApi();
  const test = useTestApi();
  const toast = useToast();
  const errorText = useErrorText();
  const [editing, setEditing] = useState(false);
  const [key, setKey] = useState('');
  const [mailto, setMailto] = useState(api.mailto ?? '');
  const [result, setResult] = useState<ConnectionTestResult>();
  const name = api.label ?? api.id;
  const takesKey = api.accepts_key ?? true;
  const takesMailto = api.accepts_mailto ?? false;
  const isLiterature = Boolean(api.role);

  const submit = (e: FormEvent) => {
    e.preventDefault();
    const secret = new OneTimeSecret(key);
    setKey('');
    save.mutate(
      {
        body: { id: api.id, kind: api.kind, mailto: takesMailto ? mailto.trim() || undefined : undefined },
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
  const setEnabled = (enabled: boolean) =>
    save.mutate(
      { body: { id: api.id, kind: api.kind, enabled } },
      {
        onSuccess: () => toast.push({ kind: 'success', message: t(enabled ? 'web.settings.apis.turned_on' : 'web.settings.apis.turned_off', { name }) }),
        onError: (err) => toast.push({ kind: 'error', message: errorText(err) }),
      },
    );

  return (
    <div>
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-medium">{name}</span>
        {(takesKey || takesMailto) &&
          (api.configured ? <Badge tone="success">{t('web.settings.apis.configured')}</Badge> : <Badge>{t('web.settings.apis.not_configured')}</Badge>)}
        {takesKey && api.key_present && <Badge tone="success">{label('models.status.key_present')}</Badge>}
        {api.mailto_required && !(api.mailto_effective ?? api.mailto) && <Badge tone="warning">{t('web.settings.apis.needs_mailto')}</Badge>}
        {api.mailto && <span className="muted font-mono text-xs">{api.mailto}</span>}
        {!api.mailto && api.mailto_effective && (
          <span className="muted text-xs">{t('web.settings.apis.mailto_shared', { mailto: api.mailto_effective })}</span>
        )}
        {!api.rate_limit && typeof api.usage_today === 'number' && (
          <span className="muted text-xs">{t('web.settings.apis.usage', { used: api.usage_today, limit: api.daily_limit ?? '∞' })}</span>
        )}
        <span className="ml-auto flex items-center gap-2">
          <TestResult result={result} />
          {isLiterature && (
            <label className="flex items-center gap-1 text-sm whitespace-nowrap">
              <input
                type="checkbox"
                checked={api.enabled}
                disabled={save.isPending}
                onChange={(e) => setEnabled(e.target.checked)}
                aria-label={t('web.settings.apis.enable_aria', { name })}
              />
              {t('web.settings.apis.enabled')}
            </label>
          )}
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
            aria-label={t('web.settings.test.aria', { name })}
          >
            {t('web.settings.test.button')}
          </button>
          {(takesKey || takesMailto) && (
            <button type="button" className="btn btn-sm" aria-expanded={editing} onClick={() => setEditing((v) => !v)} aria-label={t('web.settings.apis.configure_aria', { name })}>
              {t('web.settings.apis.configure')}
            </button>
          )}
        </span>
      </div>
      {api.rate_limit && <ApiStatusLine api={api} status={api.rate_limit} />}
      {api.terms && <p className="mt-1 max-w-prose text-xs text-amber-800 dark:text-amber-200">{label([`literature.api_status.${api.kind}_terms`, 'web.settings.apis.terms_fallback'])}</p>}
      {editing && (
        <form onSubmit={submit} className="mt-3 grid gap-x-3 sm:grid-cols-[1fr_1fr_auto] sm:items-start" autoComplete="off">
          {takesKey && (
            <Field label={t('web.settings.apis.key')} htmlFor={`api-key-${api.id}`} hint={t('web.settings.providers.api_key_hint')}>
              <input id={`api-key-${api.id}`} type="password" autoComplete="new-password" className="input font-mono" value={key} onChange={(e) => setKey(e.target.value)} />
            </Field>
          )}
          {takesMailto && (
            <Field label={t('web.settings.apis.mailto')} htmlFor={`api-mail-${api.id}`} hint={t('web.settings.apis.mailto_hint')}>
              <input id={`api-mail-${api.id}`} type="email" className="input" value={mailto} onChange={(e) => setMailto(e.target.value)} />
            </Field>
          )}
          <div className="mb-3 sm:mt-[1.375rem]">
            <button type="submit" className="btn btn-primary" disabled={save.isPending}>
              {t('common.save')}
            </button>
          </div>
        </form>
      )}
    </div>
  );
}

// -- literature sources (project) ---------------------------------------------------------------------

/** Search sources a project can query, in the default order (proper names are not translated). */
const SEARCH_SOURCES = ['openalex', 'crossref', 'arxiv', 'dblp', 'openreview', 'europepmc', 'semantic_scholar'] as const;
const EXTERNAL_SEARCH = ['off', 'keywords_only', 'full'] as const;

/** `[literature]` of orange.toml: which sources this project searches, what may leave the machine, the DOI check. */
function LiteratureSettings({ ws }: { ws: WorkspaceId }) {
  const { t, label } = useT();
  const config = useConfig(ws);
  const apis = useApis();
  const patch = usePatchConfig(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const toast = useToast();
  const errorText = useErrorText();
  const modeId = useId();
  const lit = config.data?.literature;
  if (config.isPending) return <Section id="settings-literature" title={t('web.settings.literature.title')}><Loading /></Section>;
  if (config.isError || !lit)
    return (
      <Section id="settings-literature" title={t('web.settings.literature.title')}>
        <ErrorState error={config.error} onRetry={() => void config.refetch()} />
      </Section>
    );
  const save = (body: Partial<NonNullable<ProjectConfig['literature']>>) => {
    if (readOnly) return;
    patch.mutate(
      { literature: body },
      {
        onSuccess: () => toast.push({ kind: 'success', message: t('web.settings.saved') }),
        onError: (err) => toast.push({ kind: 'error', message: errorText(err) }),
      },
    );
  };
  const sources = lit.sources ?? [];
  const toggle = (source: string, on: boolean) => save({ sources: on ? [...sources.filter((s) => s !== source), source] : sources.filter((s) => s !== source) });
  const info = (kind: string) => apis.data?.find((a) => a.kind === kind);
  const offApp = (kind: string) => info(kind)?.enabled === false;

  return (
    <Section id="settings-literature" title={t('web.settings.literature.title')}>
      <p className="muted mb-3 text-sm">{t('web.settings.literature.intro')}</p>
      <fieldset className="mb-4">
        <legend className="mb-1 text-sm font-semibold">{t('web.settings.literature.sources')}</legend>
        <ul className="grid gap-1 sm:grid-cols-2">
          {SEARCH_SOURCES.map((source) => (
            <li key={source}>
              <label className="flex items-start gap-2 text-sm">
                <input type="checkbox" className="mt-1" checked={sources.includes(source)} disabled={patch.isPending || readOnly} title={readOnly ? hint : undefined} onChange={(e) => toggle(source, e.target.checked)} />
                <span>
                  {info(source)?.label ?? label(`literature.source.${source}`)}
                  {source === 'semantic_scholar' && <span className="muted block text-xs">{t('web.settings.literature.non_commercial')}</span>}
                  {sources.includes(source) && offApp(source) && <span className="block text-xs text-amber-800 dark:text-amber-200">{t('web.settings.literature.off_app_wide')}</span>}
                </span>
              </label>
            </li>
          ))}
        </ul>
        {sources.length === 0 && <p className="mt-1 text-xs text-amber-800 dark:text-amber-200">{t('web.settings.literature.no_sources')}</p>}
      </fieldset>
      <div className="grid gap-x-4 sm:grid-cols-2">
        <Field label={t('web.settings.literature.external_search')} htmlFor={modeId} hint={label(`literature.privacy.mode.${lit.external_search}`)}>
          <select id={modeId} className="input" value={lit.external_search} disabled={patch.isPending || readOnly} title={readOnly ? hint : undefined} onChange={(e) => save({ external_search: e.target.value as (typeof EXTERNAL_SEARCH)[number] })}>
            {EXTERNAL_SEARCH.map((mode) => (
              <option key={mode} value={mode}>
                {t(`web.settings.literature.mode.${mode}`)}
              </option>
            ))}
          </select>
        </Field>
        <div className="grid min-w-0 grid-cols-1 gap-2 text-sm">
          <label className="flex min-w-0 items-start gap-2">
            <input type="checkbox" className="mt-1 shrink-0" checked={lit.doi_cross_check} disabled={patch.isPending || readOnly} title={readOnly ? hint : undefined} onChange={(e) => save({ doi_cross_check: e.target.checked })} />
            <span className="min-w-0 break-words">
              {t('web.settings.literature.doi_cross_check')}
              <span className="muted block text-xs">{t('web.settings.literature.doi_cross_check_hint')}</span>
            </span>
          </label>
          <label className="flex min-w-0 items-start gap-2">
            <input type="checkbox" className="mt-1 shrink-0" checked={lit.dblp_keyword_search} disabled={patch.isPending || readOnly} title={readOnly ? hint : undefined} onChange={(e) => save({ dblp_keyword_search: e.target.checked })} />
            <span className="min-w-0 break-words">
              {t('web.settings.literature.dblp_keyword_search')}
              <span className="muted block text-xs">{t('web.settings.literature.dblp_keyword_search_hint')}</span>
            </span>
          </label>
        </div>
      </div>
    </Section>
  );
}

// -- compute servers ---------------------------------------------------------------------------------

const EMPTY_BACKEND = { id: '', label: '', host: '', user: '', port: '', identity_file: '', jump_host: '', remote_workdir: '', notes: '' };

function backendTarget(b: ComputeBackend): string {
  const host = b.host ?? '';
  const withUser = b.user ? `${b.user}@${host}` : host;
  return b.port && b.port !== 22 ? `${withUser}:${b.port}` : withUser;
}

/** `errors.<code>` of a failed check, formatted with the report's details (hint text included). */
function useCheckText(): (r: ComputeCheckReport) => string {
  const { tryT } = useT();
  return (r) => {
    const values: Record<string, string | number> = {};
    for (const [k, v] of Object.entries(r.details ?? {})) if (typeof v === 'string' || typeof v === 'number') values[k] = v;
    return (r.code ? tryT(`errors.${r.code}`, values) : null) ?? r.message ?? r.code ?? '';
  };
}

function CheckResult({ report }: { report: ComputeCheckReport | undefined }) {
  const { t, label, formatNumber } = useT();
  const checkText = useCheckText();
  if (!report) return null;
  if (!report.ok) {
    return (
      <p role="status" className="mt-1 max-w-prose text-xs text-red-700 dark:text-red-300">
        {checkText(report)}
      </p>
    );
  }
  const gpus = report.gpus ?? [];
  const names = [...new Set(gpus.map((g) => g.name))];
  const gpuText = gpus.length === 0 ? t('web.settings.compute.no_gpu') : names.map((n) => `${gpus.filter((g) => g.name === n).length} × ${n}`).join(', ');
  return (
    <div role="status" className="mt-1 text-xs text-emerald-700 dark:text-emerald-300">
      <p>{t('web.settings.test.ok', { ms: report.latency_ms ?? 0 })}</p>
      <p className="muted">
        {t('web.settings.compute.facts', {
          os: [report.os, report.arch].filter(Boolean).join(' ') || '—',
          python: report.python ?? '—',
          cpus: report.cpus ?? '—',
          memory: typeof report.memory_gb === 'number' ? formatNumber(report.memory_gb) : '—',
          gpus: gpuText,
        })}
      </p>
      {(report.warnings ?? []).map((w) => (
        <p key={w} className="text-amber-700 dark:text-amber-300">
          {label(`compute.warning.${w}`)}
        </p>
      ))}
    </div>
  );
}

function ComputeSettings({ ws }: { ws: WorkspaceId }) {
  const { t, label } = useT();
  const backends = useComputeBackends(ws);
  const test = useTestComputeBackend();
  const remove = useRemoveComputeBackend();
  const toast = useToast();
  const errorText = useErrorText();
  const [results, setResults] = useState<Record<string, ComputeCheckReport>>({});
  const [adding, setAdding] = useState(false);

  const runTest = (id: string) =>
    test.mutate(id, {
      onSuccess: (r) => setResults((prev) => ({ ...prev, [id]: r })),
      onError: (err) => setResults((prev) => ({ ...prev, [id]: { backend_id: id, kind: '', ok: false, reachable: false, message: errorText(err) } })),
    });

  const items = backends.data?.items ?? [];
  return (
    <Section
      id="settings-compute"
      title={t('web.settings.compute.title')}
      actions={
        <button type="button" className="btn btn-sm btn-primary" onClick={() => setAdding(true)}>
          {t('web.settings.compute.add')}
        </button>
      }
    >
      <p className="muted mb-1 text-sm">{t('web.settings.compute.intro')}</p>
      <p className="muted mb-3 text-sm">{t('web.settings.compute.planned')}</p>
      {backends.isPending ? (
        <Loading />
      ) : backends.isError ? (
        <ErrorState error={backends.error} onRetry={() => void backends.refetch()} />
      ) : (
        <div className="orange-scrollbar overflow-x-auto">
          <table className="data-table min-w-[640px]">
            <thead>
              <tr>
                <th scope="col">{t('web.settings.compute.name')}</th>
                <th scope="col">{t('web.settings.compute.kind')}</th>
                <th scope="col">{t('web.settings.providers.test')}</th>
              </tr>
            </thead>
            <tbody>
              {items.map((b) => {
                const name = b.builtin ? label('compute.kind.local') : b.label || b.id;
                return (
                  <tr key={b.id}>
                    <th scope="row" className="font-medium">
                      <span className="flex flex-wrap items-center gap-1.5">
                        {name}
                        {b.is_default && <Badge tone="info">{t('web.settings.compute.default')}</Badge>}
                      </span>
                      <div className="muted font-mono text-xs font-normal">{b.builtin ? b.id : `${b.id} · ${backendTarget(b)}`}</div>
                      {b.jump_host && <div className="muted font-mono text-xs font-normal">{t('web.settings.compute.via', { jump: b.jump_host })}</div>}
                    </th>
                    <td className="text-xs">{label(`compute.kind.${b.kind}`)}</td>
                    <td>
                      <div className="flex flex-col items-start gap-1">
                        <div className="flex flex-wrap gap-1.5">
                          <button
                            type="button"
                            className="btn btn-sm"
                            onClick={() => runTest(b.id)}
                            disabled={test.isPending && test.variables === b.id}
                            aria-label={t('web.settings.test.aria', { name })}
                          >
                            {t('web.settings.test.button')}
                          </button>
                          {!b.builtin && (
                            <button
                              type="button"
                              className="btn btn-sm"
                              disabled={remove.isPending}
                              aria-label={t('web.settings.compute.remove_aria', { name })}
                              onClick={() => {
                                if (!window.confirm(t('web.settings.compute.remove_confirm', { name }))) return;
                                remove.mutate(b.id, {
                                  onSuccess: () => toast.push({ kind: 'success', message: t('web.settings.compute.removed', { name }) }),
                                  onError: (err) => toast.push({ kind: 'error', message: errorText(err) }),
                                });
                              }}
                            >
                              {t('web.settings.compute.remove')}
                            </button>
                          )}
                        </div>
                        <CheckResult report={results[b.id]} />
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      <AddBackendDialog open={adding} onClose={() => setAdding(false)} />
    </Section>
  );
}

/** PUT /compute/backends/{id} with `replace: false`. No password or key field exists on purpose. */
function AddBackendDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { t } = useT();
  const save = useSaveComputeBackend();
  const toast = useToast();
  const errorText = useErrorText();
  const [form, setForm] = useState(EMPTY_BACKEND);
  const set = (key: keyof typeof EMPTY_BACKEND) => (e: { target: { value: string } }) => setForm({ ...form, [key]: e.target.value });

  const close = () => {
    setForm(EMPTY_BACKEND);
    save.reset();
    onClose();
  };

  const submit = (e: FormEvent) => {
    e.preventDefault();
    const text = (v: string) => v.trim() || undefined;
    save.mutate(
      {
        id: form.id.trim(),
        body: {
          kind: 'ssh',
          host: form.host.trim(),
          user: text(form.user),
          port: form.port.trim() ? Number(form.port) : undefined,
          identity_file: text(form.identity_file),
          jump_host: text(form.jump_host),
          remote_workdir: text(form.remote_workdir),
          label: text(form.label),
          notes: text(form.notes),
          replace: false,
        },
      },
      {
        onSuccess: (b) => {
          toast.push({ kind: 'success', message: t('web.settings.compute.added', { name: b.label || b.id }) });
          close();
        },
      },
    );
  };

  return (
    <Dialog
      open={open}
      onClose={close}
      title={t('web.settings.compute.add_title')}
      footer={
        <>
          <button type="button" className="btn" onClick={close}>
            {t('common.cancel')}
          </button>
          <button type="submit" form="add-backend" className="btn btn-primary" disabled={save.isPending || !form.id.trim() || !form.host.trim()}>
            {t('web.settings.compute.add_submit')}
          </button>
        </>
      }
    >
      <form id="add-backend" onSubmit={submit} autoComplete="off">
        <p className="muted mb-3 text-sm">{t('web.settings.compute.auth_note')}</p>
        <div className="grid gap-x-3 sm:grid-cols-2">
          <Field label={t('web.settings.providers.id')} htmlFor="cb-id" hint={t('web.settings.compute.id_hint')}>
            <input id="cb-id" className="input font-mono" value={form.id} pattern="[a-z0-9][a-z0-9_-]*" onChange={set('id')} required />
          </Field>
          <Field label={t('web.settings.providers.label')} htmlFor="cb-label">
            <input id="cb-label" className="input" value={form.label} onChange={set('label')} />
          </Field>
          <Field label={t('web.settings.compute.host')} htmlFor="cb-host" hint={t('web.settings.compute.host_hint')}>
            <input id="cb-host" className="input font-mono" value={form.host} spellCheck={false} onChange={set('host')} required />
          </Field>
          <Field label={t('web.settings.compute.user')} htmlFor="cb-user">
            <input id="cb-user" className="input font-mono" value={form.user} spellCheck={false} onChange={set('user')} />
          </Field>
          <Field label={t('web.settings.compute.port')} htmlFor="cb-port">
            <input id="cb-port" type="number" min={1} max={65535} className="input font-mono" value={form.port} onChange={set('port')} placeholder="22" />
          </Field>
          <Field label={t('web.settings.compute.jump_host')} htmlFor="cb-jump" hint={t('web.settings.compute.jump_host_hint')}>
            <input id="cb-jump" className="input font-mono" value={form.jump_host} spellCheck={false} onChange={set('jump_host')} />
          </Field>
        </div>
        <Field label={t('web.settings.compute.identity_file')} htmlFor="cb-key" hint={t('web.settings.compute.identity_file_hint')}>
          <input id="cb-key" className="input font-mono" value={form.identity_file} spellCheck={false} placeholder="~/.ssh/id_ed25519" onChange={set('identity_file')} />
        </Field>
        <Field label={t('web.settings.compute.remote_workdir')} htmlFor="cb-workdir" hint={t('web.settings.compute.remote_workdir_hint')}>
          <input id="cb-workdir" className="input font-mono" value={form.remote_workdir} spellCheck={false} onChange={set('remote_workdir')} />
        </Field>
        <Field label={t('web.settings.compute.notes')} htmlFor="cb-notes">
          <input id="cb-notes" className="input" value={form.notes} onChange={set('notes')} />
        </Field>
        {save.isError && (
          <p role="alert" className="text-sm text-red-700 dark:text-red-300">
            {errorText(save.error)}
          </p>
        )}
      </form>
    </Dialog>
  );
}

// -- updates -----------------------------------------------------------------------------------------

type UpdateForm = { channel: UpdateChannel; auto_check: boolean; remind: boolean };

/**
 * New Orange versions (plan §5.16): the installed version, the release channel, whether the server may check
 * the release list by itself (off by default: no request until the user asks) and reminders, plus "Check
 * now". Orange never installs from here: the page shows the command (`orange self update`), which asks,
 * backs up, installs and migrates.
 */
function UpdateSettings() {
  const { t, formatDate } = useT();
  const updates = useUpdates();
  const check = useCheckUpdates();
  const patch = usePatchAppConfig();
  const toast = useToast();
  const errorText = useErrorText();
  const [form, setForm] = useState<UpdateForm | null>(null);
  const title = t('web.settings.updates.title');
  const info = updates.data;

  useEffect(() => {
    if (info && form === null) setForm({ channel: info.channel, auto_check: info.auto_check, remind: info.remind });
  }, [info, form]);

  if (updates.isPending) return <Section id="settings-updates" title={title}><Loading /></Section>;
  if (updates.isError || !info || !form)
    return (
      <Section id="settings-updates" title={title}>
        <ErrorState error={updates.error} onRetry={() => void updates.refetch()} />
      </Section>
    );

  const submit = (e: FormEvent) => {
    e.preventDefault();
    patch.mutate(
      { updates: form },
      {
        onSuccess: () => toast.push({ kind: 'success', message: t('web.settings.updates.saved') }),
        onError: (err) => toast.push({ kind: 'error', message: errorText(err) }),
      },
    );
  };
  const checkNow = () => check.mutate(undefined, { onError: (err) => toast.push({ kind: 'error', message: errorText(err) }) });
  const latest = info.latest;
  const host = info.feed_host ?? t('web.settings.updates.local_feed');

  return (
    <Section id="settings-updates" title={title}>
      <p className="muted mb-3 text-sm">{t('web.settings.updates.intro')}</p>
      <dl className="mb-4 grid gap-x-4 gap-y-1 text-sm sm:grid-cols-[max-content_1fr]" data-testid="update-status">
        <dt className="muted">{t('web.settings.updates.installed')}</dt>
        <dd className="font-mono">{info.current_version}</dd>
        <dt className="muted">{t('web.settings.updates.last_check')}</dt>
        <dd>{info.checked_at ? formatDate(info.checked_at) : t('web.settings.updates.never_checked')}</dd>
        {latest && (
          <>
            <dt className="muted">{t('web.settings.updates.latest')}</dt>
            <dd>
              <span className="font-mono">{latest.version}</span>
              {latest.prerelease && <Badge tone="warning">{t('web.settings.updates.channel.beta')}</Badge>}
              {latest.url && (
                <>
                  {' · '}
                  <a href={latest.url} target="_blank" rel="noopener noreferrer">
                    {t('web.updates.release_notes')}
                  </a>
                </>
              )}
            </dd>
          </>
        )}
      </dl>
      {info.update_available && latest ? (
        <div role="status" className={`mb-4 rounded-md border px-4 py-3 text-sm ${TONE_CLASSES.info}`}>
          <p>{t('web.settings.updates.available', { version: latest.version })}</p>
          <p className="mt-1">
            {t('web.updates.banner_how')}{' '}
            <code className="font-mono text-xs">{info.update_command}</code>
          </p>
        </div>
      ) : (
        info.checked_at &&
        !info.error && (
          <p role="status" className="mb-4 text-sm">
            {t('web.settings.updates.up_to_date')}
          </p>
        )
      )}
      {info.error && (
        <div role="alert" className={`mb-4 rounded-md border px-4 py-3 text-sm ${TONE_CLASSES.warning}`}>
          {info.error.code === 'updates.feed_not_found'
            ? t('web.settings.updates.no_release')
            : t('web.settings.updates.check_failed', { date: info.error.at ? formatDate(info.error.at) : '—' })}
        </div>
      )}
      <div className="mb-5 flex flex-wrap items-center gap-2">
        <button
          type="button"
          className="btn btn-sm"
          disabled={!info.can_check || check.isPending}
          aria-busy={check.isPending}
          onClick={checkNow}
        >
          {check.isPending ? t('web.settings.updates.checking') : t('web.settings.updates.check_now')}
        </button>
        <span className="muted text-xs">
          {info.can_check ? t('web.settings.updates.check_hint', { host }) : t('web.settings.updates.demo')}
        </span>
      </div>
      <form onSubmit={submit} data-testid="update-settings">
        <div className="grid gap-x-4 sm:grid-cols-3">
          <Field label={t('web.settings.updates.channel')} htmlFor="updates-channel" hint={t('web.settings.updates.channel_hint')}>
            <select
              id="updates-channel"
              className="input"
              value={form.channel}
              onChange={(e) => setForm({ ...form, channel: e.target.value as UpdateChannel })}
            >
              {(['stable', 'beta'] as const).map((c) => (
                <option key={c} value={c}>
                  {t(`web.settings.updates.channel.${c}`)}
                </option>
              ))}
            </select>
          </Field>
          <div className="space-y-2 sm:col-span-2 sm:pt-6">
            <label className="flex items-start gap-2 text-sm" htmlFor="updates-auto">
              <input
                id="updates-auto"
                type="checkbox"
                className="mt-0.5"
                checked={form.auto_check}
                onChange={(e) => setForm({ ...form, auto_check: e.target.checked })}
              />
              <span>
                {t('web.settings.updates.auto_check')}
                <span className="muted block text-xs">{t('web.settings.updates.auto_check_hint', { host })}</span>
              </span>
            </label>
            <label className="flex items-start gap-2 text-sm" htmlFor="updates-remind">
              <input
                id="updates-remind"
                type="checkbox"
                className="mt-0.5"
                checked={form.remind}
                onChange={(e) => setForm({ ...form, remind: e.target.checked })}
              />
              <span>
                {t('web.settings.updates.remind')}
                <span className="muted block text-xs">{t('web.settings.updates.remind_hint')}</span>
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

// -- app defaults ------------------------------------------------------------------------------------

type AppForm = {
  ui_locale: Locale;
  agent_language: string;
  paper_language: string;
  crash_reports: boolean;
  notifications_os: boolean;
  port: string;
};

function appForm(cfg: AppConfig): AppForm {
  return {
    ui_locale: SUPPORTED_LOCALES.includes(cfg.locale?.ui_locale as Locale) ? (cfg.locale.ui_locale as Locale) : 'en',
    agent_language: cfg.locale?.agent_language ?? 'en',
    paper_language: cfg.locale?.paper_language ?? 'en',
    crash_reports: cfg.telemetry?.crash_reports === true,
    notifications_os: cfg.notifications?.os === true,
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
        notifications: { os: form.notifications_os },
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
            <label className="mt-3 flex items-start gap-2 text-sm" htmlFor="app-notifications">
              <input
                id="app-notifications"
                type="checkbox"
                className="mt-0.5"
                checked={form.notifications_os}
                onChange={(e) => setForm({ ...form, notifications_os: e.target.checked })}
              />
              <span>
                {t('web.settings.app.notifications_os')}
                <span className="muted block text-xs">{t('web.settings.app.notifications_os_hint')}</span>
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
