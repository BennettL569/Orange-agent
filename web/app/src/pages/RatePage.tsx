import { useEffect, useId, useRef, useState, type FormEvent, type ReactNode } from 'react';
import { Link, useParams } from 'react-router';
import { isApiError, type BlindCard, type BlindWork, type NextToRate, type RatingResult, type WorkspaceId } from '@orange/sdk';
import { useJudgement, useNextRating, usePointAction, useRatePoint, useSkipRating } from '../api/hooks';
import { useReadOnly } from '../api/useReadOnly';
import { ConclusionBadge } from '../components/domain';
import { ImportedReasons, PassedOnText } from '../components/PassedOnText';
import { isSaveKey, RatingFields, ratingWords, type RatingDraft } from '../components/RatingDialog';
import { MyRatings, RatingTable, useTableHeading } from '../components/RatingOverview';
import { ErrorState, isStaleConflict, Loading, NotCurrentNotice, PageHeader, TONE_CLASSES, useErrorText } from '../components/ui';
import { useVenueName } from '../components/venueNames';
import { useT } from '../i18n/useT';
import { safeHttpUrl, workKeyUrl } from '../lib/safeUrl';
import { useMarkScoresSeen, useScoreSeen } from '../lib/scoresSeen';
import { usePageTitle } from '../lib/usePageTitle';

type OpenCard = NextToRate & { pid: string; digest: string; ticket: string; card: BlindCard };
const isOpen = (next: NextToRate | null | undefined): next is OpenCard => Boolean(next?.pid && next.card);

/** What was typed about a research point that could not be rated any more. */
type Left = { card: OpenCard; draft: RatingDraft; deleted: boolean };

/**
 * Blind rating (`/w/:ws/points/rate`): one new research point after the other as a colleague would see it. Until
 * the answer is saved the page shows neither its id nor anything Orange thinks of it, and asks the server for
 * nothing else about it. Below: the user's ratings, how the blind ones compare, and what the explorers are told.
 */
export function RatePage() {
  const { ws = '' } = useParams();
  const { t } = useT();
  const next = useNextRating(ws);
  // the card on the screen: whatever is loaded meanwhile, it stays until the user goes on
  const [card, setCard] = useState<OpenCard | null>(null);
  const [notice, setNotice] = useState<'changed' | Left | null>(null);
  const [moved, setMoved] = useState(false);
  const noticed = useRef<HTMLDivElement>(null);
  // the heading of a new card takes the focus, and may push the notice above it out of view
  useEffect(() => {
    // nothing is returned: Chrome answers with a promise, which React would call as the clean-up
    noticed.current?.scrollIntoView?.({ block: 'nearest' });
  }, [notice, card]);
  usePageTitle(t('web.rate.title'), ws);
  if (!card && isOpen(next.data) && !next.isFetching) setCard(next.data);

  const show = (following: NextToRate) => {
    setMoved(true);
    setCard(isOpen(following) ? following : null);
  };
  /** Ask for the card that is due now; on a failure the present one stays. */
  const load = async (): Promise<NextToRate | null> => {
    const { data, isError } = await next.refetch();
    if (isError || !data) return null;
    show(data);
    return data;
  };
  const goOn = (following?: NextToRate) => {
    setNotice(null);
    if (following) show(following);
    else void load();
  };
  /** The point was changed or deleted while it was read. */
  const outdated = async (left: Left) => {
    const now = await load();
    if (now) setNotice(now.pid === left.card.pid ? 'changed' : left);
  };

  return (
    <div className="grid grid-cols-1 gap-5">
      <nav aria-label={t('web.common.breadcrumb')} className="text-sm">
        <Link to={`/w/${encodeURIComponent(ws)}/points`}>← {t('web.nav.points')}</Link>
      </nav>
      <div>
        <PageHeader title={t('web.rate.title')} subtitle={card ? t('web.rate.intro') : undefined} />
        {notice && (
          <div role="alert" ref={noticed} className={`mb-4 scroll-mt-5 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.warning}`}>
            {notice === 'changed' ? t('errors.point.rating_changed') : <LeftSet ws={ws} left={notice} />}
          </div>
        )}
        {next.isError && (card ? <NotCurrentNotice className="mb-4" error={next.error} onRetry={() => goOn()} /> : <ErrorState error={next.error} onRetry={() => void next.refetch()} />)}
        {card ? (
          // the words typed about a point stay when its text changed
          <RateCard key={card.pid} ws={ws} next={card} focus={moved} loading={next.isFetching} onNext={goOn} onOutdated={(draft, deleted) => void outdated({ card, draft, deleted })} />
        ) : (
          !next.isError && (next.data && !next.isFetching ? <NothingWaits next={next.data} focus={moved} /> : <Loading />)
        )}
      </div>
      <Overview ws={ws} folded={card !== null || next.isPending || isOpen(next.data)} />
    </div>
  );
}

