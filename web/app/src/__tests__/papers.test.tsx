import { act, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import type { PaperFormatIssue } from '@orange/sdk';
import { qk } from '../api/keys';
import { LOCALE_STORAGE_KEY } from '../i18n/I18nProvider';
import { createMockBackend } from '../mocks/backend';
import { AUTHOR_NAMES, NO_BUILD_FACTS } from '../mocks/paperFixtures';
import { renderApp, requestsTo, WS_ID, wsPath } from '../test/renderApp';

afterEach(() => localStorage.removeItem(LOCALE_STORAGE_KEY));

describe('papers list', () => {
  it('lists the papers with status, build and self-check, and links to each paper', async () => {
    const { user, router } = renderApp(wsPath('/papers'));
    const row = await screen.findByTestId('paper-row-W0001');
    expect(row.textContent).toContain('Physics-consistent neural operators for fatigue crack growth');
    expect(within(row).getByText('Revising')).toBeTruthy();
    expect(within(row).getByText('PDF, 9 pages')).toBeTruthy();
    expect(within(row).getByText('round 1: 1 open blocker')).toBeTruthy();
    expect(within(screen.getByTestId('paper-row-W0002')).getByText('Outline to confirm')).toBeTruthy();
    expect(screen.getByRole('link', { name: 'Papers' })).toBeTruthy(); // workspace navigation
    await user.click(within(row).getByRole('link', { name: /Physics-consistent/ }));
    await screen.findByRole('heading', { level: 1, name: 'Physics-consistent neural operators for fatigue crack growth' });
    expect(router.state.location.pathname).toMatch(/\/papers\/W0001$/);
  });

  it('shows the Chinese texts', async () => {
    localStorage.setItem(LOCALE_STORAGE_KEY, 'zh-CN');
    renderApp(wsPath('/papers'), { locale: 'zh-CN' });
    const row = await screen.findByTestId('paper-row-W0001');
    expect(screen.getByRole('heading', { level: 1, name: '论文' })).toBeTruthy();
    expect(within(row).getByText('修改中')).toBeTruthy();
    expect(within(row).getByText('第 1 轮：1 条阻断意见未解决')).toBeTruthy();
  });
});

describe('starting a paper from research points', () => {
  it('from the ticked points of the list view: creates the paper, starts the writing job, opens the paper', async () => {
    const { user, backend, router } = renderApp(wsPath('/points?view=list&sort=id'));
    await screen.findByTestId('row-P0001');
    await user.click(screen.getByRole('checkbox', { name: 'Tick P0001' }));
    await user.click(screen.getByRole('checkbox', { name: 'Tick P0006' }));
    await user.click(screen.getByRole('button', { name: 'Start a paper' }));
    const dialog = await screen.findByRole('dialog', { name: 'Start a paper' });
    expect(within(dialog).getByTestId('new-paper-points').textContent).toBe('From 2 research points: P0001, P0006.');
    await user.type(within(dialog).getByLabelText('Title'), 'Operators for structures');
    await user.selectOptions(within(dialog).getByLabelText('Paper type'), 'survey');
    await user.type(within(dialog).getByLabelText('Name of author 1'), 'Ada Lovelace');
    await user.type(within(dialog).getByLabelText('Affiliation of author 1'), 'Analytical Engines');
    await user.click(within(dialog).getByRole('button', { name: 'Create paper' }));
    await screen.findByRole('heading', { level: 1, name: 'Operators for structures' });
    expect(router.state.location.pathname).toMatch(/\/papers\/W0003$/);
    const [create] = requestsTo(backend, 'POST', /\/papers$/);
    expect(create?.body).toEqual({
      title: 'Operators for structures',
      type: 'survey',
      paper_language: 'en',
      venue: 'ccf-b', // the primary target by default
      points: ['P0001', 'P0006'],
      authors: [{ name: 'Ada Lovelace', affiliation: 'Analytical Engines' }],
      keywords: [],
    });
    expect(create?.headers.get('X-Orange-Client')).toBe('web');
    expect(requestsTo(backend, 'POST', /\/papers\/W0003\/write$/)).toHaveLength(1);
    expect(await screen.findByText(/W0003 created; writing job J\d{4} started/)).toBeTruthy();
    // the paper page shows its writing job
    expect((await screen.findByTestId('paper-job')).textContent).toContain('Paper writing');
  });

  it('from the point page: the point title is the default title; the writing job can wait', async () => {
    const { user, backend } = renderApp(wsPath('/points/P0001'));
    const section = await screen.findByRole('region', { name: 'Papers' });
    expect(await within(section).findByRole('link', { name: 'Physics-consistent neural operators for fatigue crack growth' })).toBeTruthy();
    await user.click(within(section).getByRole('button', { name: 'Start a paper' }));
    const dialog = await screen.findByRole('dialog', { name: 'Start a paper' });
    expect((within(dialog).getByLabelText('Title') as HTMLInputElement).value).toBe(
      'Physics-consistent neural operator for fatigue crack growth from sparse strain gauges',
    );
    await user.click(within(dialog).getByRole('checkbox', { name: /Start the writing job now/ }));
    await user.click(within(dialog).getByRole('button', { name: 'Create paper' }));
    await screen.findByText('W0003 created.');
    expect(requestsTo(backend, 'POST', /\/papers\/W0003\/write$/)).toHaveLength(0);
    expect((requestsTo(backend, 'POST', /\/papers$/)[0]?.body as { points: string[]; authors: unknown[] }).points).toEqual(['P0001']);
  });

  it('refuses Orange or a model as an author', async () => {
    const { user } = renderApp(wsPath('/papers'));
    await user.click(await screen.findByRole('button', { name: 'New paper' }));
    const dialog = await screen.findByRole('dialog', { name: 'Start a paper' });
    await user.type(within(dialog).getByLabelText('Title'), 'T');
    await user.type(within(dialog).getByLabelText('Name of author 1'), 'ChatGPT');
    await user.click(within(dialog).getByRole('button', { name: 'Create paper' }));
    const alert = await within(dialog).findByRole('alert');
    expect(alert.textContent).toMatch(/ChatGPT/);
  });

  it('hints at a Chinese title of an English paper and keeps Create paper enabled', async () => {
    const { user } = renderApp(wsPath('/papers'));
    await user.click(await screen.findByRole('button', { name: 'New paper' }));
    const dialog = await screen.findByRole('dialog', { name: 'Start a paper' });
    const title = within(dialog).getByLabelText('Title') as HTMLInputElement;
    const submit = within(dialog).getByRole('button', { name: 'Create paper' }) as HTMLButtonElement;
    const hintText = () => {
      const id = title.getAttribute('aria-describedby');
      return id ? (document.getElementById(id)?.textContent ?? null) : null;
    };
    await user.type(title, 'Graph transfer');
    expect(hintText()).toBeNull(); // an English title: no hint
    await user.clear(title);
    await user.type(title, '图神经网络的迁移');
    expect(hintText()).toContain('an English submission needs an English title'); // linked via aria-describedby
    expect(submit.disabled).toBe(false); // the hint does not block creating the paper
    await user.selectOptions(within(dialog).getByLabelText('Paper language'), 'zh-CN');
    expect(hintText()).toBeNull(); // a Chinese paper needs no such hint
    await user.selectOptions(within(dialog).getByLabelText('Paper language'), 'en');
    await user.clear(title);
    await user.type(title, 'Graph transfer');
    expect(hintText()).toBeNull();
  });

  it('shows the hint at once when the point title is Chinese', async () => {
    const backend = createMockBackend();
    const point = backend.state.points.find((p) => p.id === 'P0001');
    expect(point).toBeTruthy();
    point!.title = '图神经网络的迁移';
    const { user } = renderApp(wsPath('/points/P0001'), { backend });
    const section = await screen.findByRole('region', { name: 'Papers' });
    await user.click(within(section).getByRole('button', { name: 'Start a paper' }));
    const dialog = await screen.findByRole('dialog', { name: 'Start a paper' });
    const title = within(dialog).getByLabelText('Title') as HTMLInputElement;
    expect(title.value).toBe('图神经网络的迁移'); // the point's title is the default title
    const id = title.getAttribute('aria-describedby');
    expect(id).toBeTruthy();
    expect(document.getElementById(id!)?.textContent).toContain('an English submission needs an English title');
  });
});

describe('paper page: outline', () => {
  it('confirms the outline', async () => {
    const { user, backend } = renderApp(wsPath('/papers/W0002'));
    const outline = await screen.findByRole('region', { name: 'Outline' });
    expect(await within(outline).findByText('Waiting for you')).toBeTruthy();
    expect(within(outline).getByTestId('outline-text').textContent).toContain('graph neural surrogate');
    expect(within(outline).queryByRole('button', { name: 'Ask for changes' })).toBeNull(); // no job waits
    await user.click(within(outline).getByRole('button', { name: 'Confirm the outline' }));
    await within(outline).findByText('Confirmed');
    expect(requestsTo(backend, 'POST', /\/papers\/W0002\/outline$/)[0]?.body).toEqual({ action: 'confirm' });
    expect(backend.state.papers[1]!.detail.status).toBe('outline_confirmed');
  });

  it('edits outline.md before confirming it (with the SHA-256 it was based on)', async () => {
    const { user, backend } = renderApp(wsPath('/papers/W0002'));
    const outline = await screen.findByRole('region', { name: 'Outline' });
    await user.click(await within(outline).findByRole('button', { name: 'Edit the text' }));
    const box = within(outline).getByLabelText('Text of papers/W0002-neurips/outline.md');
    await user.type(box, '- one more point');
    await user.click(within(outline).getByRole('button', { name: 'Save outline.md' }));
    await screen.findByText('outline.md saved.');
    const [put] = requestsTo(backend, 'PUT', /\/papers\/W0002\/outline$/);
    expect((put?.body as { markdown: string }).markdown).toMatch(/- one more point$/);
    expect((put?.body as { sha256: string }).sha256).toMatch(/^[0-9a-f]{64}$/);
    expect(backend.state.papers[1]!.outline).toContain('- one more point');
  });

  it('links the writing job question in the inbox and sends a change request', async () => {
    const backend = createMockBackend();
    backend.state.questions.push({
      ...backend.state.questions[0]!,
      id: 'Q0099',
      point_id: null,
      text: 'Confirm the outline of W0002?',
      options: ['Confirm the outline', 'Change the outline'],
      status: 'open',
      blocking: true,
    });
    backend.state.papers[1]!.questionId = 'Q0099';
    const { user } = renderApp(wsPath('/papers/W0002'), { backend });
    const outline = await screen.findByRole('region', { name: 'Outline' });
    const note = await within(outline).findByTestId('outline-question');
    expect(within(note).getByRole('link', { name: 'Open in the inbox' }).getAttribute('href')).toMatch(/\/inbox#Q0099$/);
    await user.click(within(outline).getByRole('button', { name: 'Ask for changes' }));
    await user.type(within(outline).getByLabelText('What should change?'), 'Shorter related work');
    await user.click(within(outline).getByRole('button', { name: 'Ask Orange to revise' }));
    await screen.findByText('Sent: Orange proposes a revised outline.');
    expect(requestsTo(backend, 'POST', /\/papers\/W0002\/outline$/)[0]?.body).toEqual({ action: 'revise', note: 'Shorter related work' });
    expect(backend.state.questions.find((q) => q.id === 'Q0099')?.answer).toBe('Change the outline — Shorter related work');
  });
});

describe('paper page: sections, build, checks', () => {
  it('shows the read-only LaTeX of a section', async () => {
    const { user } = renderApp(wsPath('/papers/W0001'));
    const sections = await screen.findByRole('region', { name: 'Sections' });
    const row = await within(sections).findByTestId('section-experiments');
    expect(within(row).getByText('Experiments')).toBeTruthy();
    await user.click(within(row).getByRole('button', { name: 'Show LaTeX' }));
    const source = await within(row).findByLabelText('LaTeX source of experiments');
    expect(source.textContent).toContain('\\ov{R0003.mae.test.s1}');
    expect(within(sections).getByText(/Read-only here/)).toBeTruthy();
  });

  it('marks a section file that is a link instead of calling it missing, and never opens it', async () => {
    const backend = createMockBackend();
    backend.state.papers[0]!.sections.find((x) => x.name === 'method')!.link = true;
    renderApp(wsPath('/papers/W0001'), { backend });
    const sections = await screen.findByRole('region', { name: 'Sections' });
    const row = await within(sections).findByTestId('section-method');
    expect(within(row).getByText('A link: not read')).toBeTruthy();
    expect(row.textContent).toContain('Orange does not follow links in a paper folder');
    expect(within(row).queryByText('File missing')).toBeNull();
    expect(within(row).queryByRole('button', { name: 'Show LaTeX' })).toBeNull();
  });

  it('shows the last build with its issues, the PDF link and the TeX log, and builds again', async () => {
    const { user, backend } = renderApp(wsPath('/papers/W0001'));
    const build = await screen.findByRole('region', { name: 'Build' });
    expect(within(build).getByText('Built: 9 pages')).toBeTruthy();
    const warnings = within(build).getByRole('list', { name: 'Warnings of the last build' });
    expect(warnings.textContent).toContain('papers/W0001-ccf-b/sections/experiments.tex:14:22: ');
    expect(warnings.textContent).toContain('72.4');
    expect(within(build).getByTestId('pdf-link').getAttribute('href')).toMatch(/\/papers\/W0001\/pdf$/);
    await user.click(within(build).getByRole('button', { name: 'Show TeX log' }));
    expect((await within(build).findByLabelText('TeX log of the last build')).textContent).toContain('Output written on main.pdf');
    await user.click(within(build).getByRole('button', { name: 'Build PDF' }));
    await waitFor(() => expect(requestsTo(backend, 'POST', /\/papers\/W0001\/build$/)).toHaveLength(1));
    expect(requestsTo(backend, 'POST', /\/papers\/W0001\/build$/)[0]?.body).toEqual({ engine: 'auto' });
  });

  it('shows what the last build looks like: pages, and what sticks out with its name and place', async () => {
    renderApp(wsPath('/papers/W0001'));
    const box = await screen.findByRole('region', { name: 'Format' });
    expect(within(box).getByText('Main text: 7 pages. No page limit is recorded for CCF-B AI / ML conferences.')).toBeTruthy();
    expect(within(box).getByText('The text ends on page 7 and fills about 40 % of it.')).toBeTruthy();
    expect(within(box).getByText(/With the references it is 8 pages, the whole PDF has 9\./)).toBeTruthy();
    const found = within(box).getByRole('list', { name: 'What to look at' });
    expect(within(found).getByText(/Table 2 “Error of all variants” sticks out 14\.1 mm past its column or the page/).textContent).toContain('sections/experiments.tex:21');
    expect(within(found).getByText(/The paragraph “The operator is trained on the mesh of …” sticks out 3\.2 mm/)).toBeTruthy();
    expect(within(box).getByText(/^Not checked: overlaps/)).toBeTruthy();
    expect(within(box).queryByText(/^TeX reports nothing/)).toBeNull();
  });

  it('without a venue: says so, and what was and was not checked; before the first build only what will be', async () => {
    const backend = createMockBackend();
    backend.state.papers[1]!.detail.status = 'drafting';
    const { user } = renderApp(wsPath('/papers/W0002'), { backend });
    const build = await screen.findByRole('region', { name: 'Build' });
    const before = screen.getByRole('region', { name: 'Format' });
    expect(within(before).getByTestId('paper-format').textContent).toBe('Pages, figures and fonts are checked after the first build.Change…');
    await user.click(within(build).getByRole('button', { name: 'Build PDF' }));
    const box = await screen.findByRole('region', { name: 'Format' });
    expect(within(box).getByText('Main text: 5 pages. No venue is chosen yet, so there is no limit to compare with.')).toBeTruthy();
    expect(within(box).getByText(/^TeX reports nothing that sticks out by 1 mm or more\. All fonts are embedded/)).toBeTruthy();
    expect(within(box).getByText(/^Not checked: overlaps, wide things .* \\makebox or negative space \(TeX does not report them\)/)).toBeTruthy();
    expect(within(box).queryByRole('list')).toBeNull();
  });

  it('shows five things to look at and the rest on request; an old build is to be built again', async () => {
    const backend = createMockBackend();
    const detail = backend.state.papers[0]!.detail;
    const file = `${detail.dir}/sections/experiments.tex`;
    detail.format = {
      ...detail.format!,
      verdict: 'general_template',
      venue: { id: 'venue/iclr', name: 'ICLR' },
      limit: 9,
      pages: { ...detail.format!.pages!, main: 11, text_end: 9 },
      issues: [
        { code: 'too_wide', kind: 'table', number: '1', inner: true, file, line: 4, mm: 2 },
        { code: 'too_tall', kind: 'page', page: 3, mm: 9 },
        { code: 'font_type3', kind: 'document', font: 'F1' },
        { code: 'low_resolution', kind: 'picture', key: 'figures/a.png, figures/b.png', page: 2, dpi: 90 },
        { code: 'too_wide', kind: 'reference', key: 'smith2020', mm: 4 },
        { code: 'small_text', kind: 'figure', number: '3', what: 'Loss', file, line: 9, pt: 4.9, width_mm: 88, scaled: true },
        { code: 'font_not_embedded', kind: 'figure', file, line: 30, font: 'Helvetica', chart: { name: 'loss.pdf', state: 'changed' } },
      ],
      more: 3,
      unchecked: ['figures'],
    };
    const { user } = renderApp(wsPath('/papers/W0001'), { backend });
    const box = await screen.findByRole('region', { name: 'Format' });
    expect(within(box).getByText('Not compared: general template. Main text: 11 pages; ICLR allows 9 in its own format.')).toBeTruthy();
    expect(within(box).getByText('The text ends on page 9, but a figure or table of the main text stands on page 11.')).toBeTruthy();
    const found = within(box).getByRole('list', { name: 'What to look at' });
    expect(within(found).getAllByRole('listitem').map((li) => li.textContent)).toEqual([
      `Table 1: text inside is 2 mm wider than its cell or box${file}:4`,
      'Something on page 3 is 9 mm taller than the space there is for it',
      'The PDF uses Type 3 fonts, which some publishers refuse. Export figures with TrueType fonts (matplotlib: pdf.fonttype = 42).',
      'A picture on page 2 (figures/a.png, figures/b.png) has 90 dpi when printed; publishers usually ask for 300',
      'Reference [smith2020] sticks out 4 mm past its column or the pageOpen the reference library',
    ]);
    expect(within(found).getByRole('link', { name: 'Open the reference library' }).getAttribute('href')).toBe(wsPath('/references'));
    expect(within(box).queryByText(/3 more are not listed/)).toBeNull();
    await user.click(within(box).getByRole('button', { name: 'Show 2 more' }));
    expect(within(found).getByText(/^Figure 3 “Loss”: the text in the figure is printed at 4\.9 pt; .* printed 88 mm wide: draw it at that width, and write \[width=88mm\] in the paper/)).toBeTruthy();
    expect(within(found).getByText(/^A figure: the font Helvetica is not embedded; .* The chart has changed since this build/)).toBeTruthy();
    expect(within(box).getByText(/^3 more are not listed/)).toBeTruthy();
    expect(within(box).getByText(/^Not all figures could be read/)).toBeTruthy();
  });

  it('draws a chart of Orange again as wide as the paper prints it, and says when that is not possible', async () => {
    const backend = createMockBackend();
    const detail = backend.state.papers[0]!.detail;
    const small = { code: 'small_text' as const, kind: 'figure' as const, number: '1', pt: 4.9, width_mm: 88 };
    const withChart = (chart: NonNullable<PaperFormatIssue['chart']>) => {
      detail.format = { ...detail.format!, issues: [{ ...small, chart }], more: 0, unchecked: [] };
    };
    withChart({ name: 'accuracy.pdf', state: 'redraw', width_mm: 88, papers: ['W0002', 'W0004'] });
    const { user, queryClient } = renderApp(wsPath('/papers/W0001'), { backend });
    const box = await screen.findByRole('region', { name: 'Format' });
    const found = within(box).getByRole('list', { name: 'What to look at' });
    expect(within(found).getByText(/Orange drew this chart and can draw it 88 mm wide; its text is then large enough\./)).toBeTruthy();
    expect(within(found).getByText(/^Also shown in W0002, W0004: it changes there, too\./)).toBeTruthy();
    withChart({ name: 'accuracy.pdf', state: 'changed' }); // what the server says after it
    await user.click(within(found).getByRole('button', { name: 'Draw it 88 mm wide' }));
    await within(found).findByText(/The chart has changed since this build: build the paper again\.$/);
    expect(within(found).queryByRole('button')).toBeNull();
    expect(within(found).queryByText(/Also shown in/)).toBeNull();
    const said = within(found).getByRole('status'); // the button is gone: the focus goes to what it did
    expect(said.textContent).toBe('Drawn again, 88 mm wide.');
    expect(document.activeElement).toBe(said);
    expect(requestsTo(backend, 'POST', /\/figures\/accuracy\.pdf\/redraw$/).map((r) => r.body)).toEqual([{ width_mm: 88 }]);

    withChart({ name: 'pipeline.pdf', state: 'redraw' });
    await queryClient.invalidateQueries();
    await user.click(await within(found).findByRole('button', { name: 'Draw it again' }));
    expect((await within(found).findByRole('alert')).textContent).toContain('Orange cannot draw pipeline.pdf again as it is');
    withChart({ name: 'accuracy.pdf', state: 'narrow', width_mm: 52 });
    await queryClient.invalidateQueries();
    await within(found).findByText(/cannot draw it narrow enough for this place: show it at least 52 mm wide\.$/);
    expect(within(found).queryByRole('button')).toBeNull();
    withChart({ name: 'accuracy.pdf', state: 'scaled', width_mm: 76 });
    await queryClient.invalidateQueries();
    await within(found).findByText(/write \[width=\\linewidth\] instead of scale= or height=, and build again\.$/);
    expect(within(found).queryByRole('button')).toBeNull();
  });

  it('does not say how far down the text goes when a page break ends it', async () => {
    const backend = createMockBackend();
    const format = backend.state.papers[0]!.detail.format!;
    format.pages = { ...format.pages!, used: null, used_percent: undefined };
    renderApp(wsPath('/papers/W0001'), { backend });
    const box = await screen.findByRole('region', { name: 'Format' });
    expect(within(box).getByText(/^Main text: 7 pages\./)).toBeTruthy();
    expect(within(box).queryByText(/^The text ends on page/)).toBeNull();
  });

  it('says in Chinese that an old build has to be repeated', async () => {
    localStorage.setItem(LOCALE_STORAGE_KEY, 'zh-CN');
    const backend = createMockBackend();
    backend.state.papers[0]!.detail.format = NO_BUILD_FACTS;
    renderApp(wsPath('/papers/W0001'), { backend, locale: 'zh-CN' });
    const box = await screen.findByRole('region', { name: '版式' });
    expect(within(box).getByTestId('paper-format').textContent).toBe('请重新编译以检查版式。作者署名：印出更改…');
  });

  it('says for every state what the pages mean, and offers the next step', async () => {
    const backend = createMockBackend();
    const detail = backend.state.papers[0]!.detail;
    const base = { ...detail.format!, venue: { id: 'venue/iclr', name: 'ICLR', url: 'https://iclr.cc/style.zip' }, limit: 9, profile_limit: 9, counts: 'main_text' as const, counted: 7 };
    const { queryClient } = renderApp(wsPath('/papers/W0001'), { backend });
    const box = await screen.findByTestId('paper-format');
    const shows = async (format: Partial<typeof base>, sentence: string, button?: string) => {
      detail.format = { ...base, ...format };
      await queryClient.invalidateQueries();
      await within(box).findByText(sentence);
      if (button) expect(within(box).getByRole('button', { name: button })).toBeTruthy();
      return within(await screen.findByTestId('gate-format'));
    };
    const not = { state: 'not_compared' as const };
    await shows({ ...not, verdict: 'no_venue', venue: null as never, limit: null as never }, 'Main text: 7 pages. No venue is chosen yet, so there is no limit to compare with.', 'Choose a venue…');
    expect(within(box).getByRole('button', { name: 'Change…' })).toBeTruthy(); // always, next to what helps now
    await shows({ ...not, verdict: 'no_limit', limit: null as never }, 'Main text: 7 pages. No page limit is recorded for ICLR.', 'Set a limit for this paper…');
    await shows({ ...not, verdict: 'general_template' }, 'Not compared: general template. Main text: 7 pages; ICLR allows 9 in its own format.', 'Change…');
    expect(within(box).getByRole('link', { name: /^Where ICLR offers its official template/ }).getAttribute('href')).toBe('https://iclr.cc/style.zip');
    await shows({ ...not, verdict: 'general_template', own_limit: true, limit: 8 }, 'Not compared: general template. Main text: 7 pages; your limit is 8 in the official format.');
    expect(within(box).getByText('Limit of 8 pages: set by you for this paper; the ICLR profile says 9.')).toBeTruthy();
    await shows(
      { ...not, verdict: 'template_not_linked', template_layer: 'user', template_name: 'My conference' },
      'Not compared: the template “My conference” is not marked as the format of ICLR. Main text: 7 pages, limit 9.',
      'This is the official template of ICLR',
    );
    await shows({ ...not, verdict: 'template_not_linked', template_layer: 'project', template_name: 'Ours' }, 'If it is the official template of ICLR, write this line at the top of its template.toml: venues = ["venue/iclr"]');
    await shows({ ...not, verdict: 'counts_unknown', limit: 7, counts: null as never }, 'Main text: 7 pages, 9 with everything; the limit is 7. The profile does not say what the limit counts.');
    expect(within(box).getByRole('link', { name: 'Say it in the profile' }).getAttribute('href')).toBe(wsPath('/venues/venue/iclr'));
    await shows({ verdict: 'over', state: 'failed', limit: 6 }, 'The main text ends on page 7. ICLR allows 6.');
    await shows({ verdict: 'over', state: 'failed', limit: 6, text_within: true, pages: { ...base.pages!, text_end: 6 } }, 'The text ends on page 6, but a figure or table of the main text stands on page 7. ICLR allows 6.');
    expect(within(box).queryByText('The text ends on page 6, but a figure or table of the main text stands on page 7.')).toBeNull(); // said once
    await shows({ verdict: 'over', state: 'failed', counts: 'with_references' as never, counted: 10 }, 'The main text and the references end on page 10. ICLR allows 9.');
    const row = await shows({ verdict: 'within', state: 'passed', uncounted: ['Ethics', 'Reproducibility'] }, 'Main text: 7 pages. ICLR allows 9.');
    expect(within(box).getByText(/^Counted: the main text with its figures and tables\. Not counted: Ethics, Reproducibility, acknowledgements/)).toBeTruthy();
    expect(row.getByText('— passed', { exact: false })).toBeTruthy();
    // a template that cannot be used comes first, also before the first build
    const broken = { state: 'failed' as const, template_name: 'my-conf', pages: undefined as never };
    await shows({ ...broken, verdict: 'template_missing' }, 'The template “my-conf” is not on this computer: add it again or choose another one.', 'Change…');
    await shows({ ...broken, verdict: 'template_invalid', problem: { reason: 'file_missing', file: 'own.sty' } }, 'The template “my-conf” cannot be used: own.sty is listed in its template.toml, but is not there, cannot be read or is a link to another place.');
    await shows({ ...broken, verdict: 'template_language', detail: 'zh-CN' }, 'The template “my-conf” is not made for papers in Simplified Chinese: choose another one.');
    detail.format = null;
    await queryClient.invalidateQueries();
    await within(box).findByText('Pages, figures and fonts are checked after the first build.');
  });

  it('says what the limit counts: as the venue does for a new limit, as it is otherwise, and nothing that nobody stated', async () => {
    const backend = createMockBackend();
    for (const [id, counts] of [['venue/whole', 'all'], ['venue/silent', undefined]] as const) {
      const doc = { id, kind: 'venue', name: { en: id }, scope: { summary: { en: 'Things.' } }, length: { pages: 6, counts } };
      backend.state.ownProfiles.docs.set(id, { layer: 'user', revision: 1, doc });
      backend.state.venues.profiles.push({ id, name: id, kind: 'venue', layer: 'user', editable: true });
    }
    backend.state.papers[0]!.detail.page_limit = { pages: 8, counts: 'main_text', own: true };
    const { user } = renderApp(wsPath('/papers/W0001'), { backend });
    await user.click(await screen.findByRole('button', { name: 'Change…' }));
    const dialog = await screen.findByRole('dialog');
    const counts = within(dialog).getByLabelText<HTMLSelectElement>('The limit counts');
    const limit = within(dialog).getByLabelText<HTMLInputElement>('Page limit for this paper');
    const save = within(dialog).getByRole('button', { name: 'Save' }) as HTMLButtonElement;
    await user.selectOptions(within(dialog).getByLabelText('Venue'), 'venue/whole');
    await waitFor(() => expect(save.disabled).toBe(false));
    expect(counts.value).toBe('main_text'); // the limit of the paper stays as it is
    await user.clear(limit);
    await waitFor(() => expect(counts.value).toBe('all'));
    expect(counts.disabled).toBe(true);
    await user.type(limit, '1e1');
    expect([limit.getAttribute('aria-invalid'), save.disabled]).toEqual(['true', true]);
    await user.clear(limit);
    await user.type(limit, '5');
    expect(counts.value).toBe('all');
    await user.clear(limit);
    await user.selectOptions(within(dialog).getByLabelText('Venue'), 'venue/silent');
    await waitFor(() => expect(counts.selectedOptions[0]!.textContent).toBe('Not stated'));
    await user.type(limit, '5');
    expect(counts.value).toBe('main_text');
  });

  it('proposes the template of the chosen venue and sends only what was changed', async () => {
    const { user, backend } = renderApp(wsPath('/papers/W0001'));
    await user.click(await screen.findByRole('button', { name: 'Set a limit for this paper…' }));
    const dialog = await screen.findByRole('dialog', { name: 'Venue, template and page limit' });
    const save = within(dialog).getByRole('button', { name: 'Save' }) as HTMLButtonElement;
    expect(save.disabled).toBe(true); // nothing changed yet
    await user.selectOptions(within(dialog).getByLabelText('Venue'), 'neurips');
    const template = within(dialog).getByLabelText('Template') as HTMLSelectElement;
    await waitFor(() => expect(template.value).toBe('neurips-2027'));
    expect(template.selectedOptions[0]!.textContent).toBe('NeurIPS 2027 (for NeurIPS)');
    expect(within(dialog).getByRole<HTMLOptionElement>('option', { name: 'General article (Chinese)' }).disabled).toBe(true);
    expect(within(dialog).getByText(/^The reviewers of the self-check read the paper for the old venue/)).toBeTruthy();
    const limit = within(dialog).getByLabelText('Page limit for this paper');
    await user.type(limit, '0');
    expect(save.disabled).toBe(true);
    await user.clear(limit);
    await user.type(limit, '10');
    await user.selectOptions(within(dialog).getByLabelText('The limit counts'), 'with_references');
    await user.click(save);
    await screen.findByText('Saved. Build again to check the format.');
    expect(requestsTo(backend, 'PUT', /\/papers\/W0001\/format$/)[0]?.body).toEqual({
      venue: 'neurips',
      template: 'neurips-2027',
      page_limit: 10,
      page_limit_counts: 'with_references',
      toml_sha256: 'c'.repeat(64),
    });
    expect(requestsTo(backend, 'PATCH', /papers:templates/)).toEqual([]);
  });

  it('leaves the author names out on request and says what that means', async () => {
    const backend = createMockBackend();
    Object.assign(backend.state.papers[0]!.detail, { venue: null, author_names: AUTHOR_NAMES });
    const { user } = renderApp(wsPath('/papers/W0001'), { backend });
    const box = await screen.findByTestId('author-names');
    expect(box.textContent).toBe('Author names: printed');
    await user.click(screen.getByRole('button', { name: 'Set a limit for this paper…' }));
    const dialog = await screen.findByRole('dialog');
    const names = within(dialog).getByLabelText<HTMLSelectElement>('Author names in the PDF');
    expect([...names.options].map((o) => o.textContent)).toEqual(['As the venue asks: printed (no venue yet)', 'Print', 'Leave out']);
    await user.selectOptions(names, 'omit');
    await user.click(within(dialog).getByRole('button', { name: 'Save' }));
    await screen.findByText('Saved. Build again to check the format.');
    expect(requestsTo(backend, 'PUT', /format$/)[0]?.body).toEqual({ names: 'omit', toml_sha256: 'c'.repeat(64) });
    await waitFor(() => expect(box.textContent).toContain('Author names: left out (your setting)'));
    expect(box.textContent).toContain('The last PDF is older than this setting or the template: build again.');
    expect(box.textContent).toContain('The acknowledgements are left out while the names are.');
    expect(within(screen.getByRole('region', { name: 'Word export' })).getByText(/^The Word file prints the author names\./)).toBeTruthy();
  });

  it('says what the venue asks for the author names', async () => {
    const backend = createMockBackend();
    for (const rule of ['hidden', 'shown', undefined]) {
      const id = `venue/${rule ?? 'silent'}`;
      const doc = { id, kind: 'venue', name: { en: 'Venue' }, scope: { summary: { en: 'Things.' } }, author_names: rule };
      backend.state.ownProfiles.docs.set(id, { layer: 'user', revision: 1, doc });
      backend.state.venues.profiles.push({ id, name: 'Venue', kind: 'venue', layer: 'user', editable: true });
    }
    const { user } = renderApp(wsPath('/papers/W0001'), { backend });
    await user.click(await screen.findByRole('button', { name: 'Set a limit for this paper…' }));
    const dialog = await screen.findByRole('dialog');
    for (const [venue, option] of [
      ['venue/hidden', 'As the venue asks: left out (Venue)'],
      ['venue/shown', 'As the venue asks: printed (Venue)'],
      ['venue/silent', 'As the venue asks: printed (Venue does not say)'],
    ] as const) {
      await user.selectOptions(within(dialog).getByLabelText('Venue'), venue);
      await within(dialog).findByRole('option', { name: option });
    }
  });

  it('shows where the paper names its authors and lets each gate be accepted alone', async () => {
    const backend = createMockBackend();
    const paper = backend.state.papers[0]!;
    const at = (line: number) => ({ file: 'papers/W0001/sections/method.tex', line, blocking: true, accepted: false });
    paper.detail.author_names = { ...AUTHOR_NAMES, venue: 'ICLR', blind: true, case: 'omitted_venue' };
    paper.detail.format = {
      ...paper.detail.format!,
      places: [
        ...Array.from({ length: 5 }, (_, n) => ({ code: 'name_in_text', name: 'Ada Lovelace', ...at(1), words: `…${n}. as Ada Lovelace said…`, hash: `h${n}` })),
        { code: 'name_alone', name: '高峰', count: 62, ...at(7), hash: 'w' },
        { code: 'name_maybe', file: 'papers/W0001/sections/method.tex', line: 9, name: '高峰', count: 1, blocking: false, accepted: false, hash: 'm' },
        { code: 'link_may_identify', page: 2, host: 'github.com', blocking: false, accepted: false, hash: 'l' },
      ],
    };
    paper.gates = [{ gate: 'not_anonymous', count: 6 }, { gate: 'pages_over_limit', count: 11, limit: 9, counts: 'main_text', own: false, items: ['ICLR'] }];
    const { user } = renderApp(wsPath('/papers/W0001'), { backend });
    const box = await screen.findByTestId('paper-format');
    expect(within(box).getByText('Author names: left out (ICLR reviews blind)')).toBeTruthy();
    const list = within(box).getByRole('list', { name: 'Places that may show who you are' });
    expect(list.textContent).toContain('An author’s name is in the text: Ada Lovelace');
    expect(list.textContent).toContain('“高峰” stands alone here (the first of 62 places): an author’s name, or an ordinary word?');
    expect(within(list).getAllByRole('listitem')).toHaveLength(6); // what blocks is never folded away
    await user.click(within(box).getByRole('button', { name: 'Show 2 more' }));
    expect(list.textContent).toContain('“高峰” here may be an author’s name or an ordinary word');
    expect(list.textContent).toContain('A link on page 2 of the PDF may show who you are: github.com');
    expect(box.textContent).not.toContain('No author’s name, e-mail address or ORCID was found');

    const row = screen.getByTestId('gate-format');
    await waitFor(() => expect(row.textContent).toContain('6 places in the paper may show who you are'));
    await user.click(within(row).getByRole('button', { name: 'Accept…' })); // one button: the pages cannot be accepted
    const dialog = await screen.findByRole('dialog', { name: 'Places that may show who you are' });
    expect(within(dialog).getByText(/^You accept these 6 places\. When/)).toBeTruthy();
    const lines = within(dialog).getAllByRole('listitem').map((x) => x.textContent);
    expect(new Set(lines).size).toBe(6); // five in one line of the source are told apart
    expect(lines[1]).toBe('An author’s name is in the text: Ada Lovelace“…1. as Ada Lovelace said…”papers/W0001/sections/method.tex:1');
    const accept = within(dialog).getByRole<HTMLButtonElement>('button', { name: 'Accept with this reason' });
    expect(accept.disabled).toBe(true);
    await user.type(within(dialog).getByLabelText('Your reason (kept with the paper)'), 'a historical person');
    await user.click(accept);
    await screen.findByText('Accepted. Your reason is kept with the paper.');
    expect(requestsTo(backend, 'POST', /\/format\/accept$/)[0]?.body).toEqual({ gate: 'not_anonymous', reason: 'a historical person', revision: paper.detail.revision - 1 });
    await waitFor(() => expect(row.textContent).not.toContain('may show who you are'));
    expect(row.textContent).toContain('the main text (with figures and tables) has 11 pages, ICLR allows 9');
    await waitFor(() => expect(list.textContent).toContain('An author’s name is in the text: Ada Lovelace (accepted)'));
    expect((await screen.findByTestId('paper-timeline')).textContent).toContain('Accepted: 6 places that may show who the authors are');
  });

  it('accepts places that were only counted, and says when the names were not searched for', async () => {
    const backend = createMockBackend();
    const paper = backend.state.papers[0]!;
    paper.detail.author_names = { ...AUTHOR_NAMES, venue: 'ICLR', blind: true, case: 'omitted_venue' };
    const place = { code: 'name_in_text', file: 'papers/W0001/sections/method.tex', line: 1, name: 'Ada Lovelace', blocking: true, accepted: true, hash: 'a' };
    paper.detail.format = { ...paper.detail.format!, places: [place], more_places: 3 };
    paper.gates = [{ gate: 'not_anonymous', count: 1 }];
    const { user, queryClient } = renderApp(wsPath('/papers/W0001'), { backend });
    const row = await screen.findByTestId('gate-format');
    await user.click(await within(row).findByRole('button', { name: 'Accept…' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText(/^You accept 3 places that are not listed\. When/)).toBeTruthy();
    await user.click(within(dialog).getByRole('button', { name: 'Cancel' }));

    paper.detail = { ...paper.detail, format: { ...paper.detail.format, places: [{ ...place, accepted: false }] } };
    await act(() => queryClient.invalidateQueries());
    await user.click(await within(row).findByRole('button', { name: 'Accept…' }));
    expect(await screen.findByText(/^You accept this place and 3 more that are not listed\. When/)).toBeTruthy();
    await user.click(screen.getByRole('button', { name: 'Cancel' }));

    paper.detail = { ...paper.detail, format: { ...paper.detail.format!, places: [], more_places: 0, unchecked: ['authors'] } };
    await act(() => queryClient.invalidateQueries());
    const box = screen.getByTestId('paper-format');
    await waitFor(() => expect(box.textContent).toContain('paper.toml lists no authors'));
    expect(box.textContent).not.toContain('No author’s name, e-mail address or ORCID was found');
  });

  it('asks about names that are printed for a venue that reviews blind, and names the switch of a template', async () => {
    const backend = createMockBackend();
    backend.state.config.locale.ui_locale = 'zh-CN';
    const paper = backend.state.papers[0]!;
    paper.detail.author_names = { ...AUTHOR_NAMES, setting: 'print', venue: 'ICLR', blind: true, case: 'printed_blind' };
    paper.gates = [{ gate: 'names_printed', items: ['ICLR'] }];
    const { user, queryClient } = renderApp(wsPath('/papers/W0001'), { backend, locale: 'zh-CN' });
    expect((await screen.findByTestId('author-names')).textContent).toBe('作者署名：印出，但 ICLR 匿名评审');
    const row = await screen.findByTestId('gate-format');
    await waitFor(() => expect(row.textContent).toContain('ICLR 匿名评审，但作者署名设为印出'));
    await user.click(within(row).getByRole('button', { name: '说明理由并接受…' }));
    const dialog = await screen.findByRole('dialog', { name: '印出作者署名' });
    backend.failNext('POST', /\/format\/accept$/, 409, 'papers.format_nothing_to_accept', 'no', { gate: 'names_printed', reason: 'not_open' });
    await user.type(within(dialog).getByLabelText('你的理由（会和论文一起记录）'), '终稿');
    await user.click(within(dialog).getByRole('button', { name: '写明理由并接受' }));
    expect((await within(dialog).findByRole('alert')).textContent).toContain('这里已经没有需要接受的内容');
    await user.click(within(dialog).getByRole('button', { name: '写明理由并接受' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect((await screen.findByTestId('paper-timeline')).textContent).toContain('接受：印出作者署名');
    await waitFor(() => expect(screen.getByTestId('author-names').textContent).toBe('作者署名：印出，但 ICLR 匿名评审（已接受）'));

    paper.detail = { ...paper.detail, author_names: { ...AUTHOR_NAMES, case: 'hidden', switches: ['3: %\\conffinal'], main: '/t/conf/main.tex' } };
    await act(() => queryClient.invalidateQueries());
    await waitFor(() => expect(screen.getByTestId('author-names').textContent).toContain('3: %\\conffinal'));
    expect(screen.getByTestId('author-names').textContent).toContain('/t/conf/main.tex');
  });

  it('marks an own template as the official one of the venue from the box', async () => {
    const backend = createMockBackend();
    const detail = backend.state.papers[0]!.detail;
    Object.assign(detail, { venue: 'neurips', template: 'my-conf', page_limit: { pages: 8, counts: 'all', own: true } });
    detail.format = { ...detail.format!, verdict: 'template_not_linked', venue: { id: 'neurips', name: 'NeurIPS' }, limit: 9, template_layer: 'user', template_name: 'My conference' };
    const { user } = renderApp(wsPath('/papers/W0001'), { backend });
    await user.click(await screen.findByRole('button', { name: 'This is the official template of NeurIPS' }));
    const dialog = await screen.findByRole('dialog');
    const box = await within(dialog).findByRole<HTMLInputElement>('checkbox', { name: 'This is the official template of NeurIPS' });
    expect(box.checked).toBe(true);
    expect(within(dialog).getByLabelText<HTMLInputElement>('Page limit for this paper').value).toBe('8');
    await user.click(within(dialog).getByRole('button', { name: 'Save' }));
    await screen.findByText('Saved.');
    expect(requestsTo(backend, 'PATCH', /papers:templates\/my-conf$/)[0]?.body).toEqual({ venues: ['neurips'] });
    expect(requestsTo(backend, 'PUT', /format$/)).toEqual([]); // paper.toml stays as it is
  });

  it('says that paper.toml was changed by hand meanwhile', async () => {
    const backend = createMockBackend();
    const { user } = renderApp(wsPath('/papers/W0001'), { backend });
    await user.click(await screen.findByRole('button', { name: 'Set a limit for this paper…' }));
    const dialog = await screen.findByRole('dialog');
    await user.type(within(dialog).getByLabelText('Page limit for this paper'), '8');
    backend.state.papers[0]!.detail = { ...backend.state.papers[0]!.detail, toml_file_sha256: 'd'.repeat(64) };
    await user.click(within(dialog).getByRole('button', { name: 'Save' }));
    expect((await within(dialog).findByRole('alert')).textContent).toBe('This item was changed elsewhere. Refresh and try again.');
  });

  it('sends only what was chosen here when paper.toml changed while the dialog was open', async () => {
    const backend = createMockBackend();
    const { user, queryClient } = renderApp(wsPath('/papers/W0001'), { backend });
    await user.click(await screen.findByRole('button', { name: 'Set a limit for this paper…' }));
    const dialog = await screen.findByRole('dialog');
    // somebody writes a limit into the file, and the page reads it again (as when its window gets the focus)
    const record = backend.state.papers[0]!;
    record.detail = { ...record.detail, page_limit: { pages: 12, counts: 'all', own: true }, toml_file_sha256: 'd'.repeat(64) };
    await act(() => queryClient.refetchQueries({ queryKey: qk.paper(WS_ID, 'W0001') }));
    await waitFor(() => expect(within(dialog).getByLabelText<HTMLInputElement>('Page limit for this paper').value).toBe('12'));
    await user.selectOptions(within(dialog).getByLabelText('Template'), 'my-conf');
    await user.click(within(dialog).getByRole('button', { name: 'Save' }));
    await screen.findByText('Saved. Build again to check the format.');
    expect(requestsTo(backend, 'PUT', /format$/)[0]?.body).toEqual({ template: 'my-conf', toml_sha256: 'd'.repeat(64) });
  });

  it.each([401, 500])('keeps the open dialog and what was typed when asking for the paper again fails with %i', async (status) => {
    const backend = createMockBackend();
    const { fetch } = backend;
    let fails = false;
    backend.fetch = async (input, init) =>
      fails && /\/papers\/W0001$/.test(input) && (init?.method ?? 'GET') === 'GET' ? Response.json({ error: { code: status === 401 ? 'auth.required' : 'internal', message: 'no' } }, { status }) : fetch(input, init);
    const { user, queryClient } = renderApp(wsPath('/papers/W0001'), { backend });
    await user.click(await screen.findByRole('button', { name: 'Set a limit for this paper…' }));
    const limit = () => within(screen.getByRole('dialog', { hidden: true })).getByLabelText<HTMLInputElement>('Page limit for this paper');
    await user.type(limit(), '8');
    fails = true;
    await act(() => queryClient.refetchQueries({ queryKey: qk.paper(WS_ID, 'W0001') }));
    await screen.findByTestId('not-current-notice');
    expect(limit().value).toBe('8');
    fails = false;
    await act(() => queryClient.refetchQueries({ queryKey: qk.paper(WS_ID, 'W0001') }));
    await waitFor(() => expect(screen.queryByTestId('not-current-notice')).toBeNull());
    expect(limit().value).toBe('8');
  });

  it('takes the page away when the paper is gone', async () => {
    const backend = createMockBackend();
    const { queryClient } = renderApp(wsPath('/papers/W0001'), { backend });
    await screen.findByRole('region', { name: 'Format' });
    backend.failNext('GET', /\/papers\/W0001$/, 404, 'papers.not_found', 'no such paper');
    await act(() => queryClient.refetchQueries({ queryKey: qk.paper(WS_ID, 'W0001') }));
    await waitFor(() => expect(screen.queryByRole('region', { name: 'Format' })).toBeNull());
    expect(screen.getByRole('alert')).toBeTruthy();
  });

  it('runs lint-numbers and the citation gate and lists every finding with its location', async () => {
    const { user } = renderApp(wsPath('/papers/W0001'));
    const checks = await screen.findByRole('region', { name: 'Numbers and citations' });
    await user.click(within(checks).getByRole('button', { name: 'Check numbers' }));
    const lint = await within(checks).findByRole('list', { name: 'Numbers not from the ledger' });
    expect(lint.textContent).toContain('papers/W0001-ccf-b/sections/experiments.tex:2:52: ');
    expect(lint.textContent).toContain('72.4');
    expect(within(checks).getByText('1 number typed by hand (\\orangeraw)')).toBeTruthy();
    await user.click(within(checks).getByRole('button', { name: 'Check citations' }));
    const cite = await within(checks).findByRole('list', { name: 'Findings of the citation gate' });
    expect(cite.textContent).toContain('papers/W0001-ccf-b/sections/related-work.tex:2:18: ');
    expect(cite.textContent).toContain('lu2021learning');
  });
});

describe('paper page: references, AI use, self-check, checklist, timeline', () => {
  it('accepts a proposed reference into the library', async () => {
    const { user, backend } = renderApp(wsPath('/papers/W0001'));
    const refs = await screen.findByRole('region', { name: 'Proposed references' });
    const proposal = await within(refs).findByTestId('proposal-RP1');
    expect(proposal.textContent).toContain('Physics-guided operator learning for fatigue crack growth');
    await user.click(within(proposal).getByRole('button', { name: 'Accept candidate 1 of RP1' }));
    await screen.findByText('RP1: added to the library as chen2024.');
    expect(requestsTo(backend, 'POST', /\/papers\/W0001\/references\/RP1\/accept$/)[0]?.body).toEqual({ candidate: 1 });
    await waitFor(() => expect(within(refs).queryByTestId('proposal-RP1')).toBeNull());
  });

  it('shows the AI-use ledger and the statement with its placement', async () => {
    renderApp(wsPath('/papers/W0001'));
    const ai = await screen.findByRole('region', { name: 'AI use and disclosure' });
    const statement = await within(ai).findByTestId('disclosure');
    expect(statement.textContent).toContain('Generative AI tools are not authors of this work.');
    expect(statement.textContent).toContain('Placed in: a section before the references, the submission form.');
    expect(statement.textContent).toContain('papers/W0001-ccf-b/submission/ai-disclosure.txt');
    expect(within(ai).getByText('AI-use ledger (3 entries)')).toBeTruthy();
    expect(within(ai).getAllByText('demo:deepseek-chat')).toHaveLength(3);
  });

  it('labels every round a pre-submission self-check, shows its items and accepts the open blocker', async () => {
    const { user, backend } = renderApp(wsPath('/papers/W0001'));
    const reviews = await screen.findByRole('region', { name: /Self-check/ });
    expect(within(reviews).getByTestId('self-check-note').textContent).toContain("This is not the venue's review.");
    const round = await within(reviews).findByTestId('round-1');
    expect(within(round).getByText('Pre-submission self-check')).toBeTruthy(); // on the round itself
    expect(round.textContent).toContain('Open: K1');
    await user.click(within(round).getByText('Round 1'));
    const k1 = await within(round).findByTestId('item-K1');
    expect(k1.textContent).toContain('A citation or a number is still marked as needed');
    expect(k1.textContent).toContain("Orange's check");
    const m1 = within(round).getByTestId('item-M1');
    expect(m1.textContent).toContain('changed: Added the spread over three seeds.');
    expect(within(round).getByTestId('item-C1').textContent).toContain('Lowered from Major: the quote is not in the paper');
    const form = within(reviews).getByTestId('review-accept');
    await user.type(within(form).getByLabelText('Your reason (kept with the paper)'), 'The reference is added by hand.');
    await user.click(within(form).getByRole('button', { name: 'Accept with this reason' }));
    await screen.findByText('Accepted. The reason is recorded with the paper.');
    // only the open blocker (as items): accepting it never also accepts an older round for the current text
    expect(requestsTo(backend, 'POST', /\/papers\/W0001\/review\/accept$/)[0]?.body).toEqual({ reason: 'The reference is added by hand.', items: ['K1'] });
    const gates = screen.getByRole('region', { name: 'Ready to submit?' });
    await waitFor(() => expect(within(gates).getByTestId('gate-review').dataset.ok).toBe('true'));
  });

  it('starts a self-check job and refuses a second job of the paper', async () => {
    const { user, backend } = renderApp(wsPath('/papers/W0001'));
    const reviews = await screen.findByRole('region', { name: /Self-check/ });
    await user.selectOptions(within(reviews).getByLabelText('Rounds'), '1');
    await user.click(within(reviews).getByRole('button', { name: 'Start self-check' }));
    await screen.findByText(/Self-check J\d{4} started\./);
    expect(requestsTo(backend, 'POST', /\/papers\/W0001\/review$/)[0]?.body).toEqual({ rounds: 1, revise: true });
    await waitFor(() => expect((within(reviews).getByRole('button', { name: 'Start self-check' }) as HTMLButtonElement).disabled).toBe(true));
    expect((screen.getByRole('button', { name: 'Run the writing job again' }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('offers the self-check only in the statuses the server reviews', async () => {
    const backend = createMockBackend();
    backend.state.papers[1]!.detail.status = 'outline_confirmed'; // confirmed, no section written yet
    renderApp(wsPath('/papers/W0002'), { backend });
    const reviews = await screen.findByRole('region', { name: /Self-check/ });
    expect((within(reviews).getByRole('button', { name: 'Start self-check' }) as HTMLButtonElement).disabled).toBe(true);
    expect(within(reviews).getByText(/A self-check needs written sections/)).toBeTruthy();
  });

  it('tells the user to reopen a submittable paper before starting another self-check', async () => {
    const backend = createMockBackend();
    backend.state.papers[0]!.detail.status = 'submittable';
    renderApp(wsPath('/papers/W0001'), { backend });
    const reviews = await screen.findByRole('region', { name: /Self-check/ });
    expect((within(reviews).getByRole('button', { name: 'Start self-check' }) as HTMLButtonElement).disabled).toBe(true);
    expect(within(reviews).getByText(/Use “Reopen for changes” above before starting another self-check/)).toBeTruthy();
  });

  it('explains failing venue policies in the checklist', async () => {
    const backend = createMockBackend();
    backend.state.papers[0]!.gates.push(
      { gate: 'venue_profile_missing', items: ['tier/school-a'] },
      { gate: 'ai_text_prohibited', items: ['discussion'] },
      { gate: 'ai_text_rewrite_future', items: ['2099-01-01'] },
    );
    renderApp(wsPath('/papers/W0001'), { backend });
    const row = await screen.findByTestId('gate-policy');
    expect(row.textContent).toContain('tier/school-a');
    expect(row.textContent).toContain('orange venue profile import');
    expect(row.textContent).toContain('discussion');
    expect(row.textContent).toContain('ai_text_rewritten_on');
    expect(row.textContent).toContain('2099-01-01');
  });

  it('lists the submittable checklist with what fails and refuses to mark it ready', async () => {
    renderApp(wsPath('/papers/W0001'));
    const gates = await screen.findByRole('region', { name: 'Ready to submit?' });
    const numbers = await within(gates).findByTestId('gate-numbers');
    expect(numbers.dataset.ok).toBe('false');
    expect(numbers.textContent).toContain('1 number does not come from the ledger');
    expect(within(gates).getByTestId('gate-authors').dataset.ok).toBe('true');
    expect(within(gates).getByTestId('gate-review').textContent).toContain('1 blocker of the latest self-check round still open');
    expect((within(gates).getByRole('button', { name: 'Mark ready to submit' }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('marks a paper ready to submit when every gate passes', async () => {
    const backend = createMockBackend();
    backend.state.papers[0]!.gates = [];
    const { user } = renderApp(wsPath('/papers/W0001'), { backend });
    const gates = await screen.findByRole('region', { name: 'Ready to submit?' });
    const button = within(gates).getByRole('button', { name: 'Mark ready to submit' }) as HTMLButtonElement;
    await waitFor(() => expect(button.disabled).toBe(false));
    // nobody compared the pages with a limit: not shown as passed, said above the button and after it
    const sentence = 'Main text: 7 pages. No page limit is recorded for CCF-B AI / ML conferences.';
    const row = within(gates).getByTestId('gate-format');
    expect(row.dataset.state).toBe('not_compared');
    expect(row.textContent).toBe(`–Format of the venue — not compared${sentence}`);
    expect(within(gates).getByTestId('mark-not-compared').textContent).toBe(sentence);
    await user.click(button);
    await screen.findByText(`Marked ready to submit. ${sentence}`);
    await screen.findByTestId('submittable-note');
    expect(backend.state.papers[0]!.detail.status).toBe('submittable');
    expect(screen.getByRole('button', { name: 'Reopen for changes' })).toBeTruthy();
  });

  it.each([
    ['draft', 'confirm its outline (“Outline” above) and build the PDF once more'],
    ['drafting', 'Before the paper can be marked, build the PDF once more.'],
  ] as const)('says what a %s still needs when every check passes', async (status, text) => {
    const backend = createMockBackend();
    const paper = backend.state.papers[0]!;
    paper.gates = [];
    paper.detail.status = status;
    paper.detail.actions = paper.detail.actions.filter((a) => a !== 'mark_submittable');
    renderApp(wsPath('/papers/W0001'), { backend });
    const gates = await screen.findByRole('region', { name: 'Ready to submit?' });
    expect((await within(gates).findByTestId('mark-first')).textContent).toContain(text);
    expect((within(gates).getByRole('button', { name: 'Mark ready to submit' }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('names what fails in the format, and shows nothing as passed that needs the missing template', async () => {
    const backend = createMockBackend();
    const paper = backend.state.papers[0]!;
    paper.gates = [{ gate: 'pages_over_limit', count: 11, limit: 9, counts: 'main_text', own: false, items: ['ICLR'] }];
    const { queryClient } = renderApp(wsPath('/papers/W0001'), { backend });
    const row = await screen.findByTestId('gate-format');
    await waitFor(() => expect(row.textContent).toBe('✗Format of the venue — not passedthe main text (with figures and tables) has 11 pages, ICLR allows 9'));
    expect(screen.queryByTestId('mark-not-compared')).toBeTruthy();
    paper.gates = [{ gate: 'template_language', items: ['my-conf'], detail: 'zh-CN' }];
    await queryClient.invalidateQueries();
    await waitFor(() => expect(screen.getByTestId('gate-format').textContent).toContain('the template my-conf is not made for papers in Simplified Chinese'));
    for (const id of ['citations', 'sources', 'disclosure', 'build', 'review']) {
      expect(screen.getByTestId(`gate-${id}`).dataset.state).toBe('not_checked');
      expect(screen.getByTestId(`gate-${id}`).textContent).toContain('Not checked: the template of the paper cannot be used.');
    }
    expect(screen.getByTestId('gate-numbers').dataset.state).toBe('passed');
  });

  it('says in the timeline what a change of the format did', async () => {
    const backend = createMockBackend();
    const detail = backend.state.papers[0]!.detail;
    const entry = (seq: number, type: string, data: Record<string, unknown>) => ({ seq, type, data, ts: '2026-12-01T10:00:00Z', actor: { kind: 'user' as const, id: 'web' } });
    detail.history = [
      entry(1, 'updated', { changed: ['format.page_limit', 'template'], page_limit: 10 }),
      { ...entry(2, 'review_accepted', { round: 2, items: 0, reason: 'format_changed', cause: 'format_changed' }), actor: { kind: 'system' as const, id: 'papers' } },
    ];
    renderApp(wsPath('/papers/W0001'), { backend });
    const timeline = await screen.findByTestId('paper-timeline');
    expect(timeline.textContent).toContain('paper.toml changed (format.page_limit = 10, template)');
    expect(timeline.textContent).toContain('Self-check round 2 still counts: only the template, the page limit or the choice about the names changed');
    expect(timeline.textContent).not.toContain('Blockers of round');
    expect(timeline.textContent).not.toContain('format_changed');
  });

  it('shows the timeline and follows the SSE stream', async () => {
    const { backend } = renderApp(wsPath('/papers/W0001'));
    const timeline = await screen.findByTestId('paper-timeline');
    expect(timeline.textContent).toContain('Section written: Introduction');
    expect(timeline.textContent).toContain('Self-check round 1: 1 blocker, 1 major, 1 minor');
    expect(timeline.textContent).toContain('Self-check running → Revising');
    const p = backend.state.papers[0]!;
    p.detail.status = 'cancelled';
    p.detail.actions = ['archive', 'resume'];
    backend.emit('paper.status_changed', 'W0001', { from: 'revising', to: 'cancelled', action: 'cancel' });
    expect(await screen.findByRole('button', { name: 'Resume' })).toBeTruthy();
  });

  it.each([
    ['en', 'paper.toml changed', '()'],
    ['zh-CN', 'paper.toml 有改动', '（）'],
  ] as const)('formats paper.updated timeline entries without empty parentheses (%s)', async (locale, bare, emptyParens) => {
    const backend = createMockBackend();
    backend.state.config.locale.ui_locale = locale;
    backend.state.papers[0]!.detail.history = [
      ...(backend.state.papers[0]!.detail.history ?? []),
      {
        seq: 901,
        ts: '2026-12-29T00:00:00Z',
        type: 'updated',
        actor: { kind: 'user', id: 'u' },
        data: { changed: ['disclosure.ai_text_rewritten_on'] },
      },
      {
        seq: 902,
        ts: '2026-12-29T00:01:00Z',
        type: 'updated',
        actor: { kind: 'user', id: 'u' },
        data: { changed: [] },
      },
    ];
    renderApp(wsPath('/papers/W0001'), { backend, locale });
    const timeline = await screen.findByTestId('paper-timeline');
    expect(timeline.textContent).toContain('disclosure.ai_text_rewritten_on');
    expect(timeline.textContent).toContain(bare);
    expect(timeline.textContent).not.toContain(emptyParens);
  });

  it('shows the Chinese texts', async () => {
    localStorage.setItem(LOCALE_STORAGE_KEY, 'zh-CN');
    renderApp(wsPath('/papers/W0001'), { locale: 'zh-CN' });
    const reviews = await screen.findByRole('region', { name: /自查/ });
    expect(within(reviews).getAllByText('投稿前自查').length).toBeGreaterThanOrEqual(1);
    expect(within(await within(reviews).findByTestId('round-1')).getByText('投稿前自查')).toBeTruthy();
    expect(screen.getByRole('region', { name: '可以投稿了吗？' })).toBeTruthy();
    expect(screen.getByRole('region', { name: '推荐的文献' })).toBeTruthy();
    expect(screen.getByRole('button', { name: '重新运行写作任务' })).toBeTruthy();
    expect(await screen.findByText('编译成功：9 页')).toBeTruthy();
  });
});

describe('paper page: invalid paper.toml', () => {
  it('reports the error and never shows the checklist as passed', async () => {
    const backend = createMockBackend();
    backend.state.papers[1]!.detail.toml_error = {
      code: 'papers.config_invalid',
      message: 'papers/W0002-neurips/paper.toml: titel: Extra inputs are not permitted',
      details: { path: 'papers/W0002-neurips/paper.toml', errors: [{ loc: 'titel', msg: 'Extra inputs are not permitted' }] },
    };
    renderApp(wsPath('/papers/W0002'), { backend });
    const error = await screen.findByTestId('toml-error');
    // the UI language's message (not the server's English text), and where the problem is
    expect(error.textContent).toContain('papers/W0002-neurips/paper.toml is not valid. Fix the file and try again.');
    expect(within(error).getByText('titel: Extra inputs are not permitted')).toBeTruthy();
    expect((screen.getByRole('button', { name: 'Write with Orange' }) as HTMLButtonElement).disabled).toBe(true);
    const gates = screen.getByRole('region', { name: 'Ready to submit?' });
    expect(within(gates).getByTestId('gates-unavailable')).toBeTruthy();
    expect(within(gates).queryByTestId('gate-authors')).toBeNull();
  });
});

describe('paper page: the outline before it is proposed', () => {
  it('a new paper: the scaffold is nothing to confirm; the author can write their own outline', async () => {
    const backend = createMockBackend();
    const { user } = renderApp(wsPath('/papers'), { backend });
    await user.click(await screen.findByRole('button', { name: 'New paper' }));
    const dialog = await screen.findByRole('dialog', { name: 'Start a paper' });
    await user.type(within(dialog).getByLabelText('Title'), 'My own plan');
    await user.click(within(dialog).getByRole('checkbox', { name: /Start the writing job now/ }));
    await user.click(within(dialog).getByRole('button', { name: 'Create paper' }));
    const outline = await screen.findByRole('region', { name: 'Outline' });
    expect(await within(outline).findByText('Not proposed yet')).toBeTruthy();
    expect(within(outline).getByTestId('outline-scaffold').textContent).toContain('is still the empty template');
    expect(within(outline).queryByRole('button', { name: 'Confirm the outline' })).toBeNull();
    // the author writes their own outline: then it can be confirmed
    await user.click(within(outline).getByRole('button', { name: 'Edit the text' }));
    await user.type(within(outline).getByLabelText(/^Text of /), '- my first point');
    await user.click(within(outline).getByRole('button', { name: 'Save outline.md' }));
    expect(await within(outline).findByText('Waiting for you')).toBeTruthy();
    await user.click(within(outline).getByRole('button', { name: 'Confirm the outline' }));
    await within(outline).findByText('Confirmed');
  });

  it('while the writing job drafts the outline, it can be neither confirmed nor edited', async () => {
    const { user, backend } = renderApp(wsPath('/papers/W0002'));
    await user.click(await screen.findByRole('button', { name: 'Write with Orange' }));
    const dialog = await screen.findByRole('dialog', { name: 'Writing job for W0002' });
    expect(within(dialog).getByTestId('write-dialog-note').textContent).toContain('first proposes the outline');
    // a first run writes every section: all are ticked, and the job gets its default (no list)
    expect(within(dialog).getAllByRole('checkbox').every((c) => (c as HTMLInputElement).checked)).toBe(true);
    await user.click(within(dialog).getByRole('button', { name: 'Start the writing job' }));
    await screen.findByText(/Writing job J\d{4} started\./);
    expect(requestsTo(backend, 'POST', /\/papers\/W0002\/write$/)[0]?.body).toEqual({});
    const outline = screen.getByRole('region', { name: 'Outline' });
    expect(await within(outline).findByText('Orange is writing it')).toBeTruthy();
    expect(within(outline).getByTestId('outline-writing')).toBeTruthy();
    expect(within(outline).queryByRole('button', { name: 'Confirm the outline' })).toBeNull();
    expect(within(outline).queryByRole('button', { name: 'Edit the text' })).toBeNull();
    // a paused job makes no model call: its outline can be confirmed or edited again
    const job = backend.state.jobs.find((j) => j.kind === 'write')!;
    job.state = 'paused';
    backend.emit('job.state_changed', job.id, { from: 'running', to: 'paused' });
    expect(await within(outline).findByRole('button', { name: 'Confirm the outline' })).toBeTruthy();
    expect(within(outline).getByRole('button', { name: 'Edit the text' })).toBeTruthy();
  });

  it('a stale save of outline.md is refused and says so', async () => {
    const backend = createMockBackend();
    backend.failNext('PUT', /\/papers\/W0002\/outline$/, 409, 'conflict', 'outline.md changed since it was read', { expected_sha256: 'x' });
    const { user } = renderApp(wsPath('/papers/W0002'), { backend });
    const outline = await screen.findByRole('region', { name: 'Outline' });
    await user.click(await within(outline).findByRole('button', { name: 'Edit the text' }));
    await user.type(within(outline).getByLabelText('Text of papers/W0002-neurips/outline.md'), '- mine');
    await user.click(within(outline).getByRole('button', { name: 'Save outline.md' }));
    expect(await screen.findByText('This item was changed elsewhere. Refresh and try again.')).toBeTruthy();
    expect(backend.state.papers[1]!.outline).not.toContain('- mine');
    expect(within(outline).getByLabelText('Text of papers/W0002-neurips/outline.md')).toBeTruthy(); // the edit is kept
  });
});

describe('paper page: the writing job and the paper status', () => {
  it('the paper exists when its writing job is refused: the page opens and says why', async () => {
    const backend = createMockBackend();
    backend.failNext('POST', /\/papers\/W0003\/write$/, 422, 'papers.ai_text_prohibited', 'prohibited', { venue: 'ccf-b', paper: 'W0003' });
    const { user, router } = renderApp(wsPath('/papers'), { backend });
    await user.click(await screen.findByRole('button', { name: 'New paper' }));
    const dialog = await screen.findByRole('dialog', { name: 'Start a paper' });
    await user.type(within(dialog).getByLabelText('Title'), 'No AI text here');
    await user.click(within(dialog).getByRole('button', { name: 'Create paper' }));
    await screen.findByRole('heading', { level: 1, name: 'No AI text here' });
    expect(router.state.location.pathname).toMatch(/\/papers\/W0003$/);
    expect(await screen.findByText(/W0003 was created, but the writing job did not start: The AI-use policy of ccf-b prohibits AI-generated text/)).toBeTruthy();
  });

  it.each([
    ['en', 'papers.ai_text_prohibited', 'prohibits AI-generated text'],
    ['zh-CN', 'papers.ai_text_prohibited', '禁止 AI 生成的文本'],
    ['en', 'papers.venue_profile_missing', 'could not read the paper'],
    ['zh-CN', 'papers.venue_profile_missing', '无法读取这篇论文的投稿目标画像'],
  ] as const)('shows a readable failed writing job reason without raw placeholders (%s, %s)', async (locale, reason, expected) => {
    const backend = createMockBackend();
    backend.state.config.locale.ui_locale = locale;
    backend.state.jobs.unshift({
      id: 'J0099',
      kind: 'write',
      state: 'failed',
      params: { paper_id: 'W0001' },
      progress: {
        round: 0,
        max_rounds: 0,
        phase: 'drafting',
        agents: [],
        points_added: 0,
        points_dropped: 0,
        spent: 0,
        budget: null,
        open_questions: 0,
        paper_id: 'W0001',
      },
      reason,
      error: 'raw error text',
      created_at: '2026-12-29T00:00:00Z',
      updated_at: '2026-12-29T00:00:00Z',
      has_report: false,
    });
    renderApp(wsPath('/papers/W0001'), { backend, locale });
    const card = await screen.findByTestId('paper-job');
    expect(card.textContent).toContain(expected);
    expect(card.textContent).not.toContain('{venue}');
  });

  it('a later run rewrites only the ticked sections', async () => {
    const { user, backend } = renderApp(wsPath('/papers/W0001'));
    await user.click(await screen.findByRole('button', { name: 'Run the writing job again' }));
    const dialog = await screen.findByRole('dialog', { name: 'Writing job for W0001' });
    expect(within(dialog).getByTestId('write-dialog-note').textContent).toContain('Each ticked file is replaced by a new version');
    const start = within(dialog).getByRole('button', { name: 'Start the writing job' }) as HTMLButtonElement;
    expect(start.disabled).toBe(true); // nothing is ticked by default
    await user.click(within(dialog).getByRole('checkbox', { name: /Method/ }));
    await user.click(start);
    await screen.findByText(/Writing job J\d{4} started\./);
    expect(requestsTo(backend, 'POST', /\/papers\/W0001\/write$/)[0]?.body).toEqual({ sections: ['method'] });
  });

  it('cancels the paper with a reason and the revision it was read at', async () => {
    const { user, backend } = renderApp(wsPath('/papers/W0002'));
    await user.click(await screen.findByRole('button', { name: 'Cancel paper' }));
    const dialog = await screen.findByRole('dialog', { name: 'Cancel paper W0002?' });
    await user.type(within(dialog).getByLabelText('Reason (optional)'), 'Merged into W0001');
    await user.click(within(dialog).getByRole('button', { name: 'Cancel paper' }));
    await screen.findByText('Done: Cancel paper.');
    expect(requestsTo(backend, 'POST', /\/papers\/W0002\/mark$/)[0]?.body).toEqual({ action: 'cancel', reason: 'Merged into W0001', revision: 3 });
    expect(backend.state.papers[1]!.detail.status).toBe('cancelled');
  });

  it('archives the paper without a reason', async () => {
    const { user, backend } = renderApp(wsPath('/papers/W0002'));
    await user.click(await screen.findByRole('button', { name: 'Archive' }));
    const dialog = await screen.findByRole('dialog', { name: 'Archive W0002?' });
    await user.click(within(dialog).getByRole('button', { name: 'Archive' }));
    await waitFor(() => expect(backend.state.papers[1]!.detail.status).toBe('archived'));
    expect(requestsTo(backend, 'POST', /\/papers\/W0002\/mark$/)[0]?.body).toEqual({ action: 'archive', revision: 3 });
  });

  it('while a job of the paper runs, the paper cannot be cancelled or archived', async () => {
    const { user } = renderApp(wsPath('/papers/W0001'));
    const reviews = await screen.findByRole('region', { name: /Self-check/ });
    await user.click(within(reviews).getByRole('button', { name: 'Start self-check' }));
    await screen.findByText(/Self-check J\d{4} started\./);
    await waitFor(() => expect((screen.getByRole('button', { name: 'Cancel paper' }) as HTMLButtonElement).disabled).toBe(true));
    expect((screen.getByRole('button', { name: 'Archive' }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByTestId('job-blocks-close').textContent).toContain('cancelling the paper does not stop the job');
  });

  it('the job page of a writing or self-check job shows its own progress and leads back to the paper', async () => {
    const { user, router } = renderApp(wsPath('/papers/W0001'));
    const reviews = await screen.findByRole('region', { name: /Self-check/ });
    await user.click(within(reviews).getByRole('button', { name: 'Start self-check' }));
    const bar = await screen.findByTestId('paper-job');
    await user.click(within(bar).getByRole('link', { name: 'Follow the job' }));
    await screen.findByTestId('stat-open-blockers');
    expect(screen.getByTestId('stat-review-round').textContent).toBe('1');
    expect(screen.getByTestId('stat-open-blockers').textContent).toBe('1');
    expect(screen.queryByTestId('stat-added')).toBeNull();
    await user.click(screen.getByTestId('job-paper-link'));
    await screen.findByRole('heading', { level: 1, name: 'Physics-consistent neural operators for fatigue crack growth' });
    expect(router.state.location.pathname).toMatch(/\/papers\/W0001$/);
  });

  it('shows Orange\'s own status-change reasons in words', async () => {
    const backend = createMockBackend();
    const p = backend.state.papers[0]!;
    p.detail.history = [
      ...(p.detail.history ?? []),
      { seq: 30, ts: '2026-11-28T12:00:00Z', type: 'status_changed', actor: { kind: 'system', id: 'orange' }, data: { from: 'submittable', to: 'revising', action: 'reopen', reason: 'sources_changed' } },
      { seq: 31, ts: '2026-11-28T12:05:00Z', type: 'status_changed', actor: { kind: 'user', id: 'web' }, data: { from: 'revising', to: 'cancelled', action: 'cancel', reason: 'aborted' } },
    ];
    renderApp(wsPath('/papers/W0001'), { backend });
    const timeline = await screen.findByTestId('paper-timeline');
    expect(timeline.textContent).toContain('Reason: the sources changed after the paper was marked ready to submit');
    expect(timeline.textContent).not.toContain('sources_changed');
    expect(timeline.textContent).toContain('Reason: aborted'); // a user's own reason stays as written
  });
});

describe('paper page: build log, references, self-check details', () => {
  it('does not show the log of a build that is still running', async () => {
    const backend = createMockBackend();
    backend.state.papers[0]!.buildRunning = true;
    const { user } = renderApp(wsPath('/papers/W0001'), { backend });
    const build = await screen.findByRole('region', { name: 'Build' });
    await user.click(within(build).getByRole('button', { name: 'Show TeX log' }));
    expect((await within(build).findByTestId('build-log-running')).textContent).toContain('A build of this paper is running');
    expect(within(build).queryByLabelText('TeX log of the last build')).toBeNull();
  });

  it('dismisses a proposed reference', async () => {
    const { user, backend } = renderApp(wsPath('/papers/W0001'));
    const refs = await screen.findByRole('region', { name: 'Proposed references' });
    const proposal = await within(refs).findByTestId('proposal-RP1');
    await user.click(within(proposal).getByRole('button', { name: 'Dismiss' }));
    await screen.findByText('RP1 dismissed.');
    expect(requestsTo(backend, 'POST', /\/papers\/W0001\/references\/RP1\/dismiss$/)).toHaveLength(1);
    await waitFor(() => expect(within(refs).queryByTestId('proposal-RP1')).toBeNull());
    expect(backend.state.papers[0]!.detail.reference_proposals.find((r) => r.id === 'RP1')?.status).toBe('dismissed');
  });

  it('waives the self-check before any round, with a reason', async () => {
    const { user, backend } = renderApp(wsPath('/papers/W0002'));
    const reviews = await screen.findByRole('region', { name: /Self-check/ });
    const form = await within(reviews).findByTestId('review-waive');
    await user.type(within(form).getByLabelText('Your reason (kept with the paper)'), 'Reviewed by the co-authors.');
    await user.click(within(form).getByRole('button', { name: 'Waive the self-check' }));
    await screen.findByText('Self-check waived.');
    expect(requestsTo(backend, 'POST', /\/papers\/W0002\/review\/accept$/)[0]?.body).toEqual({ reason: 'Reviewed by the co-authors.' });
    expect((await within(reviews).findByTestId('review-waived')).textContent).toContain('Reviewed by the co-authors.');
    const gates = screen.getByRole('region', { name: 'Ready to submit?' });
    await waitFor(() => expect(within(gates).getByTestId('gate-review').dataset.ok).toBe('true'));
  });

  it('accepting open blockers of an outdated round leaves the outdated round to a separate step', async () => {
    const backend = createMockBackend();
    backend.state.papers[0]!.gates.push({ gate: 'review_outdated', round: 1 });
    const { user } = renderApp(wsPath('/papers/W0001'), { backend });
    const reviews = await screen.findByRole('region', { name: /Self-check/ });
    const form = await within(reviews).findByTestId('review-accept');
    await waitFor(() => expect(form.textContent).toContain('does not count the round as a self-check of the current text'));
    await user.type(within(form).getByLabelText('Your reason (kept with the paper)'), 'The reference is added by hand.');
    await user.click(within(form).getByRole('button', { name: 'Accept with this reason' }));
    await screen.findByText('Accepted. The reason is recorded with the paper.');
    expect(requestsTo(backend, 'POST', /\/papers\/W0001\/review\/accept$/)[0]?.body).toEqual({ reason: 'The reference is added by hand.', items: ['K1'] });
    expect(backend.state.papers[0]!.gates.map((g) => g.gate)).toContain('review_outdated');
    const gates = screen.getByRole('region', { name: 'Ready to submit?' });
    // the blocker no longer fails the gate, the outdated round still does
    await waitFor(() => expect(within(gates).getByTestId('gate-review').textContent).not.toContain('blocker of the latest'));
    expect(within(gates).getByTestId('gate-review').textContent).toContain('the paper changed since the latest self-check round');
    expect(within(gates).getByTestId('gate-review').dataset.ok).toBe('false');
    // the second, explicit step: accept the round for the current text
    const again = await within(reviews).findByRole('button', { name: 'Accept the round for the current text' });
    await user.type(within(reviews).getByLabelText('Your reason (kept with the paper)'), 'Only a typo was fixed.');
    await user.click(again);
    await waitFor(() => expect(requestsTo(backend, 'POST', /\/papers\/W0001\/review\/accept$/)).toHaveLength(2));
    expect(requestsTo(backend, 'POST', /\/papers\/W0001\/review\/accept$/)[1]?.body).toEqual({ reason: 'Only a typo was fixed.' });
    await waitFor(() => expect(within(gates).getByTestId('gate-review').dataset.ok).toBe('true'));
  });

  it('shows what the revision did to each section and what is left to the authors', async () => {
    const backend = createMockBackend();
    backend.state.papers[0]!.reviews[0]!.response = {
      sections: [
        { section: 'experiments', status: 'revised', responses: [{ item_id: 'M1', action: 'changed', change: 'Added the spread over three seeds.' }] },
        { section: 'introduction', status: 'rejected', responses: [{ item_id: 'C1', action: 'not_addressed' }], notes: ['Find a fatigue study to cite here.'] },
      ],
      unassigned: ['K1'],
    };
    const { user } = renderApp(wsPath('/papers/W0001'), { backend });
    const round = await screen.findByTestId('round-1');
    await user.click(within(round).getByText('Round 1'));
    const rejected = await within(round).findByTestId('revision-introduction');
    expect(rejected.textContent).toContain('not revised: the revision was unsafe and was discarded');
    expect(rejected.textContent).toContain('Find a fatigue study to cite here.');
    expect(within(round).getByTestId('revision-experiments').textContent).toContain('revised');
    expect(within(round).getByTestId('revision-unassigned').textContent).toContain('K1');
  });

  it('an older round is superseded by the latest one, not still open', async () => {
    const backend = createMockBackend();
    const p = backend.state.papers[0]!;
    p.reviews.push({ ...structuredClone(p.reviews[0]!), round: 2, items: [], response: null, dir: `${p.detail.dir}/reviews/round-2` });
    p.detail.last_review = { ...p.detail.last_review!, round: 2, blockers: 0, majors: 0, minors: 0, open_blockers: [] };
    p.gates = p.gates.filter((g) => g.gate !== 'review_blockers');
    renderApp(wsPath('/papers/W0001'), { backend });
    const reviews = await screen.findByRole('region', { name: /Self-check/ });
    const first = await within(reviews).findByTestId('round-1');
    expect(first.textContent).not.toContain('Open: K1');
    expect(within(first).getByTestId('round-1-superseded').textContent).toBe('Superseded by round 2');
    expect(within(within(reviews).getByTestId('round-2')).getByText('Pre-submission self-check')).toBeTruthy();
    expect(within(reviews).queryByTestId('review-accept')).toBeNull(); // nothing open in the latest round
  });
});

describe('paper page: numbers from the ledger (values view)', () => {
  it('lists the values with their used state, excluded runs, and opens the source with provenance', async () => {
    const { user } = renderApp(wsPath('/papers/W0001'));
    const values = await screen.findByRole('region', { name: 'Numbers from the ledger' });
    const row = await within(values).findByTestId('value-row-R0003.mae.test.s1');
    expect(row.textContent).toContain('0.042');
    expect(row.textContent).toContain('used'); // the experiments section uses this key
    // a void run of the point is excluded with its reason
    const excluded = within(values).getByTestId('values-excluded');
    expect(excluded.textContent).toContain('R0001');
    expect(excluded.textContent).toContain('void');
    // open the source: ledger entry + run provenance
    await user.click(within(row).getByRole('button', { name: 'Source' }));
    const dialog = await screen.findByRole('dialog', { name: 'Source of R0003.mae.test.s1' });
    expect(within(dialog).getByTestId('value-source-R0003.mae.test.s1').textContent).toContain('led_0004');
    expect(dialog.textContent).toContain('Run provenance');
    expect(dialog.textContent).toContain('git commit');
    expect(within(dialog).getByRole('link', { name: 'Open run R0003' })).toBeTruthy();
  });

  it('opens the source from a \\ov{key} clicked in a section', async () => {
    const { user } = renderApp(wsPath('/papers/W0001'));
    const sections = await screen.findByRole('region', { name: 'Sections' });
    const row = await within(sections).findByTestId('section-experiments');
    await user.click(within(row).getByRole('button', { name: 'Show LaTeX' }));
    const ov = await within(row).findByTestId('ov-R0003.mae.test.s1');
    await user.click(ov);
    const dialog = await screen.findByRole('dialog', { name: 'Source of R0003.mae.test.s1' });
    expect(dialog.textContent).toContain('Run provenance');
  });

  it('marks an excluded not-marked run for paper and refreshes the values', async () => {
    const backend = createMockBackend();
    // R0002 becomes unmarked: it is linked (P0001) but not for_paper → excluded not_marked
    backend.state.runs.find((r) => r.id === 'R0002')!.mark = 'none';
    backend.state.runs.find((r) => r.id === 'R0002')!.citable = true;
    const { user } = renderApp(wsPath('/papers/W0001'), { backend });
    const values = await screen.findByRole('region', { name: 'Numbers from the ledger' });
    const excluded = await within(values).findByTestId('values-excluded');
    expect(excluded.textContent).toContain('not marked for paper');
    await user.click(within(excluded).getByRole('button', { name: 'Mark for paper' }));
    await screen.findByText('R0002 is marked for paper; the values were refreshed.');
    const [req] = requestsTo(backend, 'POST', /\/runs\/R0002\/mark$/);
    expect(req?.body).toMatchObject({ mark: 'for_paper', revision: 1 });
  });

  it('a stale revision when marking for paper shows the changed-meanwhile message', async () => {
    const backend = createMockBackend();
    backend.state.runs.find((r) => r.id === 'R0002')!.mark = 'none';
    backend.state.runs.find((r) => r.id === 'R0002')!.citable = true;
    backend.failNext('POST', /\/runs\/R0002\/mark$/, 409, 'conflict', 'the run changed since it was read', { run: 'R0002', revision: 9, expected_revision: 1 });
    const { user } = renderApp(wsPath('/papers/W0001'), { backend });
    const values = await screen.findByRole('region', { name: 'Numbers from the ledger' });
    const excluded = await within(values).findByTestId('values-excluded');
    await user.click(within(excluded).getByRole('button', { name: 'Mark for paper' }));
    expect(await screen.findByText(/changed meanwhile/)).toBeTruthy();
  });

  it('a \\ov{key} says the values are unavailable when the values GET failed', async () => {
    const backend = createMockBackend();
    backend.runs.valuesError = true;
    const { user } = renderApp(wsPath('/papers/W0001'), { backend });
    const sections = await screen.findByRole('region', { name: 'Sections' });
    const row = await within(sections).findByTestId('section-experiments');
    await user.click(within(row).getByRole('button', { name: 'Show LaTeX' }));
    const ov = await within(row).findByTestId('ov-R0003.mae.test.s1');
    await user.click(ov);
    const dialog = await screen.findByRole('dialog', { name: 'R0003.mae.test.s1' });
    expect(within(dialog).getByTestId('ov-unavailable').textContent).toContain('not available');
    expect(within(dialog).queryByTestId('ov-build-stop')).toBeNull();
  });

  it('a \\ov{key} that is no value says the build stops at it', async () => {
    const backend = createMockBackend();
    const sec = backend.state.papers[0]!.sections.find((s) => s.name === 'experiments')!;
    sec.text = '\\section{Experiments}\nThe error drops to \\ov{R0003.mae.test.s1}; see \\ov{R0003.nope}.\n';
    const { user } = renderApp(wsPath('/papers/W0001'), { backend });
    const values = await screen.findByRole('region', { name: 'Numbers from the ledger' });
    expect((await within(values).findByTestId('values-unknown')).textContent).toContain('R0003.nope');
    const sections = screen.getByRole('region', { name: 'Sections' });
    const row = within(sections).getByTestId('section-experiments');
    await user.click(within(row).getByRole('button', { name: 'Show LaTeX' }));
    const ov = await within(row).findByTestId('ov-R0003.nope');
    await user.click(ov);
    const dialog = await screen.findByRole('dialog', { name: 'R0003.nope' });
    expect(within(dialog).getByTestId('ov-build-stop').textContent).toContain('build stops at this key');
  });
});

describe('paper page: per-item blocker acceptance', () => {
  it('sends only the ticked blockers', async () => {
    const backend = createMockBackend();
    const p = backend.state.papers[0]!;
    // a second open blocker K2 (a methods blocker promoted to blocker for the test)
    p.detail.last_review!.open_blockers = ['K1', 'K2'];
    p.reviews[0]!.items.push({ id: 'K2', origin: 'methods', severity: 'blocker', section: 'method', quote: '', quote_found: false, issue: 'The baseline is not fair.', evidence: [], required_change: 'Use the same budget.' });
    const { user } = renderApp(wsPath('/papers/W0001'), { backend });
    const reviews = await screen.findByRole('region', { name: /Self-check/ });
    const form = await within(reviews).findByTestId('review-accept');
    // both ticked by default; untick K2
    const k2 = within(form).getByRole('checkbox', { name: /K2/ });
    await user.click(k2);
    await user.type(within(form).getByLabelText('Your reason (kept with the paper)'), 'K1 is handled by hand.');
    await user.click(within(form).getByRole('button', { name: 'Accept with this reason' }));
    await screen.findByText('Accepted. The reason is recorded with the paper.');
    expect(requestsTo(backend, 'POST', /\/papers\/W0001\/review\/accept$/)[0]?.body).toEqual({ reason: 'K1 is handled by hand.', items: ['K1'] });
  });

  it('refuses to submit when nothing is ticked', async () => {
    const { user } = renderApp(wsPath('/papers/W0001'));
    const reviews = await screen.findByRole('region', { name: /Self-check/ });
    const form = await within(reviews).findByTestId('review-accept');
    await user.click(within(form).getByRole('checkbox', { name: /K1/ }));
    await user.type(within(form).getByLabelText('Your reason (kept with the paper)'), 'reason');
    expect((within(form).getByRole('button', { name: 'Accept with this reason' }) as HTMLButtonElement).disabled).toBe(true);
    expect(within(form).getByText('Tick at least one blocker to accept.')).toBeTruthy();
  });
});

describe('paper page: PDF preview', () => {
  it('mounts the inline iframe only after the click, and offers a new tab and the download', async () => {
    const { user } = renderApp(wsPath('/papers/W0001'));
    const build = await screen.findByRole('region', { name: 'Build' });
    expect(within(build).queryByTestId('pdf-preview')).toBeNull();
    expect(within(build).getByTestId('pdf-link').getAttribute('href')).toMatch(/\/papers\/W0001\/pdf$/);
    expect(within(build).getByTestId('pdf-open-tab').getAttribute('href')).toContain('inline=true');
    await user.click(within(build).getByRole('button', { name: 'Preview PDF' }));
    const preview = await within(build).findByTestId('pdf-preview');
    const iframe = preview.querySelector('iframe')!;
    expect(iframe.getAttribute('src')).toContain('inline=true');
    expect(iframe.getAttribute('title')).toBe('PDF of W0001');
    expect(iframe.hasAttribute('sandbox')).toBe(false);
    // hiding removes the iframe again
    await user.click(within(build).getByRole('button', { name: 'Hide preview' }));
    expect(within(build).queryByTestId('pdf-preview')).toBeNull();
  });
});

describe('starting a paper: experiments and runs', () => {
  it('sends the ticked experiments and runs only when chosen', async () => {
    const { user, backend } = renderApp(wsPath('/papers'));
    await user.click(screen.getByRole('button', { name: 'New paper' }));
    const dialog = await screen.findByRole('dialog', { name: 'Start a paper' });
    await user.type(within(dialog).getByLabelText('Title'), 'Operators');
    await user.click(within(dialog).getByText('Experiments and runs this paper uses'));
    await user.click(within(dialog).getByRole('checkbox', { name: /Fourier neural operator surrogate/ }));
    await user.click(within(dialog).getByRole('checkbox', { name: /R0002/ }));
    await user.click(within(dialog).getByRole('button', { name: 'Create paper' }));
    await screen.findByRole('heading', { level: 1, name: 'Operators' });
    const [create] = requestsTo(backend, 'POST', /\/papers$/);
    expect(create?.body).toMatchObject({ experiments: ['E0001'], runs: ['R0002'] });
  });
});

describe('reviewing someone else’s manuscript from the web', () => {
  const pdfFile = () => new File(['%PDF-1.4 mock manuscript'], 'manuscript.pdf', { type: 'application/pdf' });

  it('always shows the publishers’ warning and the reviewer models', async () => {
    const { user } = renderApp(wsPath('/papers'));
    await user.click(screen.getByRole('button', { name: "Review someone else's manuscript" }));
    const dialog = await screen.findByRole('dialog', { name: "Review someone else's manuscript" });
    const warning = within(dialog).getByTestId('external-warning');
    expect(warning.getAttribute('role')).toBe('note');
    expect(warning.textContent).toContain('Springer Nature');
    expect(within(dialog).getByTestId('external-models').textContent).toContain('this computer');
  });

  it('uploads a PDF as base64 and shows the result items', async () => {
    const { user, backend } = renderApp(wsPath('/papers'));
    await user.click(screen.getByRole('button', { name: "Review someone else's manuscript" }));
    const dialog = await screen.findByRole('dialog', { name: "Review someone else's manuscript" });
    await user.upload(within(dialog).getByLabelText('Upload a PDF from this browser'), pdfFile());
    await user.click(within(dialog).getByRole('button', { name: 'Start review' }));
    const result = await within(dialog).findByTestId('external-result');
    expect(result.textContent).toContain('Review aid');
    expect(result.textContent).toContain('hidden text');
    expect(within(result).getByTestId('item-K1')).toBeTruthy();
    const [req] = requestsTo(backend, 'POST', /\/papers:review-external$/);
    expect(req?.body).toMatchObject({ name: 'manuscript.pdf' });
    expect(typeof (req?.body as { content_base64?: string }).content_base64).toBe('string');
  });

  it('requires the confirmation box for remote primary models', async () => {
    const backend = createMockBackend();
    backend.runs.external.remotePrimary = true;
    const { user } = renderApp(wsPath('/papers'), { backend });
    await user.click(screen.getByRole('button', { name: "Review someone else's manuscript" }));
    const dialog = await screen.findByRole('dialog', { name: "Review someone else's manuscript" });
    await within(dialog).findByTestId('external-confirm');
    await user.upload(within(dialog).getByLabelText('Upload a PDF from this browser'), pdfFile());
    const start = within(dialog).getByRole('button', { name: 'Start review' }) as HTMLButtonElement;
    expect(start.disabled).toBe(true);
    await user.click(within(dialog).getByTestId('external-confirm').querySelector('input')!);
    expect(start.disabled).toBe(false);
    await user.click(start);
    const result = await within(dialog).findByTestId('external-result');
    expect(result.textContent).toContain('Remote models were confirmed for this run.');
  });

  it('shows the confirm box when the server refuses with external_review_remote', async () => {
    const backend = createMockBackend();
    backend.failNext('POST', /\/papers:review-external$/, 409, 'papers.external_review_remote', 'needs local models', { models: 'anthropic:claude-x-1' });
    const { user } = renderApp(wsPath('/papers'), { backend });
    await user.click(screen.getByRole('button', { name: "Review someone else's manuscript" }));
    const dialog = await screen.findByRole('dialog', { name: "Review someone else's manuscript" });
    await user.type(within(dialog).getByLabelText('Or an absolute path on this computer'), '/tmp/manuscript.pdf');
    await user.click(within(dialog).getByRole('button', { name: 'Start review' }));
    const err = await within(dialog).findByTestId('external-remote-error');
    expect(err.textContent).toContain('anthropic:claude-x-1');
    expect(err.querySelector('input[type="checkbox"]')).toBeTruthy();
  });
});

/** Turns the mock's round 1 into a panel round with a merged, a disputed and a set-aside item. */
function panelRound(backend: ReturnType<typeof createMockBackend>) {
  const paper = backend.state.papers[0]!;
  const round = paper.reviews[0]!;
  const raised = (reviewer: number, severity: 'blocker' | 'major' | 'minor', issue: string) => ({
    reviewer, id: `R${reviewer}-1`, severity, issue, required_change: `Change ${reviewer}.`,
  });
  const base = { origin: 'methods' as const, quote: '', quote_found: false, evidence: ['line:1'], required_change: 'Change 1.' };
  round.panel = 2;
  round.reviewers = {
    methods_1: { status: 'ok', model: 'demo:gpt' },
    methods_2: { status: 'failed', model: 'demo:claude' },
    area_chair: { status: 'ok', model: 'demo:qwen', summary: 'The <b>seeds</b> matter most.' },
    citations: { status: 'ok', model: 'demo:claude' },
  };
  round.items = [
    { ...base, id: 'M1', severity: 'blocker', issue: 'Tuned on the test set.', raised: [raised(1, 'blocker', 'Tuned on the test set.')], ac: 'disputed', ac_reason: 'A validation split was used.' },
    { ...base, id: 'M2', severity: 'major', issue: 'One seed only.', raised: [raised(1, 'major', 'One seed only.'), raised(2, 'minor', 'No spread.')], ac: 'kept', agreement: 'Both raise it.' },
  ];
  round.set_aside = [{ ...base, id: 'M3', severity: 'minor', issue: 'Odd title.', raised: [raised(2, 'minor', 'Odd title.')], ac: 'set_aside', ac_reason: 'The title is fine.' }];
  paper.detail.last_review = { ...paper.detail.last_review!, open_blockers: ['M1'], disputed: ['M1'], accepted: [] };
}

describe('paper page: the review panel', () => {
  it('is off by default, says what it costs and is sent only when touched', async () => {
    const { user, backend } = renderApp(wsPath('/papers/W0001'));
    const reviews = await screen.findByRole('region', { name: /Self-check/ });
    const box = within(reviews).getByRole('checkbox', { name: 'Review panel' }) as HTMLInputElement;
    expect(box.checked).toBe(false);
    expect(within(reviews).getByTestId('panel-hint').textContent).toContain('one call per panel model plus one for the area chair');
    await user.click(box);
    await user.click(within(reviews).getByRole('button', { name: 'Start self-check' }));
    await waitFor(() => expect(requestsTo(backend, 'POST', /\/papers\/W0001\/review$/)[0]?.body).toEqual({ rounds: null, revise: true, panel: true }));
  });

  it('follows paper.toml and can be switched off for one job', async () => {
    const backend = createMockBackend();
    backend.state.papers[0]!.detail.toml!.review = { panel: true };
    const { user } = renderApp(wsPath('/papers/W0001'), { backend });
    const reviews = await screen.findByRole('region', { name: /Self-check/ });
    const box = within(reviews).getByRole('checkbox', { name: 'Review panel' }) as HTMLInputElement;
    expect(box.checked).toBe(true);
    await user.click(box);
    await user.click(within(reviews).getByRole('button', { name: 'Start self-check' }));
    await waitFor(() => expect(requestsTo(backend, 'POST', /\/papers\/W0001\/review$/)[0]?.body).toEqual({ rounds: null, revise: true, panel: false }));
  });

  it('shows who raised what, the disputed blocker and what the area chair set aside', async () => {
    const backend = createMockBackend();
    panelRound(backend);
    const { user } = renderApp(wsPath('/papers/W0001'), { backend });
    const reviews = await screen.findByRole('region', { name: /Self-check/ });
    const round = await within(reviews).findByTestId('round-1');
    await user.click(within(round).getByText('Round 1'));
    const m2 = await within(round).findByTestId('item-M2');
    expect(m2.textContent).toContain('Raised by: Methods reviewer 1 (Major), Methods reviewer 2 (Minor)');
    expect(m2.textContent).toContain('Severity Major: the highest any of these reviewers gave counts.');
    expect(m2.textContent).toContain('No spread.');
    expect(m2.textContent).toContain('Area chair: Both raise it.');
    const m1 = within(round).getByTestId('item-M1');
    expect(within(m1).getByText('Disputed')).toBeTruthy();
    expect(m1.textContent).toContain('A validation split was used.');
    const aside = within(round).getByTestId('round-set-aside') as HTMLDetailsElement;
    expect(aside.open).toBe(false);
    expect(aside.textContent).toContain('Why set aside: The title is fine.');
    // model text stays text
    expect(within(round).getByTestId('round-assessment').textContent).toContain('The <b>seeds</b> matter most.');
    expect(round.textContent).toContain('Methods reviewer 2: failed');
    expect(within(within(reviews).getByTestId('review-accept')).getByText('Disputed')).toBeTruthy();
    expect(m1.textContent).not.toContain('not raised again');
  });

  it.each([
    ['en', /Self-check/, 'Round 1', 'From round 1: not revised and not raised again. You decide.'],
    ['zh-CN', /自查/, '第 1 轮', '来自第 1 轮：没有据此修改，也没有被再次提出。由你决定。'],
  ] as const)('says in %s that a blocker was carried over', async (locale, name, title, line) => {
    localStorage.setItem(LOCALE_STORAGE_KEY, locale);
    const backend = createMockBackend();
    panelRound(backend);
    backend.state.papers[0]!.reviews[0]!.items[0]!.carried_from = 1;
    const { user } = renderApp(wsPath('/papers/W0001'), { backend, locale });
    const reviews = await screen.findByRole('region', { name });
    const round = await within(reviews).findByTestId('round-1');
    await user.click(within(round).getByText(title));
    expect((await within(round).findByTestId('item-M1')).textContent).toContain(line);
    expect(within(round).getByTestId('item-M2').textContent).not.toContain(line);
  });

  it('shows the Chinese texts', async () => {
    localStorage.setItem(LOCALE_STORAGE_KEY, 'zh-CN');
    const backend = createMockBackend();
    panelRound(backend);
    const { user } = renderApp(wsPath('/papers/W0001'), { backend, locale: 'zh-CN' });
    const reviews = await screen.findByRole('region', { name: /自查/ });
    expect(within(reviews).getByRole('checkbox', { name: '审稿团' })).toBeTruthy();
    const round = await within(reviews).findByTestId('round-1');
    await user.click(within(round).getByText('第 1 轮'));
    const m1 = await within(round).findByTestId('item-M1');
    expect(within(m1).getByText('有争议')).toBeTruthy();
    expect(within(round).getByTestId('round-set-aside').textContent).toContain('领域主席搁置的意见（1 条）');
  });

  it('keeps the set-aside summary disclosure triangle visible and sets the disputed reason apart in both languages', async () => {
    const backend = createMockBackend();
    panelRound(backend);
    backend.state.papers[0]!.reviews[0]!.items[0]!.ac_reason = 'Already covered in Section 3';
    const { user, unmount } = renderApp(wsPath('/papers/W0001'), { backend, locale: 'en' });
    const reviewsEn = await screen.findByRole('region', { name: /Self-check/ });
    const roundEn = await within(reviewsEn).findByTestId('round-1');
    await user.click(within(roundEn).getByText('Round 1'));
    const asideEn = await within(roundEn).findByTestId('round-set-aside');
    const summaryEn = asideEn.querySelector('summary')!;
    expect(summaryEn.className).not.toMatch(/\blabel\b|\bblock\b/);
    expect(summaryEn.className).toMatch(/\bcursor-pointer\b/);
    const m1En = within(roundEn).getByTestId('item-M1');
    expect(m1En.textContent).toContain('“Already covered in Section 3”');
    expect(m1En.textContent).not.toContain('Already covered in Section 3 It stays open');
    unmount();

    localStorage.setItem(LOCALE_STORAGE_KEY, 'zh-CN');
    backend.state.papers[0]!.reviews[0]!.items[0]!.ac_reason = '第 3 节已说明';
    const zh = renderApp(wsPath('/papers/W0001'), { backend, locale: 'zh-CN' });
    const reviewsZh = await screen.findByRole('region', { name: /自查/ });
    const roundZh = await within(reviewsZh).findByTestId('round-1');
    await zh.user.click(within(roundZh).getByText('第 1 轮'));
    const m1Zh = await within(roundZh).findByTestId('item-M1');
    expect(m1Zh.textContent).toContain('「第 3 节已说明」');
    expect(m1Zh.textContent).not.toContain('第 3 节已说明在你决定之前');
  });
});

describe('paper pages: fresh data on navigation and window focus', () => {
  it('refetches papers, paper detail, and gates on in-app navigation and window focus within staleTime', async () => {
    const backend = createMockBackend();
    const { router } = renderApp(wsPath('/papers/W0001'), { backend });
    await screen.findByRole('heading', { level: 1, name: 'Physics-consistent neural operators for fatigue crack growth' });
    const paper = backend.state.papers[0]!;

    // Navigate to Papers list and back after a hand edit of paper.toml (venue + gates)
    await router.navigate(wsPath('/papers'));
    await screen.findByTestId('paper-row-W0001');
    paper.detail.title = 'Updated title from hand edit';
    paper.detail.venue = 'venue/iclr';
    paper.gates = [...paper.gates, { gate: 'ai_text_prohibited', items: ['method'] }];

    await router.navigate(wsPath('/papers/W0001'));
    await screen.findByRole('heading', { level: 1, name: 'Updated title from hand edit' });
    await waitFor(() => {
      expect(screen.getByTestId('gate-policy').dataset.ok).toBe('false');
    });

    // Navigate back to Papers list within < 15 s -> shows updated title
    await router.navigate(wsPath('/papers'));
    await waitFor(() => {
      expect(screen.getByTestId('paper-row-W0001').textContent).toContain('Updated title from hand edit');
    });

    // Edit again and focus window (visibilitychange in TanStack Query v5) -> refetches on focus
    paper.detail.title = 'Updated title on focus';
    window.dispatchEvent(new Event('visibilitychange'));
    await waitFor(() => {
      expect(screen.getByTestId('paper-row-W0001').textContent).toContain('Updated title on focus');
    });
  });

  it('reloads paper detail, gates, and paper list on a window focus event alone (G4)', async () => {
    const backend = createMockBackend();
    const { router } = renderApp(wsPath('/papers/W0001'), { backend });
    await screen.findByRole('heading', { level: 1, name: 'Physics-consistent neural operators for fatigue crack growth' });
    const paper = backend.state.papers[0]!;

    paper.detail.title = 'Reloaded by focus event';
    paper.gates = [...paper.gates, { gate: 'ai_text_prohibited', items: ['method'] }];
    window.dispatchEvent(new Event('focus'));

    await screen.findByRole('heading', { level: 1, name: 'Reloaded by focus event' });
    await waitFor(() => {
      expect(screen.getByTestId('gate-policy').dataset.ok).toBe('false');
    });

    await router.navigate(wsPath('/papers'));
    await screen.findByTestId('paper-row-W0001');
    paper.detail.title = 'List reloaded by focus event';
    window.dispatchEvent(new Event('focus'));
    await waitFor(() => {
      expect(screen.getByTestId('paper-row-W0001').textContent).toContain('List reloaded by focus event');
    });
  });

  it('keeps the outline editor, typed text, and paper list when background refetch fails on visibilitychange and focus (G3)', async () => {
    const backend = createMockBackend();
    let failPaper = false;
    let failedHits = 0;
    const origFetch = backend.fetch;
    backend.fetch = async (input, init) => {
      const method = (init.method ?? 'GET').toUpperCase();
      if (failPaper && method === 'GET' && /\/papers(?:\/W0002(?:\/gates)?)?(?:\?|$)/.test(input)) {
        failedHits += 1;
        return new Response(JSON.stringify({ error: { code: 'internal', message: 'server restarting' } }), {
          status: 500,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      return origFetch(input, init);
    };

    const { user, router } = renderApp(wsPath('/papers/W0002'), { backend });
    await screen.findByRole('heading', { level: 1, name: 'Graph surrogates for topology optimisation' });

    const outline = await screen.findByRole('region', { name: 'Outline' });
    await user.click(within(outline).getByRole('button', { name: 'Edit the text' }));
    const editor = (await within(outline).findByRole('textbox')) as HTMLTextAreaElement;
    await user.type(editor, '\nUnsaved draft line');
    expect(editor.value).toContain('Unsaved draft line');

    failPaper = true;
    window.dispatchEvent(new Event('visibilitychange'));
    window.dispatchEvent(new Event('focus'));
    await waitFor(() => expect(failedHits).toBeGreaterThanOrEqual(2));

    // Editor and typed text are still mounted and untouched (and checklist stays visible)
    const stillOutline = screen.getByRole('region', { name: 'Outline' });
    const stillEditor = within(stillOutline).getByRole('textbox') as HTMLTextAreaElement;
    expect(stillEditor.value).toContain('Unsaved draft line');
    expect(screen.getByTestId('gate-authors')).toBeTruthy();

    // Also verify PapersPage keeps its rows when a background refetch fails
    failPaper = false;
    await router.navigate(wsPath('/papers'));
    await screen.findByTestId('paper-row-W0001');
    failedHits = 0;
    failPaper = true;
    window.dispatchEvent(new Event('visibilitychange'));
    window.dispatchEvent(new Event('focus'));
    await waitFor(() => expect(failedHits).toBeGreaterThanOrEqual(1));
    expect(screen.getByTestId('paper-row-W0001')).toBeTruthy();
  });

  it('replaces passed checklist rows on 422 and toml_error, keeps rows with notice on 500 (A)', async () => {
    const backend = createMockBackend();
    const paper = backend.state.papers[0]!;
    paper.gates = [];
    if (!paper.detail.actions.includes('mark_submittable')) {
      paper.detail.actions = [...paper.detail.actions, 'mark_submittable'];
    }

    let gatesMode: 'ok' | '422' | '500' = 'ok';
    const origFetch = backend.fetch;
    backend.fetch = async (input, init) => {
      const method = (init.method ?? 'GET').toUpperCase();
      if (method === 'GET' && /\/papers\/W0001\/gates(?:\?|$)/.test(input)) {
        if (gatesMode === '422') {
          return new Response(
            JSON.stringify({
              error: { code: 'papers.config_invalid', message: 'paper.toml invalid', details: { path: 'paper.toml' } },
            }),
            { status: 422, headers: { 'Content-Type': 'application/json' } },
          );
        }
        if (gatesMode === '500') {
          return new Response(
            JSON.stringify({ error: { code: 'internal', message: 'server error' } }),
            { status: 500, headers: { 'Content-Type': 'application/json' } },
          );
        }
      }
      return origFetch(input, init);
    };

    renderApp(wsPath('/papers/W0001'), { backend });
    const section = await screen.findByRole('region', { name: 'Ready to submit?' });
    await waitFor(() => expect(within(section).getByTestId('gate-authors').dataset.ok).toBe('true'));
    const markBtn = within(section).getByRole('button', { name: 'Mark ready to submit' }) as HTMLButtonElement;
    expect(markBtn.disabled).toBe(false);

    // 1) Gates request answers 422 -> no passed rows, ErrorState shown, button disabled
    gatesMode = '422';
    window.dispatchEvent(new Event('focus'));
    await within(section).findByRole('alert');
    expect(within(section).queryByTestId('gate-authors')).toBeNull();
    expect(markBtn.disabled).toBe(true);

    // Recover to all-passed
    gatesMode = 'ok';
    window.dispatchEvent(new Event('focus'));
    await waitFor(() => expect(within(section).getByTestId('gate-authors').dataset.ok).toBe('true'));
    expect(markBtn.disabled).toBe(false);

    // 2) paper.toml_error appears on reload -> "not checked" text, no cached passed rows, button disabled
    paper.detail.toml_error = { code: 'papers.config_invalid', message: 'bad toml', details: { path: 'paper.toml' } };
    window.dispatchEvent(new Event('focus'));
    await within(section).findByTestId('gates-unavailable');
    expect(within(section).queryByTestId('gate-authors')).toBeNull();
    expect(markBtn.disabled).toBe(true);

    // Recover paper.toml_error -> all-passed again
    paper.detail.toml_error = undefined;
    window.dispatchEvent(new Event('focus'));
    await waitFor(() => expect(within(section).getByTestId('gate-authors').dataset.ok).toBe('true'));

    // 3) Passing 500 error -> rows stay visible with a warning status notice and retry button
    gatesMode = '500';
    window.dispatchEvent(new Event('focus'));
    const notice = await within(section).findByTestId('not-current-notice');
    expect(notice.getAttribute('role')).toBe('status');
    expect(within(section).getByTestId('gate-authors').dataset.ok).toBe('true');
    expect(within(notice).getByRole('button', { name: 'Try again' })).toBeTruthy();

    // 4) Refused / not-checked gates are not passed to ReviewsPanel as current (review_outdated hidden)
    gatesMode = 'ok';
    paper.gates = [{ gate: 'review_outdated' }];
    if (paper.detail.last_review) {
      paper.detail.last_review = { ...paper.detail.last_review, open_blockers: [], accepted: [] };
    }
    window.dispatchEvent(new Event('focus'));
    const reviews = await screen.findByRole('region', { name: /Pre-submission self-check/i });
    await within(reviews).findByTestId('review-accept');

    gatesMode = '422';
    window.dispatchEvent(new Event('focus'));
    await waitFor(() => expect(within(reviews).queryByTestId('review-accept')).toBeNull());

    gatesMode = 'ok';
    window.dispatchEvent(new Event('focus'));
    await within(reviews).findByTestId('review-accept');

    paper.detail.toml_error = { code: 'papers.config_invalid', message: 'bad toml', details: { path: 'paper.toml' } };
    window.dispatchEvent(new Event('focus'));
    await waitFor(() => expect(within(reviews).queryByTestId('review-accept')).toBeNull());
  });

  it('replaces paper detail page with ErrorState when paper reload returns 404 (E)', async () => {
    const backend = createMockBackend();
    let missing = false;
    const origFetch = backend.fetch;
    backend.fetch = async (input, init) => {
      const method = (init.method ?? 'GET').toUpperCase();
      if (missing && method === 'GET' && /\/papers\/W0001(?:\?|$)/.test(input)) {
        return new Response(
          JSON.stringify({ error: { code: 'papers.not_found', message: 'not found', details: { paper: 'W0001' } } }),
          { status: 404, headers: { 'Content-Type': 'application/json' } },
        );
      }
      return origFetch(input, init);
    };

    renderApp(wsPath('/papers/W0001'), { backend });
    await screen.findByRole('heading', { level: 1, name: 'Physics-consistent neural operators for fatigue crack growth' });

    missing = true;
    window.dispatchEvent(new Event('focus'));

    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('W0001');
    expect(screen.queryByRole('heading', { level: 1 })).toBeNull();
  });

  it('PapersPage keeps old list with notice on 500 and replaces it with ErrorState on 4xx (A/E)', async () => {
    const backend = createMockBackend();
    let mode: 'ok' | '500' | '404' = 'ok';
    const origFetch = backend.fetch;
    backend.fetch = async (input, init) => {
      const method = (init.method ?? 'GET').toUpperCase();
      if (method === 'GET' && /\/papers(?:\?|$)/.test(input)) {
        if (mode === '500') {
          return new Response(JSON.stringify({ error: { code: 'internal', message: 'server error' } }), {
            status: 500,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        if (mode === '404') {
          return new Response(
            JSON.stringify({ error: { code: 'workspace.not_found', message: 'workspace missing', details: {} } }),
            { status: 404, headers: { 'Content-Type': 'application/json' } },
          );
        }
      }
      return origFetch(input, init);
    };

    renderApp(wsPath('/papers'), { backend });
    await screen.findByTestId('paper-row-W0001');

    // 500 -> old list stays + notice with retry
    mode = '500';
    window.dispatchEvent(new Event('focus'));
    const notice = await screen.findByTestId('not-current-notice');
    expect(notice.getAttribute('role')).toBe('status');
    expect(screen.getByTestId('paper-row-W0001')).toBeTruthy();
    expect(within(notice).getByRole('button', { name: 'Try again' })).toBeTruthy();

    // 404 -> old list replaced by ErrorState
    mode = '404';
    window.dispatchEvent(new Event('focus'));
    await screen.findByRole('alert');
    expect(screen.queryByTestId('paper-row-W0001')).toBeNull();
  });
});
