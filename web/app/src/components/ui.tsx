import { cloneElement, isValidElement, useEffect, useId, useRef, type ReactElement, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { isApiError, type ApiError } from '@orange/sdk';
import { useT, type MessageValues } from '../i18n/useT';
import { isComposing } from '../lib/keys';

export type Tone = 'neutral' | 'info' | 'progress' | 'success' | 'warning' | 'danger' | 'accent' | 'violet' | 'teal';

export const TONE_CLASSES: Record<Tone, string> = {
  neutral: 'border-stone-300 bg-stone-50 text-stone-700 dark:border-stone-700 dark:bg-stone-800/70 dark:text-stone-200',
  info: 'border-sky-300 bg-sky-50 text-sky-800 dark:border-sky-700/70 dark:bg-sky-950/60 dark:text-sky-100',
  progress: 'border-blue-300 bg-blue-50 text-blue-800 dark:border-blue-700/70 dark:bg-blue-950/60 dark:text-blue-100',
  success: 'border-emerald-300 bg-emerald-50 text-emerald-800 dark:border-emerald-700/70 dark:bg-emerald-950/60 dark:text-emerald-100',
  warning: 'border-amber-300 bg-amber-50 text-amber-900 dark:border-amber-700/70 dark:bg-amber-950/60 dark:text-amber-100',
  danger: 'border-red-300 bg-red-50 text-red-800 dark:border-red-700/70 dark:bg-red-950/60 dark:text-red-100',
  accent: 'border-accent-200 bg-accent-50 text-accent-700 dark:border-accent-500/50 dark:bg-accent-700/20 dark:text-accent-100',
  violet: 'border-violet-300 bg-violet-50 text-violet-800 dark:border-violet-700/70 dark:bg-violet-950/60 dark:text-violet-100',
  teal: 'border-teal-300 bg-teal-50 text-teal-800 dark:border-teal-700/70 dark:bg-teal-950/60 dark:text-teal-100',
};

export function Badge({ tone = 'neutral', children, title, className = '' }: { tone?: Tone; children: ReactNode; title?: string; className?: string }) {
  return (
    <span className={`badge ${TONE_CLASSES[tone]}${className ? ` ${className}` : ''}`} title={title}>
      {children}
    </span>
  );
}

export function PageHeader({ title, subtitle, actions }: { title: ReactNode; subtitle?: ReactNode; actions?: ReactNode }) {
  return (
    <header className="mb-5 flex flex-wrap items-end justify-between gap-3">
      <div className="min-w-0">
        <h1 className="text-2xl leading-tight sm:text-3xl">{title}</h1>
        {subtitle && <p className="muted mt-1 text-sm">{subtitle}</p>}
      </div>
      {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
    </header>
  );
}

export function Section({
  title,
  id,
  actions,
  children,
  className = '',
}: {
  title: ReactNode;
  id?: string;
  actions?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  const autoId = useId();
  const headingId = `${id ?? autoId}-h`;
  return (
    <section id={id} aria-labelledby={headingId} className={`card min-w-0 scroll-mt-5 p-4 sm:p-5 ${className}`}>
      <div className="mb-4 flex flex-wrap items-center justify-between gap-2 border-b border-stone-200/70 pb-2.5 dark:border-stone-800">
        <h2 id={headingId} className="text-lg">
          {title}
        </h2>
        {actions}
      </div>
      {children}
    </section>
  );
}

export function Loading({ label }: { label?: string }) {
  const { t } = useT();
  return (
    <div role="status" aria-live="polite" className="muted flex items-center gap-2 py-6 text-sm">
      <span className="inline-block h-3 w-3 animate-spin rounded-full border-2 border-stone-300 border-t-accent-500" aria-hidden="true" />
      {label ?? t('web.common.loading')}
    </div>
  );
}

/** ICU values from an error envelope's `details` (primitives; lists joined). */
export function detailValues(details: Record<string, unknown> | undefined): MessageValues {
  const out: MessageValues = {};
  for (const [k, v] of Object.entries(details ?? {})) {
    if (typeof v === 'string' || typeof v === 'number' || typeof v === 'boolean') out[k] = v;
    else if (Array.isArray(v)) out[k] = v.filter((x) => typeof x === 'string' || typeof x === 'number').join(', ');
  }
  return out;
}

/** True for a stale-revision conflict (core `ConflictError`, code `conflict`): "changed elsewhere — refresh". */
export function isStaleConflict(error: unknown): error is ApiError {
  return isApiError(error) && error.isConflict;
}

/** True for a passing / transient failure (no response status 0, or HTTP 5xx) where previously loaded data may stay on screen. */
export function isPassingError(error: unknown): boolean {
  return isApiError(error) && (error.status === 0 || error.status >= 500);
}

/** Error codes whose `details.reason` is a stable code, worded by `<prefix>.<reason>`. */
const REASON_TEXTS: Readonly<Record<string, string>> = {
  'point.invalid_transition': 'points.transition_error',
  'point.revise_refused': 'points.revise_error',
  'point.score_review_refused': 'points.score_review_error',
};

/**
 * Localized text for an API error:
 * 1. network failure / stale-revision `conflict` → web messages;
 * 2. an error whose `details.reason` is a stable code (`REASON_TEXTS`) → its worded reason, e.g.
 *    `point.invalid_transition` → `points.transition_error.<reason>`,
 *    `point.score_review_refused` → `points.score_review_error.<reason>`;
 * 3. `errors.<code>` formatted with the envelope's `details` (a `details.reason` code that has the label
 *    `errors.<code>.reason.<reason>` is replaced by that label);
 * 4. the server's own message (also when a placeholder value is missing).
 */
export function useErrorText(): (error: unknown) => string {
  const { t, tryT } = useT();
  return (error: unknown) => {
    if (isApiError(error)) {
      if (error.isNetwork) return t('web.error.network');
      if (error.isConflict) return t('web.error.conflict');
      const values = detailValues(error.details);
      const reasonPrefix = REASON_TEXTS[error.code];
      if (reasonPrefix && typeof error.details.reason === 'string') {
        const reason = tryT(`${reasonPrefix}.${error.details.reason}`, values);
        if (reason) return reason;
      }
      // a reason code with a catalog label (`errors.<code>.reason.<reason>`) is shown in words
      if (typeof error.details.reason === 'string') {
        const reason = tryT(`errors.${error.code}.reason.${error.details.reason}`, values);
        if (reason) values.reason = reason;
      }
      const text = tryT(`errors.${error.code}`, values) ?? tryT(`web.error.code.${error.code}`, values);
      if (text) return text;
      return error.message || t('web.error.generic');
    }
    return error instanceof Error && error.message ? error.message : t('web.error.generic');
  };
}

export function ErrorState({ error, onRetry }: { error: unknown; onRetry?: () => void }) {
  const { t } = useT();
  const text = useErrorText()(error);
  return (
    <div role="alert" className={`rounded-md border px-4 py-3 text-sm ${TONE_CLASSES.danger}`}>
      <p>{text}</p>
      {onRetry && (
        <button type="button" className="btn btn-sm mt-2" onClick={onRetry}>
          {t('web.common.retry')}
        </button>
      )}
    </div>
  );
}

/** Warning notice shown over previously loaded data after a passing background refresh failure. */
export function NotCurrentNotice({
  error,
  onRetry,
  className = '',
}: {
  error: unknown;
  onRetry?: () => void;
  className?: string;
}) {
  const { t } = useT();
  const text = useErrorText()(error);
  return (
    <div
      role="status"
      data-testid="not-current-notice"
      className={`flex flex-wrap items-center justify-between gap-2 rounded-md border px-3 py-2 text-xs ${TONE_CLASSES.warning}${className ? ` ${className}` : ''}`}
    >
      <div className="min-w-0">
        <p className="font-medium">{t('web.common.not_current')}</p>
        <p>{text}</p>
      </div>
      {onRetry && (
        <button type="button" className="btn btn-sm shrink-0" onClick={onRetry}>
          {t('web.common.retry')}
        </button>
      )}
    </div>
  );
}

export function EmptyState({ children }: { children: ReactNode }) {
  return (
    <p className="muted rounded-md border border-dashed border-stone-300 bg-stone-50/50 px-4 py-6 text-center text-sm dark:border-stone-700 dark:bg-stone-950/30">
      {children}
    </p>
  );
}

/** Horizontal meter; `value` and `max` in the same unit. */
export function Meter({
  value,
  max,
  label,
  tone = 'accent',
  valueText,
}: {
  value: number;
  max: number;
  label: string;
  tone?: 'accent' | 'warning' | 'danger' | 'success' | 'info';
  valueText?: string;
}) {
  const pct = max > 0 ? Math.max(0, Math.min(100, (value / max) * 100)) : 0;
  const fill = {
    accent: 'bg-accent-500',
    warning: 'bg-amber-500',
    danger: 'bg-red-500',
    success: 'bg-emerald-500',
    info: 'bg-sky-500',
  }[tone];
  return (
    <div
      role="meter"
      aria-label={label}
      aria-valuemin={0}
      aria-valuemax={max}
      aria-valuenow={value}
      aria-valuetext={valueText}
      className="h-2 w-full overflow-hidden rounded-full bg-stone-200 dark:bg-stone-800"
    >
      <div className={`h-full rounded-full ${fill} transition-[width] duration-500`} style={{ width: `${pct}%` }} />
    </div>
  );
}

/** Where Tab stops inside `node`: once in a group of radio buttons, at the checked one. */
function tabStops(node: HTMLElement | null): HTMLElement[] {
  const isRadio = (el: HTMLElement): el is HTMLInputElement => el instanceof HTMLInputElement && el.type === 'radio';
  const all = Array.from(
    node?.querySelectorAll<HTMLElement>('button, [href], input, select, textarea, [tabindex]:not([tabindex="-1"])') ?? [],
  ).filter((el) => !el.hasAttribute('disabled'));
  return all.filter((el) => !isRadio(el) || el.checked || !all.some((other) => isRadio(other) && other.name === el.name && other.checked));
}

/** Move the focus to the first field (or button) of a dialog; false: it has none yet, and its frame gets the focus. */
function enter(node: HTMLElement | null): boolean {
  const stops = tabStops(node);
  const first = stops.find((el) => el.tagName !== 'BUTTON') ?? stops[0];
  (first ?? node)?.focus();
  return first !== undefined;
}

/** Accessible modal dialog: focus moves in on open, Escape closes, Tab cycles inside, focus returns on close. */
export function Dialog({
  open,
  title,
  onClose,
  children,
  footer,
  wide = false,
}: {
  open: boolean;
  title: ReactNode;
  onClose: () => void;
  children: ReactNode;
  footer?: ReactNode;
  /** For a document to read. */
  wide?: boolean;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const titleId = useId();
  const onCloseRef = useRef(onClose);
  const entered = useRef(false);
  useEffect(() => {
    onCloseRef.current = onClose;
  });

  useEffect(() => {
    if (!open) return;
    const previous = document.activeElement as HTMLElement | null;
    const node = ref.current;
    entered.current = enter(node);
    const onKey = (e: KeyboardEvent) => {
      if (isComposing(e)) return;
      if (e.key === 'Escape') {
        e.preventDefault();
        onCloseRef.current();
      } else if (e.key === 'Tab') {
        const stops = tabStops(node);
        const [from, to] = e.shiftKey ? [stops[0], stops.at(-1)] : [stops.at(-1), stops[0]];
        const at = document.activeElement;
        // on the frame, or nowhere since the focused element is gone: Tab must not go on behind the dialog
        if (at !== from && at !== node && at !== document.body) return;
        e.preventDefault();
        to?.focus();
      }
    };
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('keydown', onKey);
      previous?.focus?.();
    };
  }, [open]);

  useEffect(() => {
    // the fields were still loading when the dialog opened
    if (open && !entered.current && document.activeElement === ref.current) entered.current = enter(ref.current);
  });

  if (!open) return null;
  return createPortal(
    <div className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-stone-900/40 p-4 pt-[10vh] backdrop-blur-[1px]">
      <div className="absolute inset-0" aria-hidden="true" onClick={onClose} />
      <div
        ref={ref}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        tabIndex={-1}
        className={`card relative w-full p-5 shadow-xl ${wide ? 'max-w-4xl' : 'max-w-lg'}`}
      >
        <h2 id={titleId} className="mb-4 break-words text-xl">
          {title}
        </h2>
        {children}
        {footer && <div className="mt-5 flex flex-wrap justify-end gap-2">{footer}</div>}
      </div>
    </div>,
    document.body,
  );
}

/** Label + control + visible hint; the hint is linked to the control with `aria-describedby`. */
export function Field({
  label,
  hint,
  children,
  htmlFor,
}: {
  label: ReactNode;
  hint?: ReactNode;
  children: ReactNode;
  htmlFor: string;
}) {
  const hintId = `${htmlFor}-hint`;
  const control =
    hint && isValidElement(children)
      ? cloneElement(children as ReactElement<{ 'aria-describedby'?: string }>, {
          'aria-describedby': [(children.props as { 'aria-describedby'?: string })['aria-describedby'], hintId].filter(Boolean).join(' '),
        })
      : children;
  return (
    <div className="mb-3 min-w-0">
      <label className="label" htmlFor={htmlFor}>
        {label}
      </label>
      {control}
      {hint && (
        <p id={hintId} className="muted mt-1 text-xs break-words">
          {hint}
        </p>
      )}
    </div>
  );
}