/** The point is not in the set any more: its name and the user's own words, to copy. */
function LeftSet({ ws, left: { card, draft, deleted } }: { ws: WorkspaceId; left: Left }) {
  const { t } = useT();
  const words = Object.values(ratingWords(draft));
  return (
    <div className="grid gap-2 [overflow-wrap:anywhere]">
      <p>{t(deleted ? 'web.rate.left_deleted' : 'web.rate.left_set', { title: card.card.title })}</p>
      {words.length > 0 && <p>{t('web.rate.left_words')}</p>}
      {words.map((text, i) => (
        <p key={i} className="border-l-2 pl-3 whitespace-pre-wrap select-all">
          {text}
        </p>
      ))}
      {!deleted && (
        <p>
          {words.length > 0 && t('web.rate.left_keep')}{' '}
          {/* in a new tab: the words stay here */}
          <a href={`/w/${encodeURIComponent(ws)}/points/${card.pid}`} target="_blank" rel="noopener noreferrer">
            {t('web.rate.open', { id: card.pid })}
          </a>
        </p>
      )}
    </div>
  );
}

function NothingWaits({ next, focus }: { next: NextToRate; focus: boolean }) {
  const { t } = useT();
  const ref = useRef<HTMLParagraphElement>(null);
  useEffect(() => {
    if (focus) ref.current?.focus();
  }, [focus]);
  return (
    <p ref={ref} tabIndex={-1} className="card p-4 text-sm outline-none sm:p-5" data-testid="nothing-waits">
      {next.done > 0 && next.job_id ? t('points.rating.set_done', { job: next.job_id }) : t('points.rating.nothing')}
    </p>
  );
}

