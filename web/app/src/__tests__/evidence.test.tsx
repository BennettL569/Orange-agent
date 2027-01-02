import { cleanup, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { qk } from '../api/keys';
import { createMockBackend } from '../mocks/backend';
import { answerText, evidenceLine, evidenceStanding, planLines } from '../lib/plan';
import { addResults, addRun, changeView, lockPlan, PLAN } from '../test/plans';
import { renderApp, requestsTo, WS_ID, wsPath } from '../test/renderApp';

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
    expect(within(dialog).getByTestId('evidence-summary').textContent).toContain('Evidence strength 3/5');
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
    expect(saved).toEqual({ ...preview, dry_run: undefined, plan_seq: 0, revision: expect.any(Number) });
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

/** What was recorded for P0001: rel_l2 on the validation split, against R0003. */
const RECORDED = {
  metric: 'rel_l2', split: 'val', better: 'lower' as const, runs: [{ run_id: 'R0002', experiment_id: 'E0001', arm: 'method' as const, used: true, reason: null }, { run_id: 'R0003', experiment_id: 'E0001', arm: 'baseline' as const, used: true, reason: null }],
  values: [], method: { seeds: [1], n: 1, mean: 0.5, std: null }, baseline: { seeds: [1], n: 1, mean: 0.6, std: null }, difference: 0.1, paired: true, stable: false,
  p_value: null, seeds: 1, e_score: 2, reason: 'too_few_seeds', notes: [], rule_version: 'experiment-evidence-1', rigor: {}, recorded_at: '2026-12-20T10:00:00Z', void_runs: [],
};

describe('one evidence record per point', () => {
  it('names the record that will be replaced before anything is recorded', async () => {
    const backend = createMockBackend();
    backend.state.points.find((p) => p.id === 'P0001')!.experiment_evidence = RECORDED;
    const { user } = renderApp(wsPath('/points/P0001'), { backend });
    const dialog = await fill(user);
    const replaced = 'A point keeps one evidence record. Recording this one replaces the present one: rel_l2 (val), compared with R0003, evidence strength 2/5.';
    expect(within(dialog).getByTestId('evidence-one').textContent).toBe(replaced);
    await user.click(within(dialog).getByRole('button', { name: 'Preview' }));
    await within(dialog).findByTestId('evidence-preview');
    expect(within(dialog).getByTestId('evidence-replaces').textContent).toBe(replaced);
    await user.click(within(dialog).getByRole('button', { name: 'Record evidence' }));
    expect(await screen.findByText('Evidence recorded: rel_l2, compared with R0003, evidence strength 3/5.')).toBeTruthy();
  });

  it('says that a later record replaces the first one while there is none', async () => {
    const { user } = renderApp(wsPath('/points/P0001'), { backend: createMockBackend() });
    const dialog = await fill(user);
    expect(within(dialog).getByTestId('evidence-one').textContent).toBe('A point keeps one evidence record. A later one replaces it.');
    await user.click(within(dialog).getByRole('button', { name: 'Preview' }));
    await within(dialog).findByTestId('evidence-preview');
    expect(within(dialog).queryByTestId('evidence-replaces')).toBeNull();
  });

  it('says in the preview whether this is enough for "verified by experiment"', async () => {
    const { user } = renderApp(wsPath('/points/P0001'), { backend: createMockBackend() });
    const dialog = await fill(user);
    const standing = async () => {
      await user.click(within(dialog).getByRole('button', { name: 'Preview' }));
      return (await within(dialog).findByTestId('evidence-standing')).textContent;
    };
    expect(await standing()).toBe('Not verified by experiment yet: every item of the rigor checklist must pass.');
    for (const item of ['Metric pre-registered', 'Fair baseline', 'No data leakage', 'Evaluator sealed', 'No post-hoc metric swap']) await user.selectOptions(within(dialog).getByLabelText(item), 'yes');
    expect(await standing()).toMatch(/^This is enough for "verified by experiment"/);
  });

  it('tells which part is missing, and what was compared under a plan', () => {
    const rigor = Object.fromEntries(['preregistered_metric', 'fair_baseline', 'no_leakage', 'sealed_evaluator', 'no_post_hoc_metric_swap'].map((i) => [i, true]));
    expect([[3, rigor], [2, rigor], [5, {}], [0, {}]].map(([e_score, r]) => evidenceStanding({ e_score: e_score as number, rigor: r as typeof rigor }))).toEqual(['enough', 'score_open', 'rigor_open', 'both_open']);
    const tr = { t: (key: string, params?: object) => JSON.stringify([key, params]) } as unknown as Parameters<typeof evidenceLine>[0];
    const plan = { compared: { baselines: ['CNN'], datasets: ['Plate A'] } } as unknown as NonNullable<Parameters<typeof evidenceLine>[1]['plan']>;
    expect(evidenceLine(tr, { ...RECORDED, split: null, plan })).toContain('CNN');
    expect(evidenceLine(tr, { ...RECORDED, split: null, plan })).not.toContain('R0003');
    expect(evidenceLine(tr, { ...RECORDED, split: 'test', notes: [], plan })).not.toContain('split_some');
    expect(evidenceLine(tr, { ...RECORDED, split: 'test', notes: ['other_split'], plan })).toContain('split_some'); // the values of CNN are from another one
  });
});

describe('experiment evidence with an experiment plan', () => {
  const setup = (over: Parameters<typeof lockPlan>[3] = {}) => {
    const backend = createMockBackend();
    lockPlan(backend, 'P0006', {}, over);
    addResults(backend);
    addRun(backend, 'R0015', {}, { accuracy: 0.5, memory: 9 });
    return backend;
  };
  const posts = (backend: ReturnType<typeof createMockBackend>) => requestsTo(backend, 'POST', /\/points\/P0006\/evidence$/).map((r) => r.body as Record<string, unknown>);
  async function open(backend: ReturnType<typeof createMockBackend>, last: string | null = 'R0015') {
    const { user } = renderApp(wsPath('/points/P0006/plan'), { backend });
    await user.click(await screen.findByRole('button', { name: 'Record evidence…' }));
    const dialog = within(await screen.findByRole('dialog'));
    await dialog.findByLabelText('R0011');
    if (last) await dialog.findByLabelText(last);
    return { user, dialog };
  }
  const roles = (dialog: Awaited<ReturnType<typeof open>>['dialog']) => ['R0011', 'R0012', 'R0013', 'R0014', 'R0015'].map((id) => (dialog.queryByLabelText(id) as HTMLSelectElement | null)?.value);

  it('fills in direction and roles from a planned comparison, and all of it can be changed', async () => {
    const backend = setup();
    const { user, dialog } = await open(backend);
    const compare = dialog.getByLabelText('Compare with') as HTMLSelectElement;
    expect([...compare.options].map((o) => o.text)).toEqual(['Choose by hand', 'CNN, Plate A']);
    const metric = dialog.getByLabelText('Metric') as HTMLSelectElement;
    // planned metrics come first
    expect([...metric.options].slice(0, 3).map((o) => o.text)).toEqual(['—', 'accuracy, in the plan', 'memory, in the plan']);
    await user.selectOptions(compare, 'CNN, Plate A');
    expect(roles(dialog)).toEqual(['method', 'method', 'baseline', 'baseline', '']);
    expect(metric.value).toBe(''); // two are planned: the user chooses
    await user.selectOptions(metric, 'memory');
    expect((dialog.getByLabelText('Direction') as HTMLSelectElement).value).toBe('lower');
    expect(roles(dialog)).toEqual(['method', 'method', 'baseline', 'baseline', '']);
    await user.selectOptions(metric, 'accuracy');
    expect((dialog.getByLabelText('Direction') as HTMLSelectElement).value).toBe('higher');
    // once a role is changed by hand it is no longer the planned comparison
    await user.selectOptions(dialog.getByLabelText('R0015'), 'method');
    expect(compare.value).toBe('');
    expect(roles(dialog)).toEqual(['method', 'method', 'baseline', 'baseline', 'method']);
  });

  it('takes the only planned metric with the comparison, and lets the user choose another value', async () => {
    const backend = createMockBackend();
    lockPlan(backend, 'P0006', { metrics: [PLAN.metrics[0]!] });
    addResults(backend, { accuracy: 'accuracy', memory: 'loss' });
    const { user, dialog } = await open(backend, null);
    const metric = dialog.getByLabelText('Metric') as HTMLSelectElement;
    const direction = dialog.getByLabelText('Direction') as HTMLSelectElement;
    const compare = dialog.getByLabelText('Compare with') as HTMLSelectElement;
    await user.selectOptions(compare, 'CNN, Plate A');
    expect([metric.value, direction.value]).toEqual(['accuracy', 'higher']);
    await user.selectOptions(metric, 'loss');
    // what the plan says about accuracy says nothing about loss; the runs are those of the comparison all the same
    expect([metric.value, direction.value]).toEqual(['loss', '']);
    expect(roles(dialog).slice(0, 4)).toEqual(['method', 'method', 'baseline', 'baseline']);
    expect(compare.value).not.toBe('');
    await user.selectOptions(direction, 'lower');
    await user.selectOptions(metric, '');
    expect(metric.value).toBe('');
    await user.selectOptions(metric, 'accuracy');
    expect([metric.value, direction.value]).toEqual(['accuracy', 'higher']);
    // a value chosen first stays when a comparison is chosen
    await user.selectOptions(compare, '');
    await user.selectOptions(metric, 'loss');
    await user.selectOptions(compare, 'CNN, Plate A');
    expect(metric.value).toBe('loss');
  });

  it('starts on the only planned comparison, and never over a choice that was made', async () => {
    const { dialog } = await open(setup());
    await waitFor(() => expect((dialog.getByLabelText('Compare with') as HTMLSelectElement).selectedOptions[0]!.text).toBe('CNN, Plate A'));
    expect(roles(dialog)).toEqual(['method', 'method', 'baseline', 'baseline', '']);
    cleanup();
    const backend = setup();
    backend.state.plans.plans.P0006!.versions[0]!.plan.baselines.push({ name: 'FNO', note: '' });
    addRun(backend, 'R0016', { role: 'FNO', dataset: 'Plate A' }, { accuracy: 0.9, memory: 8 });
    const two = await open(backend, 'R0016');
    expect((two.dialog.getByLabelText('Compare with') as HTMLSelectElement).value).toBe('');
    expect(roles(two.dialog)).toEqual(['', '', '', '', '']);
  });

  it('uses runs with another name for the metric, and says so', async () => {
    const backend = setup();
    const entry = backend.state.ledger.find((e) => e.run_id === 'R0014' && e.name === 'accuracy')!;
    entry.name = 'acc';
    changeView(backend, (view) => ({
      comparison: { ...view.comparison!, pairs: view.comparison!.pairs.map((p) => ({ ...p, renamed: (p.metric === 'accuracy' ? { R0014: { name: 'acc', split: null } } : {}) as typeof p.renamed })) },
    }));
    const { user, dialog } = await open(backend);
    await user.selectOptions(dialog.getByLabelText('Metric'), 'accuracy');
    const about = (id: string) => dialog.getByLabelText(id).closest('label')!.textContent;
    expect(about('R0014')).toContain('acc = 0.9');
    expect(about('R0013')).toContain('accuracy = 0.9');
    expect(dialog.queryByTestId('evidence-absent')).toBeNull();
  });

  it('says why planned runs are not used while nobody has said how they call the metric', async () => {
    const backend = setup();
    backend.state.plans.comparison.P0006 = { deviations: [{ kind: 'metric_absent', runs: ['R0014'], datasets: [], counted: true, metric: 'accuracy', version: null, changed: [], reason: '' }] };
    const { user, dialog } = await open(backend);
    expect(dialog.queryByTestId('evidence-absent')).toBeNull();
    await user.selectOptions(dialog.getByLabelText('Metric'), 'accuracy');
    const absent = dialog.getByTestId('evidence-absent');
    expect(absent.textContent).toContain('R0014: no value for accuracy.');
    expect(within(absent).getByRole('link').getAttribute('href')).toBe(wsPath('/points/P0006/plan#values'));
  });

  it('says under which name a run of the recorded evidence has the metric', async () => {
    const backend = createMockBackend();
    const arm = { seeds: [1, 2, 3], n: 3, mean: 0.5, std: 0.1 };
    const run = { experiment_id: 'E0001', used: true, reason: null };
    backend.state.points.find((p) => p.id === 'P0001')!.experiment_evidence = {
      metric: 'rel_l2', better: 'lower', runs: [{ ...run, run_id: 'R0002', arm: 'method' }, { ...run, run_id: 'R0003', arm: 'baseline', metric: 'l2_err', split: 'test' }],
      values: [], method: arm, baseline: arm, difference: 0.1, paired: true, stable: true,
      p_value: null, seeds: 3, e_score: 3, reason: 'stable', notes: [], rule_version: 'experiment-evidence-1', rigor: {},
      recorded_at: '2026-12-20T10:00:00Z', void_runs: [],
    };
    renderApp(wsPath('/points/P0001'), { backend });
    const row = async (id: string) => (await screen.findByRole('link', { name: id })).closest('li')!.textContent;
    expect(await row('R0003')).toContain('R0003, as l2_err (test)');
    expect(await row('R0002')).not.toContain(', as');
  });

  it('says of which data split the value of a run is, when it is not the one of the evidence', async () => {
    const backend = createMockBackend();
    const arm = { seeds: [1, 2, 3], n: 3, mean: 0.5, std: 0.1 };
    const run = { experiment_id: 'E0001', used: true, reason: null, arm: 'baseline' as const };
    backend.state.points.find((p) => p.id === 'P0001')!.experiment_evidence = {
      metric: 'rel_l2', better: 'lower', split: 'test',
      runs: [{ ...run, run_id: 'R0002', arm: 'method' }, { ...run, run_id: 'R0003', metric: 'rel_l2', split: 'val' }, { ...run, run_id: 'R0004', metric: 'rel_l2' }],
      values: [], method: arm, baseline: arm, difference: 0.1, paired: true, stable: true,
      p_value: null, seeds: 3, e_score: 3, reason: 'stable', notes: ['other_split'], rule_version: 'experiment-evidence-1', rigor: {},
      recorded_at: '2026-12-20T10:00:00Z', void_runs: [],
    };
    renderApp(wsPath('/points/P0001'), { backend });
    const row = async (id: string) => (await screen.findByRole('link', { name: id })).closest('li')!.textContent;
    expect(await row('R0003')).toContain('R0003, as rel_l2 (val)');
    expect(await row('R0004')).toContain('R0004, as rel_l2 (no data split named)');
    const summary = screen.getByTestId('evidence-summary').textContent;
    expect(summary).toContain('lower is better · test (not in every run)');
    expect(summary).toContain('Not all values are from the same data split');
  });

  it('shows the data split of a run that has the metric from another one, when choosing the runs', async () => {
    const backend = setup();
    for (const e of backend.state.ledger.filter((x) => x.name === 'accuracy' && x.run_id.startsWith('R001'))) e.split = ['R0013', 'R0014'].includes(e.run_id) ? 'val' : 'test';
    changeView(backend, (view) => ({
      comparison: { ...view.comparison!, pairs: view.comparison!.pairs.map((p) => (p.metric === 'accuracy' ? { ...p, split: 'test', renamed: { R0013: { name: 'accuracy', split: 'val' }, R0014: { name: 'accuracy', split: 'val' } } } : p)) },
    }));
    const { user, dialog } = await open(backend);
    await user.selectOptions(dialog.getByLabelText('Metric'), 'accuracy');
    const about = (id: string) => dialog.getByLabelText(id).closest('label')!.textContent;
    expect(about('R0014')).toContain('accuracy (val) = 0.9');
    expect(about('R0011')).toContain('accuracy = 0.91');
  });

  it('names a planned comparison that it cannot offer yet, and where the reason is', async () => {
    const backend = setup();
    const more = { ...PLAN, datasets: [...PLAN.datasets, { name: 'Plate B', note: '' }, { name: 'Plate C', note: '' }] };
    backend.state.plans.plans.P0006!.versions[0]!.plan = more;
    addRun(backend, 'R0018', { role: 'CNN', dataset: 'Plate C' }, { err: 0.1 }); // no result of the method there: still to run
    for (const [id, role] of [['R0016', 'method'], ['R0017', 'CNN']] as const) addRun(backend, id, { role, dataset: 'Plate B' }, { err: 0.1 });
    changeView(backend, (view) => ({ comparison: { ...view.comparison!, pairs: view.comparison!.pairs.filter((p) => p.dataset === 'Plate A') } }));
    const { dialog } = await open(backend, 'R0018');
    expect([...(dialog.getByLabelText('Compare with') as HTMLSelectElement).options].map((o) => o.text)).toEqual(['Choose by hand', 'CNN, Plate A']);
    const note = dialog.getByTestId('evidence-not-offered');
    expect(note.textContent).toContain('Not in this list: CNN (Plate B).');
    expect(within(note).getByRole('link').getAttribute('href')).toBe(wsPath('/points/P0006/plan'));
  });

  it('says on the point page that a run of the record was set aside since, and no longer once it is recorded again', async () => {
    const backend = setup();
    addRun(backend, 'R0016', { role: 'CNN', dataset: 'Plate A' }, { accuracy: 0.8, memory: 9 });
    const arm = { seeds: [1], n: 1, mean: 0.9, std: null };
    const run = { experiment_id: 'E0001', used: true, reason: null };
    backend.state.points.find((p) => p.id === 'P0006')!.experiment_evidence = {
      metric: 'accuracy', better: 'higher', runs: [{ ...run, run_id: 'R0011', arm: 'method' }, { ...run, run_id: 'R0013', arm: 'baseline' }], values: [], method: arm, baseline: arm,
      difference: 0, paired: true, stable: false, p_value: null, seeds: 1, e_score: 1, reason: 'no_advantage', notes: [], rule_version: 'experiment-evidence-1', rigor: {}, recorded_at: '2026-12-20T10:00:00Z', void_runs: [],
    };
    changeView(backend, () => ({ evidence_since: [{ run: 'R0013', why: 'set_aside', said: '', at: '2026-12-22T10:00:00Z' }] }));
    // the answer about the new record never comes: what was said since the old one must not stay with it
    const { fetch } = backend;
    let silent = false;
    backend.fetch = (input, init) => (silent && /\/plan$/.test(input) ? new Promise(() => {}) : fetch(input, init));
    const { user } = renderApp(wsPath('/points/P0006'), { backend });
    expect((await screen.findByTestId('evidence-since')).textContent).toContain('R0013 (set aside from the plan on Dec 22, 2026). The record has not changed.');
    silent = true;
    await user.click(screen.getByTestId('record-evidence'));
    const dialog = within(await screen.findByRole('dialog'));
    await user.selectOptions(await dialog.findByLabelText('Metric'), 'accuracy');
    await user.click(dialog.getByRole('button', { name: 'Preview' }));
    await dialog.findByTestId('evidence-preview');
    await user.click(dialog.getByRole('button', { name: 'Record evidence' }));
    await screen.findByText(/^Evidence recorded: /);
    expect(screen.queryByTestId('evidence-since')).toBeNull();
  });

  it('says on which datasets nothing is compared, where that is not known, and where two values look like a fraction and a percentage', () => {
    const tr = { t: (key: string, params?: object) => JSON.stringify([key, params]), label: (key: string) => key, formatDate: String, formatNumber: String } as unknown as Parameters<typeof planLines>[0];
    const lines = (compared: object, rest: object = {}) =>
      planLines(tr, { plan: { version: 1, locked_at: '', compared: { baselines: ['CNN'], baselines_planned: 1, datasets: [], datasets_planned: 2, ...compared }, ...rest } } as unknown as Parameters<typeof planLines>[1]).map((l) => JSON.parse(l) as [string, Record<string, string>]);
    const find = (all: [string, Record<string, string>][], key: string) => all.find(([k]) => k === key)?.[1];
    expect(find(lines({ one_side: ['A'] }), 'plans.evidence.one_side')).toEqual({ datasets: 'A' });
    expect(find(lines({}), 'plans.evidence.one_side')).toBeUndefined();
    const open = lines({ dataset_open: ['R0001'] });
    expect(find(open, 'plans.evidence.compared_open')).toMatchObject({ runs: 'R0001' });
    expect(find(open, 'plans.evidence.compared')).toBeUndefined();
    const other = { metric: 'f1', better: 'higher', dataset: 'A', method_mean: 92, baseline_mean: 0.9, difference: 91 };
    expect(find(lines({}, { other_metrics: [{ ...other, looks_percent: true }] }), 'plans.numbers.looks_percent')).toMatchObject({ metric: 'f1', names: 'CNN' });
    expect(find(lines({}, { other_metrics: [other] }), 'plans.numbers.looks_percent')).toBeUndefined();
  });

  it('names what left the plan, in recorded evidence', () => {
    const tr = { t: (key: string, params?: object) => JSON.stringify([key, params]), label: (key: string) => key, formatDate: String, formatNumber: String } as unknown as Parameters<typeof planLines>[0];
    const compared = { baselines: [], baselines_planned: 1, datasets: [], datasets_planned: 1, added_later: [], dropped_later: ['SVHN'] };
    const lines = planLines(tr, { plan: { version: 2, locked_at: '', compared } } as unknown as Parameters<typeof planLines>[1]);
    expect(lines).toContain(JSON.stringify(['plans.evidence.dropped_later', { names: 'SVHN' }]));
  });

  it('takes the data split of the planned comparison', async () => {
    const backend = setup();
    const { ledger, plans } = backend.state;
    for (const e of ledger.filter((x) => ['R0011', 'R0012', 'R0013', 'R0014'].includes(x.run_id) && x.name === 'memory')) {
      e.split = 'val';
      ledger.push({ ...e, id: `${e.id}t`, split: 'test' });
    }
    plans.plans.P0006!.values.memory = { values: [{ name: 'memory', split: 'test', dataset: null }], at: '2026-12-04T08:00:00Z' };
    const { user, dialog } = await open(backend);
    await user.selectOptions(dialog.getByLabelText('Compare with'), 'CNN, Plate A');
    await user.selectOptions(dialog.getByLabelText('Metric'), 'memory');
    expect((dialog.getByLabelText('Data split') as HTMLSelectElement).selectedOptions[0]!.text).toBe('test');
    await waitFor(() => expect(posts(backend)).toHaveLength(1));
    expect(posts(backend)[0]).toMatchObject({ metric: 'memory', split: 'test' });
  });

  it('shows no answer of the plan about another choice than the one on the page', async () => {
    const backend = setup();
    const { user, dialog } = await open(backend);
    await user.selectOptions(dialog.getByLabelText('Compare with'), 'CNN, Plate A');
    await user.selectOptions(dialog.getByLabelText('Metric'), 'memory');
    await dialog.findByTestId('plan-answer-preregistered_metric');
    await user.selectOptions(dialog.getByLabelText('Metric'), 'accuracy');
    expect(dialog.queryByText(/^Passed, by the dates in run\.json/)).toBeNull();
    await waitFor(() => expect(dialog.getAllByText(/^Passed, by the dates in run\.json/)).toHaveLength(2));
  });

  it('says whose answer counts, and which direction the plan has', () => {
    const tr = { t: (key: string, params: object) => JSON.stringify([key, params]), label: (key: string) => key, formatDate: String, formatNumber: String } as unknown as Parameters<typeof answerText>[0];
    const said = (reason: string, source: 'plan' | 'user', better: 'higher' | 'lower' = 'higher') => {
      const answer = { answer: 'cannot_tell', reason, runs: [], version: 1, source };
      const [key, params] = JSON.parse(answerText(tr, { metric: 'accuracy', better, plan: { answers: { preregistered_metric: answer } } } as unknown as Parameters<typeof answerText>[1], 'preregistered_metric')!) as [string, { planned: string }];
      return [key, params.planned];
    };
    for (const reason of ['planned_before_runs', 'locked_after_runs', 'other_version']) {
      expect(said(reason, 'plan')[0]).toBe(`plans.answer.${reason}`);
      expect(said(reason, 'user')[0]).toBe(`plans.answer.${reason}_user`);
    }
    expect(said('start_unknown', 'user')[0]).toBe('plans.answer.start_unknown');
    expect(said('direction_differs', 'user', 'higher')[1]).toBe('lower');
    expect(said('direction_differs', 'user', 'lower')[1]).toBe('higher');
  });

  it('shows the answer of the plan in place of the question, before the preview', async () => {
    const backend = setup();
    const { user, dialog } = await open(backend);
    await user.selectOptions(dialog.getByLabelText('Metric'), 'memory');
    await user.selectOptions(dialog.getByLabelText('Compare with'), 'CNN, Plate A');
    for (const item of ['preregistered_metric', 'no_post_hoc_metric_swap'])
      expect((await dialog.findByTestId(`plan-answer-${item}`)).textContent).toContain('Passed, by the dates in run.json. Version 1 was locked before the runs used here.');
    expect(dialog.queryByLabelText('Metric pre-registered')).toBeNull();
    expect(dialog.getByLabelText('Fair baseline')).toBeTruthy();
    // asked in the background and without the user's answers; no preview yet
    expect(posts(backend)).toHaveLength(1);
    expect(posts(backend)[0]).toMatchObject({ dry_run: true, metric: 'memory', rigor: {} });
    expect(dialog.queryByTestId('evidence-preview')).toBeNull();

    await user.click(dialog.getByRole('button', { name: 'Preview' }));
    expect((await dialog.findByTestId('evidence-plan')).textContent).toContain('From the experiment plan');
    await user.click(dialog.getByRole('button', { name: 'Record evidence' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(posts(backend).filter((body) => !body.dry_run)).toMatchObject([{ plan_seq: 7, metric: 'memory' }]);
  });

  it('lets the user answer where the plan cannot tell', async () => {
    const backend = setup();
    const kept = backend.state.plans.plans.P0006!.versions[0]!;
    const open_ = { answer: 'cannot_tell' as const, reason: 'start_unknown', runs: [{ run: 'R0011', why: 'no_start' }], version: null, source: 'user' as const };
    backend.state.plans.evidence.P0006 = {
      version: 1, sha256: kept.sha256, locked_at: kept.locked_at,
      answers: { preregistered_metric: open_, no_post_hoc_metric_swap: open_ },
      compared: { baselines: ['CNN'], baselines_planned: 1, datasets: ['Plate A'], datasets_planned: 1 },
    };
    const { user, dialog } = await open(backend);
    await user.selectOptions(dialog.getByLabelText('Metric'), 'memory');
    await user.selectOptions(dialog.getByLabelText('Compare with'), 'CNN, Plate A');
    expect((await dialog.findByTestId('plan-answer-preregistered_metric')).textContent).toMatch(/^It is open whether these runs started after the lock: R0011.*Your answer counts\./);
    await user.selectOptions(dialog.getByLabelText('Metric pre-registered'), 'yes');
    await user.click(dialog.getByRole('button', { name: 'Preview' }));
    await dialog.findByTestId('evidence-preview');
    expect(posts(backend).at(-1)!.rigor).toMatchObject({ preregistered_metric: true });
  });

  it('offers a note against "older than the plan", and no answer against "not in the plan"', async () => {
    const backend = setup({ locked_at: '2026-12-10T08:00:00Z' }); // the runs started on the 3rd
    for (const id of ['R0011', 'R0012', 'R0013', 'R0014']) backend.state.ledger.push({ ...backend.state.ledger.find((e) => e.run_id === id)!, id: `x${id}`, name: 'speed' });
    const { user, dialog } = await open(backend);
    await user.selectOptions(dialog.getByLabelText('Metric'), 'memory');
    await user.selectOptions(dialog.getByLabelText('Compare with'), 'CNN, Plate A');
    expect((await dialog.findByTestId('plan-answer-preregistered_metric')).textContent).toContain('answer "Passed" and note');
    expect(dialog.getByLabelText('Metric pre-registered')).toBeTruthy();
    expect(dialog.getByLabelText('Note on Metric pre-registered (needed for “Passed”)')).toBeTruthy();

    await user.click(dialog.getByRole('button', { name: 'Cancel' }));
    await user.click(screen.getByRole('button', { name: 'Record evidence…' }));
    const again = within(await screen.findByRole('dialog'));
    await user.selectOptions(await again.findByLabelText('Compare with'), 'CNN, Plate A');
    await user.selectOptions(again.getByLabelText('Metric'), 'speed');
    await user.selectOptions(again.getByLabelText('Direction'), 'higher');
    const answer = await again.findByTestId('plan-answer-preregistered_metric');
    await waitFor(() => expect(answer.textContent).toContain('is none of the metrics of the plan'));
    expect(again.queryByLabelText('Metric pre-registered')).toBeNull();
    expect(within(answer).getByRole('link', { name: 'Open the experiment plan' }).getAttribute('href')).toBe(wsPath('/points/P0006/plan#values'));
  });

  it('keeps the user\'s own "no" in sight and lets the user answer although the plan does', async () => {
    const { user, dialog } = await open(setup());
    await user.selectOptions(dialog.getByLabelText('Metric'), 'memory');
    await user.selectOptions(dialog.getByLabelText('Metric pre-registered'), 'no');
    await user.selectOptions(dialog.getByLabelText('Compare with'), 'CNN, Plate A');
    const row = await dialog.findByTestId('plan-answer-preregistered_metric');
    expect(row.textContent).toContain('Passed');
    expect((dialog.getByLabelText('Metric pre-registered') as HTMLSelectElement).value).toBe('no');
    expect(dialog.queryByLabelText('No post-hoc metric swap')).toBeNull();
    await user.click(within(dialog.getByTestId('rigor-no_post_hoc_metric_swap')).getByRole('button', { name: 'Answer it myself' }));
    expect(dialog.getByLabelText('No post-hoc metric swap')).toBeTruthy();
  });

  it('says on the point page which answers come from the plan, and which from the user', async () => {
    const backend = setup();
    const { user, dialog } = await open(backend);
    await user.selectOptions(dialog.getByLabelText('Metric'), 'memory');
    await user.selectOptions(dialog.getByLabelText('Compare with'), 'CNN, Plate A');
    await user.selectOptions(dialog.getByLabelText('Fair baseline'), 'yes');
    await user.click(dialog.getByRole('button', { name: 'Preview' }));
    await dialog.findByTestId('evidence-preview');
    await user.click(dialog.getByRole('button', { name: 'Record evidence' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    await user.click(screen.getByRole('link', { name: /^← P0006/ }));
    const plan = await screen.findByTestId('evidence-plan');
    expect(plan.textContent).toContain('it cannot prove the order');
    const rows = within(screen.getByTestId('evidence-statement'));
    expect(rows.getByText('Passed (your statement)')).toBeTruthy();
    expect(screen.getByTestId('evidence-note').textContent).toContain('What the experiment plan answers in the rigor checklist rests on the dates in run.json');
    expect(screen.queryByText(/Write an experiment plan before the next runs/)).toBeNull();
  });

  it('does not say that the plan vouches for a checklist that it could not answer', async () => {
    const backend = setup();
    const kept = backend.state.plans.plans.P0006!.versions[0]!;
    const mine = { answer: 'cannot_tell' as const, reason: 'start_unknown', runs: [{ run: 'R0011', why: 'no_start' }], version: null, source: 'user' as const };
    backend.state.plans.evidence.P0006 = {
      version: 1, sha256: kept.sha256, locked_at: kept.locked_at,
      answers: { preregistered_metric: mine, no_post_hoc_metric_swap: mine },
      compared: { baselines: ['CNN'], baselines_planned: 1, datasets: ['Plate A'], datasets_planned: 1 },
    };
    const { user, dialog } = await open(backend);
    await user.selectOptions(dialog.getByLabelText('Compare with'), 'CNN, Plate A');
    await user.selectOptions(dialog.getByLabelText('Metric'), 'memory');
    await user.click(dialog.getByRole('button', { name: 'Preview' }));
    await dialog.findByTestId('evidence-preview');
    await user.click(dialog.getByRole('button', { name: 'Record evidence' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    await user.click(screen.getByRole('link', { name: /^← P0006/ }));
    await screen.findByTestId('evidence-plan');
    const note = screen.getByTestId('evidence-note').textContent!;
    expect(note).not.toContain('What the experiment plan answers');
    expect(note).toContain('rigor checklist');
  });

  it('suggests a plan in one muted line where there is none', async () => {
    renderApp(wsPath('/points/P0006'));
    const line = await screen.findByText(/Write an experiment plan before the next runs, and Orange can answer “Metric pre-registered” and “No post-hoc metric swap” in the rigor checklist from dates\./);
    expect(within(line).getByRole('link').getAttribute('href')).toBe(wsPath('/points/P0006/plan'));
  });
});
