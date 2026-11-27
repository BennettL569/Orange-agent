import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from 'react';
import { IntlProvider } from 'react-intl';
import { isSupportedLocale, messagesFor, normalizeLocale, SOURCE_LOCALE, type Locale } from './catalogs';

export const LOCALE_STORAGE_KEY = 'orange.locale';

interface LocaleContextValue {
  locale: Locale;
  /** Explicit user choice: persisted in localStorage. */
  setLocale: (locale: Locale) => void;
  /** Default from the open workspace (`ui_locale`); ignored when the user chose a locale. */
  adoptWorkspaceLocale: (locale: string | null | undefined) => void;
}

const LocaleContext = createContext<LocaleContextValue | null>(null);

function readStored(): Locale | null {
  try {
    const value = localStorage.getItem(LOCALE_STORAGE_KEY);
    return isSupportedLocale(value) ? value : null;
  } catch {
    return null;
  }
}

function browserLocale(): Locale {
  return typeof navigator !== 'undefined' ? normalizeLocale(navigator.language) : SOURCE_LOCALE;
}

export function I18nProvider({ children, initialLocale }: { children: ReactNode; initialLocale?: Locale }) {
  const [explicit, setExplicit] = useState<boolean>(() => readStored() !== null);
  const [locale, setLocaleState] = useState<Locale>(() => initialLocale ?? readStored() ?? browserLocale());

  const setLocale = useCallback((next: Locale) => {
    setLocaleState(next);
    setExplicit(true);
    try {
      localStorage.setItem(LOCALE_STORAGE_KEY, next);
    } catch {
      /* private mode */
    }
  }, []);

  const adoptWorkspaceLocale = useCallback(
    (tag: string | null | undefined) => {
      if (!explicit && tag) setLocaleState(normalizeLocale(tag));
    },
    [explicit],
  );

  useEffect(() => {
    document.documentElement.lang = locale;
  }, [locale]);

  const messages = useMemo(() => messagesFor(locale), [locale]);
  const value = useMemo(() => ({ locale, setLocale, adoptWorkspaceLocale }), [locale, setLocale, adoptWorkspaceLocale]);

  return (
    <LocaleContext.Provider value={value}>
      <IntlProvider
        locale={locale}
        defaultLocale={SOURCE_LOCALE}
        messages={messages}
        onError={(err) => {
          // Missing domain labels are expected while other areas fill their catalogs; useT().label() humanizes them.
          if (err.code === 'MISSING_TRANSLATION') return;
          if (import.meta.env.DEV) console.warn(err);
        }}
      >
        {children}
      </IntlProvider>
    </LocaleContext.Provider>
  );
}

export function useLocale(): LocaleContextValue {
  const ctx = useContext(LocaleContext);
  if (!ctx) throw new Error('useLocale must be used inside <I18nProvider>');
  return ctx;
}
