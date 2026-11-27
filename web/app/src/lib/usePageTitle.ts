import { useEffect } from 'react';
import { useSummary } from '../api/hooks';
import { useT } from '../i18n/useT';

/** `document.title` = "<page> · <workspace> · Orange" (WCAG 2.4.2). */
export function usePageTitle(page: string | null | undefined, ws?: string) {
  const { t } = useT();
  const summary = useSummary(ws ?? '', Boolean(ws));
  const name = ws ? (summary.data?.name ?? null) : null;
  const app = t('common.app_name');
  useEffect(() => {
    document.title = [page, name, app].filter(Boolean).join(' · ');
  }, [page, name, app]);
}