function RateCard({ ws, next, focus, loading, onNext, onOutdated }: { ws: WorkspaceId; next: OpenCard; focus: boolean; loading: boolean; onNext: (following?: NextToRate) => void; onOutdated: (draft: RatingDraft, deleted: boolean) => void }) {
  const { t, formatDate } = useT();
  const errorText = useErrorText();
  const { readOnly, hint } = useReadOnly(ws);
  const rate = useRatePoint(ws);
  const skip = useSkipRating(ws);
  const [draft, setDraft] = useState<RatingDraft>({ answer: null, reason: '', known_work: '' });
  const seenHere = useScoreSeen(ws, next.pid);
  const seenOn = next.seen_on ?? seenHere;
  const [said, setSaid] = useState<boolean | null>(null); // the user's own word about it
  const unknown = seenOn === null && next.score_seen === 'unknown'; // then the user has to say it
  const seen = said ?? (unknown ? null : seenOn !== null);
  const heading = useRef<HTMLHeadingElement>(null);
  const id = useId();
  useEffect(() => {
    if (focus) heading.current?.focus();
  }, [focus, next.digest]);

  const result = rate.data;
  const busy = rate.isPending || skip.isPending || loading;
  const save = () => {
    if (!draft.answer || seen === null || busy || readOnly) return;
    rate.mutate(
      { pid: next.pid, answer: draft.answer, ...ratingWords(draft), digest: next.digest, ticket: next.ticket, seen_before: seen },
      {
        onError: (error) => {
          if (!isApiError(error) || (error.code !== 'point.rating_changed' && error.code !== 'point.not_found')) return;
          setDraft((now) => ({ ...now, answer: null })); // about a text that is gone: the new one is asked for
          rate.reset();
          onOutdated(draft, error.code === 'point.not_found');
        },
      },
    );
  };
  const pass = (body: Parameters<typeof skip.mutate>[0]) => skip.mutate(body, { onSuccess: (following) => onNext(following) });
  const button = { type: 'button', className: 'btn', disabled: busy || readOnly, title: readOnly ? hint : undefined } as const;
  const failure = rate.error ?? skip.error;
  return (
    <article className="card p-4 [overflow-wrap:anywhere] sm:p-5" aria-labelledby={`${id}-title`} data-testid="rate-card">
      <p className="muted mb-1 text-sm" data-testid="rate-progress">
        {t('web.rate.progress', { n: next.done + 1, size: next.size })}
      </p>
      <h2 id={`${id}-title`} ref={heading} tabIndex={-1} className="mb-4 text-xl outline-none sm:text-2xl">
        {next.card.title}
      </h2>
      <CardText card={next.card} />
      <div className="mt-5 border-t border-stone-200 pt-5 dark:border-stone-700">
        {result ? (
          <Outcome ws={ws} result={result} loading={loading} onNext={() => onNext()} />
        ) : (
          <form
            className="max-w-3xl text-sm"
            onSubmit={(e: FormEvent) => {
              e.preventDefault();
              save();
            }}
            onKeyDown={(e) => {
              // only Cmd/Ctrl+Enter: a stray Enter would show Orange's view too early
              if (e.key !== 'Enter' || !(isSaveKey(e) || e.target instanceof HTMLInputElement)) return;
              e.preventDefault();
              if (isSaveKey(e)) save();
            }}
          >
            <RatingFields ws={ws} value={draft} onChange={setDraft} />
            {unknown ? (
              <fieldset className="mb-4" aria-describedby={`${id}-seen`}>
                <legend className="mb-1 font-medium">{t('web.rate.seen_question')}</legend>
                <div className="flex flex-wrap gap-x-5 gap-y-1">
                  {([true, false] as const).map((value) => (
                    <label key={String(value)} className="flex items-center gap-2">
                      <input type="radio" name={`${id}-seen`} checked={said === value} onChange={() => setSaid(value)} />
                      {t(value ? 'web.rate.seen_yes' : 'web.rate.seen_no')}
                    </label>
                  ))}
                </div>
                <p id={`${id}-seen`} className="muted mt-1 text-xs">
                  {t('web.rate.seen_unknown')}
                </p>
              </fieldset>
            ) : (
              <div className="mb-4">
                <label className="flex items-start gap-2">
                  <input type="checkbox" className="mt-0.5" checked={seen ?? false} onChange={(e) => setSaid(e.target.checked)} aria-describedby={`${id}-seen`} />
                  {t('web.rate.seen')}
                </label>
                <p id={`${id}-seen`} className="muted mt-1 ml-5 text-xs">
                  {seenOn && <span className="block">{t('web.rate.seen_on', { date: formatDate(seenOn, { year: 'numeric', month: 'short', day: 'numeric' }) })}</span>}
                  <span className="block">{t('web.rate.seen_hint')}</span>
                </p>
              </div>
            )}
            {failure && (
              <p role="alert" className={`mb-3 rounded-md border px-3 py-2 ${TONE_CLASSES.danger}`}>
                {errorText(failure)}
              </p>
            )}
            <div className="flex flex-wrap gap-2">
              <button {...button} type="submit" className="btn btn-primary" disabled={!draft.answer || seen === null || busy || readOnly}>
                {t('web.rate.save')}
              </button>
              <button {...button} aria-describedby={`${id}-skip`} onClick={() => pass({ pid: next.pid })}>
                {t('web.rate.skip')}
              </button>
              <button {...button} aria-describedby={`${id}-skip`} onClick={() => pass({ rest: true, ...(next.job_id ? { job_id: next.job_id } : {}) })}>
                {t('web.rate.enough')}
              </button>
            </div>
            <p id={`${id}-skip`} className="muted mt-2 text-xs">
              {t('web.rate.skip_hint')}
            </p>
          </form>
        )}
      </div>
    </article>
  );
}

