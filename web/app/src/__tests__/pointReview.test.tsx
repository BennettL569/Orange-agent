import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { packVerified } from '../components/domain';
import { allowedActions, reviewNote } from '../lib/points';
import { createMockBackend } from '../mocks/backend';
import { renderApp, requestsTo, wsPath } from '../test/renderApp';

const HINT = 'Read-only: this workspace was written by a newer version of Orange. Upgrade Orange to make changes.';

/** P0011 as it stands after a revision that no verification has covered yet. */
function revisedBackend() {
  const backend = createMockBackend();
  const p = backend.state.points.find((point) => point.id === 'P0011')!;
  p.revisions = [{ previous: {}, check: null, reviews: [], changes: [], model: 'deepseek:deepseek-v3.2', ts: '2026-12-29T12:00:00Z' }];
  p.revision_pending = true;
  return { backend, p };
}

describe('reasoning check', () => {
  it('shows the checked result, disputed claim, to-do items, arguments and counterexamples', async () => {
    renderApp(wsPath('/points/P0011'));
    const section = await screen.findByRole('region', { name: 'Reasoning check' });

    expect(screen.getAllByText('Reasoning check done').length).toBeGreaterThan(0);
    expect(within(section).getByTestId('review-outcome').textContent).toBe('No fatal flaw found by reasoning; still to fix: 2.');
    expect(within(section).getByText('This is a check by reasoning only. It does not show that the hypothesis is true.')).toBeTruthy();
    expect(screen.getByTestId('evidence-note').textContent).toMatch(/looked for flaws by reasoning/);
    expect(screen.queryByTestId('review-group-fatal')).toBeNull();
    expect(screen.queryByTestId('review-group-undecided')).toBeNull();

    const boxes = within(section).getAllByRole('checkbox') as HTMLInputElement[];
    expect(boxes).toHaveLength(3);
    expect(boxes.map((box) => box.checked)).toEqual([false, false, true]);
    expect(within(section).getByTestId('disputed-D1').textContent).toBe('One reviewer called this fatal; a second model family disagreed.');
    const d1 = within(section).getByTestId('defect-D1');
    expect(d1.textContent).toMatch(/two mirrored crack paths produce the same strain readings/);
    expect(d1.textContent).toMatch(/do not share every residual term/);
    expect(d1.textContent).toMatch(/Second opinion \(deepseek\)/);
    expect(within(section).getByTestId('defect-D2').textContent).toMatch(/Repeat the same held-out layouts/);
    expect(within(section).getByTestId('defect-D3').textContent).toMatch(/The reviewer named no repair/);
    expect(d1.textContent).not.toMatch(/The reviewer named no repair/);
    // a code the interface has a sentence for never shows as a code
    expect(section.textContent).not.toMatch(/no_repair/);

    const args = within(section).getByTestId('review-arguments') as HTMLDetailsElement;
    const counterexamples = within(section).getByTestId('review-counterexamples') as HTMLDetailsElement;
    expect(args.open).toBe(false);
    expect(counterexamples.open).toBe(false);
    expect(args.textContent).toMatch(/isolates sensor dropout/);
    expect(counterexamples.textContent).toMatch(/narrows the claim/);
    expect(document.body.textContent).not.toMatch(/proven|已证明|guaranteed/i);
  });

  it('shows a standing fatal claim with proof, source and second opinion', async () => {
    renderApp(wsPath('/points/P0012'));
    const section = await screen.findByRole('region', { name: 'Reasoning check' });
    expect(within(section).getByTestId('review-outcome').textContent).toBe(
      'A fatal flaw was found by reasoning and confirmed by a second model family.',
    );
    const fatal = within(section).getByTestId('review-group-fatal');
    expect(fatal.textContent).toMatch(/already reported by the Fourier Neural Operator/);
    expect(fatal.textContent).toMatch(/arxiv:2010\.08895/);
    expect(fatal.textContent).toMatch(/two-dimensional linear elasticity/);
    expect(fatal.textContent).toMatch(/Second opinion \(qwen\)/);
    expect(fatal.textContent).toMatch(/the flaw is real and cannot be repaired/);
    expect(fatal.textContent).toMatch(/Two model families found this independently/);
    expect(within(section).getByText('Nothing listed.')).toBeTruthy();
    expect(within(section).queryAllByRole('checkbox')).toHaveLength(0);
  });

  it('shows an unsettled claim without a checkbox', async () => {
    renderApp(wsPath('/points/P0013'));
    const section = await screen.findByRole('region', { name: 'Reasoning check' });
    expect(within(section).getByTestId('review-outcome').textContent).toBe('Undecided: a possible fatal flaw could not be settled.');
    const unsettled = within(section).getByTestId('review-group-undecided');
    expect(unsettled.textContent).toMatch(/cannot distinguish a faster solver/);
    expect(unsettled.textContent).toMatch(/Second opinion \(deepseek\)/);
    expect(unsettled.textContent).toMatch(/insufficient to settle this claim/);
    expect(within(section).queryAllByRole('checkbox')).toHaveLength(0);
  });

  it('ticks and unticks through the fixes route, updating only the open count', async () => {
    const { user, backend } = renderApp(wsPath('/points/P0011'));
    const section = await screen.findByRole('region', { name: 'Reasoning check' });
    const d2 = within(section).getByRole('checkbox', { name: 'Item D2 is done' }) as HTMLInputElement;
    await user.click(d2);

    await waitFor(() => expect(requestsTo(backend, 'POST', /\/points\/P0011\/fixes\/D2$/)).toHaveLength(1));
    expect(requestsTo(backend, 'POST', /\/points\/P0011\/fixes\/D2$/)[0]!.body).toEqual({ done: true, revision: 3 });
    await waitFor(() => expect(d2.checked).toBe(true));
    expect(within(section).getByTestId('review-outcome').textContent).toBe('No fatal flaw found by reasoning; still to fix: 1.');

    const d3 = within(section).getByRole('checkbox', { name: 'Item D3 is done' });
    await user.click(d3);
    await waitFor(() => expect(requestsTo(backend, 'POST', /\/points\/P0011\/fixes\/D3$/)).toHaveLength(1));
    expect(requestsTo(backend, 'POST', /\/points\/P0011\/fixes\/D3$/)[0]!.body).toEqual({ done: false, revision: 4 });
    await waitFor(() => expect(within(section).getByTestId('review-outcome').textContent).toBe('No fatal flaw found by reasoning; still to fix: 2.'));
    expect(backend.state.points.find((p) => p.id === 'P0011')!.status).toBe('verified');
    expect(backend.state.points.find((p) => p.id === 'P0011')!.composite).toBe(68);
    expect(screen.getAllByText('Reasoning check done').length).toBeGreaterThan(0);
  });

  it('disables every to-do checkbox in a read-only workspace', async () => {
    const backend = createMockBackend({ readOnly: 'schema' });
    renderApp(wsPath('/points/P0011'), { backend });
    await screen.findByTestId('read-only-banner');
    const section = await screen.findByRole('region', { name: 'Reasoning check' });
    const boxes = within(section).getAllByRole('checkbox') as HTMLInputElement[];
    expect(boxes).toHaveLength(3);
    for (const box of boxes) {
      expect(box.disabled).toBe(true);
      expect(box.title).toBe(HINT);
    }
  });

  it('renders the checked badge and section in zh-CN', async () => {
    const backend = createMockBackend();
    backend.state.config.locale.ui_locale = 'zh-CN';
    backend.state.workspaces[0]!.ui_locale = 'zh-CN';
    renderApp(wsPath('/points/P0011'), { backend, locale: 'zh-CN' });
    const section = await screen.findByRole('region', { name: '推理检查' });
    expect(screen.getAllByText('推理检查完成').length).toBeGreaterThan(0);
    expect(within(section).getByTestId('review-outcome').textContent).toBe('推理未发现致命缺陷；待修正 2 项。');
    expect(within(section).getByText('这只是推理层面的检查，不能说明假设成立。')).toBeTruthy();
    expect(within(section).getByRole('checkbox', { name: '第 D2 项已完成' })).toBeTruthy();
    expect(within(section).getByTestId('defect-D3').textContent).toMatch(/提出者：claude、deepseek/);
    expect(within(section).getByTestId('disputed-D1').textContent).toBe('一个复核者认为致命，另一个模型家族不同意。');
    expect(document.body.textContent).not.toMatch(/proven|已证明|guaranteed/i);
  });

  it('says who disagreed and who only sees a repair', async () => {
    const backend = createMockBackend();
    const d1 = backend.state.points.find((p) => p.id === 'P0011')!.reasoning_check!.defects[0]!;
    d1.check = { ...d1.check!, verdict: 'repairable', repair: 'Add a gauge off the line.' };
    renderApp(wsPath('/points/P0011'), { backend });
    expect((await screen.findByTestId('disputed-D1')).textContent).toBe(
      'One reviewer called this fatal; a second model family says it can be repaired.',
    );
  });

  it('does not promise anything for a revised card that was not checked again', async () => {
    const { backend } = revisedBackend();
    renderApp(wsPath('/points/P0011'), { backend });
    const section = await screen.findByRole('region', { name: 'Reasoning check' });
    const note = 'This check belongs to an earlier text of the card. Verify the point again.';
    expect(within(section).getByTestId('review-note').textContent).toBe(note);
    expect(within(section).queryByTestId('review-outcome')).toBeNull();
    expect(screen.getByTestId('pack-unverified')).toBeTruthy();
    expect(screen.getAllByText('Card changed, not checked again yet')).toHaveLength(1);
    expect(screen.getByTestId('evidence-note').textContent).toBe(note);
    expect(document.body.textContent).not.toMatch(/No fatal flaw found|Reasoning check done|none that is fatal/);
    expect(within(section).getByTestId('defect-D2')).toBeTruthy();
    expect(screen.getByRole('button', { name: /^Verify P0011/ })).toBeTruthy();
    expect(screen.queryByRole('button', { name: /^Select P0011/ })).toBeNull();
  });

  it.each(['verified', 'selected'] as const)('does not promise anything after an edit by the user (%s)', async (status) => {
    const backend = createMockBackend();
    const p = backend.state.points.find((point) => point.id === 'P0011')!;
    p.status = status;
    p.flags = { ...p.flags, stale: true, stale_reasons: ['edited_after_verification'] };
    renderApp(wsPath('/points/P0011'), { backend });
    const section = await screen.findByRole('region', { name: 'Reasoning check' });
    expect(within(section).getByTestId('review-note').textContent).toBe(
      `This check belongs to an earlier text of the card.${status === 'verified' ? ' Verify the point again.' : ''}`,
    );
    expect(document.body.textContent).not.toMatch(/No fatal flaw found|Reasoning check done|none that is fatal/);
    expect(screen.queryAllByRole('button', { name: /^Select P0011/ })).toHaveLength(status === 'verified' ? 1 : 0);
  });

  it('knows from the check alone that it judged another text', () => {
    // no stale flag: a changed claimed contribution sets none
    const row = { status: 'verified', evidence_type: 'reasoning', pinned: false, flags: {}, check_outdated: true } as const;
    expect(allowedActions(row)).toContain('verify');
    expect(allowedActions({ ...row, check_outdated: false })).not.toContain('verify');
    for (const status of ['verified', 'selected', 'in_progress', 'completed'] as const) {
      expect(packVerified({ ...row, status })).toBe(false);
      expect(packVerified({ ...row, status, check_outdated: false })).toBe(true);
    }
    // a verdict by experiment stands, whatever text the old reasoning check judged
    const byExperiment = { ...row, evidence_type: 'experiment' } as const;
    expect(allowedActions(byExperiment)).not.toContain('verify');
    expect(packVerified(byExperiment)).toBe(true);
    expect(reviewNote(byExperiment)).toBe('points.review.outdated');
  });

  it('puts no space between Chinese sentences', async () => {
    const { backend } = revisedBackend();
    backend.state.config.locale.ui_locale = 'zh-CN';
    backend.state.workspaces[0]!.ui_locale = 'zh-CN';
    renderApp(wsPath('/points/P0011'), { backend, locale: 'zh-CN' });
    expect((await screen.findByTestId('review-note')).textContent).toBe('这份检查针对的是改动前的卡片。请重新验证。');
  });

  it('says that a waiting point shows its last finished check', async () => {
    const backend = createMockBackend();
    backend.state.points.find((point) => point.id === 'P0012')!.status = 'queued';
    renderApp(wsPath('/points/P0012'), { backend });
    expect((await screen.findByTestId('review-note')).textContent).toMatch(/^This is the last finished check/);
  });

  it('marks a revised, unchecked card on the board too', async () => {
    const { backend } = revisedBackend();
    renderApp(wsPath('/points'), { backend });
    const card = await screen.findByTestId('card-P0011');
    expect(within(card).getByText('Card changed, not checked again yet')).toBeTruthy();
    expect(card.textContent).not.toMatch(/No fatal flaw found/);
  });

  it('keeps the outcome of a point that did not pass, with the note about the revision', async () => {
    const backend = createMockBackend();
    const p = backend.state.points.find((point) => point.id === 'P0012')!;
    p.revision_pending = true;
    renderApp(wsPath('/points/P0012'), { backend });
    const outcome = await screen.findByTestId('review-outcome');
    expect(outcome.textContent).toBe('A fatal flaw was found by reasoning and confirmed by a second model family.');
    expect(screen.getByTestId('review-note').textContent).toMatch(/earlier text of the card/);
  });

  it.each(['queued', 'verifying'] as const)('does not let items be ticked while the point is %s', async (status) => {
    const backend = createMockBackend();
    backend.state.points.find((point) => point.id === 'P0011')!.status = status;
    renderApp(wsPath('/points/P0011'), { backend });
    const section = await screen.findByRole('region', { name: 'Reasoning check' });
    for (const box of within(section).getAllByRole('checkbox') as HTMLInputElement[]) {
      expect(box.disabled).toBe(true);
      expect(box.title).toMatch(/makes a new list/);
    }
  });

  it('does not say that there is no experiment when one is recorded', async () => {
    const backend = createMockBackend();
    const p = backend.state.points.find((point) => point.id === 'P0011')!;
    const arm = { seeds: [1, 2], n: 2, mean: 0.5, std: 0.1 };
    p.experiment_evidence = {
      metric: 'rel_l2', better: 'lower', runs: [], values: [], method: arm, baseline: arm, difference: 0, paired: false,
      stable: false, p_value: null, seeds: 2, e_score: 2, reason: 'within_noise', notes: [], rule_version: 'evidence-1', rigor: {},
      valid: true, passes: false,
    };
    renderApp(wsPath('/points/P0011'), { backend });
    const note = await screen.findByTestId('evidence-note');
    expect(note.textContent).toMatch(/recorded experiment does not count as an experiment verification yet/);
    expect(note.textContent).not.toMatch(/no experiment yet/);
  });

  it('asks to verify an old-rule point only where that is possible', async () => {
    const backend = createMockBackend();
    backend.state.points.find((point) => point.id === 'P0001')!.status = 'selected';
    renderApp(wsPath('/points/P0001'), { backend });
    const note = await screen.findByTestId('earlier-review-rule');
    expect(note.textContent).toMatch(/Checked under the earlier rule/);
    expect(note.textContent).not.toMatch(/Verify the point again/);
  });

  it('keeps the old-rule badge, adds its note and allows verification again', async () => {
    renderApp(wsPath('/points/P0001'));
    const section = await screen.findByRole('region', { name: 'Reasoning check' });
    expect(screen.getAllByText('Verified (reasoning)').length).toBeGreaterThan(0);
    expect(within(section).getByTestId('earlier-review-rule').textContent).toMatch(/Checked under the earlier rule.*Verify the point again/);
    expect(within(section).getByTestId('earlier-reviews').textContent).toMatch(/Paris-law residual/);
    expect(within(section).getAllByText('Passed')).toHaveLength(2);
    expect(screen.getByRole('button', { name: /^Verify P0001/ })).toBeTruthy();
    expect(screen.queryByRole('button', { name: /^Revise by the objections/ })).toBeNull();
  });

  it('offers revision on a verified point with open fixes', async () => {
    renderApp(wsPath('/points/P0011'));
    await screen.findByRole('region', { name: 'Reasoning check' });
    expect(screen.getByRole('button', { name: /^Revise by the objections/ })).toBeTruthy();
  });

  it('lists defects instead of old pass/fail reviews in a revision with a check', async () => {
    const backend = createMockBackend();
    const p = backend.state.points.find((point) => point.id === 'P0011')!;
    p.revisions = [
      {
        previous: {},
        check: p.reasoning_check,
        reviews: [{ model: 'old-rule:model', family: 'old', passed: false, rationale: 'An old-rule answer.' }],
        changes: [],
        model: 'deepseek:deepseek-v3.2',
        ts: '2026-12-29T12:00:00Z',
      },
    ];
    const { user } = renderApp(wsPath('/points/P0011'), { backend });
    const revisions = (await screen.findByTestId('point-revisions')) as HTMLDetailsElement;
    await user.click(revisions.querySelector('summary')!);
    expect(within(revisions).getByText(/Four collinear gauges/)).toBeTruthy();
    expect(within(revisions).queryByText(/old-rule:model/)).toBeNull();
    expect(within(revisions).queryAllByRole('checkbox')).toHaveLength(0);
  });

  it('shows the existing changed-elsewhere text on a revision conflict', async () => {
    const backend = createMockBackend();
    backend.failNext('POST', /\/points\/P0011\/fixes\/D2$/, 409, 'conflict', 'stale revision', { expected: 3, actual: 4 });
    const { user } = renderApp(wsPath('/points/P0011'), { backend });
    const section = await screen.findByRole('region', { name: 'Reasoning check' });
    await user.click(within(section).getByRole('checkbox', { name: 'Item D2 is done' }));
    const alert = await within(section).findByRole('alert');
    expect(alert.textContent).toMatch(/This point was changed elsewhere/);
    expect((within(section).getByRole('checkbox', { name: 'Item D2 is done' }) as HTMLInputElement).checked).toBe(false);
    expect(within(section).getByTestId('review-outcome').textContent).toContain('still to fix: 2');
  });
});
