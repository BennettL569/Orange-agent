import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { ResearchPoint } from '@orange/sdk';
import { LOCALE_STORAGE_KEY } from '../i18n/I18nProvider';
import { cardPatchErrors, createMockBackend } from '../mocks/backend';
import { renderApp, requestsTo, WS_ID, wsPath } from '../test/renderApp';
import { cardPatch } from '../components/PointDrafts';
import { draftState } from '../lib/points';
import { importFileProblem, pointPdfProblem } from '../lib/files';

const pdf = (name = 'paper.pdf', size = 20) => new File(['%PDF-1.4 '.padEnd(size, 'x')], name, { type: 'application/pdf' });

describe('card drafts (plan §5.2.1)', () => {
  it('adds a draft with datasets and a PDF, shows what was resolved and confirms it', async () => {
    const { user, backend, router } = renderApp(wsPath('/points'));
    await screen.findByTestId('card-P0001');
    await user.click(screen.getByRole('button', { name: '+ Add research point' }));
    const dialog = await screen.findByRole('dialog', { name: 'Add a research point' });
    await user.type(within(dialog).getByLabelText('Your idea'), 'Sparse attention for rail fatigue');
    await user.type(within(dialog).getByLabelText('Datasets (optional)'), 'CASP15, PDB');
    await user.type(within(dialog).getByLabelText('Related papers (optional)'), 'arXiv:1706.03762');
    await user.upload(within(dialog).getByLabelText('PDFs of related papers (optional)'), pdf('notes.pdf'));
    await user.click(within(dialog).getByRole('button', { name: 'Add' }));
    await waitFor(() => expect(router.state.location.pathname).toBe(wsPath('/points/P0011')));

    // the PDF goes in its own request first; the point names the stored file
    const [upload] = requestsTo(backend, 'POST', /\/points:pdf$/);
    expect(upload?.body).toMatchObject({ name: 'notes.pdf' });
    expect(atob((upload?.body as { content_base64: string }).content_base64)).toMatch(/^%PDF-/);
    const [req] = requestsTo(backend, 'POST', /\/points$/);
    const body = req?.body as Record<string, unknown>;
    expect(body).toMatchObject({ idea: 'Sparse attention for rail fatigue', datasets: ['CASP15', 'PDB'], papers: ['arXiv:1706.03762'], draft: true });
    expect(body.pdfs).toEqual([{ name: 'notes.pdf', stored: { path: expect.stringMatching(/^references\/pdf\/.*-notes\.pdf$/), sha256: expect.any(String) } }]);
    expect(JSON.stringify(body)).not.toMatch(/content_base64/);

    const panel = await screen.findByTestId('draft-panel');
    expect(within(panel).getByTestId('draft-state').textContent).toMatch(/The card draft is ready/);
    const refs = within(panel).getByTestId('draft-references');
    expect(within(refs).getByText('read, paper not identified')).toBeTruthy();
    expect(within(refs).getByText('found and verified')).toBeTruthy();
    // the mock draft leaves hypothesis and method empty: confirming now lets the verification draft them
    expect(within(panel).getByTestId('draft-incomplete').textContent).toMatch(/the verification drafts it first/);

    await user.click(within(panel).getByRole('button', { name: 'Confirm draft' }));
    await waitFor(() => expect(screen.queryByTestId('draft-panel')).toBeNull());
    const [confirm] = requestsTo(backend, 'POST', /\/points\/P0011\/confirm$/);
    expect(confirm?.body).toEqual({ revision: 1 });
    expect(backend.state.points.find((p) => p.id === 'P0011')?.status).toBe('unverified');
  });

  it('uploads each PDF in its own request and adds the point once, also when submitted twice', async () => {
    const { user, backend, router } = renderApp(wsPath('/points'));
    await screen.findByTestId('card-P0001');
    await user.click(screen.getByRole('button', { name: '+ Add research point' }));
    const dialog = await screen.findByRole('dialog', { name: 'Add a research point' });
    await user.type(within(dialog).getByLabelText('Your idea'), 'Two papers');
    await user.upload(within(dialog).getByLabelText('PDFs of related papers (optional)'), [pdf('a.pdf', 40), pdf('b.pdf', 60)]);
    // two submits back to back, before the dialog re-renders with the button disabled
    const form = dialog.querySelector('form#add-point')!;
    fireEvent.submit(form);
    fireEvent.submit(form);
    await waitFor(() => expect(router.state.location.pathname).toMatch(/\/points\/P\d{4}$/));
    const uploads = requestsTo(backend, 'POST', /\/points:pdf$/);
    expect(uploads.map((r) => (r.body as { name: string }).name)).toEqual(['a.pdf', 'b.pdf']);
    const posts = requestsTo(backend, 'POST', /\/points$/);
    expect(posts).toHaveLength(1);
    const pdfs = (posts[0]!.body as { pdfs: { name: string; stored: { path: string } }[] }).pdfs;
    expect(pdfs.map((x) => [x.name, x.stored.path.endsWith(`-${x.name}`)])).toEqual([
      ['a.pdf', true],
      ['b.pdf', true],
    ]);
    expect(backend.state.points.filter((p) => p.title === 'Two papers')).toHaveLength(1);
  });

  it('refuses more than five PDFs before anything is sent', async () => {
    const { user, backend } = renderApp(wsPath('/points'));
    await screen.findByTestId('card-P0001');
    await user.click(screen.getByRole('button', { name: '+ Add research point' }));
    const dialog = await screen.findByRole('dialog', { name: 'Add a research point' });
    await user.type(within(dialog).getByLabelText('Your idea'), 'x');
    await user.upload(
      within(dialog).getByLabelText('PDFs of related papers (optional)'),
      [1, 2, 3, 4, 5, 6].map((i) => pdf(`p${i}.pdf`)),
    );
    expect(within(dialog).getByRole('alert').textContent).toMatch(/more than 5|too many|at most/i);
    expect((within(dialog).getByRole('button', { name: 'Add' }) as HTMLButtonElement).disabled).toBe(true);
    expect(requestsTo(backend, 'POST', /\/points$/)).toHaveLength(0);
  });

  it('imports pasted notes as a draft job', async () => {
    const { user, backend, router } = renderApp(wsPath('/points'));
    await screen.findByTestId('card-P0001');
    await user.click(screen.getByRole('button', { name: 'Import ideas' }));
    const dialog = await screen.findByRole('dialog', { name: 'Import research ideas' });
    await user.type(within(dialog).getByLabelText('Or paste your notes'), '- Sparse attention');
    await user.click(within(dialog).getByRole('button', { name: 'Import' }));
    await waitFor(() => expect(router.state.location.pathname).toMatch(/\/explore\/J\d{4}$/));
    const [req] = requestsTo(backend, 'POST', /\/points:import$/);
    expect(req?.body).toEqual({ max_points: 10, text: '- Sparse attention', name: 'notes.md' });
  });

  it('imports a file once, also when submitted twice', async () => {
    const { user, backend, router } = renderApp(wsPath('/points'));
    await screen.findByTestId('card-P0001');
    await user.click(screen.getByRole('button', { name: 'Import ideas' }));
    const dialog = await screen.findByRole('dialog', { name: 'Import research ideas' });
    await user.upload(within(dialog).getByLabelText('File'), new File(['- Sparse attention'], 'ideas.md', { type: 'text/markdown' }));
    const form = dialog.querySelector('form#import-points')!;
    fireEvent.submit(form);
    fireEvent.submit(form);
    await waitFor(() => expect(router.state.location.pathname).toMatch(/\/explore\/J\d{4}$/));
    const posts = requestsTo(backend, 'POST', /\/points:import$/);
    expect(posts).toHaveLength(1);
    const body = posts[0]!.body as { name: string; content_base64: string };
    expect(body.name).toBe('ideas.md');
    expect(atob(body.content_base64)).toBe('- Sparse attention');
  });

  it('lists what an import added and left out, and says when the source was cut', async () => {
    const backend = createMockBackend();
    const job = backend.state.jobs[0]!;
    backend.state.jobs.unshift({
      ...job,
      id: 'J0099',
      kind: 'draft',
      state: 'completed',
      params: { source: { name: 'paper.pdf' }, max_points: 10 },
      progress: {
        ...job.progress!,
        phase: 'done',
        points_added: 1,
        points_dropped: 2,
        created: ['P0001'],
        duplicates: [
          { title: 'Sparse attention again', duplicate_of: 'P0002', similarity: 0.93 },
          { title: 'Twice in the file', duplicate_of: 'file:0', similarity: 0.97 },
        ],
        truncated: true,
      } as typeof job.progress,
    });
    renderApp(wsPath('/explore/J0099'), { backend });
    const result = await screen.findByTestId('draft-job-result');
    expect(within(result).getByTestId('draft-job-truncated').textContent).toMatch(/longer than 60,000 characters/);
    const created = within(result).getByTestId('draft-job-created');
    expect(within(created).getByRole('link', { name: 'P0001' }).getAttribute('href')).toBe(wsPath('/points/P0001'));
    const title = backend.state.points.find((p) => p.id === 'P0001')!.title;
    await waitFor(() => expect(created.textContent).toContain(title));
    const dups = within(result).getByTestId('draft-job-duplicates');
    expect(dups.textContent).toMatch(/Sparse attention again.*duplicate of.*P0002/);
    expect(within(dups).getByRole('link', { name: 'P0002' })).toBeTruthy();
    expect(dups.textContent).toMatch(/Twice in the file.*repeats an earlier idea of the same file/);
  });

  it('edits the card with its revision and keeps the user values on a conflict', async () => {
    const backend = createMockBackend();
    const { user } = renderApp(wsPath('/points/P0002'), { backend });
    await screen.findByRole('heading', { level: 1 });
    await user.click(screen.getByRole('button', { name: 'Edit card' }));
    const dialog = await screen.findByRole('dialog', { name: /Edit the card of P0002/ });
    const field = within(dialog).getByLabelText('Falsifiable hypothesis');
    await user.clear(field);
    await user.type(field, 'My hypothesis');
    const point = backend.state.points.find((p) => p.id === 'P0002')!;
    const opened = point.revision;
    // someone else changes the point meanwhile
    Object.assign(point, { revision: opened + 1, hypothesis: 'Their hypothesis' });
    await user.click(within(dialog).getByRole('button', { name: 'Save' }));
    expect((await within(dialog).findByTestId('edit-conflict')).textContent).toMatch(/Falsifiable hypothesis/);
    expect((within(dialog).getByLabelText('Falsifiable hypothesis') as HTMLTextAreaElement).value).toBe('My hypothesis');
    await user.click(within(dialog).getByRole('button', { name: 'Save my changes over the new version' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    const patches = requestsTo(backend, 'PATCH', /\/points\/P0002$/);
    expect(patches.map((r) => (r.body as { revision: number }).revision)).toEqual([opened, opened + 1]);
    expect((patches[1]!.body as { patch: Record<string, unknown> }).patch).toEqual({ hypothesis: 'My hypothesis' });
    expect(point.hypothesis).toBe('My hypothesis');
  });

  it('saves a stop criterion of a point whose upgrade experiment is empty (no null is sent)', async () => {
    const backend = createMockBackend();
    const point = backend.state.points.find((p) => p.id === 'P0002')!;
    point.validation = { ...point.validation, upgrade_experiment: null, success_threshold: null };
    const { user } = renderApp(wsPath('/points/P0002'), { backend });
    await screen.findByRole('heading', { level: 1 });
    await user.click(screen.getByRole('button', { name: 'Edit card' }));
    const dialog = await screen.findByRole('dialog', { name: /Edit the card of P0002/ });
    await user.type(within(dialog).getByLabelText('Stop criteria'), 'No gain on two seeds');
    await user.click(within(dialog).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    const [req] = requestsTo(backend, 'PATCH', /\/points\/P0002$/);
    const sent = (req!.body as { patch: { validation: Record<string, unknown> } }).patch.validation;
    expect(sent).toMatchObject({ kill_criteria: 'No gain on two seeds', upgrade_experiment: '', success_threshold: '' });
    expect(Object.values(sent).every((v) => typeof v === 'string')).toBe(true);
    expect(point.validation.kill_criteria).toBe('No gain on two seeds');
  });

  it('the mock refuses what the server refuses in a card patch', () => {
    expect(cardPatchErrors({ validation: { kind: 'undecided', mve_plan: 'x', upgrade_experiment: null } })).toEqual([
      { loc: 'validation.upgrade_experiment', msg: 'Input should be a valid string' },
    ]);
    expect(cardPatchErrors({ resources: { datasets: ['A'], compute: null, est_cost_cny: null } })).toHaveLength(1);
    expect(cardPatchErrors({ hypothesis: 'H', risks: ['r'], resources: { datasets: [], compute: '', est_cost_cny: 3 } })).toEqual([]);
  });

  it('discards the edits after a conflict and shows the new version', async () => {
    const backend = createMockBackend();
    const { user } = renderApp(wsPath('/points/P0002'), { backend });
    await screen.findByRole('heading', { level: 1 });
    await user.click(screen.getByRole('button', { name: 'Edit card' }));
    const dialog = await screen.findByRole('dialog', { name: /Edit the card of P0002/ });
    const stop = within(dialog).getByLabelText('Stop criteria');
    await user.type(stop, 'No gain on two seeds');
    const point = backend.state.points.find((p) => p.id === 'P0002')!;
    Object.assign(point, { revision: point.revision + 1, method: 'Their method' });
    await user.click(within(dialog).getByRole('button', { name: 'Save' }));
    await within(dialog).findByTestId('edit-conflict');
    await user.click(within(dialog).getByRole('button', { name: 'Discard my edits' }));
    expect(within(dialog).queryByTestId('edit-conflict')).toBeNull();
    expect((within(dialog).getByLabelText('Stop criteria') as HTMLTextAreaElement).value).toBe('');
    expect((within(dialog).getByLabelText('Method') as HTMLTextAreaElement).value).toBe('Their method');
    const [first] = requestsTo(backend, 'PATCH', /\/points\/P0002$/);
    expect((first!.body as { patch: { validation: { kill_criteria: string } } }).patch.validation.kill_criteria).toBe('No gain on two seeds');
  });

  it('confirms the ticked drafts in one go', async () => {
    const backend = createMockBackend();
    for (const idea of ['Idea one', 'Idea two'])
      await backend.fetch(`/api/workspaces/${WS_ID}/points`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Orange-Client': 'web' },
        body: JSON.stringify({ idea, draft: true }),
      });
    const drafts = backend.state.points.filter((p) => p.status === 'draft').map((p) => p.id);
    expect(drafts).toHaveLength(2);
    const { user } = renderApp(wsPath('/points?view=list'), { backend });
    for (const id of drafts) await user.click(await screen.findByRole('checkbox', { name: `Tick ${id}` }));
    await user.click(screen.getByTestId('batch-confirm'));
    await waitFor(() => expect(backend.state.points.filter((p) => drafts.includes(p.id)).map((p) => p.status)).toEqual(['unverified', 'unverified']));
  });

  it('wording in zh-CN', async () => {
    localStorage.setItem(LOCALE_STORAGE_KEY, 'zh-CN');
    const { user } = renderApp(wsPath('/points'), { locale: 'zh-CN' });
    await screen.findByTestId('card-P0001');
    await user.click(screen.getByRole('button', { name: '导入想法' }));
    expect(await screen.findByRole('dialog', { name: '导入研究想法' })).toBeTruthy();
  });
});

describe('draft helpers', () => {
  it('derives the draft state', () => {
    const base = { flags: { needs_input: false }, draft: { job_id: 'J0001', completed: false, error: null } };
    expect(draftState(base, true)).toBe('pending');
    expect(draftState(base, false)).toBe('not_started');
    expect(draftState({ ...base, flags: { needs_input: true } }, true)).toBe('waiting');
    expect(draftState({ ...base, draft: { ...base.draft, completed: true } }, false)).toBe('ready');
    expect(draftState({ ...base, draft: { ...base.draft, error: 'budget' } }, false)).toBe('error');
  });

  it('checks files before they are sent', () => {
    expect(importFileProblem({ name: 'a.docx', size: 10 })).toBe('unsupported_type');
    expect(importFileProblem({ name: 'a.md', size: 0 })).toBe('empty');
    expect(importFileProblem({ name: 'a.md', size: 3 * 1024 * 1024 })).toBe('too_large');
    expect(importFileProblem({ name: 'a.pdf', size: 3 * 1024 * 1024 })).toBeNull();
    expect(pointPdfProblem([{ name: 'a.txt', size: 1 }])).toBe('not_pdf');
    expect(pointPdfProblem([{ name: 'a.pdf', size: 11 * 1024 * 1024 }])).toBe('too_large');
    expect(pointPdfProblem([{ name: 'a.pdf', size: 1 }])).toBeNull();
  });

  it('sends only the changed card fields', () => {
    const point = {
      title: 'T',
      problem: null,
      hypothesis: 'H',
      motivation: null,
      method: null,
      claimed_delta: null,
      resources: { datasets: ['A'], compute: '1 GPU', est_cost_cny: null },
      validation: { kind: 'undecided', mve_plan: 'Run it', success_threshold: '', kill_criteria: '', upgrade_experiment: 'U' },
      risks: [],
    } as unknown as ResearchPoint;
    const same = { mve_plan: 'Run it', success_threshold: '', kill_criteria: '' };
    const form = { title: 'T', problem: '', hypothesis: 'H2', motivation: '', method: '', claimed_delta: '', datasets: 'A\nB', compute: '1 GPU', ...same, risks: '' };
    expect(cardPatch(point, form)).toEqual({ hypothesis: 'H2', resources: { datasets: ['A', 'B'], compute: '1 GPU', est_cost_cny: null } });
    // validation fields go as the whole validation object, the other values kept
    expect(cardPatch(point, { ...form, hypothesis: 'H', datasets: 'A', kill_criteria: ' < 1 point ' })).toEqual({
      validation: { kind: 'undecided', mve_plan: 'Run it', success_threshold: '', kill_criteria: '< 1 point', upgrade_experiment: 'U' },
    });
  });

  it('never sends null in the validation plan (the SDK reads an empty field as null)', () => {
    const point = {
      title: 'T',
      problem: null,
      hypothesis: null,
      motivation: null,
      method: null,
      claimed_delta: null,
      resources: { datasets: [], compute: '', est_cost_cny: null },
      validation: { kind: 'reasoning', mve_plan: null, success_threshold: null, kill_criteria: null, upgrade_experiment: null },
      risks: [],
    } as unknown as ResearchPoint;
    const form = { title: 'T', problem: '', hypothesis: '', motivation: '', method: '', claimed_delta: '', datasets: '', compute: '', mve_plan: '', success_threshold: '', kill_criteria: 'Stop', risks: '' };
    const patch = cardPatch(point, form);
    expect(patch).toEqual({ validation: { kind: 'reasoning', mve_plan: '', success_threshold: '', kill_criteria: 'Stop', upgrade_experiment: '' } });
    expect(cardPatchErrors(patch)).toEqual([]);
  });
});
