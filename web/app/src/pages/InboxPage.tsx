import { useEffect, useId, useState, type FormEvent } from 'react';
import { Link, useLocation, useParams, useSearchParams } from 'react-router';
import { stripOptionNumber, type AnswerRequest, type Question, type WorkspaceId } from '@orange/sdk';
import { useAnswerQuestion, useQuestions } from '../api/hooks';
import { useReadOnly } from '../api/useReadOnly';
import { useToast } from '../components/Toasts';
import { Badge, EmptyState, ErrorState, Loading, PageHeader, Section, useErrorText } from '../components/ui';
import { useT } from '../i18n/useT';
import { usePageTitle } from '../lib/usePageTitle';

/**
 * The answer body: a chosen option, free text, or both — the option plus a note
 * (`"<option> — <note>"` with `option_index`, which core accepts because it names no other option).
 * The option is sent exactly as the server listed it (numbers are only added for display).
 */
export function answerBody(options: readonly string[], choice: number | null, text: string): AnswerRequest | null {
  const note = text.trim();
  if (choice !== null && options[choice] !== undefined) {
    const option = options[choice]!;
    return { answer: note ? `${option} — ${note}` : option, option_index: choice };
  }
  return note ? { answer: note } : null;
}

/**
 * A scope question (the domain scan's "which sub-directions?") takes several options: one picked
 * option is sent like a single choice, several as their numbers (`"1,3"`, plus `" — note"`), which
 * the server applies to the direction at once.
 */
export function scopeAnswerBody(options: readonly string[], picked: readonly number[], text: string): AnswerRequest | null {
  const chosen = [...new Set(picked)].filter((i) => options[i] !== undefined).sort((a, b) => a - b);
  if (chosen.length === 1) return answerBody(options, chosen[0]!, text);
  const note = text.trim();
  if (chosen.length === 0) return note ? { answer: note } : null;
  const numbers = chosen.map((i) => i + 1).join(',');
  return { answer: note ? `${numbers} — ${note}` : numbers };
}

/** Whether the question lets the user pick several options (the scope question of a domain scan). */
export const isMultiChoice = (q: Pick<Question, 'category' | 'options'>): boolean => q.category === 'scope' && q.options.length > 1;

/** Blocking questions first, then oldest first (plan §5.6). */
export function sortInbox(questions: readonly Question[]): Question[] {
  return [...questions].sort((a, b) => Number(b.blocking) - Number(a.blocking) || a.created_at.localeCompare(b.created_at));
}

