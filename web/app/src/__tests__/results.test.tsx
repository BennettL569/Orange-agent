import { act, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { LOCALE_STORAGE_KEY } from '../i18n/I18nProvider';
import { createMockBackend } from '../mocks/backend';
import { renderApp, requestsTo, wsPath } from '../test/renderApp';

afterEach(() => localStorage.removeItem(LOCALE_STORAGE_KEY));

const datasetsRegion = () => screen.findByRole('region', { name: 'Datasets' });

describe('Data & figures: datasets', () => {
  it('is reachable from the navigation and lists datasets, the manifest and runs with other data', async () => {
    const { user, router } = renderApp(wsPath('/'));
    await user.click(await screen.findByRole('link', { name: 'Data & figures' }));
    expect(router.state.location.pathname).toBe(wsPath('/results'));
    const section = await datasetsRegion();
    const d1 = await within(section).findByTestId('dataset-row-D0001');
    expect(d1.textContent).toContain('Elasticity benchmark');
    expect(d1.textContent).toContain('CC-BY-4.0');
    expect(d1.textContent).toContain('raw (read-only)');
    expect(d1.textContent).toContain('700 MB');
    expect(within(d1).getByRole('link', { name: 'https://zenodo.org/records/1234567' })).toBeTruthy();
    const d2 = within(section).getByTestId('dataset-row-D0002');
    expect(d2.textContent).toContain('unknown licence');
    expect(d2.textContent).toContain('changed');
    const manifest = within(section).getByTestId('manifest-status');
    expect(manifest.textContent).toContain('data/MANIFEST.sha256');
    expect(manifest.textContent).toContain('15 files listed');
    expect(manifest.textContent).toContain('1 added, 1 changed, 0 removed');
    expect(within(section).getByTestId('runs-data-differs').textContent).toContain('Run R0002 recorded a data manifest that differs');
  });

  it('imports a dataset with its metadata and shows the import warnings', async () => {
    const { user, backend } = renderApp(wsPath('/results'));
    const section = await datasetsRegion();
    await within(section).findByTestId('dataset-row-D0001');
    await user.click(within(section).getByRole('button', { name: 'Import dataset…' }));
    const dialog = await screen.findByRole('dialog', { name: 'Import a dataset' });
    await user.type(within(dialog).getByLabelText('File or folder on this computer'), '/home/me/links/mnist');
    await user.selectOptions(within(dialog).getByLabelText('Kind'), 'processed');
    await user.type(within(dialog).getByLabelText('Name'), 'MNIST');
    await user.type(within(dialog).getByLabelText('Licence'), 'CC-BY-SA-3.0');
    await user.click(within(dialog).getByRole('button', { name: 'Import' }));
    const notice = await within(section).findByTestId('data-notice');
    expect(notice.textContent).toContain('Imported as D0003 into data/processed/mnist.');
    expect(within(notice).getByRole('list', { name: 'Warnings' }).textContent).toContain('Skipped the link latest');
    expect(screen.queryByRole('dialog')).toBeNull();
    const [req] = requestsTo(backend, 'POST', /\/datasets:import$/);
    expect(req?.body).toMatchObject({ path: '/home/me/links/mnist', kind: 'processed', name: 'MNIST', license: 'CC-BY-SA-3.0', source: '' });
    expect(await within(section).findByTestId('dataset-row-D0003')).toBeTruthy();
    // the import wrote the manifest again
    await waitFor(() => expect(within(section).getByTestId('manifest-status').textContent).toContain('up to date'));
  });

  it('shows the localized error of a refused registration', async () => {
    const { user } = renderApp(wsPath('/results'));
    const section = await datasetsRegion();
    await within(section).findByTestId('dataset-row-D0001');
    await user.click(within(section).getByRole('button', { name: 'Register existing…' }));
    const dialog = await screen.findByRole('dialog', { name: 'Register a dataset' });
    await user.type(within(dialog).getByLabelText('Path in the project'), 'notes/table.csv');
    await user.type(within(dialog).getByLabelText('Name'), 'Notes');
    await user.click(within(dialog).getByRole('button', { name: 'Register' }));
    expect((await within(dialog).findByRole('alert')).textContent).toContain('Register a file or folder under data/raw/ or data/processed/');
  });

  it('edits a dataset with its revision and reports an edit made elsewhere', async () => {
    const { user, backend } = renderApp(wsPath('/results'));
    const section = await datasetsRegion();
    await within(section).findByTestId('dataset-row-D0002');
    await user.click(within(section).getByRole('button', { name: 'Edit D0002' }));
    let dialog = await screen.findByRole('dialog', { name: 'Edit D0002' });
    const license = within(dialog).getByLabelText('Licence');
    await user.type(license, 'MIT');
    await user.click(within(dialog).getByRole('button', { name: 'Save' }));
    expect((await within(section).findByTestId('data-notice')).textContent).toContain('D0002 was saved.');
    const [req] = requestsTo(backend, 'PATCH', /\/datasets\/D0002$/);
    expect(req?.body).toEqual({ revision: 2, license: 'MIT' });
    await waitFor(() => expect(within(section).getByTestId('dataset-row-D0002').textContent).toContain('MIT'));

    // changed elsewhere (CLI) since the page read it
    const elsewhere = backend.results.datasets.find((d) => d.id === 'D0002')!;
    elsewhere.revision = 9;
    elsewhere.description = 'Set from the CLI';
    await user.click(within(section).getByRole('button', { name: 'Edit D0002' }));
    dialog = await screen.findByRole('dialog', { name: 'Edit D0002' });
    await user.type(within(dialog).getByLabelText('Version'), 'v3');
    await user.click(within(dialog).getByRole('button', { name: 'Save' }));
    expect((await within(dialog).findByRole('alert')).textContent).toContain('changed elsewhere');
    // the dialog takes the dataset as it is now: untouched fields get the new values, the user's edit
    // stays, and saving again sends the current revision (not the stale one forever)
    await waitFor(() => expect((within(dialog).getByLabelText('Description') as HTMLTextAreaElement).value).toBe('Set from the CLI'));
    expect((within(dialog).getByLabelText('Version') as HTMLInputElement).value).toBe('v3');
    await user.click(within(dialog).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Edit D0002' })).toBeNull());
    expect(within(section).getByTestId('data-notice').textContent).toContain('D0002 was saved.');
    const patches = requestsTo(backend, 'PATCH', /\/datasets\/D0002$/);
    expect(patches.map((r) => r.body)).toEqual([
      { revision: 2, license: 'MIT' },
      { revision: 3, version: 'v3' },
      { revision: 9, version: 'v3' },
    ]);
    await waitFor(() => expect(within(section).getByTestId('dataset-row-D0002').textContent).toContain('v3'));
  });

  it('reads no data file to show the page and checks files never checked on this computer', async () => {
    const { user, backend } = renderApp(wsPath('/results'));
    const section = await datasetsRegion();
    await within(section).findByTestId('dataset-row-D0001');
    // the project was copied to this computer: its files were never hashed here
    act(() => {
      backend.results.datasets.find((d) => d.id === 'D0001')!.status = 'unchecked';
      backend.results.manifest = {
        ...backend.results.manifest,
        stale: false,
        added: [],
        changed: [],
        unchecked: ['raw/elasticity-benchmark/f1.npz', 'raw/elasticity-benchmark/f2.npz'],
        counts: { added: 0, changed: 0, removed: 0, unchecked: 12 },
      };
      backend.emit('dataset.updated', 'D0001', {});
    });
    await waitFor(() => expect(within(section).getByTestId('dataset-row-D0001').textContent).toContain('not checked on this computer'));
    const line = within(section).getByTestId('data-unchecked');
    expect(line.textContent).toContain('12 data files were never checked on this computer');
    expect(within(section).getByTestId('manifest-status').textContent).not.toContain('up to date');
    await user.click(within(line).getByRole('button', { name: 'Check files' }));
    await waitFor(() => expect(within(section).queryByTestId('data-unchecked')).toBeNull());
    expect(requestsTo(backend, 'POST', /\/data\/manifest:check$/)).toHaveLength(1);
    expect(requestsTo(backend, 'POST', /\/data\/manifest$/)).toHaveLength(0);
    await waitFor(() => expect(within(section).getByTestId('dataset-row-D0001').textContent).toContain('unchanged'));
  });

  it('rehashes and unregisters datasets, and writes the manifest again', async () => {
    const { user, backend } = renderApp(wsPath('/results'));
    const section = await datasetsRegion();
    await within(section).findByTestId('dataset-row-D0002');
    await user.click(within(section).getByRole('button', { name: 'Hash the files of D0002 again' }));
    expect((await within(section).findByTestId('data-notice')).textContent).toContain('The files of D0002 changed');

    await user.click(within(section).getByRole('button', { name: 'Unregister D0001' }));
    const dialog = await screen.findByRole('dialog', { name: 'Unregister D0001?' });
    expect(dialog.textContent).toContain('The files in data/raw/elasticity-benchmark are kept');
    await user.click(within(dialog).getByRole('button', { name: 'Unregister' }));
    await waitFor(() => expect(within(section).queryByTestId('dataset-row-D0001')).toBeNull());
    expect(requestsTo(backend, 'DELETE', /\/datasets\/D0001$/)).toHaveLength(1);

    backend.results.manifest = { ...backend.results.manifest, stale: true, counts: { added: 2, changed: 0, removed: 0 } };
    backend.emit('dataset.updated', 'D0002', {});
    const refresh = await within(section).findByRole('button', { name: 'Write manifest and datasheet' });
    await user.click(refresh);
    await waitFor(() => expect(within(section).getByTestId('manifest-status').textContent).toContain('up to date'));
    expect(requestsTo(backend, 'POST', /\/data\/manifest$/)).toHaveLength(1);
  });

  it('follows dataset events from elsewhere', async () => {
    const { backend } = renderApp(wsPath('/results'));
    const section = await datasetsRegion();
    await within(section).findByTestId('dataset-row-D0001');
    act(() => {
      backend.results.datasets.push({ ...backend.results.datasets[0]!, id: 'D0007', name: 'From the CLI', path: 'data/raw/cli' });
      backend.emit('dataset.created', 'D0007', { display_id: 'D0007', path: 'data/raw/cli' });
    });
    expect((await within(section).findByTestId('dataset-row-D0007')).textContent).toContain('From the CLI');
  });
});

describe('Data & figures: figures and charts', () => {
  it('lists figures with their provenance status and the plotted values of an Orange chart', async () => {
    const { user } = renderApp(wsPath('/results'));
    const section = await screen.findByRole('region', { name: 'Figures' });
    const chart = await within(section).findByTestId('figure-accuracy.pdf');
    expect(chart.textContent).toContain('provenance OK');
    expect(chart.textContent).toContain('Orange chart');
    expect(within(chart).getByRole('img', { name: 'Preview of accuracy.pdf' }).getAttribute('src')).toMatch(/\/figures\/accuracy\.pdf\/preview$/);
    const loose = within(section).getByTestId('figure-loss_curve.png');
    expect(loose.textContent).toContain('no provenance');
    expect(loose.textContent).toContain('figure loss_curve.png has no .provenance.json');
    expect(within(section).getByTestId('figure-pipeline.pdf').textContent).toContain('author’s illustration');

    await user.click(within(chart).getByRole('button', { name: 'Provenance' }));
    const prov = await within(chart).findByTestId('provenance-accuracy.pdf');
    expect(prov.textContent).toContain('L0003, L0004');
    expect(prov.textContent).toContain('Bar chart of rel_l2; x: run; split: test');
    await waitFor(() => expect(within(prov).getByRole('table', { name: 'Plotted values' }).textContent).toContain('0.0123'));
  });

  it('draws a chart in one click, asking for the split when a run has several', async () => {
    const { user, backend } = renderApp(wsPath('/results'));
    const section = await screen.findByRole('region', { name: 'Figures' });
    const form = await within(section).findByTestId('chart-form');
    await user.click(within(form).getByText('Chart from the ledger'));
    await user.type(within(form).getByLabelText('Name'), 'acc');
    // only citable runs are offered (R0001 is void)
    const runs = within(form).getByRole('group', { name: 'Runs' });
    expect(within(runs).queryByText('R0001')).toBeNull();
    await user.click(within(form).getByRole('checkbox', { name: 'rel_l2' }));
    await user.click(within(form).getByRole('button', { name: 'Draw chart' }));
    const alert = await within(form).findByRole('alert');
    expect(alert.textContent).toContain('Run R0002 has values of “rel_l2” for several splits (test, val)');
    await user.click(within(alert).getByRole('button', { name: 'Use “test”' }));
    expect((await within(form).findByTestId('chart-result')).textContent).toContain('Written to results/figures/acc.pdf.');
    const reqs = requestsTo(backend, 'POST', /\/charts$/);
    expect(reqs.map((r) => (r.body as { split: string | null }).split)).toEqual([null, 'test']);
    expect(reqs[1]?.body).toMatchObject({ name: 'acc', kind: 'bar', metrics: ['rel_l2'], runs: [], x: 'run', width_mm: null });
    expect(await within(section).findByTestId('figure-acc.pdf')).toBeTruthy();
  });

  it('offers the names of the ledger for a run with several seeds and splits', async () => {
    const backend = createMockBackend();
    const run = backend.state.runs.find((r) => r.id === 'R0002')!;
    run.metrics = { 'accuracy/test#0': 0.9, 'accuracy/test#1': 0.91, 'loss/total': 0.1 };
    const entry = backend.state.ledger.find((e) => e.run_id === 'R0002')!;
    backend.state.ledger.push(...(['accuracy', 'accuracy', 'loss/total'] as const).map((name, n) => ({ ...entry, id: `L09${n}`, name, split: 'test', seed: n })));
    const { user } = renderApp(wsPath('/results'), { backend });
    const form = await screen.findByTestId('chart-form');
    await user.click(within(form).getByText('Chart from the ledger'));
    await user.click(await within(form).findByRole('checkbox', { name: 'accuracy' }));
    expect(within(form).getByRole('checkbox', { name: 'loss/total' })).toBeTruthy();
    expect(within(form).queryByRole('checkbox', { name: 'accuracy/test#0' })).toBeNull();
  });

  it('draws a chart as wide as a column of the paper, and offers the line that shows it at that width', async () => {
    const { user, backend } = renderApp(wsPath('/results'));
    const form = await screen.findByTestId('chart-form');
    await user.click(within(form).getByText('Chart from the ledger'));
    await user.type(within(form).getByLabelText('Name'), 'speed');
    await user.click(await within(form).findByRole('checkbox', { name: 'speedup' }));
    const width = within(form).getByLabelText('Width in the paper');
    expect(within(width).getAllByRole('option').map((o) => o.textContent)).toEqual(['Default (127 mm)', 'One column (88 mm)', 'Two columns (180 mm)', 'Other…']);
    const draw = within(form).getByRole('button', { name: 'Draw chart' });
    await user.selectOptions(width, 'One column (88 mm)');
    await user.click(draw);
    expect((await within(form).findByTestId('chart-result')).textContent).toContain('\\includegraphics[width=\\linewidth]{figures/speed.pdf}');
    await user.click(within(form).getByRole('checkbox', { name: 'Replace an Orange chart of the same name' }));
    await user.selectOptions(width, 'Other…');
    expect(draw).toHaveProperty('disabled', true);
    await user.type(within(form).getByLabelText('Width in mm'), '20');
    expect(draw).toHaveProperty('disabled', true); // 60 to 200
    await user.type(within(form).getByLabelText('Width in mm'), '0');
    await user.click(draw);
    await waitFor(() => expect(requestsTo(backend, 'POST', /\/charts$/).map((r) => (r.body as { width_mm: number }).width_mm)).toEqual([88, 200]));
  });

  it('records the provenance of a figure made elsewhere', async () => {
    const { user, backend } = renderApp(wsPath('/results'));
    const section = await screen.findByRole('region', { name: 'Figures' });
    await within(section).findByTestId('figure-loss_curve.png');
    await user.click(within(section).getByRole('button', { name: 'Record the provenance of loss_curve.png' }));
    const dialog = await screen.findByRole('dialog', { name: 'Provenance of loss_curve.png' });
    await user.type(within(dialog).getByLabelText('Plotting script'), 'analysis/plot_loss.py');
    await user.click(within(dialog).getByRole('checkbox', { name: /R0002/ }));
    await user.click(within(dialog).getByRole('button', { name: 'Record provenance' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    const [req] = requestsTo(backend, 'POST', /\/figures\/loss_curve\.png\/provenance$/);
    expect(req?.body).toEqual({ generator: 'code', script: 'analysis/plot_loss.py', runs: ['R0002'], entries: [], note: null, overwrite: false });
    await waitFor(() => expect(within(section).getByTestId('figure-loss_curve.png').textContent).toContain('provenance OK'));
  });

  it('marks a figure invalid and a table run void when a run is voided', async () => {
    const { backend } = renderApp(wsPath('/results'));
    const section = await screen.findByRole('region', { name: 'Figures' });
    await within(section).findByTestId('figure-accuracy.pdf');
    const tables = screen.getByRole('region', { name: 'Tables' });
    expect((await within(tables).findByTestId('table-main')).textContent).toContain('For paper');
    act(() => {
      const run = backend.state.runs.find((r) => r.id === 'R0002')!;
      run.mark = 'void';
      run.citable = false;
      backend.emit('run.marked', 'R0002', { mark: 'void' });
    });
    await waitFor(() => expect(within(section).getByTestId('figure-accuracy.pdf').textContent).toContain('provenance invalid'));
    expect(within(section).getByTestId('figure-accuracy.pdf').textContent).toContain('a run it names is void');
    await waitFor(() => expect(within(tables).getByTestId('table-main').textContent).toContain('Void'));
  });
});

describe('Data & figures: tables', () => {
  it('generates a table into a paper and shows the LaTeX source of a table', async () => {
    const { user, backend } = renderApp(wsPath('/results'));
    const section = await screen.findByRole('region', { name: 'Tables' });
    const main = await within(section).findByTestId('table-main');
    expect(main.textContent).toContain('rel_l2, speedup');
    await user.click(within(main).getByRole('button', { name: 'Show source' }));
    expect((await within(main).findByTestId('table-tex-main')).textContent).toContain('\\ov{r0002-rel-l2}');

    const form = within(section).getByTestId('table-form');
    await user.click(within(form).getByText('Table from the ledger'));
    await user.type(within(form).getByLabelText('Name'), 'ablation');
    await user.selectOptions(within(form).getByLabelText('Copy into paper'), 'W0001');
    await user.click(within(form).getByRole('checkbox', { name: 'speedup' }));
    await user.click(within(form).getByRole('button', { name: 'Generate table' }));
    const result = await within(form).findByTestId('table-result');
    expect(result.textContent).toContain('Written to results/tables/ablation.tex.');
    expect(result.textContent).toContain('Copied into papers/W0001/tables/ablation.tex.');
    expect(result.textContent).toContain('\\input{tables/ablation}');
    const [req] = requestsTo(backend, 'POST', /\/tables$/);
    expect(req?.body).toEqual({ name: 'ablation', metrics: ['speedup'], runs: [], split: null, paper: 'W0001', overwrite: false });
  });
});

describe('Data & figures: reproduction packages', () => {
  it('exports the package of a paper with a download link, contents and warnings', async () => {
    const { user, backend } = renderApp(wsPath('/results'));
    const section = await screen.findByRole('region', { name: 'Reproduction package' });
    await waitFor(() => expect((within(section).getByLabelText('Paper') as HTMLSelectElement).value).toBe('W0001'));
    await user.click(within(section).getByRole('button', { name: 'Export package' }));
    const result = await within(section).findByTestId('repro-result');
    expect(result.textContent).toContain('Written to results/repro/repro-W0001-20261204-120000.zip.');
    expect(result.textContent).toContain('2 runs, 3 ledger values, 1 figure, 1 table, 2 datasets');
    expect(within(result).getByRole('link', { name: 'Download' }).getAttribute('href')).toMatch(/\/repro\/repro-W0001-20261204-120000\.zip$/);
    expect(within(result).getByRole('list', { name: 'Warnings' }).textContent).toContain('Run R0002 recorded a data manifest that differs');
    // the mocked env_lock_missing warning of R0003 is localized text, not the raw code
    const warnings = within(result).getByRole('list', { name: 'Warnings' });
    expect(warnings.textContent).toContain('The environment lock that run R0003 recorded is not in the package');
    expect(warnings.textContent).not.toContain('env_lock_missing');
    const [req] = requestsTo(backend, 'POST', /\/repro$/);
    expect(req?.body).toEqual({ paper: 'W0001', zip: true, include_code: true, include_plan: true });
  });

  it('exports chosen runs as a folder without code and without the experiment plan', async () => {
    const { user, backend } = renderApp(wsPath('/results'));
    const section = await screen.findByRole('region', { name: 'Reproduction package' });
    await user.click(within(section).getByRole('radio', { name: 'Chosen runs' }));
    const runs = await within(section).findByRole('group', { name: 'Runs' });
    await user.click(await within(runs).findByRole('checkbox', { name: /R0002/ }));
    await user.click(within(section).getByRole('checkbox', { name: 'One .zip file' }));
    await user.click(within(section).getByRole('checkbox', { name: 'Include code snapshots (git)' }));
    await user.click(within(section).getByRole('checkbox', { name: 'Include the experiment plan, all versions (hypothesis, notes, budget)' }));
    await user.click(within(section).getByRole('button', { name: 'Export package' }));
    const result = await within(section).findByTestId('repro-result');
    expect(within(result).queryByRole('link', { name: 'Download' })).toBeNull();
    expect(result.textContent).toContain('1 item left out');
    const [req] = requestsTo(backend, 'POST', /\/repro$/);
    expect(req?.body).toEqual({ runs: ['R0002'], zip: false, include_code: false, include_plan: false });
  });

  it('offers the package on the paper page', async () => {
    const { user, backend } = renderApp(wsPath('/papers/W0001'));
    const section = await screen.findByRole('region', { name: 'Reproduction package' });
    await user.click(within(section).getByRole('button', { name: 'Export reproduction package' }));
    expect((await within(section).findByTestId('repro-result')).textContent).toContain('repro-W0001-20261204-120000.zip');
    const [req] = requestsTo(backend, 'POST', /\/repro$/);
    expect(req?.body).toEqual({ paper: 'W0001', zip: true, include_code: true, include_plan: true });
  });
});

describe('Data & figures in Chinese', () => {
  it('shows the Chinese texts', async () => {
    localStorage.setItem(LOCALE_STORAGE_KEY, 'zh-CN');
    renderApp(wsPath('/results'), { locale: 'zh-CN' });
    expect(await screen.findByRole('heading', { level: 1, name: '数据与图表' })).toBeTruthy();
    expect(await screen.findByRole('link', { name: '数据与图表' })).toBeTruthy();
    const section = await screen.findByRole('region', { name: '数据集' });
    expect((await within(section).findByTestId('dataset-row-D0002')).textContent).toContain('许可未知');
    expect(screen.getByRole('region', { name: '复现包' })).toBeTruthy();
  });
});
