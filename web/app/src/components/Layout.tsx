import { useEffect, type ReactNode } from 'react';
import { Link, NavLink, Outlet, useParams } from 'react-router';
import { isApiError } from '@orange/sdk';
import { useSummary } from '../api/hooks';
import { SignOutButton } from '../auth/AuthGate';
import { SUPPORTED_LOCALES, type Locale } from '../i18n/catalogs';
import { useLocale } from '../i18n/I18nProvider';
import { useT } from '../i18n/useT';
import { ConnectionIndicator, WorkspaceLive } from '../live/WorkspaceLive';
import { useTheme, type ThemePreference } from '../theme';
import { ReadOnlyBanner } from './ReadOnlyBanner';
import { StorageBanner } from './StorageBanner';
import { Badge, Section } from './ui';
import { UpdateBanner } from './UpdateBanner';

export function LocaleSwitcher() {
  const { locale, setLocale } = useLocale();
  const { t } = useT();
  return (
    <label className="inline-flex items-center gap-1 text-sm">
      <span className="sr-only">{t('web.header.language')}</span>
      <span aria-hidden="true" className="muted">
        文A
      </span>
      <select
        className="input w-auto py-1"
        value={locale}
        onChange={(e) => setLocale(e.target.value as Locale)}
        aria-label={t('web.header.language')}
      >
        {SUPPORTED_LOCALES.map((l) => (
          <option key={l} value={l}>
            {t(`common.locale.${l}`)}
          </option>
        ))}
      </select>
    </label>
  );
}

const NEXT_THEME: Record<ThemePreference, ThemePreference> = { system: 'light', light: 'dark', dark: 'system' };
const THEME_ICON: Record<ThemePreference, string> = { system: '◐', light: '☀', dark: '☾' };

export function ThemeToggle() {
  const { preference, setPreference } = useTheme();
  const { t } = useT();
  const label = t('web.header.theme', { theme: t(`web.theme.${preference}`) });
  return (
    <button type="button" className="btn btn-ghost btn-sm" onClick={() => setPreference(NEXT_THEME[preference])} aria-label={label} title={label}>
      <span aria-hidden="true">{THEME_ICON[preference]}</span>
    </button>
  );
}

export function RootLayout() {
  const { t } = useT();
  return (
    <div className="flex min-h-screen flex-col">
      <a href="#main" className="sr-only-focusable fixed top-2 left-2 z-50 rounded bg-white px-3 py-2 shadow dark:bg-stone-900">
        {t('web.header.skip')}
      </a>
      <header className="border-b border-stone-200 bg-white/80 print:hidden backdrop-blur dark:border-stone-800 dark:bg-stone-950/80">
        <div className="mx-auto flex max-w-7xl items-center gap-3 px-4 py-2">
          <Link to="/" className="flex items-center gap-2 font-serif text-lg font-semibold text-ink no-underline hover:no-underline dark:text-stone-100">
            <span aria-hidden="true" className="inline-block h-3.5 w-3.5 rounded-full bg-accent-500" />
            {t('common.app_name')}
          </Link>
          <span className="muted hidden text-xs sm:inline">{t('web.header.tagline')}</span>
          <div className="ml-auto flex items-center gap-2">
            <LocaleSwitcher />
            <ThemeToggle />
            <SignOutButton />
          </div>
        </div>
      </header>
      <div className="print:hidden">
        <UpdateBanner />
      </div>
      <Outlet />
    </div>
  );
}

function NavItem({ to, children, end }: { to: string; children: ReactNode; end?: boolean }) {
  return (
    <NavLink
      to={to}
      end={end}
      className={({ isActive }) =>
        `inline-flex items-center gap-1.5 border-b-2 px-2.5 py-2 text-sm whitespace-nowrap no-underline transition-colors hover:no-underline ${
          isActive
            ? 'border-accent-500 font-semibold text-ink dark:text-stone-100'
            : 'border-transparent text-stone-600 hover:text-ink dark:text-stone-400 dark:hover:text-stone-100'
        }`
      }
    >
      {children}
    </NavLink>
  );
}