export function InboxPage() {
  const { ws = '' } = useParams();
  const { t } = useT();
  const [params, setParams] = useSearchParams();
  const pointFilter = params.get('point');
  const open = useQuestions(ws, 'open');
  const answered = useQuestions(ws, 'answered');
  const { hash } = useLocation();
  usePageTitle(t('web.inbox.title'), ws);

  // Deep links (overview → inbox#Q0003): scroll once the questions are rendered.
  const loaded = open.isSuccess && answered.isSuccess;
  useEffect(() => {
    if (!loaded || !hash) return;
    const target = document.getElementById(decodeURIComponent(hash.slice(1)));
    if (!target) return;
    target.scrollIntoView?.({ block: 'start' });
    target.focus?.({ preventScroll: true });
  }, [loaded, hash]);

  const openList = sortInbox((open.data ?? []).filter((q) => !pointFilter || q.point_id === pointFilter));
  const answeredList = [...(answered.data ?? [])]
    .filter((q) => !pointFilter || q.point_id === pointFilter)
    .sort((a, b) => (b.answered_at ?? b.created_at).localeCompare(a.answered_at ?? a.created_at));

  return (
    <>
      <PageHeader
        title={t('web.inbox.title')}
        subtitle={t('web.inbox.subtitle')}
        actions={
          pointFilter && (
            <span className="inline-flex items-center gap-2 text-sm">
              <Badge tone="accent">{t('web.inbox.filtered_by', { id: pointFilter })}</Badge>
              <button type="button" className="btn btn-sm" onClick={() => setParams({}, { replace: true })}>
                {t('web.inbox.clear_filter')}
              </button>
            </span>
          )
        }
      />
      <div className="grid grid-cols-1 gap-6">
        <section aria-labelledby="inbox-open">
          <h2 id="inbox-open" className="mb-3 text-lg">
            {t('web.inbox.open', { count: openList.length })}
          </h2>
          {open.isPending ? (
            <Loading />
          ) : open.isError ? (
            <ErrorState error={open.error} onRetry={() => void open.refetch()} />
          ) : openList.length === 0 ? (
            <EmptyState>{t('web.inbox.empty')}</EmptyState>
          ) : (
            <ul className="grid gap-4">
              {openList.map((q) => (
                <li key={q.id}>
                  <QuestionCard ws={ws} question={q} />
                </li>
              ))}
            </ul>
          )}
        </section>

        <Section title={t('web.inbox.answered')}>
          {answered.isPending ? (
            <Loading />
          ) : answeredList.length === 0 ? (
            <EmptyState>{t('web.inbox.no_answered')}</EmptyState>
          ) : (
            <ul className="divide-y divide-stone-100 dark:divide-stone-800">
              {answeredList.map((q) => (
                <li key={q.id} id={q.id} tabIndex={-1} className="py-3 text-sm first:pt-0 last:pb-0" data-testid={`answered-${q.id}`}>
                  <p className="font-medium">{q.text}</p>
                  <p className="mt-1">
                    <span className="muted">{t('web.inbox.your_answer')}</span> {q.answer}
                  </p>
                  <QuestionMeta ws={ws} question={q} />
                </li>
              ))}
            </ul>
          )}
        </Section>
      </div>
    </>
  );
}

function QuestionMeta({ ws, question: q }: { ws: WorkspaceId; question: Question }) {
  const { t, label, formatDate } = useT();
  const base = `/w/${encodeURIComponent(ws)}`;
  return (
    <p className="muted mt-1 flex flex-wrap gap-x-3 text-xs">
      <span className="font-mono">{q.id}</span>
      <span>{label(`questions.category.${q.category}`)}</span>
      {q.point_id && <Link to={`${base}/points/${encodeURIComponent(q.point_id)}`}>{t('web.inbox.about_point', { id: q.point_id })}</Link>}
      {q.job_id && <Link to={`${base}/explore/${encodeURIComponent(q.job_id)}`}>{t('web.inbox.from_job', { id: q.job_id })}</Link>}
      <time dateTime={q.created_at}>{formatDate(q.created_at)}</time>
    </p>
  );
}

