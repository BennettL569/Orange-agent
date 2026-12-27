import { screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { createMockBackend } from '../mocks/backend';
import { renderApp, wsPath } from '../test/renderApp';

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