/** Plain text only: agents and the web wrote it. */
function CardText({ card }: { card: BlindCard }) {
  const { t } = useT();
  const resources = [card.datasets.join(t('points.view.list_separator')), card.compute].filter(Boolean).join('\n');
  const rows: [string, string][] = [
    ['web.point.field.problem', card.problem],
    ['web.point.field.hypothesis', card.hypothesis],
    ['web.point.field.motivation', card.motivation],
    ['web.point.field.claimed_delta', card.claimed_delta],
    ['web.point.field.method', card.method],
    ['points.rating.heading.mve_plan', card.mve_plan],
    ['points.rating.heading.resources', resources],
  ];
  return (
    <dl className="grid max-w-3xl gap-3 text-sm">
      {rows
        .filter(([, text]) => text)
        .map(([key, text]) => (
          <div key={key}>
            <dt className="label">{t(key)}</dt>
            <dd className="leading-relaxed whitespace-pre-line">{text}</dd>
          </div>
        ))}
      <div>
        <dt className="label">{t('points.view.heading.closest_work')}</dt>
        <dd>
          {card.closest_work.length === 0 ? (
            <p>{t('points.rating.no_works')}</p>
          ) : (
            <ul className="list-disc pl-5">
              {card.closest_work.map((work) => (
                <li key={work.key}>
                  <Work work={work} />
                </li>
              ))}
            </ul>
          )}
        </dd>
      </div>
    </dl>
  );
}

function Work({ work }: { work: BlindWork }) {
  const href = safeHttpUrl(work.url) ?? workKeyUrl(work.key);
  const where = [work.venue, work.year].filter(Boolean).join(' · ');
  return (
    <span>
      {href ? (
        <a href={href} target="_blank" rel="noopener noreferrer">
          {work.title}
        </a>
      ) : (
        work.title
      )}{' '}
      {where && <span className="muted text-xs">{where}</span>}
    </span>
  );
}

/** The user's answer next to Orange's view, and what can be done with the point now. */
function Outcome({ ws, result, loading, onNext }: { ws: WorkspaceId; result: RatingResult; loading: boolean; onNext: () => void }) {
  const { t, tryT, formatScore } = useT();
  const venueName = useVenueName(ws);
  const { rating, orange, point } = result;
  const top = useRef<HTMLParagraphElement>(null);
  const open = useRef<HTMLAnchorElement>(null);
  const following = useRef<HTMLButtonElement>(null);
  useEffect(() => top.current?.focus(), []);
  useMarkScoresSeen(ws, [point.id]); // it may be offered again after a rollback
  // the reason may be about another venue than the score
  const args = { ...orange.args, ...(typeof orange.args.target === 'string' ? { target: venueName(orange.args.target) } : {}) };
  const score =
    orange.composite === null
      ? null
      : orange.target
        ? t('points.rating.score', { score: formatScore(orange.composite), target: venueName(orange.target) })
        : t('points.rating.score_no_target', { score: formatScore(orange.composite) });
  return (
    <div className="grid gap-4 text-sm" data-testid="rate-outcome">
      <p ref={top} tabIndex={-1} className="font-medium outline-none">
        {t('web.rate.result')}
      </p>
      <div className="grid gap-4 sm:grid-cols-2">
        <Column title={t('points.rating.your_answer')}>
          <p>
            <strong>{t(`points.rating.answer.${rating.answer}`)}</strong>
          </p>
          {rating.reason && <p>{t('web.rate.why', { text: rating.reason })}</p>}
          {rating.known_work && <p>{t('web.rate.work', { text: rating.known_work })}</p>}
        </Column>
        <Column title={t('points.rating.orange_view')}>
          <p className="flex flex-wrap items-center gap-x-2 gap-y-1">
            <ConclusionBadge value={orange.conclusion} />
            {score && <span>{score}</span>}
            <span>{t(orange.checked ? 'points.rating.checked' : 'points.rating.early')}</span>
          </p>
          <p>{tryT(orange.reason_key, args)}</p>
          {orange.defect && <p>{t(`points.rating.defect.${orange.defect.state}`, { text: orange.defect.statement })}</p>}
          {orange.closest_work && (
            <p>
              {t('points.rating.closest_work')} <Work work={orange.closest_work} />
            </p>
          )}
        </Column>
      </div>
      {point.status === 'candidate' && rating.answer !== 'unsure' && <p>{t(rating.answer === 'worth' ? 'points.rating.not_retired' : 'points.rating.not_verified_alone')}</p>}
      <div className="flex flex-wrap items-center gap-2">
        <FollowUp ws={ws} result={result} onDone={() => following.current?.focus()} onChanged={() => open.current?.focus()} />
        <Link ref={open} className="btn" to={`/w/${encodeURIComponent(ws)}/points/${encodeURIComponent(point.id)}`}>
          {t('web.rate.open', { id: point.id })}
        </Link>
        <button ref={following} type="button" className="btn btn-primary" disabled={loading} onClick={onNext}>
          {t('web.rate.next')}
        </button>
      </div>
    </div>
  );
}

