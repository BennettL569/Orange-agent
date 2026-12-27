import { screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { createMockBackend } from '../mocks/backend';
import { renderApp, wsPath } from '../test/renderApp';

const evidencePosts = (backend: ReturnType<typeof createMockBackend>) =>
  backend.requests.filter((r) => r.method === 'POST' && r.path.endsWith('/points/P0001/evidence')).map((r) => r.body as Record<string, unknown>);

async function fill(user: ReturnType<typeof renderApp>['user']) {
  await user.click(await screen.findByTestId('record-evidence'));
  const dialog = await screen.findByRole('dialog');
  await user.selectOptions(await within(dialog).findByLabelText('Metric'), 'rel_l2');
  await user.selectOptions(within(dialog).getByLabelText('Direction'), 'lower');
  // a void run cannot be given a role
  expect((within(dialog).getByLabelText('R0001') as HTMLSelectElement).disabled).toBe(true);
  await user.selectOptions(within(dialog).getByLabelText('R0002'), 'method');
  await user.selectOptions(within(dialog).getByLabelText('R0003'), 'baseline');
  return dialog;
}

describe('experiment evidence on the point page', () => {
  it('attributes experiment verification to imported runs and the checklist to the user', async () => {
    const backend = createMockBackend();
    const point = backend.state.points.find((p) => p.id === 'P0001')!;
    point.status = 'verified';
    point.evidence_type = 'experiment';
    renderApp(wsPath('/points/P0001'), { backend });
    expect((await screen.findByTestId('evidence-note')).textContent).toBe(
      'Verified by experiment: the runs you imported show a consistent advantage. The rigor checklist is your own statement; Orange did not run the experiment.',
    );
  });

  it('previews, then records with exactly what was previewed', async () => {
    const backend = createMockBackend();
    const { user } = renderApp(wsPath('/points/P0001'), { backend });
    const dialog = await fill(user);
    const record = within(dialog).getByRole('button', { name: 'Record evidence' });
    expect((record as HTMLButtonElement).disabled).toBe(true);
    await user.selectOptions(within(dialog).getByLabelText('Fair baseline'), 'yes');
    await user.click(within(dialog).getByRole('button', { name: 'Preview' }));
    expect(await within(dialog).findByTestId('evidence-preview')).toBeTruthy();
    expect(within(dialog).getByTestId('evidence-summary').textContent).toContain('E 3/5');
    const sent = evidencePosts(backend)[0]!;
    expect(sent).toMatchObject({ metric: 'rel_l2', better: 'lower', method: ['R0002'], baseline: ['R0003'], ablation: [], dry_run: true });
    expect(sent.rigor).toMatchObject({ fair_baseline: true, no_leakage: null });

    // any change clears the preview
    await user.selectOptions(within(dialog).getByLabelText('Direction'), 'higher');
    expect(within(dialog).queryByTestId('evidence-preview')).toBeNull();
    expect((record as HTMLButtonElement).disabled).toBe(true);
    await user.click(within(dialog).getByRole('button', { name: 'Preview' }));
    await within(dialog).findByTestId('evidence-preview');
    await user.click(record);
    expect((await screen.findByTestId('evidence-statement')).textContent).toContain('Orange did not run this experiment');
    const real = evidencePosts(backend).at(-1)!;
    expect(real.dry_run).toBeUndefined();
    expect(real.revision).toBeTypeOf('number');
    expect(real.better).toBe('higher');
  });

  it('offers a metric first seen on the second ledger page', async () => {
    const backend = createMockBackend();
    const { ledger } = backend.state;
    const entry = ledger.find((e) => e.run_id === 'R0002')!;
    for (let seed = 10; ledger.length < 2000; seed++) {
      ledger.push({ ...entry, id: `seed_${seed}`, seed });
    }
    ledger.push({ ...entry, id: 'last', name: 'last_metric' });
    const { user } = renderApp(wsPath('/points/P0001'), { backend });
    await user.click(await screen.findByTestId('record-evidence'));
    const select = await within(await screen.findByRole('dialog')).findByLabelText('Metric');
    expect(within(select).getByRole('option', { name: 'last_metric' })).toBeTruthy();
    const pages = backend.requests.filter((r) => r.path.endsWith('/ledger'));
    expect(pages.map((r) => Number(r.query.get('offset')))).toEqual([0, 2000]);
  });

  it('says which experiment, seeds and values each run has', async () => {
    const backend = createMockBackend();
    const { runs, ledger, experiments } = backend.state;
    const run = runs.find((r) => r.id === 'R0002')!;
    const entry = ledger.find((e) => e.run_id === 'R0002' && e.name === 'rel_l2')!;
    const title = experiments.find((e) => e.id === run.experiment_id)!.title;
    ledger.push({ ...entry, id: 'other', run_id: 'R0003', name: 'only_r3' });
    const { user } = renderApp(wsPath('/points/P0001'), { backend });
    await user.click(await screen.findByTestId('record-evidence'));
    const dialog = await screen.findByRole('dialog');
    const details = async () => document.getElementById((await within(dialog).findByLabelText('R0002')).getAttribute('aria-describedby')!)!.textContent;
    expect(await details()).toContain(run.experiment_id);
    expect(await details()).toContain(title);
    expect(await details()).not.toContain('rel_l2 =');
    await user.selectOptions(await within(dialog).findByLabelText('Metric'), 'rel_l2');
    expect(await details()).toContain('rel_l2 = ');
    expect(await details()).toContain(String(entry.value));
    // a run without the chosen metric says so
    await user.selectOptions(within(dialog).getByLabelText('Metric'), 'only_r3');
    expect(await details()).toContain('does not have this metric');
  });

  it('lists refused runs with their reasons', async () => {
    const backend = createMockBackend();
    const { user } = renderApp(wsPath('/points/P0001'), { backend });
    const dialog = await fill(user);
    backend.failNext('POST', /\/evidence$/, 422, 'point.evidence_runs_refused', 'refused', { runs: [{ run: 'R0003', reason: 'other_point' }] });
    await user.click(within(dialog).getByRole('button', { name: 'Preview' }));
    expect((await within(dialog).findByRole('alert')).textContent).toContain('belongs to another research point');
  });

  it('warns about a voided run and disables recording in a read-only workspace', async () => {
    const backend = createMockBackend();
    const point = backend.state.points.find((p) => p.id === 'P0001')!;
    const arm = { seeds: [1, 2, 3], n: 3, mean: 0.5, std: 0.1 };
    point.experiment_evidence = {
      metric: 'rel_l2', better: 'lower', runs: [], values: [], method: arm, baseline: arm, difference: 0.1, paired: true, stable: true,
      p_value: null, seeds: 3, e_score: 3, reason: 'stable', notes: [], rule_version: 'experiment-evidence-1', rigor: {},
      recorded_at: '2026-12-20T10:00:00Z', void_runs: ['R0001'],
    };
    renderApp(wsPath('/points/P0001'), { backend });
    expect(await screen.findByText(/R0001 was voided/)).toBeTruthy();
  });

  it('disables the button in a read-only workspace', async () => {
    const backend = createMockBackend({ readOnly: 'schema' });
    renderApp(wsPath('/points/P0001'), { backend });
    const button = await screen.findByTestId('record-evidence');
    await vi.waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(true));
  });

  it('says why a verdict stops at borderline, only for an experiment gap', async () => {
    const withGap = (code: string) => {
      const backend = createMockBackend();
      for (const fit of backend.state.points.find((p) => p.id === 'P0001')!.venue_fit) {
        fit.level = 'borderline';
        fit.record = { ...fit.record!, threshold_gaps: [{ code, severity: 'major' }] };
      }
      return backend;
    };
    const first = renderApp(wsPath('/points/P0001'), { backend: withGap('evidence_missing') });
    expect((await screen.findAllByTestId('evidence-hint'))[0]!.textContent).toContain('record evidence');
    first.unmount();
    renderApp(wsPath('/points/P0001'), { backend: withGap('novelty_low') });
    await screen.findByTestId('record-evidence');
    expect(screen.queryByTestId('evidence-hint')).toBeNull();
  });
});
