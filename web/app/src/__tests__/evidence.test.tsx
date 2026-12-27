import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { qk } from '../api/keys';
import { createMockBackend } from '../mocks/backend';
import { renderApp, WS_ID, wsPath } from '../test/renderApp';

const evidencePosts = (backend: ReturnType<typeof createMockBackend>) =>
  backend.requests.filter((r) => r.method === 'POST' && r.path.endsWith('/points/P0001/evidence')).map((r) => r.body as Record<string, unknown>);

function delayFirstPreview(backend: ReturnType<typeof createMockBackend>) {
  let release!: () => void;
  const gate = new Promise<void>((resolve) => { release = resolve; });
  const fetch = backend.fetch;
  let first = true;
  backend.fetch = async (input, init) => {
    const response = await fetch(input, init);
    if (first && input.endsWith('/evidence')) {
      first = false;
      await gate;
    }
    return response;
  };
  return release;
}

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
    expect(within(screen.getByRole('region', { name: 'Venue fit' })).getAllByTestId('venue-outdated')).toHaveLength(3);
    const real = evidencePosts(backend).at(-1)!;
    expect(real.dry_run).toBeUndefined();
    expect(real.revision).toBeTypeOf('number');
    expect(real.better).toBe('higher');
  });

  it('ignores a preview that arrives after a direction change', async () => {
    const backend = createMockBackend();
    const release = delayFirstPreview(backend);
    const { user, queryClient } = renderApp(wsPath('/points/P0001'), { backend });
    const dialog = within(await fill(user));
    const preview = dialog.getByRole('button', { name: 'Preview' });
    await user.click(preview);
    expect(preview.getAttribute('aria-busy')).toBe('true');
    await user.selectOptions(dialog.getByLabelText('Direction'), 'higher');
    release();
    await waitFor(() => expect(queryClient.isMutating()).toBe(0));
    await waitFor(() => expect(preview.getAttribute('aria-busy')).toBe('false'));
    expect(dialog.queryByTestId('evidence-preview')).toBeNull();
    expect((dialog.getByRole('button', { name: 'Record evidence' }) as HTMLButtonElement).disabled).toBe(true);
    expect(evidencePosts(backend)).toHaveLength(1);
  });

  it('keeps the newer preview and records it when an earlier preview succeeds late', async () => {
    const backend = createMockBackend();
    const release = delayFirstPreview(backend);
    const { user, queryClient } = renderApp(wsPath('/points/P0001'), { backend });
    const dialog = within(await fill(user));
    const preview = dialog.getByRole('button', { name: 'Preview' });
    await user.click(preview);
    await user.selectOptions(dialog.getByLabelText('Direction'), 'higher');
    await user.click(preview);
    expect((await dialog.findByTestId('evidence-preview')).textContent).toContain('higher is better');
    release();
    await waitFor(() => expect(queryClient.isMutating()).toBe(0));
    expect(dialog.getByTestId('evidence-preview').textContent).toContain('higher is better');
    expect(dialog.getByTestId('evidence-preview').textContent).not.toContain('lower is better');
    await user.click(dialog.getByRole('button', { name: 'Record evidence' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(evidencePosts(backend).at(-1)?.better).toBe('higher');
  });

  it('keeps the newer preview when an earlier request fails late', async () => {
    const backend = createMockBackend();
    const release = delayFirstPreview(backend);
    backend.failNext('POST', /\/evidence$/, 422, 'point.evidence_runs_refused', 'refused');
    const { user, queryClient } = renderApp(wsPath('/points/P0001'), { backend });
    const dialog = within(await fill(user));
    const preview = dialog.getByRole('button', { name: 'Preview' });
    await user.click(preview);
    await user.selectOptions(dialog.getByLabelText('Direction'), 'higher');
    await user.click(preview);
    release();
    await waitFor(() => expect(queryClient.isMutating()).toBe(0));
    expect(evidencePosts(backend).map((p) => p.better)).toEqual(['lower', 'higher']);
    expect(await dialog.findByTestId('evidence-preview')).toBeTruthy();
    expect(dialog.queryByRole('alert')).toBeNull();
  });

  it('retires the previous preview as soon as another is requested, even if it fails', async () => {
    const backend = createMockBackend();
    const { user } = renderApp(wsPath('/points/P0001'), { backend });
    const dialog = within(await fill(user));
    const preview = dialog.getByRole('button', { name: 'Preview' });
    await user.click(preview);
    await dialog.findByTestId('evidence-preview');
    backend.failNext('POST', /\/evidence$/, 422, 'point.evidence_runs_refused', 'refused');
    await user.click(preview);
    await dialog.findByRole('alert');
    expect(dialog.queryByTestId('evidence-preview')).toBeNull();
    expect((dialog.getByRole('button', { name: 'Record evidence' }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('uses the server preview revision across a point refresh and surfaces the 409', async () => {
    const backend = createMockBackend();
    const point = backend.state.points.find((p) => p.id === 'P0001')!;
    const { user, queryClient } = renderApp(wsPath('/points/P0001'), { backend });
    const dialog = within(await fill(user));
    // The open form, dry run and refreshed point all have different revisions.
    const revision = ++point.revision;
    await user.click(dialog.getByRole('button', { name: 'Preview' }));
    await dialog.findByTestId('evidence-preview');
    point.revision++;
    point.title = 'Edited elsewhere';
    await queryClient.refetchQueries({ queryKey: qk.point(WS_ID, point.id) });
    await screen.findByText(point.title);
    const record = dialog.getByRole('button', { name: 'Record evidence' }) as HTMLButtonElement;
    await user.click(record);
    expect(evidencePosts(backend)[1]?.revision).toBe(revision);
    expect((await dialog.findByRole('alert')).textContent).toMatch(/changed elsewhere/);
    expect(dialog.queryByTestId('evidence-preview')).toBeNull();
    expect(record.disabled).toBe(true);
    expect(point.experiment_evidence).toBeFalsy();
  });

  it('records the exact preview request even if a ledger refresh hides the split field', async () => {
    const backend = createMockBackend();
    const { user, queryClient } = renderApp(wsPath('/points/P0001'), { backend });
    const dialog = within(await fill(user));
    const split = dialog.getByLabelText('Data split');
    await user.selectOptions(split, within(split).getByRole('option', { name: 'test' }));
    await user.click(dialog.getByRole('button', { name: 'Preview' }));
    await dialog.findByTestId('evidence-preview');
    for (const entry of backend.state.ledger) entry.split = 'test';
    await queryClient.refetchQueries({ queryKey: qk.runs(WS_ID) });
    await waitFor(() => expect(dialog.queryByLabelText('Data split')).toBeNull());
    await user.click(dialog.getByRole('button', { name: 'Record evidence' }));
    const [preview, saved] = evidencePosts(backend);
    expect(preview?.split).toBe('test');
    expect(saved).toEqual({ ...preview, dry_run: undefined, revision: expect.any(Number) });
  });

  it('distinguishes the literal "-" split from no split for run values and requests', async () => {
    const backend = createMockBackend();
    const { ledger } = backend.state;
    const entry = ledger.find((e) => e.run_id === 'R0002' && e.name === 'rel_l2')!;
    ledger.push({ ...entry, id: 'dash', split: '-', value: 0.777 }, { ...entry, id: 'none', split: null, value: 0.888 });
    const { user } = renderApp(wsPath('/points/P0001'), { backend });
    const dialog = within(await fill(user));
    const split = dialog.getByLabelText('Data split');
    const run = dialog.getByLabelText('R0002');
    for (const [name, value, expected] of [['-', '0.777', '-'], ['(no split)', '0.888', '']]) {
      await user.selectOptions(split, within(split).getByRole('option', { name }));
      expect(document.getElementById(run.getAttribute('aria-describedby')!)!.textContent).toContain(`rel_l2 = ${value}`);
      await user.click(dialog.getByRole('button', { name: 'Preview' }));
      await dialog.findByTestId('evidence-preview');
      expect(evidencePosts(backend).at(-1)?.split).toBe(expected);
    }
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

  it('explains when evidence is invalid because the hypothesis or method changed, including alongside void runs', async () => {
    const arm = { seeds: [1, 2, 3], n: 3, mean: 0.5, std: 0.1 };
    const makeEvidence = (extra: Record<string, unknown>) => ({
      metric: 'rel_l2', better: 'lower' as const, runs: [], values: [], method: arm, baseline: arm, difference: 0.1,
      paired: true, stable: true, p_value: null, seeds: 3, e_score: 3, reason: 'stable', notes: [],
      rule_version: 'experiment-evidence-1', rigor: {}, recorded_at: '2026-12-20T10:00:00Z',
      void_runs: [] as string[], valid: false, ...extra,
    });

    const onlyChanged = createMockBackend();
    onlyChanged.state.points.find((p) => p.id === 'P0001')!.experiment_evidence = makeEvidence({ card_changed: true });
    const first = renderApp(wsPath('/points/P0001'), { backend: onlyChanged });
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toMatch(/hypothesis or the method changed/i);
    expect(alert.textContent).toMatch(/record.*again/i);
    expect(alert.textContent).not.toMatch(/voided/i);
    expect(within(screen.getByTestId('dim-E')).queryByTestId('evidence-explanation')).toBeNull();
    first.unmount();

    const both = createMockBackend();
    both.state.points.find((p) => p.id === 'P0001')!.experiment_evidence = makeEvidence({ void_runs: ['R0001'], card_changed: true });
    const second = renderApp(wsPath('/points/P0001'), { backend: both });
    const bothAlert = await screen.findByRole('alert');
    expect(bothAlert.textContent).toMatch(/R0001 was voided/);
    expect(bothAlert.textContent).toMatch(/hypothesis or the method changed/i);
    second.unmount();

    const zh = createMockBackend();
    zh.state.config.locale.ui_locale = 'zh-CN';
    zh.state.points.find((p) => p.id === 'P0001')!.experiment_evidence = makeEvidence({ card_changed: true });
    renderApp(wsPath('/points/P0001'), { backend: zh, locale: 'zh-CN' });
    const zhAlert = await screen.findByRole('alert');
    expect(zhAlert.textContent).toContain('假设或方法');
    expect(zhAlert.textContent).toContain('重新记录证据');
  });

  it('marks verdicts in outdated_verdicts on the point page and excludes them from the board highest target', async () => {
    const backend = createMockBackend();
    const point = backend.state.points.find((p) => p.id === 'P0001')!;
    point.outdated_verdicts = ['cas-q2'];

    const en = renderApp(wsPath('/points/P0001'), { backend });
    const venues = await screen.findByRole('region', { name: 'Venue fit' });
    const cas = await within(venues).findByTestId('venue-cas-q2');
    const outdated = within(cas).getByTestId('venue-outdated');
    expect(outdated.textContent).toMatch(/made before the current evidence/i);
    // explanation is both on the badge title and readable by screen readers
    const badge = within(outdated).getByText(/made before the current evidence/i);
    expect(badge.getAttribute('title')).toMatch(/assess/i);
    expect(outdated.textContent).toMatch(/assess/i);
    expect(within(within(venues).getByTestId('venue-ccf-b')).queryByTestId('venue-outdated')).toBeNull();
    en.unmount();

    const zhBackend = createMockBackend();
    zhBackend.state.config.locale.ui_locale = 'zh-CN';
    zhBackend.state.points.find((p) => p.id === 'P0001')!.outdated_verdicts = ['cas-q2'];
    const zh = renderApp(wsPath('/points/P0001'), { backend: zhBackend, locale: 'zh-CN' });
    const zhVenues = await screen.findByRole('region', { name: '期刊适配' });
    const zhOutdated = within(await within(zhVenues).findByTestId('venue-cas-q2')).getByTestId('venue-outdated');
    expect(zhOutdated.textContent).toContain('早于当前证据');
    expect(zhOutdated.textContent).toContain('重新做期刊/会议评估');
    zh.unmount();

    // Board list view: outdated CAS Q2 ("meets") is not shown as the highest target reached.
    const board = renderApp(wsPath('/points?view=list'), { backend });
    const row = await screen.findByTestId('row-P0001');
    expect(await within(row).findByText('CCF-B')).toBeTruthy();
    expect(within(row).queryByText('CAS Q2')).toBeNull();
    board.unmount();

    // Older server payloads without outdated_verdicts treat it as [].
    const legacy = createMockBackend();
    renderApp(wsPath('/points/P0001'), { backend: legacy });
    const legacyVenues = await screen.findByRole('region', { name: 'Venue fit' });
    await within(legacyVenues).findByTestId('venue-cas-q2');
    expect(within(legacyVenues).queryByTestId('venue-outdated')).toBeNull();
  });

  it('says "no experiment yet" on a reasoning-verified point only when no experiment evidence is recorded', async () => {
    const arm = { seeds: [1, 2], n: 2, mean: 0.5, std: 0.1 };
    const weak = {
      metric: 'rel_l2', better: 'lower' as const, runs: [], values: [], method: arm, baseline: arm, difference: 0.1,
      paired: true, stable: false, p_value: null, seeds: 2, e_score: 2, reason: 'too_few_seeds', notes: [],
      rule_version: 'experiment-evidence-1', rigor: {}, recorded_at: '2026-12-20T10:00:00Z', void_runs: [],
    };

    const withoutExp = createMockBackend();
    const first = renderApp(wsPath('/points/P0001'), { backend: withoutExp });
    expect((await screen.findByTestId('evidence-note')).textContent).toMatch(/no experiment yet/);
    first.unmount();

    const withExp = createMockBackend();
    withExp.state.points.find((p) => p.id === 'P0001')!.experiment_evidence = weak;
    const second = renderApp(wsPath('/points/P0001'), { backend: withExp });
    const enNote = (await screen.findByTestId('evidence-note')).textContent ?? '';
    expect(enNote).not.toMatch(/no experiment yet/i);
    expect(enNote).toMatch(/recorded experiment.*does not.*experiment verification/i);
    second.unmount();

    const zhWithExp = createMockBackend();
    zhWithExp.state.config.locale.ui_locale = 'zh-CN';
    zhWithExp.state.points.find((p) => p.id === 'P0001')!.experiment_evidence = weak;
    renderApp(wsPath('/points/P0001'), { backend: zhWithExp, locale: 'zh-CN' });
    const zhNote = (await screen.findByTestId('evidence-note')).textContent ?? '';
    expect(zhNote).not.toContain('尚未做实验');
    expect(zhNote).toContain('已记录的实验');
  });
});
