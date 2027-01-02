import { useEffect, useRef, useState, useSyncExternalStore, type ReactNode } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { useLocation, useNavigate } from 'react-router';
import { isApiError, SUPPORTED_API_VERSION, type OrangeClient } from '@orange/sdk';
import { useErrorText } from '../components/ui';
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
 * SameSite=Strict cookie via `POST /api/auth/session`. Any 401 afterwards shows {@link UnauthorizedPage} over the
 * page, which stays as it is below: text that was not saved yet is there again after the next sign-in.
 */
export function AuthGate({ children, authCode = null }: { children: ReactNode; authCode?: string | null }) {
  const client = useClient();
  const qc = useQueryClient();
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
  }, [client, unauthorized]);

  const goOn = () => {
    setPhase('ready');
    authStore.reset();
    void qc.invalidateQueries();
  };

  if (phase === 'failed' || unauthorized === 'signed_out') return <UnauthorizedPage onSignedIn={goOn} />;
  if (phase === 'exchanging') return <Splash />;
  return (
    <>
      <div hidden={unauthorized === 'ended'}>
        {incompatible && <IncompatibleBanner />}
        {children}
      </div>
      {unauthorized === 'ended' && <UnauthorizedPage kept onSignedIn={goOn} />}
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

/** `kept`: the page is still there below, with whatever was typed. */
function UnauthorizedPage({ kept = false, onSignedIn }: { kept?: boolean; onSignedIn: () => void }) {
  const client = useClient();
  const { t } = useT();
  const errorText = useErrorText();
  const [answer, setAnswer] = useState('');
  const button = useRef<HTMLButtonElement>(null);
  const box = useRef<HTMLElement>(null);
  useEffect(() => {
    button.current?.focus();
    // an open dialog of the page is beside the page in the document, and keeps its text as well
    const dialogs = kept ? [...document.body.children].filter((el) => !el.contains(box.current) && !el.hasAttribute('hidden')) : [];
    for (const el of dialogs) el.toggleAttribute('hidden', true);
    return () => {
      for (const el of dialogs) el.removeAttribute('hidden');
    };
  }, [kept]);
  const check = () => {
    setAnswer('');
    client.listWorkspaces().then(onSignedIn, (error: unknown) => setAnswer(isApiError(error) && error.isUnauthorized ? t('web.auth.unauthorized.still') : errorText(error)));
  };
  return (
    // no key reaches the page below: Escape would close its dialog
    <main ref={box} tabIndex={-1} className="fixed inset-0 overflow-y-auto bg-paper outline-none dark:bg-stone-950" aria-labelledby="unauth-title" onKeyDown={(e) => e.stopPropagation()}>
      <div className="mx-auto flex min-h-full max-w-xl flex-col justify-center gap-4 px-6">
        <div className="text-5xl" aria-hidden="true">
          🍊
        </div>
        <h1 id="unauth-title" className="text-2xl">
          {t('web.auth.unauthorized.title')}
        </h1>
        <p>{t('web.auth.unauthorized.body')}</p>
        <pre className="card px-4 py-3 font-mono text-sm">orange web</pre>
        <p className="muted text-sm">{t('web.auth.unauthorized.hint')}</p>
        {kept && <p className="text-sm">{t('web.auth.unauthorized.kept')}</p>}
        <div>
          <button ref={button} type="button" className="btn" onClick={check}>
            {t('web.auth.unauthorized.go_on')}
          </button>
        </div>
        {answer && <p role="alert" className="text-sm text-red-700 dark:text-red-300">{answer}</p>}
      </div>
    </main>
  );
}

/**
 * Header control: end the browser session (`DELETE /api/auth/session`), then show the signed-out page. It leaves
 * the page first, as a link does, so a page with unsaved text saves it or asks.
 */
export function SignOutButton() {
  const client = useClient();
  const navigate = useNavigate();
  const { t } = useT();
  const leaving = (useLocation().state as { signOut?: boolean } | null)?.signOut === true;
  useEffect(() => {
    if (!leaving) return;
    const done = () => {
      void navigate('/', { replace: true });
      authStore.markUnauthorized('signed_out');
    };
    client.deleteSession().then(done, done);
  }, [leaving, client, navigate]);
  return (
    <button type="button" className="btn btn-ghost btn-sm" onClick={() => void navigate('/', { state: { signOut: true } })} disabled={leaving} data-testid="sign-out">
      {t('web.header.sign_out')}
    </button>
  );
}