/** One open question: why it is asked, option buttons or free text → POST …/answer. */
export function QuestionCard({ ws, question: q }: { ws: WorkspaceId; question: Question }) {
  const { t } = useT();
  const toast = useToast();
  const errorText = useErrorText();
  const answer = useAnswerQuestion(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const [choice, setChoice] = useState<number | null>(null);
  const [picked, setPicked] = useState<number[]>([]);
  const [text, setText] = useState('');
  const multi = isMultiChoice(q);
  const togglePick = (i: number) => setPicked((cur) => (cur.includes(i) ? cur.filter((x) => x !== i) : [...cur, i]));
  const groupId = useId();
  const textId = useId();

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (readOnly) return;
    const body = multi ? scopeAnswerBody(q.options, picked, text) : answerBody(q.options, choice, text);
    if (!body) return;
    answer.mutate(
      { qid: q.id, body },
      {
        onSuccess: () => toast.push({ kind: 'success', message: t('web.inbox.answered_toast', { id: q.id }) }),
      },
    );
  };

  return (
    <article
      id={q.id}
      tabIndex={-1}
      aria-labelledby={`${q.id}-text`}
      className={`card scroll-mt-4 p-4 sm:p-5 ${q.blocking ? 'border-l-4 border-l-amber-500' : ''}`}
      data-testid={`question-${q.id}`}
    >
      <div className="mb-2 flex flex-wrap items-center gap-2">
        {q.blocking ? <Badge tone="warning">{t('web.inbox.blocking')}</Badge> : <Badge>{t('web.inbox.non_blocking')}</Badge>}
      </div>
      <h3 id={`${q.id}-text`} className="font-sans text-base font-semibold">
        {q.text}
      </h3>
      <p className="mt-1 text-sm">
        <span className="muted">{t('web.inbox.why')}</span> {q.why}
      </p>
      <QuestionMeta ws={ws} question={q} />

      <form onSubmit={submit} className="mt-3 grid gap-3">
        {multi && (
          <fieldset className="grid gap-1.5" data-testid={`scope-options-${q.id}`}>
            <legend id={groupId} className="label">
              {t('web.inbox.options_several')}
            </legend>
            {q.options.map((opt, i) => (
              <label
                key={`${i}-${opt}`}
                className={`flex cursor-pointer items-start gap-2 rounded-md border px-3 py-2 text-sm transition-colors ${
                  picked.includes(i)
                    ? 'border-accent-500 bg-accent-50 dark:border-accent-500/80 dark:bg-accent-700/15'
                    : 'border-stone-200 hover:bg-stone-50 dark:border-stone-700 dark:hover:bg-stone-800/70'
                }`}
              >
                <input type="checkbox" className="mt-0.5" checked={picked.includes(i)} onChange={() => togglePick(i)} />
                <span>
                  <span className="font-medium tabular-nums">{i + 1}.</span> {stripOptionNumber(opt)}
                </span>
              </label>
            ))}
          </fieldset>
        )}
        {!multi && q.options.length > 0 && (
          <div role="radiogroup" aria-labelledby={groupId} className="grid gap-1.5">
            <span id={groupId} className="label">
              {t('web.inbox.options')}
            </span>
            {q.options.map((opt, i) => (
              <label
                key={`${i}-${opt}`}
                className={`flex cursor-pointer items-start gap-2 rounded-md border px-3 py-2 text-sm transition-colors ${
                  choice === i
                    ? 'border-accent-500 bg-accent-50 dark:border-accent-500/80 dark:bg-accent-700/15'
                    : 'border-stone-200 hover:bg-stone-50 dark:border-stone-700 dark:hover:bg-stone-800/70'
                }`}
              >
                <input type="radio" name={`opt-${q.id}`} className="mt-0.5" checked={choice === i} onChange={() => setChoice(i)} />
                {/* Clients number the options (answers may refer to them, e.g. "1,3"); servers never do. */}
                <span>
                  <span className="font-medium tabular-nums">{i + 1}.</span> {stripOptionNumber(opt)}
                </span>
              </label>
            ))}
          </div>
        )}
        {choice !== null && (
          <button type="button" className="btn btn-ghost btn-sm justify-self-start" onClick={() => setChoice(null)}>
            {t('web.inbox.clear_choice')}
          </button>
        )}
        <div>
          <label htmlFor={textId} className="label">
            {q.options.length === 0
              ? t('web.inbox.free_text')
              : choice !== null || picked.length > 0
                ? t('web.inbox.note')
                : t('web.inbox.free_text_or')}
          </label>
          <textarea id={textId} className="input min-h-16" value={text} onChange={(e) => setText(e.target.value)} rows={2} />
        </div>
        {answer.isError && (
          <p role="alert" className="text-sm text-red-700 dark:text-red-300">
            {errorText(answer.error)}
          </p>
        )}
        <div>
          <button type="submit" className="btn btn-primary" disabled={answer.isPending || readOnly || (choice === null && picked.length === 0 && !text.trim())} title={readOnly ? hint : undefined}>
            {t('web.inbox.submit')}
          </button>
        </div>
      </form>
    </article>
  );
}
