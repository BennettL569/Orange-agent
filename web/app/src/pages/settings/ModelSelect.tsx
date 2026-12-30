import { useId, useState, type FormEvent } from 'react';
import type { ModelInfo } from '@orange/sdk';
import { useT } from '../../i18n/useT';

/** Catalog model types that are not chat models (the server refuses them for chat roles: `models.kind_mismatch`). */
const NON_CHAT_TYPES = new Set(['embedding', 'reranking']);

/** The models a role of this kind can use: embedding / reranking roles their own type, every other role the rest. */
export function modelsForKind(models: ModelInfo[], kind: string | undefined): ModelInfo[] {
  if (kind === 'embedding' || kind === 'reranking') return models.filter((m) => m.type === kind);
  return models.filter((m) => !NON_CHAT_TYPES.has(m.type ?? ''));
}

/** The provider id Orange reserves for its own local models (optional components): always available, never in `/providers`. */
export const LOCAL_PROVIDER = 'local';

/** `<select>` value of the "Other model…" entry (never a model id: those always contain `:`). */
const OTHER_MODEL = '__other__';
/** Above this many models the options are only added when the list is about to be used: a relay can list thousands of
 * models, and the page has a select for every role and scope (5000 models: 55 000 options, two seconds to draw). */
export const LONG_LIST = 200;
/** `provider:model` with both parts present. */
const MODEL_REF = /^[^:\s]+:\S.*$/;

export function ModelSelect({
  id,
  label,
  value,
  models,
  providers,
  providerLabels,
  disabled,
  title,
  onChange,
  inheritLabel,
  otherFor,
}: {
  id: string;
  label: string;
  value: string;
  models: ModelInfo[];
  providers: string[];
  /** Optional display labels per provider id (used as `<optgroup label>` instead of raw ids). */
  providerLabels?: Record<string, string>;
  disabled?: boolean;
  title?: string;
  onChange: (model: string) => void;
  inheritLabel: string;
  /** Role label: offer "Other model…" for a name the catalog does not list (a local server's model). */
  otherFor?: string;
}) {
  const { t } = useT();
  const [other, setOther] = useState<string | null>(null);
  const [invalid, setInvalid] = useState(false);
  const [used, setUsed] = useState(false);
  const errorId = useId();
  const known = models.some((m) => m.id === value);
  const groups = new Map<string, ModelInfo[]>();
  for (const m of used || models.length <= LONG_LIST ? models : models.filter((m) => m.id === value)) {
    const group = groups.get(m.provider);
    if (group) group.push(m);
    else groups.set(m.provider, [m]);
  }

  const pick = (next: string) => {
    if (next === OTHER_MODEL) {
      setOther(value && !known ? value : '');
      setInvalid(false);
      return;
    }
    setOther(null);
    onChange(next);
  };
  const submitOther = (e: FormEvent) => {
    e.preventDefault();
    const name = (other ?? '').trim();
    if (!MODEL_REF.test(name)) {
      setInvalid(true);
      return;
    }
    setOther(null);
    onChange(name);
  };

  return (
    <div className="flex flex-col gap-1.5">
      <select
        id={id}
        aria-label={label}
        className="input font-mono text-xs"
        value={other !== null ? OTHER_MODEL : value}
        disabled={disabled}
        title={title}
        onPointerDown={() => setUsed(true)} // before the browser opens the list
        onFocus={() => setUsed(true)}
        onChange={(e) => pick(e.target.value)}
      >
        <option value="">{inheritLabel}</option>
        {value && !known && <option value={value}>{value}</option>}
        {[...groups.entries()].map(([provider, list]) => {
          const groupName = provider === LOCAL_PROVIDER ? provider : (providerLabels?.[provider] || provider);
          return (
            <optgroup key={provider} label={providers.includes(provider) ? groupName : `${groupName} ✕`}>
              {list.map((m) => (
                <option key={m.id} value={m.id}>
                  {m.installed === false ? `${m.id} (${t('web.settings.routing.not_installed')})` : m.id}
                </option>
              ))}
            </optgroup>
          );
        })}
        {otherFor !== undefined && <option value={OTHER_MODEL}>{t('web.settings.routing.other')}</option>}
      </select>
      {otherFor !== undefined && other !== null && (
        <form className="flex flex-wrap items-center gap-1.5" onSubmit={submitOther} data-testid={`${id}-other`}>
          <input
            className="input min-w-0 flex-1 font-mono text-xs"
            aria-label={t('web.settings.routing.other_aria', { role: otherFor })}
            aria-invalid={invalid || undefined}
            aria-describedby={invalid ? errorId : undefined}
            placeholder="provider:model"
            spellCheck={false}
            autoComplete="off"
            value={other}
            disabled={disabled}
            onChange={(e) => {
              setOther(e.target.value);
              setInvalid(false);
            }}
          />
          <button type="submit" className="btn btn-sm btn-primary" disabled={disabled}>
            {t('web.settings.routing.other_use')}
          </button>
          <button type="button" className="btn btn-sm" onClick={() => setOther(null)}>
            {t('web.settings.routing.other_cancel')}
          </button>
          {invalid && (
            <p id={errorId} role="alert" className="w-full text-xs text-red-700 dark:text-red-300">
              {t('web.settings.routing.other_invalid')}
            </p>
          )}
        </form>
      )}
    </div>
  );
}
