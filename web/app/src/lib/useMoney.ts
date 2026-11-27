import { useCallback } from 'react';
import type { WorkspaceId } from '@orange/sdk';
import { useConfig } from '../api/hooks';
import { useT } from '../i18n/useT';

/**
 * Money in the project currency (`[budget] currency`, plan §5.9). Point costs are stored in USD
 * (`cost_usd`) and converted with `[budget] usd_to_cny` so they read in the same currency as the
 * budgets everywhere else.
 */
export function useMoney(ws: WorkspaceId) {
  const { formatMoney } = useT();
  const config = useConfig(ws);
  const budget = config.data?.budget;
  const currency = budget?.currency ?? null;
  const rate = budget?.usd_to_cny ?? null;
  /** A USD cost shown in the project currency; '—' until the config is known. */
  const cost = useCallback(
    (usd: number) => {
      if (!currency) return config.isError ? formatMoney(usd, 'USD') : '—';
      if (currency === 'CNY') return rate ? formatMoney(usd * rate, 'CNY') : formatMoney(usd, 'USD');
      return formatMoney(usd, currency);
    },
    [currency, rate, config.isError, formatMoney],
  );
  /** An amount that is already in the project currency (budgets, explore spend). */
  const amount = useCallback((value: number) => formatMoney(value, currency ?? 'CNY'), [currency, formatMoney]);
  return { cost, amount, currency: currency ?? 'CNY' };
}
