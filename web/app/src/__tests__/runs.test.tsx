import { screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { LOCALE_STORAGE_KEY } from '../i18n/I18nProvider';
import { createMockBackend } from '../mocks/backend';
import { lockPlan } from '../test/plans';
import { renderApp, requestsTo, wsPath } from '../test/renderApp';

afterEach(() => localStorage.removeItem(LOCALE_STORAGE_KEY));

const runsRegion = () => screen.findByRole('region', { name: 'Runs' });

describe('Experiments page: run list', () => {
  it('is reachable from the navigation and shows seeds, duration and cost', async () => {
    const { user, router } = renderApp(wsPath('/'));
    await user.click(await screen.findByRole('link', { name: 'Experiments' }));
    expect(router.state.location.pathname).toBe(wsPath('/runs'));
    const section = await runsRegion();
    const r2 = await within(section).findByTestId('run-row-R0002');
    expect(r2.textContent).toContain('rel_l2=0.0123');
    expect(r2.textContent).toContain('3 h 20 min');
    expect(within(r2).getByTestId('cost-R0002').textContent).toContain('12.5');
    expect(within(r2).getByTestId('cost-R0002').textContent).toContain('GPU-h');
    const r3 = within(section).getByTestId('run-row-R0003');
    expect(r3.textContent).toContain('6.4');
    // a void run is struck through and shows its reason
    const r1 = within(section).getByTestId('run-row-R0001');
    expect(r1.textContent).toContain('wrong boundary conditions');
  });

  it('keeps the filters in the URL and filters the list', async () => {
    const { router } = renderApp(wsPath('/runs?mark=void'));
    const section = await runsRegion();
    await within(section).findByTestId('run-row-R0001');
    expect(within(section).queryByTestId('run-row-R0002')).toBeNull();
    expect(router.state.location.search).toContain('mark=void');
  });

  it('removes a mark and marks for paper again, sending the revision', async () => {
    const { user, backend } = renderApp(wsPath('/runs'));
    const section = await runsRegion();
    const r2 = await within(section).findByTestId('run-row-R0002');
    await user.click(within(r2).getByRole('button', { name: 'Remove the mark of run R0002' }));
    await waitFor(() => expect(within(section).getByTestId('run-row-R0002').textContent).not.toContain('For paper'));
    const [req] = requestsTo(backend, 'POST', /\/runs\/R0002\/mark$/);
    expect(req?.body).toMatchObject({ mark: 'none', revision: 1 });
    const r2b = within(section).getByTestId('run-row-R0002');
    await user.click(within(r2b).getByRole('button', { name: 'Mark run R0002 for paper' }));
    await waitFor(() => expect(within(section).getByTestId('run-row-R0002').textContent).toContain('For paper'));
  });

  it('voiding needs a reason and is final', async () => {
    const { user } = renderApp(wsPath('/runs'));
    const section = await runsRegion();
    const r2 = await within(section).findByTestId('run-row-R0002');
    await user.click(within(r2).getByRole('button', { name: 'Void run R0002' }));
    const dialog = await screen.findByRole('dialog', { name: 'Void run R0002' });
    const confirm = within(dialog).getByRole('button', { name: 'Void run' }) as HTMLButtonElement;
    expect(confirm.disabled).toBe(true);
    await user.type(within(dialog).getByLabelText('Reason (required)'), 'data leak');
    expect(confirm.disabled).toBe(false);
    await user.click(confirm);
    await waitFor(() => expect(within(section).getByTestId('run-row-R0002').textContent).toContain('Void'));
    // void is final: no mark / unmark buttons remain for it
    const r2b = within(section).getByTestId('run-row-R0002');
    expect(within(r2b).queryByRole('button', { name: 'Mark run R0002 for paper' })).toBeNull();
    expect(within(r2b).queryByRole('button', { name: 'Void run R0002' })).toBeNull();
  });

  it('shows a conflict message when the run changed meanwhile', async () => {
    const { user, backend } = renderApp(wsPath('/runs'));
    const section = await runsRegion();
    const r2 = await within(section).findByTestId('run-row-R0002');
    backend.state.runs.find((r) => r.id === 'R0002')!.revision = 9;
    await user.click(within(r2).getByRole('button', { name: 'Remove the mark of run R0002' }));
    expect(await screen.findByText(/changed meanwhile/)).toBeTruthy();
  });
});

describe('Experiments page: compare and curves', () => {
  it('compares metrics in a table and overlays curves with a legend and a no-curve note', async () => {
    const { user } = renderApp(wsPath('/runs'));
    const section = await runsRegion();
    await within(section).findByTestId('run-row-R0002');
    await user.click(within(section).getByRole('checkbox', { name: 'Compare run R0002' }));
    await user.click(within(section).getByRole('checkbox', { name: 'Compare run R0003' }));
    const compare = await screen.findByRole('region', { name: 'Compare runs' });
    // metric table: union of metrics, "—" when a run lacks one
    expect(compare.textContent).toContain('rel_l2');
    expect(compare.textContent).toContain('mae');
    expect(compare.textContent).toContain('—');
    // curves overlay: speedup — only R0002 logged it (one line), R0003 did not
    await user.selectOptions(within(compare).getByLabelText('Metric'), 'speedup');
    const chart = await within(compare).findByRole('img');
    await waitFor(() => expect(chart.getAttribute('aria-label')).toContain('speedup'));
    expect(within(compare).getAllByTestId(/curve-path-/).length).toBe(1);
    expect(compare.textContent).toContain('R0003: no curve logged for this metric');
    // switch to mae: now R0003 has the curve and R0002 does not
    await user.selectOptions(within(compare).getByLabelText('Metric'), 'mae');
    await waitFor(() => expect(compare.textContent).toContain('R0002: no curve logged for this metric'));
    await waitFor(() => expect(within(compare).getAllByTestId(/curve-path-/).length).toBe(1));
  });
});

describe('Run page', () => {
  it('shows provenance, metrics, ledger entries and files', async () => {
    renderApp(wsPath('/runs/R0002'));
    const prov = await screen.findByTestId('prov-git_commit');
    expect(prov.textContent).toContain('a1b2c3d4e5f6');
    expect(screen.getByTestId('prov-contract_sha256').textContent).not.toContain('missing');
    const ledger = await screen.findByRole('region', { name: 'Ledger entries' });
    expect(ledger.textContent).toContain('rel_l2');
    expect(ledger.textContent).toContain('metrics.jsonl:20');
    const files = screen.getByRole('region', { name: 'Files' });
    expect(files.textContent).toContain('metrics.jsonl');
  });

  it('shows no contract hash for a run that recorded none', async () => {
    renderApp(wsPath('/runs/R0003'));
    await screen.findByTestId('prov-git_commit');
    expect(screen.queryByTestId('prov-contract_sha256')).toBeNull();
  });

  it('does not list the contract hash as missing for an old run', async () => {
    renderApp(wsPath('/runs/R0001'));
    await screen.findByTestId('prov-git_commit');
    expect(screen.queryByTestId('prov-contract_sha256')).toBeNull();
    // the missing-provenance summary names git commit and seeds, not the contract hash
    expect(screen.queryByText('contract hash')).toBeNull();
  });

  it('shows the not-found state for an unknown run', async () => {
    renderApp(wsPath('/runs/R0099'));
    expect(await screen.findByText('This run does not exist.')).toBeTruthy();
  });
});

describe('Experiments page: import', () => {
  const pathLabel = 'Folder on the computer where Orange runs (absolute path)';

  it('an import without warnings closes and opens the new run', async () => {
    const { user, router } = renderApp(wsPath('/runs'));
    const section = await runsRegion();
    await within(section).findByTestId('run-row-R0002');
    await user.click(screen.getByRole('button', { name: 'Import results…' }));
    const dialog = await screen.findByRole('dialog', { name: 'Import results' });
    const path = within(dialog).getByLabelText(pathLabel);
    expect(document.getElementById(path.getAttribute('aria-describedby')!)!.textContent).toContain('The folder of one run');
    await user.type(path, '/home/me/run-new');
    await user.click(within(dialog).getByRole('button', { name: 'Import' }));
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Import results' })).toBeNull());
    expect(router.state.location.pathname).toBe(wsPath('/runs/R0004'));
    // the page of the run says which folder it is
    expect((await screen.findByText('Imported from')).parentElement!.textContent).toContain('run-new');
  });

  it('an import with warnings shows them after success, and Open run goes to the run', async () => {
    const { user, router } = renderApp(wsPath('/runs'));
    const section = await runsRegion();
    await within(section).findByTestId('run-row-R0002');
    await user.click(screen.getByRole('button', { name: 'Import results…' }));
    const dialog = await screen.findByRole('dialog', { name: 'Import results' });
    await user.type(within(dialog).getByLabelText(pathLabel), '/home/me/links/run-x');
    await user.click(within(dialog).getByRole('button', { name: 'Import' }));
    // the dialog stays open in a result step with the localized warnings
    const warnings = await within(dialog).findByTestId('import-warnings');
    expect(warnings.textContent).toContain('Skipped the link latest');
    expect(warnings.textContent).toContain('renamed to artifacts/_renamed/notes.txt');
    expect(warnings.textContent).toContain('artifacts/uv.lock was found in the folder and recorded');
    expect(warnings.textContent).toContain('Provenance is partial');
    expect(warnings.textContent).toContain('The start time in run.json has no time zone; Orange reads it as UTC.');
    expect(warnings.textContent).toContain('The start time in run.json is not given to the minute.');
    expect(warnings.textContent).toContain('The start or end time in run.json is later than the import.');
    expect(warnings.textContent).toContain('The start time in run.json is before the year 2000');
    expect(within(dialog).getByTestId('import-done').textContent).toContain('Imported run-x as R0004');
    await user.click(within(dialog).getByTestId('import-open-run'));
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Import results' })).toBeNull());
    expect(router.state.location.pathname).toBe(wsPath('/runs/R0004'));
  });

  it('a duplicate is refused, then a second copy is imported', async () => {
    const { user, backend } = renderApp(wsPath('/runs'));
    const section = await runsRegion();
    await within(section).findByTestId('run-row-R0002');
    await user.click(screen.getByRole('button', { name: 'Import results…' }));
    const dialog = await screen.findByRole('dialog', { name: 'Import results' });
    await user.type(within(dialog).getByLabelText(pathLabel), '/home/me/links/run-x');
    await user.click(within(dialog).getByRole('button', { name: 'Import' }));
    await within(dialog).findByTestId('import-warnings');
    await user.click(within(dialog).getByRole('button', { name: 'Close' }));
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Import results' })).toBeNull());
    // importing the same folder again is refused, then allowed as a second copy
    await user.click(screen.getByRole('button', { name: 'Import results…' }));
    const dialog2 = await screen.findByRole('dialog', { name: 'Import results' });
    await user.type(within(dialog2).getByLabelText(pathLabel), '/home/me/links/run-x');
    await user.click(within(dialog2).getByRole('button', { name: 'Import' }));
    const dup = await within(dialog2).findByTestId('import-duplicate');
    expect(dup.textContent).toContain('already imported');
    await user.click(within(dup).getByRole('button', { name: 'Import a second copy anyway' }));
    const warnings2 = await within(dialog2).findByTestId('import-warnings');
    expect(warnings2.textContent).toContain('second copy of R0004');
    const imports = requestsTo(backend, 'POST', /\/runs:import$/);
    expect(imports.at(-1)?.body).toMatchObject({ allow_duplicate: true });
  });
});

describe('Experiments page: import for an experiment plan', () => {
  const pathLabel = 'Folder on the computer where Orange runs (absolute path)';

  it('takes the point from the filter and the experiment from its plan, says what is still to run, and keeps both for the next folder', async () => {
    const backend = createMockBackend();
    lockPlan(backend);
    const { user } = renderApp(wsPath('/runs?point=P0006'), { backend });
    await user.click(await screen.findByRole('button', { name: 'Import results…' }));
    const dialog = within(await screen.findByRole('dialog', { name: 'Import results' }));
    const point = dialog.getByLabelText('Research point') as HTMLSelectElement;
    // the point comes first, because the rest follows from it
    expect(point.compareDocumentPosition(dialog.getByLabelText(pathLabel)) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    await waitFor(() => expect(point.value).toBe('P0006'));
    await waitFor(() => expect((dialog.getByLabelText('Experiment') as HTMLSelectElement).value).toBe('E0001'));
    await user.type(dialog.getByLabelText(pathLabel), '/home/me/ours-1');
    await user.type(dialog.getByLabelText(/^Labels/), 'role=method');
    await user.click(dialog.getByRole('button', { name: 'Import' }));
    const result = await dialog.findByTestId('import-plan');
    const made = backend.state.runs.find((r) => r.point_id === 'P0006')!;
    expect(dialog.getByTestId('import-done').textContent).toBe(`Imported ours-1 as ${made.id}.`);
    expect((await screen.findByTestId(`run-row-${made.id}`)).textContent).toContain('ours-1');
    expect(result.textContent).toContain('In the experiment plan: Our method (Plate A).');
    expect(result.textContent).toContain('1 of 4 results in. Still missing: Our method, Plate A: 1 (1 of 2 in); CNN, Plate A: 2 (0 of 2 in).');
    expect(result.textContent).toContain('Which value in the results is the planned metric');
    expect(within(result).getByRole('link').getAttribute('href')).toBe(wsPath('/points/P0006/plan'));

    await user.click(dialog.getByRole('button', { name: 'Import another' }));
    const path = dialog.getByLabelText(pathLabel) as HTMLInputElement;
    expect(path.value).toBe('');
    expect(document.activeElement).toBe(path);
    await user.type(path, '/home/me/ours-2');
    await user.click(dialog.getByRole('button', { name: 'Import' }));
    await waitFor(() => expect(dialog.getByTestId('import-plan').textContent).toContain('Still missing: CNN, Plate A: 2 (0 of 2 in).'));
    const sent = requestsTo(backend, 'POST', /\/runs:import$/).map((r) => r.body);
    expect(sent).toHaveLength(2);
    for (const body of sent) expect(body).toMatchObject({ point: 'P0006', experiment: 'E0001', labels: { role: 'method' } });
  });

  it('makes the new experiment that the user asked for, and names it', async () => {
    const backend = createMockBackend();
    lockPlan(backend);
    const { user } = renderApp(wsPath('/runs?point=P0006'), { backend });
    await user.click(await screen.findByRole('button', { name: 'Import results…' }));
    const dialog = within(await screen.findByRole('dialog', { name: 'Import results' }));
    const experiment = dialog.getByLabelText('Experiment') as HTMLSelectElement;
    await waitFor(() => expect(experiment.value).toBe('E0001'));
    await user.selectOptions(experiment, '');
    await user.type(dialog.getByLabelText(pathLabel), '/home/me/links/extra-run/');
    await user.type(dialog.getByLabelText(/^Labels/), 'role=method');
    await user.click(dialog.getByRole('button', { name: 'Import' }));
    await dialog.findByTestId('import-plan');
    const made = backend.state.experiments.at(-1)!;
    expect(made).toMatchObject({ title: 'extra-run', point_id: 'P0006' });
    expect(backend.state.runs.filter((r) => r.experiment_id === made.id)).toHaveLength(1);
    expect(dialog.getByText(`Experiment: ${made.id} · extra-run`)).toBeTruthy();
    // the title that the user writes counts
    await user.click(dialog.getByRole('button', { name: 'Import another' }));
    await user.selectOptions(dialog.getByLabelText('Experiment'), '');
    await user.type(dialog.getByLabelText('Title of the new experiment'), 'Extra runs');
    await user.type(dialog.getByLabelText(pathLabel), '/home/me/links/b');
    await user.click(dialog.getByRole('button', { name: 'Import' }));
    await dialog.findByText(/^Experiment: .*Extra runs$/);
  });

  it('puts the next folders of a new experiment into that experiment', async () => {
    const { user, backend } = renderApp(wsPath('/runs'));
    await user.click(await screen.findByRole('button', { name: 'Import results…' }));
    const dialog = within(await screen.findByRole('dialog', { name: 'Import results' }));
    await user.type(dialog.getByLabelText(pathLabel), '/home/me/links/a');
    await user.click(dialog.getByRole('button', { name: 'Import' }));
    await user.click(await dialog.findByRole('button', { name: 'Import another' }));
    await user.type(dialog.getByLabelText(pathLabel), '/home/me/links/b');
    await user.click(dialog.getByRole('button', { name: 'Import' }));
    await waitFor(() => expect(requestsTo(backend, 'POST', /\/runs:import$/)).toHaveLength(2));
    const [first, second] = requestsTo(backend, 'POST', /\/runs:import$/).map((r) => r.body as { experiment?: string });
    expect(first!.experiment).toBeUndefined();
    expect(second!.experiment).toBe(backend.state.experiments.at(-1)!.id);
  });
});

describe('Experiments page: evidence ledger', () => {
  it('loads lazily when opened and sends the page mark filter', async () => {
    const { user, backend } = renderApp(wsPath('/runs?mark=for_paper'));
    const section = await runsRegion();
    await within(section).findByTestId('run-row-R0002');
    expect(requestsTo(backend, 'GET', /\/ledger/)).toHaveLength(0);
    const ledger = document.getElementById('runs-ledger') as HTMLDetailsElement;
    await user.click(within(ledger).getByText('Evidence ledger'));
    await waitFor(() => expect(requestsTo(backend, 'GET', /\/ledger/).length).toBeGreaterThan(0));
    expect(requestsTo(backend, 'GET', /\/ledger/)[0]?.query.get('mark')).toBe('for_paper');
    await within(ledger).findByTestId('ledger-row-led_0002');
    // a void run's entry is filtered out by mark=for_paper
    expect(within(ledger).queryByTestId('ledger-row-led_0001')).toBeNull();
  });

  it('Show more loads the next page', async () => {
    const backend = createMockBackend();
    const base = backend.state.ledger[0]!;
    for (let i = 0; i < 205; i++) {
      backend.state.ledger.push({ ...base, id: `led_x${i}`, name: `m${i}`, value: i });
    }
    const { user } = renderApp(wsPath('/runs'), { backend });
    const section = await runsRegion();
    await within(section).findByTestId('run-row-R0002');
    const ledger = document.getElementById('runs-ledger') as HTMLDetailsElement;
    await user.click(within(ledger).getByText('Evidence ledger'));
    const more = await within(ledger).findByRole('button', { name: 'Show more' });
    await user.click(more);
    await waitFor(() => expect(within(ledger).getAllByTestId(/^ledger-row-/).length).toBe(209));
  });
});

describe('Experiments page: chart table fallback', () => {
  it('renders the values table with a header and the img has a label', async () => {
    const { user } = renderApp(wsPath('/runs'));
    const section = await runsRegion();
    await within(section).findByTestId('run-row-R0002');
    await user.click(within(section).getByRole('checkbox', { name: 'Compare run R0002' }));
    const compare = await screen.findByRole('region', { name: 'Compare runs' });
    const img = await within(compare).findByRole('img');
    expect(img.getAttribute('aria-label')).toBeTruthy();
    await user.click(within(compare).getByText('Show the values as a table'));
    const table = within(compare).getByRole('table');
    expect(within(table).getByRole('columnheader', { name: 'x' })).toBeTruthy();
  });
});

describe('Experiments page: zh-CN smoke', () => {
  it('renders the page in Chinese', async () => {
    // an explicit stored choice is not overridden by the workspace's ui_locale
    localStorage.setItem(LOCALE_STORAGE_KEY, 'zh-CN');
    renderApp(wsPath('/runs'), { locale: 'zh-CN' });
    expect(await screen.findByRole('heading', { name: '实验数据', level: 1 })).toBeTruthy();
    const section = await screen.findByRole('region', { name: '运行' });
    await within(section).findByTestId('run-row-R0002');
    expect(section.textContent).toContain('用于论文');
  });
});
