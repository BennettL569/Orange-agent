import type {
  BlindWork,
  ConclusionValue,
  JudgementTable,
  JudgementView,
  NextToRate,
  OrangeEvent,
  OrangeView,
  PointRating,
  RateRequest,
  RatingAnswer,
  RatingResult,
  SkipRatingRequest,
} from '@orange/sdk';
import type { MockPoint } from './fixtures';

/** What the mock keeps about ratings, besides `ratings` of each point. */
export function createRatingsState() {
  return {
    /** The latest finished exploration that created research points, and these points. */
    set: { job_id: 'J0006' as string | null, ids: ['P0002', 'P0005'] },
    /** Points the user did something with: not offered, and never rated blind any more. */
    touched: new Set<string>(),
    skipped: new Set<string>(),
    /** What the user had written about a point when they said "do not pass on". */
    heldBack: new Map<string, string[]>(),
    /** When a point was first shown with its score, and points older than that record. */
    seen: new Map<string, string>(),
    olderThanRecord: new Set<string>(),
    /** When the archive reason was typed (event number); a reason of the fixtures is the oldest. */
    archived: new Map<string, number>(),
  };
}

const SET_SIZE = 5;
const LABELS: Record<RatingAnswer, string> = { worth: 'worth a week of work', not_worth: 'not worth a week of work', unsure: 'cannot tell' };

