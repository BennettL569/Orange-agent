import { useEffect, useId, useMemo, useRef, useState, type FormEvent } from 'react';
import type { ConnectionTestResult, ModelPrice, ProviderInfo } from '@orange/sdk';
import {
  useEditProvider,
  useProviderModels,
  useRefreshProviderModels,
  useTestProvider,
  type CachedProviderModel,
} from '../../api/hooks';
import { useToast } from '../../components/Toasts';
import { Badge, Dialog, ErrorState, Field, Loading, NotCurrentNotice, isPassingError, useErrorText } from '../../components/ui';
import { useT, type Translator } from '../../i18n/useT';
import { formatMultiplierValue, isChatModel, testErrorValues } from './providerUtils';

const FILTER_THRESHOLD = 15;
const PAGE_SIZE = 50;

type ModelRow = CachedProviderModel & {
  /** True when the entry exists only in `provider.model_prices`, not in the fetched model list. */
  unlisted?: boolean;
};

type PriceDialogState = {
  /** Empty string when adding a brand-new unlisted model id. */
  model: string;
  adding: boolean;
};

/** Format a per-1M-token rate cleanly with its currency symbol (`$1.50`, `¥7.20`, `$0`). */
function formatRate(amount: number, currency: 'USD' | 'CNY', formatNumber: Translator['formatNumber']): string {
  const symbol = currency === 'CNY' ? '¥' : '$';
  const formatted = formatNumber(amount, {
    minimumFractionDigits: amount === 0 ? 0 : 2,
    maximumFractionDigits: 4,
  });
  return `${symbol}${formatted}`;
}

/** Format a tiny test-call USD cost (`$0.00225`, `$0.00`). */
function formatTestCost(costUsd: number, formatNumber: Translator['formatNumber']): string {
  const formatted = formatNumber(costUsd, {
    minimumFractionDigits: 2,
    maximumFractionDigits: 6,
  });
  return `$${formatted}`;
}

/**
 * Expandable "Models & prices" panel for any configured provider (relay or built-in).
 * Lists discovered models plus manually priced unlisted models, supports filtering & paging up to
 * 5,000 IDs without rendering all rows at once, edits `model_prices` preserving unrelated entries,
 * and runs the paid mini model test with an upfront cost notice.
 */
