import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { Job } from '@orange/sdk';
import { qk } from '../api/keys';
import { createMockBackend } from '../mocks/backend';
import { addRun, lockPlan, PLAN } from '../test/plans';
import { renderApp, requestsTo, WS_ID, wsPath } from '../test/renderApp';

describe('point detail', () => {
  it('shows conclusion, evidence badge, score bars, venue matrix, closest work, plan and history', async () => {
    renderApp(wsPath('/points/P0001'));
    expect(await screen.findByRole('heading', { level: 1, name: /Physics-consistent neural operator/ })).toBeTruthy();

    // conclusion line on top (§5.3.1)
    const conclusion = screen.getByTestId('conclusion');
    expect(within(conclusion).getByText('Doable, with clear gaps')).toBeTruthy();
    expect(conclusion.textContent).toMatch(/Run the 3-seed MVE/);

    // verified (reasoning), not (experiment)
    expect(screen.getAllByText('Verified (reasoning)').length).toBeGreaterThan(0);
    expect(screen.queryByText('Verified (experiment)')).toBeNull();

    // dimensions: value, ± disagreement, evidence in the expandable part; E not scored; R checklist
    const n = screen.getByTestId('dim-N');
    expect(within(n).getByText('Novelty')).toBeTruthy();
    expect(within(n).getByText('3.3')).toBeTruthy();
    expect(within(n).getByText('±0.5')).toBeTruthy();
    expect(within(n).getByText(/No operator-learning work with a fatigue growth-law constraint/)).toBeTruthy();
    expect(within(n).getByRole('meter').getAttribute('aria-valuenow')).toBe('3.3');
    expect(within(screen.getByTestId('dim-E')).getByText('not scored')).toBeTruthy();
    expect(within(screen.getByTestId('dim-R')).getByText('Rigor checklist')).toBeTruthy();

    // venue-fit matrix: target, level, gaps count, confidence
    const venues = screen.getByRole('region', { name: 'Venue fit' });
    const rows = within(venues).getAllByRole('row').slice(1);
    expect(rows).toHaveLength(3);
    expect(await within(rows[0]!).findByText('CCF-B')).toBeTruthy();
    expect(within(rows[0]!).getByText('Borderline')).toBeTruthy();
    expect(within(rows[0]!).getByText('2 gaps')).toBeTruthy();
    expect(within(rows[0]!).getByText('Medium')).toBeTruthy();

    // closest work with verified badges and difference columns
    const closest = screen.getByRole('region', { name: 'Closest prior work' });
    const fno = within(closest).getByRole('link', { name: /Fourier Neural Operator/ });
    expect(fno.getAttribute('href')).toBe('https://arxiv.org/abs/2010.08895');
    expect(fno.getAttribute('rel')).toContain('noopener');
    expect(within(closest).getAllByText(/Verified/).length).toBe(2);
    expect(within(closest).getByText('No physical law enforced during training.')).toBeTruthy();
    // DOI without URL links to doi.org
    expect(within(closest).getByRole('link', { name: /Physics-informed neural networks/ }).getAttribute('href')).toBe(
      'https://doi.org/10.1016/j.jcp.2018.10.045',
    );

    // validation plan incl. the experiment needed to upgrade reasoning evidence
    const plan = screen.getByRole('region', { name: 'Validation plan' });
    expect(within(plan).getByText(/3-seed MVE on the synthetic 2D plate dataset/)).toBeTruthy();

    // history timeline (newest first): core transitions with {kind, id} actors and role labels
    const history = screen.getByRole('region', { name: 'History' });
    const items = within(history).getAllByRole('listitem');
    expect(items.length).toBe(4);
    expect(items[0]!.textContent).toMatch(/Verifying → Verified/);
    expect(items[0]!.textContent).toMatch(/Agent \(Judge panel\)/);
    expect(items.at(-1)!.textContent).toMatch(/Created.*Agent \(Explorer \(gaps\)\)/);
  });

  it('links a needs-input point to the filtered inbox', async () => {
    renderApp(wsPath('/points/P0003'));
    const link = await screen.findByRole('link', { name: /Answer in the inbox/ });
    expect(link.getAttribute('href')).toBe(wsPath('/inbox?point=P0003'));
    // Verify is not offered while a blocking question is open; the reason is shown instead.
    expect(screen.queryByRole('button', { name: /^Verify P0003/ })).toBeNull();
    expect(screen.getByTestId('action-blocked').textContent).toMatch(/Answer the open blocking questions/);
  });

  it('shows the experiment badge for experiment-verified points', async () => {
    renderApp(wsPath('/points/P0006'));
    expect((await screen.findAllByText('Verified (experiment)')).length).toBeGreaterThan(0);
    expect(within(screen.getByTestId('dim-R')).getByText('5/5')).toBeTruthy();
  });
});