/** Blind rating and what the explorers are told (core `explore/judgement.py`, `points/ratings.py`), without the limits. */
export function createRatingsMock({
  points,
  state,
  enabled,
  primaryTarget,
  imported,
  user,
  save,
}: {
  points: () => MockPoint[];
  state: ReturnType<typeof createRatingsState>;
  enabled: () => boolean;
  primaryTarget: (p: MockPoint) => string | null;
  imported: () => JudgementView['imported'];
  user: OrangeEvent['actor'];
  /** Bump the revision and send the event; returns it. */
  save: (p: MockPoint, type: 'point.rated' | 'point.rating_skipped', data: unknown) => OrangeEvent;
}) {
  const digest = (p: MockPoint): string => {
    const text = JSON.stringify([p.title, p.problem, p.hypothesis, p.motivation, p.claimed_delta, p.method, p.validation.mve_plan, p.resources.datasets, p.resources.compute]);
    let hash = 5381;
    for (let i = 0; i < text.length; i += 1) hash = (hash * 33 + text.charCodeAt(i)) >>> 0;
    return `d${hash.toString(16)}`;
  };
  const ticket = (p: MockPoint) => `ticket-${p.id}-${digest(p)}`;
  const work = (w: MockPoint['closest_work'][number]): BlindWork => ({ key: w.key, title: w.title, year: w.year ?? null, venue: w.venue ?? null, url: w.url ?? null });

  const next = (): NextToRate => {
    const own = points().filter((p) => state.set.ids.includes(p.id));
    const done = own.filter((p) => state.skipped.has(p.id) || (p.ratings?.length ?? 0) > 0).length;
    const waiting = own.filter((p) => !state.touched.has(p.id) && !p.ratings?.length && !['archived', 'draft', 'queued', 'verifying'].includes(p.status));
    const size = Math.min(SET_SIZE, done + waiting.length);
    const p = done < SET_SIZE ? waiting[0] : undefined;
    const nothing = { job_id: state.set.job_id, done, size, pid: null, digest: null, ticket: null, card: null, score_seen: null, seen_on: null };
    if (!p) return nothing;
    return {
      ...nothing,
      pid: p.id,
      digest: digest(p),
      ticket: ticket(p),
      card: {
        title: p.title,
        problem: p.problem ?? '',
        hypothesis: p.hypothesis ?? '',
        motivation: p.motivation ?? '',
        claimed_delta: p.claimed_delta ?? '',
        method: p.method ?? '',
        mve_plan: p.validation.mve_plan ?? '',
        datasets: p.resources.datasets,
        compute: p.resources.compute,
        closest_work: p.closest_work.map(work),
      },
      score_seen: state.seen.has(p.id) ? 'yes' : state.olderThanRecord.has(p.id) ? 'unknown' : 'no',
      seen_on: state.seen.get(p.id) ?? null,
    };
  };

  const skip = (body: SkipRatingRequest): NextToRate => {
    const record = (pid: string) => {
      state.skipped.add(pid);
      state.touched.add(pid);
      const p = points().find((x) => x.id === pid);
      if (p) save(p, 'point.rating_skipped', {});
    };
    if ('pid' in body) record(body.pid);
    else if (!body.job_id || body.job_id === state.set.job_id) for (let now = next(); now.pid; now = next()) record(now.pid);
    return next();
  };

  const orangeView = (p: MockPoint): OrangeView => {
    const reasonKey = p.conclusion?.reason_key ?? 'points.reason.not_scored';
    const order = ['fatal', 'undecided', 'todo'];
    const [worst] = (p.reasoning_check?.defects ?? []).filter((d) => order.includes(d.state) && !d.done).sort((a, b) => order.indexOf(a.state) - order.indexOf(b.state));
    return {
      status: p.status,
      checked: p.evidence_type !== null || ['rejected', 'below_bar', 'inconclusive'].includes(p.status),
      conclusion: p.conclusion?.value ?? 'not_assessed',
      reason_key: reasonKey,
      args: p.conclusion?.args ?? {},
      composite: p.composite ?? null,
      target: primaryTarget(p),
      rubric_version: p.rubric_version ?? null,
      defect: worst ? { state: worst.state, statement: worst.statement } : null,
      closest_work: reasonKey.startsWith('points.reason.novelty') && p.closest_work[0] ? work(p.closest_work[0]) : null,
    };
  };

  /** The result, or the error code of a refusal. */
  const rate = (p: MockPoint, body: RateRequest): RatingResult | 'point.rating_refused' | 'point.rating_changed' => {
    if (p.status === 'draft') return 'point.rating_refused';
    const { defect, closest_work, ...view } = orangeView(p);
    const answerOf = (rating: PointRating): RatingResult => ({
      rating,
      orange: { ...rating.orange, defect, closest_work },
      point: { id: p.id, title: p.title, revision: p.revision, status: p.status, note_withheld: withheld(p) },
    });
    const [reason, known_work] = [body.reason?.trim() || null, body.known_work?.trim() || null];
    const current = p.ratings?.at(-1);
    if (current && current.answer === body.answer && current.reason === reason && current.known_work === known_work && current.idea.digest === body.digest) return answerOf(current);
    if (body.digest !== digest(p)) return 'point.rating_changed';
    const blind = body.ticket === ticket(p) && !state.touched.has(p.id) && !p.ratings?.length;
    const data = {
      answer: body.answer,
      reason,
      known_work,
      not_blind: !blind ? ('picked' as const) : body.seen_before ? ('seen' as const) : null,
      idea: { digest: digest(p), title: p.title, hypothesis: p.hypothesis ?? '' },
      orange: view,
    };
    state.touched.add(p.id);
    const event = save(p, 'point.rated', data);
    const rating: PointRating = { ...data, actor: user, ts: event.ts, seq: event.seq };
    p.ratings = [...(p.ratings ?? []), rating];
    return answerOf(rating);
  };

  /** The user's present sentence about a point (the newer one of both) and the work they named. */
  const words = (p: MockPoint) => {
    const rating = p.ratings?.at(-1);
    const archive = p.status === 'archived' && p.archive_reason_typed ? (p.archive_reason ?? null) : null;
    const rated = Boolean(rating?.reason) && (!archive || (rating?.seq ?? 0) > (state.archived.get(p.id) ?? 0));
    const work = rating?.known_work ?? null;
    const source = rated ? ('rating' as const) : archive ? ('archive' as const) : work ? ('rating' as const) : null;
    return { rating, source, reason: rated ? rating!.reason : archive, work };
  };
  const withheld = (p: MockPoint): boolean => {
    const { reason, work: named } = words(p);
    const then = state.heldBack.get(p.id) ?? [];
    return [reason, named].some((text) => text !== null && then.includes(text));
  };
  const withhold = (p: MockPoint, away: boolean): void => {
    if (!away) return void state.heldBack.delete(p.id);
    const written = [...(p.ratings ?? []).flatMap((r) => [r.reason, r.known_work]), p.archive_reason, ...p.history.map((h) => h.reason)];
    state.heldBack.set(p.id, written.filter((text): text is string => Boolean(text)));
  };

  /** Blind first answers per conclusion, for the current rules and the project's present target. */
  const table = (): JudgementTable => {
    const target = points().length ? primaryTarget({ ...points()[0]!, primary_venue: null }) : null;
    const excluded = { not_blind: 0, older_rubric: 0, other_target: 0 };
    const rows: JudgementTable['rows'] = [];
    let n = 0;
    for (const p of points()) {
      if (!p.ratings?.length) continue;
      const first = p.ratings.find((r) => r.not_blind === null);
      if (!first) excluded.not_blind += 1;
      else if (first.orange.rubric_version !== '2026.11') excluded.older_rubric += 1;
      else if (first.orange.target !== target) excluded.other_target += 1;
      else {
        n += 1;
        const { checked, conclusion } = first.orange;
        let row = rows.find((r) => r.checked === checked && r.conclusion === conclusion);
        if (!row) rows.push((row = { checked, conclusion, worth: 0, not_worth: 0, unsure: 0 }));
        row[first.answer] += 1;
      }
    }
    const order: ConclusionValue[] = ['recommend', 'doable_with_gaps', 'not_recommended', 'not_assessed'];
    rows.sort((a, b) => Number(b.checked) - Number(a.checked) || order.indexOf(a.conclusion) - order.indexOf(b.conclusion));
    return { target, n, rows, excluded };
  };

  /** `GET …/judgement`; points with the same label and reason share a line. */
  const judgement = (): JudgementView => {
    const lines = (away: boolean) => {
      const groups = new Map<string, { p: MockPoint; label: string; reason: string | null; work: string | null; source: 'rating' | 'archive' }[]>();
      for (const p of [...points()].reverse()) {
        const { rating, source, reason, work: named } = words(p);
        if (!source || withheld(p) !== away) continue;
        const label = [...(rating ? [LABELS[rating.answer]] : []), ...(p.status === 'archived' ? ['archived by the researcher'] : [])].join(' and ');
        const key = [label, reason, named ? p.id : ''].join('|');
        groups.set(key, [...(groups.get(key) ?? []), { p, label, reason, work: named, source }]);
      }
      return [...groups.values()].map((notes) => {
        const { label, reason, work: named, source } = notes[0]!;
        const head = `${notes.length > 1 ? `${notes.length} ideas: ` : ''}${notes.map(({ p }) => `${p.id} "${p.title}"`).join('; ')}`;
        return {
          text: [`- ${head}`, label, ...(reason ? [`why: "${reason}"`] : []), ...(named ? [`named by the researcher as existing work, not checked: "${named}"`] : [])].join(' | '),
          ids: notes.map(({ p }) => p.id),
          source,
        };
      });
    };
    const passedOn = lines(false);
    return {
      enabled: enabled(),
      passed_on: { lines: passedOn, count: passedOn.flatMap((l) => l.ids).length, left_out: 0 },
      withheld: lines(true),
      imported: imported(),
      ratings: points()
        .filter((p) => p.ratings?.length)
        .map((p) => ({ id: p.id, title: p.title, changed: p.ratings!.at(-1)!.idea.digest !== digest(p), rating: p.ratings!.at(-1)! }))
        .sort((a, b) => b.rating.seq - a.rating.seq),
      table: table(),
    };
  };

  return { next, skip, rate, judgement, digest, source: (p: MockPoint) => words(p).source, withheld, withhold };
}
