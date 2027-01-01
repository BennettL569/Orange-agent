import { useEffect, useState, type FormEvent } from 'react';
import { useLocation } from 'react-router';
import type { ExploreDepth, WorkspaceId } from '@orange/sdk';
import { useConfig, usePatchConfig } from '../../api/hooks';
import { useReadOnly } from '../../api/useReadOnly';
import { PassedOnText } from '../../components/PassedOnText';
import { useToast } from '../../components/Toasts';
import { ErrorState, Field, Loading, Section, useErrorText } from '../../components/ui';
import { useT } from '../../i18n/useT';

type ResearchForm = {
  verify_mode: 'auto' | 'manual';
  verify_depth: ExploreDepth;
  ask_policy: 'balanced' | 'strict';
  revise_after_review: boolean;
  use_my_reasons: boolean;
};

const DEPTHS: ExploreDepth[] = ['quick', 'standard', 'deep'];

/**
 * Project research options (`[points]` of orange.toml, plan §5.2 / §5.6): how queued points are
 * verified, the default verification depth, and whether gaps become questions or sourced assumptions.
 * Saved through `PATCH …/config {points}`; the privacy modes live in the Privacy section.
 */
export function ResearchSettings({ ws }: { ws: WorkspaceId }) {
  const { t } = useT();
  const config = useConfig(ws);
  const patch = usePatchConfig(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const toast = useToast();
  const errorText = useErrorText();
  const [form, setForm] = useState<ResearchForm | null>(null);
  const [textShown, setTextShown] = useState(false);
  const { hash } = useLocation();
  const title = t('web.settings.research.title');

  useEffect(() => {
    const p = config.data?.points;
    if (p && form === null) {
      setForm({
        verify_mode: p.verify_mode,
        verify_depth: p.verify_depth,
        ask_policy: p.ask_policy,
        revise_after_review: p.revise_after_review ?? true,
        use_my_reasons: config.data?.explore?.use_my_reasons ?? true,
      });
    }
  }, [config.data, form]);

  // "Change" in the start window leads here
  const ready = form !== null;
  useEffect(() => {
    if (ready && hash === '#settings-research') document.getElementById('settings-research')?.scrollIntoView?.({ block: 'start' });
  }, [ready, hash]);

  if (config.isPending) return <Section id="settings-research" title={title}><Loading /></Section>;
  if (config.isError || !form)
    return (
      <Section id="settings-research" title={title}>
        <ErrorState error={config.error} onRetry={() => void config.refetch()} />
      </Section>
    );

  const saved = config.data.points;
  const unchanged =
    saved !== undefined &&
    form.verify_mode === saved.verify_mode &&
    form.verify_depth === saved.verify_depth &&
    form.ask_policy === saved.ask_policy &&
    form.revise_after_review === (saved.revise_after_review ?? true) &&
    form.use_my_reasons === (config.data.explore?.use_my_reasons ?? true);

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (readOnly) return;
    patch.mutate(
      {
        points: {
          verify_mode: form.verify_mode,
          verify_depth: form.verify_depth,
          ask_policy: form.ask_policy,
          revise_after_review: form.revise_after_review,
        },
        explore: { use_my_reasons: form.use_my_reasons },
      },
      {
        onSuccess: () => toast.push({ kind: 'success', message: t('web.settings.saved') }),
        onError: (err) => toast.push({ kind: 'error', message: errorText(err) }),
      },
    );
  };

  const radio = (
    name: keyof ResearchForm,
    value: string,
    current: string,
    labelKey: string,
    hintKey: string,
  ) => (
    <label key={value} className="mb-2 flex items-start gap-2 text-sm" htmlFor={`research-${name}-${value}`}>
      <input
        id={`research-${name}-${value}`}
        type="radio"
        name={`research-${name}`}
        className="mt-0.5"
        checked={current === value}
        disabled={patch.isPending}
        onChange={() => setForm({ ...form, [name]: value })}
      />
      <span>
        {t(labelKey)}
        <span className="muted block text-xs">{t(hintKey)}</span>
      </span>
    </label>
  );

  return (
    <Section id="settings-research" title={title}>
      <p className="muted mb-3 text-sm">{t('web.settings.research.intro')}</p>
      <form onSubmit={submit} data-testid="research-settings">
        <fieldset className="mb-4">
          <legend className="label mb-1">{t('web.settings.research.verify_mode')}</legend>
          {(['auto', 'manual'] as const).map((v) =>
            radio('verify_mode', v, form.verify_mode, `web.settings.research.verify_mode_${v}`, `web.settings.research.verify_mode_${v}_hint`),
          )}
        </fieldset>
        <Field label={t('web.settings.research.verify_depth')} htmlFor="research-verify-depth">
          <select
            id="research-verify-depth"
            className="input max-w-md"
            value={form.verify_depth}
            disabled={patch.isPending}
            onChange={(e) => setForm({ ...form, verify_depth: e.target.value as ExploreDepth })}
          >
            {DEPTHS.map((d) => (
              <option key={d} value={d}>
                {t(`web.explore.depth.${d}`)}
              </option>
            ))}
          </select>
        </Field>
        <p className="muted mb-4 text-xs" data-testid="research-depth-hint">
          {t(`web.explore.depth_hint.${form.verify_depth}`)}
        </p>
        <fieldset className="mb-4">
          <legend className="label mb-1">{t('web.settings.research.ask_policy')}</legend>
          {(['balanced', 'strict'] as const).map((v) =>
            radio('ask_policy', v, form.ask_policy, `web.settings.research.ask_policy_${v}`, `web.settings.research.ask_policy_${v}_hint`),
          )}
        </fieldset>
        <div className="mb-4">
          <label className="flex items-start gap-2 text-sm" htmlFor="research-revise-after-review">
            <input
              id="research-revise-after-review"
              type="checkbox"
              className="mt-0.5"
              checked={form.revise_after_review}
              disabled={patch.isPending}
              onChange={(e) => setForm({ ...form, revise_after_review: e.target.checked })}
            />
            <span>
              {t('web.settings.research.revise_after_review')}
              <span className="muted block text-xs">{t('web.settings.research.revise_after_review_hint')}</span>
            </span>
          </label>
        </div>
        <div className="mb-4">
          <label className="flex items-start gap-2 text-sm" htmlFor="research-use-my-reasons">
            <input
              id="research-use-my-reasons"
              type="checkbox"
              className="mt-0.5"
              checked={form.use_my_reasons}
              disabled={patch.isPending}
              onChange={(e) => setForm({ ...form, use_my_reasons: e.target.checked })}
            />
            <span>
              {t('web.settings.research.use_my_reasons')}
              <span className="muted block text-xs">{t('web.settings.research.use_my_reasons_hint')}</span>
            </span>
          </label>
        </div>
        <p className="muted mb-4 text-xs">
          <a href="#settings-privacy">{t('web.settings.research.privacy_pointer')}</a>
        </p>
        <button type="submit" className="btn btn-primary" disabled={unchanged || patch.isPending || readOnly} title={readOnly ? hint : undefined}>
          {t('common.save')}
        </button>
      </form>
      <details className="mt-4 text-sm" onToggle={(e) => setTextShown(e.currentTarget.open)} data-testid="research-reasons">
        <summary className="cursor-pointer">{t('web.settings.research.reasons_text')}</summary>
        <div className="mt-3">{textShown && <PassedOnText ws={ws} />}</div>
      </details>
    </Section>
  );
}