describe('point detail: §5.3.1 signals', () => {
  it('renders the conclusion from reason/next-step keys with venue names', async () => {
    renderApp(wsPath('/points/P0001'));
    const conclusion = await screen.findByTestId('conclusion');
    expect(conclusion.textContent).toMatch(/Borderline for CCF-B \(2 gaps\)\./);
    expect(conclusion.textContent).toMatch(/Close the gap “Needs a 3-seed experiment, not only reasoning” to reach CCF-B\./);
  });

  it('names the composite target, explains ±, and shows priority and rationale in the venue matrix', async () => {
    renderApp(wsPath('/points/P0001'));
    expect((await screen.findByTestId('composite')).textContent).toMatch(/Composite for CCF-B: 64/);
    expect(screen.getByTestId('scores-legend').textContent).toMatch(/± is the spread between judges/);
    const n = within(screen.getByTestId('dim-N')).getByRole('meter');
    expect(n.getAttribute('aria-label')).toBe('Novelty: 3.3 of 5, judges differ by ±0.5');
    // nothing checked yet: the R meter does not claim "0 of 5 passed"
    expect(within(screen.getByTestId('dim-R')).getByRole('meter').getAttribute('aria-label')).toBe('Rigor checklist: not checked yet (5 items)');

    const venues = screen.getByRole('region', { name: 'Venue fit' });
    const headers = within(venues).getAllByRole('columnheader').map((h) => h.textContent);
    expect(headers).toEqual(['Target', 'Priority', 'Score', 'Verdict', 'Gaps', 'Confidence']);
    const ccfb = await within(venues).findByTestId('venue-ccf-b');
    expect(within(ccfb).getByText('Primary')).toBeTruthy();
    expect(within(ccfb).getByText('±0.4 between judges')).toBeTruthy();
    expect(within(ccfb).getByText(/evidence strength below typical CCF-B papers/)).toBeTruthy();
    expect(within(within(venues).getByTestId('venue-cas-q2')).getByText('Fallback')).toBeTruthy();
    expect(within(venues).getByText(/spread of the judges' verdicts/)).toBeTruthy();
  });

  it('flags stale data and low-confidence estimates, and shows notes and the judgment record', async () => {
    const { user } = renderApp(wsPath('/points/P0001'));
    const venues = await screen.findByRole('region', { name: 'Venue fit' });
    const ccfa = await within(venues).findByTestId('venue-ccf-a');
    expect(within(ccfa).getByTestId('venue-stale').textContent).toBe('⚠ Data may be outdated: review_criteria');
    const cas = within(venues).getByTestId('venue-cas-q2');
    expect(within(cas).getByTestId('venue-low-estimate').textContent).toMatch(/Low-confidence estimate: no public review data/);
    expect(within(venues).getByText(/^≈ Low-confidence estimate/)).toBeTruthy();

    const ccfb = within(venues).getByTestId('venue-ccf-b');
    await user.click(within(ccfb).getByText('2 gaps'));
    // notes in the UI language from the note code, not the model's language
    expect(within(ccfb).getByTestId('venue-notes').textContent).toMatch(
      /This target requires a disclosure of AI use\. https:\/\/example\.org\/ai-policy/,
    );
    const record = within(ccfb).getByTestId('venue-record');
    await user.click(within(record).getByText('Judgment record'));
    const text = record.textContent ?? '';
    expect(text).toMatch(/Scope check: 4\/5 \(in scope\)/);
    expect(text).toMatch(/Similarity to recently accepted papers: 0\.62/);
    expect(text).toMatch(/Level capped by: a minor threshold gap \(at most Borderline\)/);
    expect(text).toMatch(/Weighted composite of the scores for this target: 64\/100 \(a score, not a probability\)/);
    expect(text).toMatch(/CCF recommended list: B, JCR quartile: Q2 \(JCR 2025, imported list\)/);
    expect(text).toMatch(/Evaluation basis: CCF recommended list, CAS journal ranking 2025/);
    expect(text).toMatch(/anthropic:claude-sonnet-4-5-20250929 \(stance 1\): Borderline/);
    expect(text).toMatch(/Weaknesses: Single material/);
    expect(text).toMatch(/deepseek:deepseek-v3\.2 \(stance 2\) dropped out: timeout/);
    expect(text).not.toMatch(/%|probability of/i);
  });

  it('takes the low-confidence flag from the target for a verdict without a judgment record', async () => {
    const backend = createMockBackend();
    const fit = backend.state.points.find((p) => p.id === 'P0001')!.venue_fit!.find((f) => f.target_id === 'cas-q2')!;
    delete fit.low_confidence_only;
    expect(fit.record).toBeUndefined();
    renderApp(wsPath('/points/P0001'), { backend });
    const venues = await screen.findByRole('region', { name: 'Venue fit' });
    const cas = await within(venues).findByTestId('venue-cas-q2');
    expect(within(cas).getByTestId('venue-low-estimate').textContent).toMatch(/Low-confidence estimate/);
    expect(within(venues).getByText(/^≈ Low-confidence estimate/)).toBeTruthy();
  });

  it('names a custom evaluation system by its id in the judgment record', async () => {
    const backend = createMockBackend();
    const fit = backend.state.points.find((p) => p.id === 'P0001')!.venue_fit!.find((f) => f.target_id === 'ccf-b')!;
    fit.record = { ...fit.record!, systems: ['ccf', 'uni_list'], ranks: [{ system: 'uni_list', tier: 'T1', origin: 'import' }] };
    const { user } = renderApp(wsPath('/points/P0001'), { backend });
    const venues = await screen.findByRole('region', { name: 'Venue fit' });
    const record = within(await within(venues).findByTestId('venue-ccf-b')).getByTestId('venue-record');
    await user.click(within(record).getByText('Judgment record'));
    expect(record.textContent).toMatch(/uni_list: T1/);
    expect(record.textContent).toMatch(/Evaluation basis: CCF recommended list, uni_list/);
  });

  it('shows needs-human-review on the closed row and in the header', async () => {
    renderApp(wsPath('/points/P0002'));
    const row = await screen.findByTestId('dim-C');
    expect((row as HTMLDetailsElement).open).toBe(false);
    expect(within(row).getByTestId('review-C')).toBeTruthy();
    expect(screen.getAllByText('Judges disagree').length).toBeGreaterThan(0);
  });

  it('lays the score bar out on its own line on phones and shows an expand chevron', async () => {
    renderApp(wsPath('/points/P0001'));
    const summary = (await screen.findByTestId('dim-N')).querySelector('summary')!;
    // mobile-first grid: letter · name · value on one line, the bar spans the next line
    expect(summary.className).toMatch(/grid-cols-\[0\.75rem_1\.5rem_minmax\(0,1fr\)_auto\]/);
    const bar = within(summary).getByRole('meter').parentElement!;
    expect(bar.className).toContain('col-span-4');
    expect(bar.className).toContain('order-last');
    expect(bar.className).toContain('sm:col-span-1');
    expect(summary.textContent).toContain('▶');
  });

  it('renders structured resources, the evidence note and costs in the project currency', async () => {
    renderApp(wsPath('/points/P0001'));
    const resources = await screen.findByTestId('resources');
    expect(resources.textContent).toMatch(/Synthetic FEM crack-growth plates/);
    expect(resources.textContent).toMatch(/1 GPU for ≈6 h/);
    expect(screen.getByTestId('evidence-note').textContent).toMatch(/no experiment yet/);
    // 1.28 USD × 7.2 = 9.22 CNY
    expect(await screen.findByText(/Spent CN¥9\.22/)).toBeTruthy();
    expect(document.title).toMatch(/^P0001 Physics-consistent .* · Neural operators for structural mechanics · Orange$/);
    // no revisions on the default fixture -> section hidden
    expect(screen.queryByTestId('point-revisions')).toBeNull();
  });

  it('shows card revisions collapsed by default and expands objections, responses and earlier fields', async () => {
    const backend = createMockBackend();
    const p1 = backend.state.points.find((p) => p.id === 'P0001')!;
    p1.revisions = [
      {
        previous: {
          hypothesis: 'Old unnarrowed hypothesis over all operators.',
          method: 'Use Lanczos directly on general operators.',
        },
        reviews: [
          {
            model: 'openai:gpt-5',
            family: 'gpt',
            passed: false,
            rationale: 'Lanczos requires a symmetric operator; most benchmark problems are non-symmetric.',
          },
          {
            model: 'anthropic:claude-sonnet',
            family: 'claude',
            passed: false,
            rationale: 'Non-symmetric operators break Lanczos orthogonality.',
          },
        ],
        changes: [
          {
            objection: 'Lanczos needs a symmetric operator.',
            response: 'Switched to Arnoldi iteration and narrowed scope to SPD / non-symmetric benchmark split.',
          },
        ],
        model: 'deepseek:deepseek-v3.2',
        ts: '2026-12-27T12:00:00Z',
      },
    ];
    const { user } = renderApp(wsPath('/points/P0001'), { backend });
    const details = (await screen.findByTestId('point-revisions')) as HTMLDetailsElement;
    expect(details.open).toBe(false);
    expect(within(details).getByText(/Revised once after the review/)).toBeTruthy();

    await user.click(details.querySelector('summary')!);
    expect(details.open).toBe(true);
    expect(within(details).getByText(/deepseek:deepseek-v3\.2/)).toBeTruthy();
    expect(within(details).getByText(/Lanczos needs a symmetric operator\./)).toBeTruthy();
    expect(within(details).getByText(/Switched to Arnoldi iteration/)).toBeTruthy();
    expect(within(details).getByText(/Old unnarrowed hypothesis over all operators\./)).toBeTruthy();
    expect(within(details).getByText(/Non-symmetric operators break Lanczos orthogonality\./)).toBeTruthy();
  });
});

describe('point detail: revise by the reviews', () => {
  it('shows the secondary button beside Verify only for server-eligible points', async () => {
    renderApp(wsPath('/points/P0007'));
    await screen.findByRole('heading', { level: 1 });
    const actions = screen.getByRole('group', { name: 'Actions for P0007' });
    const verify = within(actions).getByRole('button', { name: /^Verify P0007/ });
    const revise = within(actions).getByRole('button', { name: /^Revise by the objections/ });
    expect(revise.textContent).toBe('Revise by the objections');
    expect(revise.className).toContain('btn');
    expect(revise.className).not.toContain('btn-primary');
    expect(revise.className).not.toContain('btn-danger');
    // placed right beside the verify action
    expect(verify.compareDocumentPosition(revise) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it('shows the button on a rejected eligible agent point alongside earlier-rule Verify', async () => {
    const backend = createMockBackend();
    const p7 = backend.state.points.find((p) => p.id === 'P0007')!;
    p7.status = 'rejected';
    renderApp(wsPath('/points/P0007'), { backend });
    await screen.findByRole('heading', { level: 1 });
    expect(screen.getByRole('button', { name: /^Verify P0007/ })).toBeTruthy();
    expect(screen.getByRole('button', { name: /^Revise by the objections/ })).toBeTruthy();
  });

  it.each([
    ['P0001', 'verified agent point'],
    ['P0004', 'verifying agent point'],
    ['P0005', 'hard-gate rejected agent point'],
    ['P0009', 'user point'],
    ['P0010', 'queued agent point'],
  ])('does not show the button on %s (%s)', async (pid) => {
    renderApp(wsPath(`/points/${pid}`));
    await screen.findByRole('heading', { level: 1 });
    expect(screen.queryByRole('button', { name: /^Revise by the objections/ })).toBeNull();
  });

  it('hides the button while an active verify job targets the point', async () => {
    const backend = createMockBackend();
    backend.state.jobs.unshift({
      id: 'J0099',
      kind: 'verify',
      state: 'running',
      params: { point_ids: ['P0007'], revise: true },
      progress: null,
      created_at: '2026-12-27T12:00:00Z',
    });
    renderApp(wsPath('/points/P0007'), { backend });
    await screen.findByRole('heading', { level: 1 });
    expect(screen.queryByRole('button', { name: /^Revise by the objections/ })).toBeNull();
  });

  it('disables the button with the read-only tooltip when the workspace is read-only, like Verify', async () => {
    const backend = createMockBackend({ readOnly: 'schema' });
    renderApp(wsPath('/points/P0007'), { backend });
    await screen.findByTestId('read-only-banner');
    const verify = (await screen.findByRole('button', { name: /^Verify P0007/ })) as HTMLButtonElement;
    const revise = screen.getByRole('button', { name: /^Revise by the objections/ }) as HTMLButtonElement;
    expect(revise.disabled).toBe(true);
    expect(revise.getAttribute('title')).toBe(verify.getAttribute('title'));
    expect(revise.getAttribute('title')).toMatch(/Read-only/);
  });

  it('does not show the button on board cards', async () => {
    renderApp(wsPath('/points'));
    const card = await screen.findByTestId('card-P0007');
    expect(within(card).queryByRole('button', { name: /^Revise by the objections/ })).toBeNull();
  });

  it('opens a confirmation dialog (no window.confirm), defaults to standard, omits quick, and posts revise job', async () => {
    const confirmSpy = vi.spyOn(window, 'confirm');
    const { user, backend } = renderApp(wsPath('/points/P0007'));
    await screen.findByRole('heading', { level: 1 });
    await user.click(screen.getByRole('button', { name: /^Revise by the objections/ }));
    expect(confirmSpy).not.toHaveBeenCalled();

    const dialog = await screen.findByRole('dialog', { name: 'Revise P0007 by the objections' });
    expect(within(dialog).getByText(/rewrites the card once/i)).toBeTruthy();
    expect(within(dialog).getByText(/revision history/i)).toBeTruthy();
    expect(within(dialog).getByText(/model calls/i)).toBeTruthy();

    const radios = within(dialog).getAllByRole('radio') as HTMLInputElement[];
    expect(radios).toHaveLength(2);
    const standard = within(dialog).getByRole('radio', { name: /^Standard/ }) as HTMLInputElement;
    const deep = within(dialog).getByRole('radio', { name: /^Deep/ }) as HTMLInputElement;
    expect(standard.checked).toBe(true);
    expect(deep.checked).toBe(false);
    expect(within(dialog).queryByRole('radio', { name: /Quick/i })).toBeNull();

    await user.click(within(dialog).getByRole('button', { name: 'Start revision' }));
    await waitFor(() => expect(requestsTo(backend, 'POST', /\/points:verify$/)).toHaveLength(1));
    expect(requestsTo(backend, 'POST', /\/points:verify$/)[0]!.body).toEqual({
      ids: ['P0007'],
      depth: 'standard',
      revise: true,
    });
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    // point is now shown as verifying and the revise button is gone
    const header = screen.getByRole('article').querySelector('header')!;
    expect(await within(header).findByText('Verifying')).toBeTruthy();
    expect(screen.queryByRole('button', { name: /^Revise by the objections/ })).toBeNull();
    confirmSpy.mockRestore();
  });

  it('sends depth: deep when Deep is selected and renders zh-CN labels', async () => {
    const backend = createMockBackend();
    backend.state.config.locale.ui_locale = 'zh-CN';
    backend.state.workspaces[0]!.ui_locale = 'zh-CN';
    const { user } = renderApp(wsPath('/points/P0007'), { backend, locale: 'zh-CN' });
    await screen.findByRole('heading', { level: 1 });
    await user.click(await screen.findByRole('button', { name: /按意见修订/ }));
    const dialog = await screen.findByRole('dialog', { name: '按意见修订 P0007' });
    expect(within(dialog).getByRole('button', { name: '取消' })).toBeTruthy();
    await user.click(within(dialog).getByRole('radio', { name: /^深入/ }));
    await user.click(within(dialog).getByRole('button', { name: '开始修订' }));
    await waitFor(() => expect(requestsTo(backend, 'POST', /\/points:verify$/)).toHaveLength(1));
    expect(requestsTo(backend, 'POST', /\/points:verify$/)[0]!.body).toEqual({
      ids: ['P0007'],
      depth: 'deep',
      revise: true,
    });
  });

  it('shows the server refusal reason when the server refuses revision', async () => {
    const backend = createMockBackend();
    backend.failNext('POST', /\/points:verify$/, 409, 'point.revise_refused', 'cannot revise', {
      point_id: 'P0007',
      reason: 'hard_gate',
    });
    const { user } = renderApp(wsPath('/points/P0007'), { backend });
    await screen.findByRole('heading', { level: 1 });
    await user.click(screen.getByRole('button', { name: /^Revise by the objections/ }));
    const dialog = await screen.findByRole('dialog', { name: 'Revise P0007 by the objections' });
    await user.click(within(dialog).getByRole('button', { name: 'Start revision' }));
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toMatch(/failed a hard requirement/i);
    expect(alert.textContent).not.toMatch(/changed elsewhere/);
  });

  it('shows mock backend refusal when reviews disappeared before submit', async () => {
    const { user, backend } = renderApp(wsPath('/points/P0007'));
    await screen.findByRole('heading', { level: 1 });
    await user.click(screen.getByRole('button', { name: /^Revise by the objections/ }));
    const dialog = await screen.findByRole('dialog', { name: 'Revise P0007 by the objections' });
    backend.state.points.find((p) => p.id === 'P0007')!.reasoning_reviews = [];
    await user.click(within(dialog).getByRole('button', { name: 'Start revision' }));
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toMatch(/no failed reasoning review and no open item to revise from/i);
  });

  it('manages keyboard focus in the dialog: moves in, wraps Tab/Shift+Tab, and Escape restores trigger focus', async () => {
    const { user, backend } = renderApp(wsPath('/points/P0007'));
    await screen.findByRole('heading', { level: 1 });
    const trigger = screen.getByRole('button', { name: /^Revise by the objections/ });
    trigger.focus();
    await user.click(trigger);

    const dialog = await screen.findByRole('dialog', { name: 'Revise P0007 by the objections' });
    const standard = within(dialog).getByRole('radio', { name: /^Standard/ });
    const submit = within(dialog).getByRole('button', { name: 'Start revision' });
    expect(dialog.contains(document.activeElement)).toBe(true);
    expect(document.activeElement).toBe(standard);

    // Shift+Tab from the first focusable wraps to the last focusable (Start revision)
    await user.keyboard('{Shift>}{Tab}{/Shift}');
    expect(document.activeElement).toBe(submit);

    // Tab from the last focusable wraps back to the first focusable (Standard)
    await user.keyboard('{Tab}');
    expect(document.activeElement).toBe(standard);

    // Escape closes without submitting and returns focus to the trigger button
    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(document.activeElement).toBe(trigger);
    expect(requestsTo(backend, 'POST', /\/points:verify$/)).toHaveLength(0);
  });

  it('hides and restores the revise button automatically on verify job lifecycle events, without refreshing on progress', async () => {
    const { backend } = renderApp(wsPath('/points/P0007'));
    await screen.findByRole('heading', { level: 1 });
    expect(screen.getByRole('button', { name: /^Revise by the objections/ })).toBeTruthy();
    await waitFor(() => expect(backend.sources.size).toBe(1));

    // Another tab or CLI starts a verify job for P0007 -> button disappears on its own
    const verifyJob: Job = {
      id: 'J0099',
      kind: 'verify',
      state: 'running',
      params: { point_ids: ['P0007'], revise: true },
      progress: null,
      created_at: '2026-12-27T12:00:00Z',
    };
    backend.state.jobs.unshift(verifyJob);
    backend.emit('job.created', verifyJob.id, { display_id: verifyJob.id, kind: 'verify' });
    await waitFor(() => expect(screen.queryByRole('button', { name: /^Revise by the objections/ })).toBeNull());

    // Progress updates do not trigger point detail refetches
    const fetchesBeforeProgress = requestsTo(backend, 'GET', /\/points\/P0007$/).length;
    backend.emit('job.progress', verifyJob.id, { state: 'running', progress: { phase: 'verifying' } });
    await new Promise((r) => setTimeout(r, 20));
    expect(requestsTo(backend, 'GET', /\/points\/P0007$/).length).toBe(fetchesBeforeProgress);

    // Job is cancelled -> button reappears on its own
    verifyJob.state = 'cancelled';
    backend.emit('job.state_changed', verifyJob.id, { from: 'running', to: 'cancelled' });
    expect(await screen.findByRole('button', { name: /^Revise by the objections/ })).toBeTruthy();
  });

  it('disables the open revise dialog with a reason and blocks submission when can_revise turns false', async () => {
    const { user, backend } = renderApp(wsPath('/points/P0007'));
    await screen.findByRole('heading', { level: 1 });
    await waitFor(() => expect(backend.sources.size).toBe(1));

    const actions = screen.getByRole('group', { name: 'Actions for P0007' });
    await user.click(within(actions).getByRole('button', { name: /^Revise by the objections/ }));
    const dialog = await screen.findByRole('dialog', { name: 'Revise P0007 by the objections' });
    const startBtn = within(dialog).getByTestId('revise-start') as HTMLButtonElement;
    expect(startBtn.disabled).toBe(false);

    // Someone starts a verify job for P0007 in another tab / CLI while the dialog is open
    backend.state.jobs.unshift({
      id: 'J0098',
      kind: 'verify',
      state: 'running',
      params: { point_ids: ['P0007'] },
      progress: null,
      created_at: '2026-12-27T12:00:00Z',
    });
    backend.emit('job.created', 'J0098', { display_id: 'J0098', kind: 'verify' });

    await waitFor(() => expect(startBtn.disabled).toBe(true));
    const notice = within(dialog).getByTestId('revise-unavailable');
    expect(notice.textContent).toMatch(/can no longer be revised/i);
    expect(startBtn.getAttribute('aria-describedby')).toBe(notice.id);

    // Neither clicking the button nor submitting the form directly sends a request
    await user.click(startBtn);
    const form = dialog.querySelector('form')!;
    fireEvent.submit(form);
    expect(requestsTo(backend, 'POST', /\/points:verify$/)).toHaveLength(0);

    // Closing the dialog after the trigger vanished moves focus to the stable actions group, not body
    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(document.activeElement).toBe(actions);
    expect(document.activeElement).not.toBe(document.body);
  });

  it('moves focus to the stable actions group (not document.body) with preventScroll after starting revision', async () => {
    const { user } = renderApp(wsPath('/points/P0007'));
    await screen.findByRole('heading', { level: 1 });
    const actions = screen.getByRole('group', { name: 'Actions for P0007' });
    const trigger = within(actions).getByRole('button', { name: /^Revise by the objections/ });
    trigger.focus();
    await user.click(trigger);

    const dialog = await screen.findByRole('dialog', { name: 'Revise P0007 by the objections' });
    const focusSpy = vi.spyOn(actions, 'focus');
    await user.click(within(dialog).getByRole('button', { name: 'Start revision' }));

    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    await waitFor(() => expect(screen.queryByRole('button', { name: /^Revise by the objections/ })).toBeNull());
    expect(document.activeElement).toBe(actions);
    expect(document.activeElement).not.toBe(document.body);
    expect(focusSpy).toHaveBeenCalledWith({ preventScroll: true });
    expect(actions.getAttribute('tabindex')).toBe('-1');
    expect(actions.className).toContain('focus:not-focus-visible:outline-none');
    focusSpy.mockRestore();
  });
});

describe('point detail: the experiment plan', () => {
  const link = (name: string) => screen.findByRole('link', { name });
  const status = async () => (await screen.findByTestId('plan-status')).textContent;

  it('has only a small link on a candidate, and nothing on a draft or an archived point', async () => {
    const backend = createMockBackend();
    const { router } = renderApp(wsPath('/points/P0002'), { backend });
    expect((await link('Write an experiment plan')).getAttribute('href')).toBe(wsPath('/points/P0002/plan'));
    expect(screen.queryByTestId('plan-status')).toBeNull();
    expect(screen.queryByText(/Write an experiment plan before the next runs/)).toBeNull();
    for (const [pid, state] of [['P0008', 'archived'], ['P0003', 'draft']] as const) {
      backend.state.points.find((p) => p.id === pid)!.status = state;
      await act(() => router.navigate(wsPath(`/points/${pid}`)));
      await screen.findByText(pid, { selector: 'span' });
      await screen.findByRole('heading', { name: 'Validation plan' });
      await waitFor(() => expect(requestsTo(backend, 'GET', /\/runs$/).length).toBeGreaterThan(0));
      expect(screen.queryByTestId('plan-status')).toBeNull();
      expect(screen.queryByRole('link', { name: 'Write an experiment plan' })).toBeNull();
    }
  });

  it('says how far the plan is, from none to the results', async () => {
    const backend = createMockBackend();
    const { queryClient } = renderApp(wsPath('/points/P0006'), { backend });
    expect(await status()).toBe('No experiment plan yet. Orange fills in what the card says; you add the rest.Write the plan');
    const again = () => act(() => queryClient.refetchQueries({ queryKey: qk.plans(WS_ID) }));
    backend.state.plans.plans.P0006 = { draft: { ...PLAN, success: '', metrics: [{ name: 'accuracy', better: null, note: '' }] }, draftAt: '2026-12-02T08:00:00Z', draftSeq: 3, planSeq: 0, versions: [], runs: {}, values: {}, verdict: null };
    await again();
    await waitFor(async () => expect(await status()).toMatch(/^Draft saved .*Still needed: Metrics, accuracy: Better when higher or lower; What counts as success\.Continue$/));
    lockPlan(backend);
    await again();
    await waitFor(async () => expect(await status()).toMatch(/^Version 1, locked Dec 1, 2026\. No results yet\.Open$/));
    addRun(backend, 'R0011', { role: 'method', dataset: 'Plate A' }, { acc: 0.9, memory: 4 }, { started_at: '2026-11-01T08:00:00Z' });
    await again();
    await waitFor(async () => expect(await status()).toMatch(/1 of 4 results in\. 1 different from the plan\. 1 question for you\.Open$/));
  });

  it('puts the plan in the place of the success and stop texts of the card, also where the card is edited', async () => {
    const backend = createMockBackend();
    lockPlan(backend, 'P0001');
    const { user } = renderApp(wsPath('/points/P0001'), { backend });
    const section = (await screen.findByTestId('plan-status')).closest('section')!;
    const replaced = await within(section).findByRole('link', { name: 'Replaced by the experiment plan, version 1' });
    expect(replaced.getAttribute('href')).toBe(wsPath('/points/P0001/plan'));
    expect(section.textContent).not.toContain('No improvement at ≤8 sensors');
    expect(section.textContent).toContain('3-seed MVE on the synthetic 2D plate dataset'); // the other texts stay
    await user.click(screen.getByRole('button', { name: 'Edit card' }));
    const dialog = within(await screen.findByRole('dialog'));
    // both fields can still be changed here: the sentence says which ones no longer count
    expect(dialog.getByRole('link', { name: 'The next two fields (Success threshold, Stop criteria) are replaced by the experiment plan, version 1' })).toBeTruthy();
    expect((dialog.getByLabelText(/^Success/) as HTMLTextAreaElement).value).toContain('≥20% lower relative L2 error'); // nothing is deleted
  });

  it.each([401, 500])('keeps the open card editor and its text when asking for the point again fails with %i', async (status) => {
    const backend = createMockBackend();
    const { fetch } = backend;
    let fails = false;
    backend.fetch = async (input, init) =>
      fails && /\/points\/P0001$/.test(input) && (init?.method ?? 'GET') === 'GET' ? Response.json({ error: { code: status === 401 ? 'auth.required' : 'internal', message: 'no' } }, { status }) : fetch(input, init);
    const { user, queryClient } = renderApp(wsPath('/points/P0001'), { backend });
    await user.click(await screen.findByRole('button', { name: 'Edit card' }));
    const field = () => within(screen.getByRole('dialog', { hidden: true })).getByLabelText(/^Success/) as HTMLTextAreaElement;
    await user.type(field(), ' My own words.');
    fails = true;
    await act(() => queryClient.refetchQueries({ queryKey: qk.point(WS_ID, 'P0001') }));
    await screen.findByTestId('not-current-notice');
    expect(field().value).toContain('My own words.');
    fails = false;
    await act(() => queryClient.refetchQueries({ queryKey: qk.point(WS_ID, 'P0001') }));
    expect(field().value).toContain('My own words.');
    await waitFor(() => expect(screen.queryByTestId('not-current-notice')).toBeNull());
    expect(field().value).toContain('My own words.');
  });

  it('leads to the plan after the work was started, and says what goes when a point is deleted', async () => {
    const { user, router } = renderApp(wsPath('/points/P0006'));
    await user.click(await screen.findByRole('button', { name: /Start working on P0006/ }));
    // the plan may be locked already, so the message asks for none
    expect(screen.queryByRole('button', { name: 'Write an experiment plan' })).toBeNull();
    await user.click(await screen.findByRole('button', { name: 'Open the experiment plan' }));
    expect(router.state.location.pathname).toBe(wsPath('/points/P0006/plan'));
    await act(() => router.navigate(wsPath('/points/P0008')));
    await user.click(await screen.findByRole('button', { name: /Delete P0008 permanently/ }));
    expect((await screen.findByRole('dialog')).textContent).toContain('Its experiment plan, if there is one, is deleted too; experiments and their runs stay.');
  });
});