export function ProviderModelsPanel({ provider }: { provider: ProviderInfo }) {
  const { t, tryT, formatDate, formatNumber } = useT();
  const modelsQuery = useProviderModels(provider.id, provider.configured);
  const refresh = useRefreshProviderModels();
  const testModel = useTestProvider();
  const errorText = useErrorText();
  const filterId = useId();

  const [filter, setFilter] = useState('');
  const [page, setPage] = useState(0);
  const [priceDialog, setPriceDialog] = useState<PriceDialogState | null>(null);
  const [modelTests, setModelTests] = useState<Record<string, ConnectionTestResult>>({});
  const [testingModels, setTestingModels] = useState<Set<string>>(() => new Set());
  const testingRef = useRef<Set<string>>(new Set());
  const refreshingRef = useRef(false);

  const modelPrices = useMemo<Record<string, ModelPrice>>(
    () => modelsQuery.data?.model_prices ?? provider.model_prices ?? {},
    [modelsQuery.data?.model_prices, provider.model_prices],
  );

  const combined = useMemo<ModelRow[]>(() => {
    const discovered = modelsQuery.data?.items ?? [];
    const seen = new Set(discovered.map((m) => m.model));
    const extras: ModelRow[] = [];
    for (const [mid, mp] of Object.entries(modelPrices)) {
      if (seen.has(mid)) continue;
      extras.push({
        id: `${provider.id}:${mid}`,
        model: mid,
        family: null,
        type: null,
        price: {
          input: mp.input,
          output: mp.output,
          cache_read: mp.cache_read ?? null,
          cache_write: mp.cache_write ?? null,
          source: 'user',
        },
        unlisted: true,
      });
    }
    // Put manually added unlisted models first so newly added entries are immediately visible.
    return [...extras, ...discovered];
  }, [modelsQuery.data?.items, provider.id, modelPrices]);

  const query = filter.trim().toLowerCase();
  const filtered = useMemo(
    () =>
      query
        ? combined.filter(
            (m) => m.model.toLowerCase().includes(query) || (m.family ? m.family.toLowerCase().includes(query) : false),
          )
        : combined,
    [combined, query],
  );

  const totalPages = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE));
  const safePage = Math.min(page, totalPages - 1);
  const pageStart = safePage * PAGE_SIZE;
  const visible = filtered.slice(pageStart, pageStart + PAGE_SIZE);
  const hasChatModel = visible.some(isChatModel);

  const onRefresh = () => {
    if (refreshingRef.current || refresh.isPending) return;
    refreshingRef.current = true;
    refresh.mutate(provider.id, {
      onSettled: () => {
        refreshingRef.current = false;
      },
    });
  };

  const onTestModel = (modelId: string) => {
    if (testingRef.current.has(modelId)) return;
    testingRef.current.add(modelId);
    setTestingModels(new Set(testingRef.current));
    testModel.mutate(
      { id: provider.id, body: { model: modelId } },
      {
        onSuccess: (res) => setModelTests((prev) => ({ ...prev, [modelId]: res })),
        onError: (err) => setModelTests((prev) => ({ ...prev, [modelId]: { ok: false, message: errorText(err) } })),
        onSettled: () => {
          testingRef.current.delete(modelId);
          setTestingModels(new Set(testingRef.current));
        },
      },
    );
  };

  const sourceLabel = (m: ModelRow): string => {
    if (modelPrices[m.model]) return t('web.settings.providers.price_source_user');
    const src = m.price.source;
    if (src === 'unknown' || m.price.input === null || m.price.output === null) {
      return t('web.settings.providers.price_source_unknown');
    }
    if (src === 'local') return t('web.settings.providers.price_source_local');
    if (src === 'user') {
      if (provider.price_multiplier === 0) {
        return t('web.settings.providers.price_source_free');
      }
      return t('web.settings.providers.price_source_user');
    }
    if (provider.price_multiplier != null && provider.price_multiplier !== 1) {
      return t('web.settings.providers.price_source_scaled', { multiplier: formatMultiplierValue(provider.price_multiplier) });
    }
    return t('web.settings.providers.price_source_list');
  };

  const modelTestError = (res: ConnectionTestResult): string =>
    (res.code ? tryT(`errors.${res.code}`, testErrorValues(res)) : null) ?? res.message ?? t('web.error.generic');

  const fetchedAt = modelsQuery.data?.fetched_at ?? null;
  const stale = modelsQuery.data?.stale ?? false;
  const modelsStale = modelsQuery.isError && Boolean(modelsQuery.data) && isPassingError(modelsQuery.error);

  return (
    <div
      className="mt-3 rounded-md border border-stone-200/90 bg-stone-50/70 p-3 dark:border-stone-800 dark:bg-stone-950/50"
      data-testid={`provider-models-${provider.id}`}
    >
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <button
            type="button"
            className="btn btn-sm"
            disabled={refresh.isPending}
            onClick={onRefresh}
          >
            {refresh.isPending
              ? t('web.settings.providers.models_fetching')
              : fetchedAt
                ? t('web.settings.providers.models_refresh')
                : t('web.settings.providers.models_fetch')}
          </button>
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => setPriceDialog({ model: '', adding: true })}
          >
            {t('web.settings.providers.price_add_model')}
          </button>
          <span className="muted">
            {fetchedAt
              ? t('web.settings.providers.models_fetched_at', { time: formatDate(fetchedAt) })
              : t('web.settings.providers.models_never_fetched')}
          </span>
          {fetchedAt && stale && <Badge tone="warning">{t('web.settings.providers.models_stale')}</Badge>}
        </div>
      </div>

      {refresh.isError && (
        <p role="alert" className="mb-2 text-xs text-red-700 dark:text-red-300">
          {errorText(refresh.error)}
        </p>
      )}

      {modelsStale && <NotCurrentNotice error={modelsQuery.error} onRetry={() => void modelsQuery.refetch()} className="mb-2" />}

      {modelsQuery.isPending ? (
        <Loading />
      ) : modelsQuery.isError && !modelsStale ? (
        <ErrorState error={modelsQuery.error} onRetry={() => void modelsQuery.refetch()} />
      ) : combined.length === 0 ? (
        <p className="muted py-2 text-xs">{t('web.settings.providers.models_empty')}</p>
      ) : (
        <>
          {combined.length > FILTER_THRESHOLD && (
            <div className="mb-2 flex flex-wrap items-center gap-2">
              <input
                id={filterId}
                type="search"
                className="input max-w-xs text-xs"
                value={filter}
                placeholder={t('web.settings.providers.models_filter_placeholder')}
                aria-label={t('web.settings.providers.models_filter_aria', { name: provider.label })}
                onChange={(e) => {
                  setFilter(e.target.value);
                  setPage(0);
                }}
              />
              {filtered.length > PAGE_SIZE && (
                <span className="muted text-xs tabular-nums">
                  {t('web.settings.providers.models_page_info', {
                    start: pageStart + 1,
                    end: Math.min(pageStart + PAGE_SIZE, filtered.length),
                    total: formatNumber(filtered.length),
                  })}
                </span>
              )}
            </div>
          )}

          {hasChatModel && (
            <p className="muted mb-2 text-xs" data-testid={`test-cost-note-${provider.id}`}>
              {t('web.settings.providers.models_test_cost_note')}
            </p>
          )}

          {filtered.length === 0 ? (
            <p className="muted py-2 text-xs">{t('web.settings.providers.models_filter_empty', { query: filter.trim() })}</p>
          ) : (
            <ul className="divide-y divide-stone-200/80 dark:divide-stone-800" data-testid={`provider-models-list-${provider.id}`}>
              {visible.map((m) => {
                const userEntry = modelPrices[m.model];
                const pricePending = !userEntry && Boolean(m.price_pending);
                const unknown =
                  !userEntry &&
                  !pricePending &&
                  (m.price.source === 'unknown' || m.price.input === null || m.price.output === null);
                const displayCurrency: 'USD' | 'CNY' = userEntry ? (userEntry.currency ?? 'USD') : 'USD';
                const displayInput = userEntry ? userEntry.input : m.price.input;
                const displayOutput = userEntry ? userEntry.output : m.price.output;
                const displayCacheRead = userEntry ? (userEntry.cache_read ?? null) : (m.price.cache_read ?? null);
                const testRes = modelTests[m.model];
                const isTesting = testingModels.has(m.model);
                const chat = isChatModel(m);
                return (
                  <li
                    key={m.model}
                    className="flex flex-col gap-2 py-2 sm:flex-row sm:items-start sm:justify-between"
                    data-testid={`provider-model-${m.model}`}
                  >
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="font-mono text-xs font-medium break-all">{m.model}</span>
                        {m.unlisted && <Badge>{t('web.settings.providers.price_unlisted_tag')}</Badge>}
                        {m.type === 'embedding' && <Badge>{t('web.settings.providers.model_type_embedding')}</Badge>}
                        {m.type === 'reranking' && <Badge>{t('web.settings.providers.model_type_reranking')}</Badge>}
                      </div>
                      {pricePending ? (
                        <div className="mt-1 flex flex-wrap items-center gap-1.5 text-xs">
                          <span className="muted">{t('web.settings.providers.price_updating')}</span>
                        </div>
                      ) : unknown ? (
                        <div className="mt-1 flex flex-wrap items-center gap-1.5">
                          <Badge tone="warning">{t('web.settings.providers.price_source_unknown')}</Badge>
                          <span className="text-xs text-amber-800 dark:text-amber-200">
                            {t('web.settings.providers.price_unknown_warning')}
                          </span>
                        </div>
                      ) : (
                        <div className="mt-1 flex flex-wrap items-center gap-1.5 text-xs">
                          <span className="muted tabular-nums">
                            {displayCacheRead !== null
                              ? t('web.settings.providers.price_per_million_cached', {
                                  input: formatRate(displayInput!, displayCurrency, formatNumber),
                                  output: formatRate(displayOutput!, displayCurrency, formatNumber),
                                  cache_read: formatRate(displayCacheRead, displayCurrency, formatNumber),
                                })
                              : t('web.settings.providers.price_per_million', {
                                  input: formatRate(displayInput!, displayCurrency, formatNumber),
                                  output: formatRate(displayOutput!, displayCurrency, formatNumber),
                                })}
                          </span>
                          <Badge>{sourceLabel(m)}</Badge>
                        </div>
                      )}
                      {isTesting ? (
                        <p role="status" className="muted mt-1 text-xs">
                          {t('web.settings.providers.testing')}
                        </p>
                      ) : testRes ? (
                        testRes.ok ? (
                          <p role="status" className="mt-1 text-xs text-emerald-700 dark:text-emerald-300">
                            {typeof testRes.cost_usd === 'number'
                              ? t('web.settings.providers.test_model_ok_cost', {
                                  ms: testRes.latency_ms ?? 0,
                                  cost: formatTestCost(testRes.cost_usd, formatNumber),
                                })
                              : t('web.settings.providers.test_model_ok', { ms: testRes.latency_ms ?? 0 })}
                            {testRes.usage_estimated && (
                              <span className="mt-0.5 block text-amber-800 dark:text-amber-200">
                                {t('web.settings.providers.test_usage_missing')}
                              </span>
                            )}
                          </p>
                        ) : (
                          <p role="alert" className="mt-1 text-xs text-red-700 dark:text-red-300">
                            {t('web.settings.test.failed', { message: modelTestError(testRes) })}
                          </p>
                        )
                      ) : null}
                    </div>
                    <div className="flex shrink-0 flex-wrap items-center gap-1.5">
                      <button
                        type="button"
                        className={`btn btn-sm ${unknown ? 'btn-primary' : ''}`}
                        onClick={() => setPriceDialog({ model: m.model, adding: false })}
                      >
                        {unknown ? t('web.settings.providers.price_set') : t('web.settings.providers.price_edit')}
                      </button>
                      {chat && (
                        <button
                          type="button"
                          className="btn btn-sm"
                          disabled={isTesting}
                          title={t('web.settings.providers.models_test_cost_note')}
                          aria-label={t('web.settings.providers.test_model_aria', { model: m.model })}
                          onClick={() => onTestModel(m.model)}
                        >
                          {isTesting ? t('web.settings.providers.testing') : t('web.settings.providers.test_model')}
                        </button>
                      )}
                    </div>
                  </li>
                );
              })}
            </ul>
          )}

          {filtered.length > PAGE_SIZE && (
            <div className="mt-2 flex flex-wrap items-center justify-between gap-2 border-t border-stone-200/80 pt-2 text-xs dark:border-stone-800">
              <span className="muted tabular-nums">
                {t('web.settings.providers.models_page_info', {
                  start: pageStart + 1,
                  end: Math.min(pageStart + PAGE_SIZE, filtered.length),
                  total: formatNumber(filtered.length),
                })}
              </span>
              <div className="flex gap-1.5">
                <button
                  type="button"
                  className="btn btn-sm"
                  disabled={safePage === 0}
                  onClick={() => setPage((p) => Math.max(0, p - 1))}
                >
                  {t('web.settings.providers.models_prev')}
                </button>
                <button
                  type="button"
                  className="btn btn-sm"
                  disabled={safePage >= totalPages - 1}
                  onClick={() => setPage((p) => Math.min(totalPages - 1, p + 1))}
                >
                  {t('web.settings.providers.models_next')}
                </button>
              </div>
            </div>
          )}
        </>
      )}

      <ModelPriceDialog
        provider={provider}
        modelPrices={modelPrices}
        target={priceDialog}
        onClose={() => setPriceDialog(null)}
      />
    </div>
  );
}

