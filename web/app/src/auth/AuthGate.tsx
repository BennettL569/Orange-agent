import { useEffect, useState, useSyncExternalStore, type ReactNode } from 'react';
import { isApiError, SUPPORTED_API_VERSION, type OrangeClient } from '@orange/sdk';
import { useT } from '../i18n/useT';
import { useClient } from '../services';
import { authStore } from './authStore';

/** One exchange per code, even under React StrictMode's double effects (the code is single-use). */
const exchanges = new Map<string, Promise<void>>();

/**
 * Read the one-time `?code=` and remove it from the address bar right away (keeps path, other
 * params and hash). Call this BEFORE creating the router: the router then never sees the code, so
 * nothing (e.g. a filter that rewrites the query string) can put it back into the URL.
 */
export function takeAuthCode(): string | null {
  const url = new URL(window.location.href);
  if (!url.searchParams.has('code')) return null;
  const code = url.searchParams.get('code');
  url.searchParams.delete('code');
  window.history.replaceState(window.history.state, '', `${url.pathname}${url.search}${url.hash}`);
  return code || null;
}

export function exchangeCode(client: OrangeClient, code: string): Promise<void> {
  let pending = exchanges.get(code);
  if (!pending) {
    pending = client.createSession(code);
    exchanges.set(code, pending);
  }
  return pending;
}

type Phase = 'exchanging' | 'ready' | 'failed';

/**
 * Auth bootstrap (plan §5.17): `orange web` opens `/?code=<one-time code>`; main.tsx takes the code
 * out of the URL before the router starts ({@link takeAuthCode}) and we exchange it for an HttpOnly
 * SameSite=Strict cookie via `POST /api/auth/session`. Any 401 afterwards shows {@link UnauthorizedPage}.
 */
export function AuthGate({ children, authCode = null }: { children: ReactNode; authCode?: string | null }) {
  const client = useClient();
  const [phase, setPhase] = useState<Phase>(() => (authCode ? 'exchanging' : 'ready'));
  const unauthorized = useSyncExternalStore(authStore.subscribe, () => authStore.unauthorized);
  const [incompatible, setIncompatible] = useState(false);

  useEffect(() => {
    const code = authCode;
    if (!code) return;
    let alive = true;
    exchangeCode(client, code).then(
      () => {
        authStore.reset();
        if (alive) setPhase('ready');
      },
      (err: unknown) => {
        if (!(isApiError(err) && (err.status === 401 || err.status === 403 || err.status === 400))) {
          if (alive) setPhase('failed');
          return;
        }
        // An already-used link (e.g. opened again from the history) while this browser still holds
        // a valid session: keep using the session instead of showing "Not signed in".
        client.listWorkspaces().then(
          () => {
            authStore.reset();
            if (alive) setPhase('ready');
          },
          () => {
            authStore.markUnauthorized();
            if (alive) setPhase('failed');
          },
        );
      },
    );
    return () => {
      alive = false;
    };
  }, [client, authCode]);

  useEffect(() => {
    let alive = true;
    client.version().then(
      (v) => alive && setIncompatible(typeof v?.api_version === 'number' && v.api_version !== SUPPORTED_API_VERSION),
      () => undefined,
    );
    return () => {
      alive = false;
    };
  }, [client]);

  if (unauthorized || phase === 'failed') return <UnauthorizedPage />;
  if (phase === 'exchanging') return <Splash />;
  return (
    <>
      {incompatible && <IncompatibleBanner />}
      {children}
    </>
  );
}

function Splash() {
  const { t } = useT();
  return (
    <div className="grid min-h-screen place-items-center" role="status" aria-live="polite">
      <p className="muted">{t('web.auth.signing_in')}</p>
    </div>
  );
}

function IncompatibleBanner() {
  const { t } = useT();
  return (
    <div role="alert" className="bg-amber-100 px-4 py-2 text-center text-sm text-amber-900 dark:bg-amber-950 dark:text-amber-200">
      {t('web.auth.incompatible')}
    </div>
  );
}

export function UnauthorizedPage() {
  const { t } = useT();
  return (
    <main className="mx-auto flex min-h-screen max-w-xl flex-col justify-center gap-4 px-6" aria-labelledby="unauth-title">
      <div className="text-5xl" aria-hidden="true">
        🍊
      </div>
      <h1 id="unauth-title" className="text-2xl">
        {t('web.auth.unauthorized.title')}
      </h1>
      <p>{t('web.auth.unauthorized.body')}</p>
      <pre className="card px-4 py-3 font-mono text-sm">orange web</pre>
      <p className="muted text-sm">{t('web.auth.unauthorized.hint')}</p>
      <div>
        <button type="button" className="btn" onClick={() => window.location.reload()}>
          {t('web.auth.unauthorized.reload')}
        </button>
      </div>
    </main>
  );
}

/** Header control: end the browser session (`DELETE /api/auth/session`), then show the signed-out page. */
export function SignOutButton() {
  const client = useClient();
  const { t } = useT();
  const [busy, setBusy] = useState(false);
  const signOut = () => {
    setBusy(true);
    client.deleteSession().then(
      () => authStore.markUnauthorized(),
      () => authStore.markUnauthorized(),
    );
  };
  return (
    <button type="button" className="btn btn-ghost btn-sm" onClick={signOut} disabled={busy} data-testid="sign-out">
      {t('web.header.sign_out')}
    </button>
  );
}
