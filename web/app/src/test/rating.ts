import type { PointRating, RatedView } from '@orange/sdk';

/** One of the user's ratings; blind, newest rules and target unless `over` / `orange` say otherwise. */
export function aRating(over: Partial<Omit<PointRating, 'orange'>> & { orange?: Partial<RatedView> } = {}): PointRating {
  const { orange, ...rest } = over;
  return {
    answer: 'not_worth',
    reason: null,
    known_work: null,
    not_blind: null,
    idea: { digest: 'an older text', title: 'As it was rated', hypothesis: '' },
    orange: { status: 'candidate', checked: false, conclusion: 'recommend', reason_key: 'points.reason.meets_target', args: { target: 'ccf-b' }, composite: 62, target: 'ccf-b', rubric_version: '2026.11', ...orange },
    actor: { kind: 'user', id: 'web' },
    ts: '2026-11-20T10:00:00Z',
    seq: 0,
    ...rest,
  };
}