export function WorkspaceLayout() {
  const { ws = '' } = useParams();
  const { t } = useT();
  const summary = useSummary(ws);
  const { adoptWorkspaceLocale } = useLocale();
  const base = `/w/${encodeURIComponent(ws)}`;
  const open = summary.data?.open_questions ?? 0;
  const notFound =
    summary.isError && isApiError(summary.error) && summary.error.code === 'workspace.not_found'
      ? summary.error
      : null;

  useEffect(() => {
    adoptWorkspaceLocale(summary.data?.ui_locale);
  }, [summary.data?.ui_locale, adoptWorkspaceLocale]);

  if (notFound) {
    const missing = Boolean(notFound.details?.missing);
    const missingPath = typeof notFound.details?.path === 'string' ? notFound.details.path : null;
    return (
      <WorkspaceLive ws={ws}>
        <main id="main" tabIndex={-1} className="mx-auto w-full max-w-3xl flex-1 px-4 py-10 focus:outline-none">
          <Section title={t(missing ? 'web.workspace.missing_panel.title' : 'web.workspace.removed_panel.title')}>
            <p className="text-sm">{t(missing ? 'web.workspace.missing_panel.body' : 'web.workspace.removed_panel.body')}</p>
            {missingPath && (
              <p className="muted mt-2 break-all font-mono text-xs">{missingPath}</p>
            )}
            <div className="mt-4">
              <Link to="/" className="btn btn-primary btn-sm">
                {t('web.workspace.not_found.back')}
              </Link>
            </div>
          </Section>
        </main>
      </WorkspaceLive>
    );
  }

  return (
    <WorkspaceLive ws={ws}>
      <div className="border-b border-stone-200 bg-white print:hidden dark:border-stone-800 dark:bg-stone-900">
        <div className="mx-auto max-w-7xl px-4">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1 pt-3">
            <span className="font-serif text-base font-semibold">{summary.data?.name ?? ws}</span>
            {summary.data?.path && <span className="muted truncate font-mono text-xs" data-truncate-ok>{summary.data.path}</span>}
            {summary.data?.read_only && <Badge tone="warning">{t('web.workspace.read_only')}</Badge>}
            <span className="ml-auto">
              <ConnectionIndicator />
            </span>
          </div>
          <nav aria-label={t('web.nav.label')} className="-mb-px flex overflow-x-auto [contain:paint]">
            <NavItem to={base} end>
              {t('web.nav.overview')}
            </NavItem>
            <NavItem to={`${base}/points`}>{t('web.nav.points')}</NavItem>
            <NavItem to={`${base}/papers`}>{t('web.nav.papers')}</NavItem>
            <NavItem to={`${base}/references`}>{t('web.nav.references')}</NavItem>
            <NavItem to={`${base}/results`}>{t('web.nav.results')}</NavItem>
            <NavItem to={`${base}/runs`}>{t('web.nav.runs')}</NavItem>
            <NavItem to={`${base}/inbox`}>
              {t('web.nav.inbox')}
              {open > 0 && (
                <span className="rounded-full bg-accent-700 px-1.5 text-xs leading-5 font-semibold text-white">
                  <span aria-hidden="true">{open}</span>
                  <span className="sr-only">{t('web.nav.inbox_count', { count: open })}</span>
                </span>
              )}
            </NavItem>
            <NavItem to={`${base}/explore`}>{t('web.nav.explore')}</NavItem>
            <NavItem to={`${base}/direction`}>{t('web.nav.direction')}</NavItem>
            <NavItem to={`${base}/chat`}>{t('web.nav.chat')}</NavItem>
            <NavItem to={`${base}/history`}>{t('web.nav.history')}</NavItem>
            <NavItem to={`${base}/settings`}>{t('web.nav.settings')}</NavItem>
          </nav>
        </div>
      </div>
      <main id="main" tabIndex={-1} className="mx-auto w-full max-w-7xl flex-1 px-4 py-6 focus:outline-none">
        <div className="print:hidden">
          <ReadOnlyBanner key={`read-only-${ws}`} ws={ws} />
          {summary.data && <StorageBanner key={`storage-${ws}`} ws={ws} summary={summary.data} />}
        </div>
        <Outlet />
      </main>
    </WorkspaceLive>
  );
}
