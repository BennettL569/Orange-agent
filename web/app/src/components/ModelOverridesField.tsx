import type { TaskModels } from '@orange/sdk';
import { Field } from './ui';
import { useT } from '../i18n/useT';

/** Roles whose value is a panel: several models, comma-separated (plan §5.7). */
const PANEL_ROLES = new Set(['judge', 'review_panel']);
const LINE = /^([A-Za-z_][\w.]*)\s*=\s*(.+)$/;
const isRef = (value: string) => /^[^\s:]+:\S+$/.test(value);

export interface ParsedModelOverrides {
  /** `undefined` when the text sets nothing (the job then uses the routing). */
  models?: TaskModels;
  /** The first malformed line (1-based) and its text. */
  invalid?: { line: number; text: string };
}

/**
 * The text of {@link ModelOverridesField} as the `models` job parameter. One `role = provider:model`
 * per line; a panel role (judge, review_panel) takes comma-separated models; blank lines and `#` comments are skipped;
 * a later line for the same role replaces an earlier one. Roles are checked by the server.
 */
export function parseModelOverrides(text: string): ParsedModelOverrides {
  const models: TaskModels = {};
  const lines = text.split(/\r?\n/);
  for (let i = 0; i < lines.length; i += 1) {
    const line = (lines[i] ?? '').trim();
    if (!line || line.startsWith('#')) continue;
    const match = LINE.exec(line);
    const role = match?.[1];
    const value = match?.[2]?.trim() ?? '';
    if (!role) return { invalid: { line: i + 1, text: line } };
    if (PANEL_ROLES.has(role)) {
      const members = value.split(',').map((m) => m.trim()).filter(Boolean);
      if (members.length === 0 || !members.every(isRef)) return { invalid: { line: i + 1, text: line } };
      models[role] = members;
    } else {
      if (!isRef(value)) return { invalid: { line: i + 1, text: line } };
      models[role] = value;
    }
  }
  return Object.keys(models).length > 0 ? { models } : {};
}

/**
 * Optional per-job model routing for a start dialog (plan §5.7 task level): a collapsed section with
 * one text area. The parent keeps the text and sends `parseModelOverrides(text).models`.
 */
export function ModelOverridesField({ id, value, onChange }: { id: string; value: string; onChange: (text: string) => void }) {
  const { t } = useT();
  const { invalid } = parseModelOverrides(value);
  return (
    <details className="mt-3" data-testid="model-overrides">
      <summary className="cursor-pointer text-sm">{t('web.models_override.summary')}</summary>
      <div className="mt-2">
        <Field label={t('web.models_override.label')} htmlFor={id} hint={t('web.models_override.hint')}>
          <textarea
            id={id}
            className="input font-mono text-xs"
            rows={3}
            spellCheck={false}
            autoCapitalize="off"
            autoCorrect="off"
            placeholder={t('web.models_override.placeholder')}
            value={value}
            aria-invalid={invalid ? true : undefined}
            onChange={(e) => onChange(e.target.value)}
          />
        </Field>
        {invalid && (
          <p role="alert" className="-mt-2 mb-2 text-xs text-red-700 dark:text-red-300">
            {t('web.models_override.invalid', { line: invalid.line, text: invalid.text })}
          </p>
        )}
      </div>
    </details>
  );
}