/**
 * Dialog to set, edit or clear a per-model price (in USD or CNY per 1M tokens), or add an unlisted
 * model id. Sends the full `model_prices` map via `PATCH /providers/{id}` so unrelated entries stay.
 */
function ModelPriceDialog({
  provider,
  modelPrices,
  target,
  onClose,
}: {
  provider: ProviderInfo;
  modelPrices: Record<string, ModelPrice>;
  target: PriceDialogState | null;
  onClose: () => void;
}) {
  const { t } = useT();
  const edit = useEditProvider();
  const toast = useToast();
  const errorText = useErrorText();
  const formId = useId();
  const modelFieldId = useId();
  const inputFieldId = useId();
  const outputFieldId = useId();
  const cacheReadFieldId = useId();
  const currencyFieldId = useId();

  const [modelId, setModelId] = useState('');
  const [inputPrice, setInputPrice] = useState('');
  const [outputPrice, setOutputPrice] = useState('');
  const [cacheReadPrice, setCacheReadPrice] = useState('');
  const [currency, setCurrency] = useState<'USD' | 'CNY'>('USD');
  const [problem, setProblem] = useState<string | null>(null);
  const busyRef = useRef(false);

  const open = target !== null;
  const existingEntry = target && !target.adding ? modelPrices[target.model] : undefined;
  const hasExisting = Boolean(existingEntry);

  useEffect(() => {
    if (!target) return;
    setProblem(null);
    edit.reset();
    if (target.adding) {
      setModelId('');
      setInputPrice('');
      setOutputPrice('');
      setCacheReadPrice('');
      setCurrency('USD');
    } else {
      const cur = modelPrices[target.model];
      setModelId(target.model);
      setInputPrice(cur ? String(cur.input) : '');
      setOutputPrice(cur ? String(cur.output) : '');
      setCacheReadPrice(cur?.cache_read != null ? String(cur.cache_read) : '');
      setCurrency(cur?.currency ?? 'USD');
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [target]);

  const close = () => {
    setProblem(null);
    edit.reset();
    onClose();
  };

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (busyRef.current || edit.isPending || !target) return;
    setProblem(null);
    const mid = (target.adding ? modelId : target.model).trim();
    if (!mid) {
      setProblem(t('web.settings.providers.price_model_required'));
      return;
    }
    const inVal = Number(inputPrice.trim());
    const outVal = Number(outputPrice.trim());
    if (
      inputPrice.trim() === '' ||
      outputPrice.trim() === '' ||
      !Number.isFinite(inVal) ||
      !Number.isFinite(outVal) ||
      inVal < 0 ||
      outVal < 0
    ) {
      setProblem(t('web.settings.providers.price_invalid'));
      return;
    }
    const cacheTrimmed = cacheReadPrice.trim();
    let cacheVal: number | null = null;
    if (cacheTrimmed !== '') {
      const parsed = Number(cacheTrimmed);
      if (!Number.isFinite(parsed) || parsed < 0) {
        setProblem(t('web.settings.providers.price_cache_read_invalid'));
        return;
      }
      if (parsed > inVal) {
        setProblem(t('web.settings.providers.price_cache_read_above_input'));
        return;
      }
      cacheVal = parsed;
    }
    const prev = modelPrices[mid];
    const entry: ModelPrice = { input: inVal, output: outVal, currency };
    if (cacheVal !== null) {
      entry.cache_read = cacheVal;
    } else if (prev?.cache_read != null) {
      entry.cache_read = null;
    }
    if (prev?.cache_write != null) {
      // No field for it: kept, unless the currency changes (the number would then mean something else).
      entry.cache_write = (prev.currency ?? 'USD') === currency ? prev.cache_write : null;
    }
    const nextMap: Record<string, ModelPrice> = {
      ...modelPrices,
      [mid]: entry,
    };
    busyRef.current = true;
    edit.mutate(
      { id: provider.id, body: { model_prices: nextMap } },
      {
        onSuccess: () => {
          toast.push({ kind: 'success', message: t('web.settings.providers.price_saved', { model: mid }) });
          close();
        },
        onSettled: () => {
          busyRef.current = false;
        },
      },
    );
  };

  const clearPrice = () => {
    if (busyRef.current || edit.isPending || !target || target.adding) return;
    const mid = target.model;
    const nextMap: Record<string, ModelPrice> = { ...modelPrices };
    delete nextMap[mid];
    busyRef.current = true;
    edit.mutate(
      { id: provider.id, body: { model_prices: nextMap } },
      {
        onSuccess: () => {
          toast.push({ kind: 'success', message: t('web.settings.providers.price_cleared', { model: mid }) });
          close();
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
      title={
        target?.adding
          ? t('web.settings.providers.price_add_title')
          : t('web.settings.providers.price_edit_title', { model: target?.model ?? '' })
      }
      footer={
        <>
          {hasExisting && (
            <button type="button" className="btn btn-danger mr-auto" disabled={edit.isPending} onClick={clearPrice}>
              {t('web.settings.providers.price_clear')}
            </button>
          )}
          <button type="button" className="btn" onClick={close}>
            {t('common.cancel')}
          </button>
          <button type="submit" form={formId} className="btn btn-primary" disabled={edit.isPending}>
            {t('common.save')}
          </button>
        </>
      }
    >
      <form id={formId} onSubmit={submit} autoComplete="off" noValidate>
        {target?.adding && (
          <Field
            label={t('web.settings.providers.price_model_id')}
            htmlFor={modelFieldId}
            hint={t('web.settings.providers.price_model_id_hint')}
          >
            <input
              id={modelFieldId}
              className="input font-mono"
              spellCheck={false}
              value={modelId}
              onChange={(e) => setModelId(e.target.value)}
            />
          </Field>
        )}
        <Field label={t('web.settings.providers.price_currency')} htmlFor={currencyFieldId}>
          <select
            id={currencyFieldId}
            className="input"
            value={currency}
            onChange={(e) => setCurrency(e.target.value as 'USD' | 'CNY')}
          >
            <option value="USD">{t('web.settings.budget.currency.usd')}</option>
            <option value="CNY">{t('web.settings.budget.currency.cny')}</option>
          </select>
        </Field>
        <div className="grid gap-x-3 sm:grid-cols-2">
          <Field label={t('web.settings.providers.price_input')} htmlFor={inputFieldId} hint={t('web.settings.providers.price_zero_hint')}>
            <input
              id={inputFieldId}
              type="number"
              min={0}
              step="any"
              className="input font-mono"
              value={inputPrice}
              onChange={(e) => setInputPrice(e.target.value)}
            />
          </Field>
          <Field label={t('web.settings.providers.price_output')} htmlFor={outputFieldId} hint={t('web.settings.providers.price_zero_hint')}>
            <input
              id={outputFieldId}
              type="number"
              min={0}
              step="any"
              className="input font-mono"
              value={outputPrice}
              onChange={(e) => setOutputPrice(e.target.value)}
            />
          </Field>
        </div>
        <Field
          label={t('web.settings.providers.price_cache_read', { currency })}
          htmlFor={cacheReadFieldId}
          hint={t('web.settings.providers.price_cache_read_hint')}
        >
          <input
            id={cacheReadFieldId}
            type="number"
            min={0}
            step="any"
            className="input font-mono"
            value={cacheReadPrice}
            onChange={(e) => setCacheReadPrice(e.target.value)}
          />
        </Field>
        {(problem || edit.isError) && (
          <p role="alert" className="mt-2 text-sm text-red-700 dark:text-red-300">
            {problem ?? errorText(edit.error)}
          </p>
        )}
      </form>
    </Dialog>
  );
}