function Column({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="grid content-start gap-2 rounded-md border border-stone-200 p-3 dark:border-stone-700">
      <h3 className="label mb-0">{title}</h3>
      {children}
    </section>
  );
}

/**
 * One click with the reason just given: archive for good, or have Orange verify it first. `onChanged`: the point has
 * changed since the answer, so the user has to look at it first.
 */
function FollowUp({ ws, result, onDone, onChanged }: { ws: WorkspaceId; result: RatingResult; onDone: () => void; onChanged: () => void }) {
  const { t } = useT();
  const errorText = useErrorText();
  const { readOnly, hint } = useReadOnly(ws);
  const action = usePointAction(ws);
  const { rating, point } = result;
  const archive = rating.answer === 'not_worth' && point.status !== 'archived';
  const pin = rating.answer === 'worth' && point.status === 'candidate';
  if (!archive && !pin) return null;
  if (action.isSuccess) {
    return (
      <p role="status" className="w-full">
        {t(archive ? 'web.points.archive.done_blocked' : 'web.points.action_done.pin', { id: point.id })}
      </p>
    );
  }
  if (isStaleConflict(action.error)) {
    return (
      <p role="alert" className={`w-full rounded-md border px-3 py-2 ${TONE_CLASSES.warning}`}>
        {t('web.rate.changed_meanwhile', { id: point.id })}
      </p>
    );
  }
  const run = () =>
    action.mutate(
      archive ? { point, action: 'archive', extra: { ...(rating.reason ? { reason: rating.reason } : {}), negative_memory: true } } : { point, action: 'pin' },
      { onSuccess: onDone, onError: (error) => isStaleConflict(error) && onChanged() },
    );
  return (
    <>
      <button type="button" className={`btn ${archive ? 'btn-danger' : ''}`} disabled={action.isPending || readOnly} title={readOnly ? hint : undefined} onClick={run}>
        {t(!archive ? 'web.rate.pin' : rating.reason ? 'web.rate.archive' : 'web.points.archive.never_again')}
      </button>
      {action.isError && (
        <p role="alert" className={`w-full rounded-md border px-3 py-2 ${TONE_CLASSES.danger}`}>
          {errorText(action.error)}
        </p>
      )}
    </>
  );
}

/** What the user's answers add up to; folded while a card is open, or may still come. */
function Overview({ ws, folded }: { ws: WorkspaceId; folded: boolean }) {
  const { t } = useT();
  const judgement = useJudgement(ws);
  const [listShown, setListShown] = useState(!folded);
  const view = judgement.data;
  if (!view) return judgement.isError ? <ErrorState error={judgement.error} onRetry={() => void judgement.refetch()} /> : null;
  return (
    <>
      {view.imported?.mine === null && (
        <div className="card p-4 text-sm sm:p-5">
          <ImportedReasons ws={ws} imported={view.imported} />
        </div>
      )}
      <Fold title={t('web.rate.mine')} open={!folded} testId="my-ratings" onToggle={setListShown}>
        <MyRatings ws={ws} ratings={view.ratings} shown={listShown} />
      </Fold>
      {view.ratings.length > 0 && <TableFold ws={ws} table={view.table} open={!folded} />}
      <Fold title={t('web.settings.research.reasons_text')} open={!folded} testId="reasons">
        <PassedOnText ws={ws} />
      </Fold>
    </>
  );
}

function TableFold({ ws, table, open }: { ws: WorkspaceId; table: Parameters<typeof RatingTable>[0]['table']; open: boolean }) {
  return (
    <Fold title={useTableHeading(ws, table)} open={open} testId="comparison">
      <RatingTable ws={ws} table={table} />
    </Fold>
  );
}

function Fold({ title, open, testId, onToggle, children }: { title: string; open: boolean; testId: string; onToggle?: (open: boolean) => void; children: ReactNode }) {
  return (
    <details open={open} onToggle={(e) => onToggle?.(e.currentTarget.open)} className="card min-w-0 p-4 sm:p-5" data-testid={testId}>
      <summary className="cursor-pointer">
        <h2 className="inline text-lg">{title}</h2>
      </summary>
      <div className="mt-4">{children}</div>
    </details>
  );
}
