import { screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import type { AddPaperTemplateRequest, PaperTemplateSample } from '@orange/sdk';
import { LOCALE_STORAGE_KEY } from '../i18n/I18nProvider';
import { readTemplateFolder, readTemplateZip } from '../lib/templateFiles';
import { createMockBackend } from '../mocks/backend';
import { renderApp, requestsTo, wsPath } from '../test/renderApp';

afterEach(() => localStorage.removeItem(LOCALE_STORAGE_KEY));

/** A file of a chosen folder, as the browser gives it. */
function inFolder(path: string, text = '', size?: number): File {
  const file = new File([text], path.split('/').pop()!);
  Object.defineProperty(file, 'webkitRelativePath', { value: path });
  if (size) Object.defineProperty(file, 'size', { value: size });
  return file;
}
const zip = (name = 'conf.zip') => new File(['PK'], name);
const MIB = 1024 * 1024;

describe('the files of an official template', () => {
  it.each([
    ['style.docx', 'word'],
    ['Style.DOTX', 'word'],
    ['style.doc', 'word_old'],
    ['style.caj', 'caj'],
    ['style.tar.gz', 'archive'],
    ['style.rar', 'archive'],
    ['style.txt', 'other'],
  ])('%s is named as what it is', async (name, kind) => {
    expect(await readTemplateZip(new File(['x'], name))).toEqual({ code: 'template_file_type', values: { file: name, kind } });
  });

  it('refuses a zip over 10 MB and a folder with too much before anything is sent', async () => {
    const big = zip();
    Object.defineProperty(big, 'size', { value: 10 * MIB + 1 });
    expect(await readTemplateZip(big)).toMatchObject({ code: 'template_too_large', values: { kind: 'size', limit: 10 } });
    expect(await readTemplateFolder([inFolder('kit/a.cls', '', 6 * MIB), inFolder('kit/b.cls', '', 5 * MIB)])).toMatchObject({ code: 'template_too_large' });
    const many = Array.from({ length: 2001 }, (_, n) => inFolder(`kit/${n}.txt`));
    expect(await readTemplateFolder(many)).toMatchObject({ values: { kind: 'members', limit: 2000 } });
  });

  it('sends the TeX files of a folder and the pictures they name, and only names the rest', async () => {
    const source = await readTemplateFolder([
      inFolder('kit/paper/sample.tex', '\\includegraphics{img/logo}'),
      inFolder('kit/conf.cls', 'class'),
      inFolder('kit/paper/img/logo.pdf', 'pdf'),
      inFolder('kit/paper/img/holiday.jpg', 'jpg'),
      inFolder('kit/conf.dtx', 'dtx'),
      inFolder('kit/.git/config', 'x'),
      inFolder('kit/__MACOSX/conf.cls', 'x'),
    ]);
    expect(source).toEqual({
      name: 'kit',
      files: [
        { path: 'paper/sample.tex', content_base64: btoa('\\includegraphics{img/logo}') },
        { path: 'conf.cls', content_base64: btoa('class') },
        { path: 'paper/img/logo.pdf', content_base64: btoa('pdf') },
        { path: 'conf.dtx', content_base64: null },
      ],
    });
  });
});

const SAMPLES: PaperTemplateSample[] = [
  { file: 'conf/review.tex', class: 'conf', options: 'review', bibliography: 'plain', anonymous: true, usable: true, proposed: true, reason: '' },
  { file: 'conf/journal.tex', class: 'conf', options: '', bibliography: '', anonymous: false, usable: true, proposed: false, reason: '' },
  { file: 'conf/lua.tex', class: 'conf', options: '', bibliography: '', anonymous: false, usable: false, proposed: false, reason: 'lualatex' },
];

/** The paper page with a venue and the general template, as after its first build. */
function withVenue(backend = createMockBackend()) {
  const detail = backend.state.papers[0]!.detail;
  detail.venue = 'neurips';
  detail.format = { ...detail.format!, verdict: 'general_template', venue: { id: 'neurips', name: 'NeurIPS' }, limit: 9 };
  return backend;
}

describe('adding an official template', () => {
  it('from the paper: asks for the sample, shows the report, uses it and builds', async () => {
    const backend = withVenue();
    backend.state.templateSamples = SAMPLES;
    const { user } = renderApp(wsPath('/papers/W0001'), { backend });
    await user.click(await screen.findByRole('button', { name: 'Add the official template of NeurIPS…' }));
    let dialog = await screen.findByRole('dialog', { name: 'Add an official template' });
    const submit = () => within(dialog).getByRole<HTMLButtonElement>('button', { name: 'Add and try it' });
    expect(submit().disabled).toBe(true);
    await waitFor(() => expect(within(dialog).getByLabelText<HTMLSelectElement>('For which venue? (optional)').value).toBe('neurips'));
    expect(dialog.textContent).toContain('The files belong to their publisher.');
    await user.upload(within(dialog).getByLabelText('The publisher\'s .zip file (up to 10 MB)'), zip());
    await waitFor(() => expect(submit().disabled).toBe(false));
    await user.type(within(dialog).getByLabelText('Name (optional)'), 'Conf 2027');
    await user.click(submit());
    // several samples: one is proposed, the one that cannot be built is folded away with the reason
    const first = await within(dialog).findByRole<HTMLInputElement>('radio', { name: /conf\/review\.tex/ });
    expect(first.checked).toBe(true);
    expect(within(dialog).getAllByRole('radio')).toHaveLength(2);
    expect(dialog.textContent).toContain('conf[review] · Reference style: plain · without author names');
    expect(dialog.textContent).toContain('conf/lua.tex: Orange cannot build it: lualatex');
    await user.click(within(dialog).getByRole('radio', { name: /conf\/journal\.tex/ }));
    await user.click(submit());
    const report = await screen.findByTestId('template-report');
    expect(report.textContent).toContain('The sample builds: 3 pages, two columns.');
    expect(report.textContent).toContain('In the sample PDF: title, abstract.');
    expect(report.textContent).toContain('Not found in the sample PDF: keywords.');
    expect(report.textContent).toContain("The publisher's sample has no keywords: those of the paper are not printed.");
    expect(report.textContent).toContain('Installation files, not run: style.ins, style.dtx');
    expect(within(report).getByRole('link', { name: 'Open the sample PDF' }).getAttribute('href')).toMatch(/\/papers:templates\/conf-2027\/sample$/);
    const sent = requestsTo(backend, 'POST', /papers:templates$/).map((r) => r.body as AddPaperTemplateRequest);
    expect(sent[1]).toEqual({ name: 'conf.zip', content_base64: btoa('PK'), venue: 'neurips', title: 'Conf 2027', sample: 'conf/journal.tex' });
    dialog = screen.getByRole('dialog', { name: 'Conf 2027' });
    await user.click(within(dialog).getByRole('button', { name: 'Use it for W0001 and build' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(requestsTo(backend, 'PUT', /W0001\/format$/)[0]?.body).toEqual({ template: 'conf-2027', toml_sha256: 'c'.repeat(64) });
    expect(requestsTo(backend, 'POST', /W0001\/build$/)).toHaveLength(1);
  });

  it('between samples of one kind none is chosen for the user', async () => {
    const backend = createMockBackend();
    backend.state.templateSamples = ['num', 'harv'].map((x) => ({ ...SAMPLES[0]!, file: `${x}.tex`, bibliography: x, proposed: false }));
    const { user } = renderApp(wsPath('/papers'), { backend });
    await user.click(await screen.findByRole('button', { name: 'Paper templates…' }));
    await user.click(await screen.findByRole('button', { name: 'Add an official template…' }));
    await user.upload(screen.getByLabelText('The publisher\'s .zip file (up to 10 MB)'), zip());
    const submit = await screen.findByRole<HTMLButtonElement>('button', { name: 'Add and try it' });
    await user.click(submit);
    const radios = await screen.findAllByRole<HTMLInputElement>('radio');
    expect(radios.map((x) => x.checked)).toEqual([false, false]);
    await waitFor(() => expect(submit.getAttribute('aria-busy')).toBe('false'));
    expect(submit.disabled).toBe(true);
    await user.click(radios[1]!);
    expect(submit.disabled).toBe(false);
    await user.click(submit);
    await screen.findByTestId('template-report');
    expect((requestsTo(backend, 'POST', /papers:templates$/)[1]?.body as AddPaperTemplateRequest).sample).toBe('harv.tex');
  });

  it.each(['general_template', 'template_missing'] as const)('a paper without a venue offers it too (%s)', async (verdict) => {
    const backend = createMockBackend();
    const detail = backend.state.papers[0]!.detail;
    detail.format = { ...detail.format!, verdict, venue: null, limit: 8, own_limit: true };
    const { user } = renderApp(wsPath('/papers/W0001'), { backend });
    const box = await screen.findByTestId('paper-format');
    await user.click(within(box).getByRole('button', { name: 'Add an official template…' }));
    const dialog = await screen.findByRole('dialog', { name: 'Add an official template' });
    await user.upload(within(dialog).getByLabelText('The publisher\'s .zip file (up to 10 MB)'), zip());
    await user.click(within(dialog).getByRole('button', { name: 'Add and try it' }));
    await screen.findByRole('button', { name: 'Use it for W0001 and build' });
  });

  it('a sample that does not build: names error, place and file, cannot be used, and is tried again', async () => {
    const backend = withVenue();
    const good = backend.state.templateReport;
    backend.state.templateReport = {
      ...good,
      pdf: false,
      trial: { ok: false, errors: [{ severity: 'error', stage: 'compile', code: 'error', file: 'main.tex', line: 12, message: 'Undefined control sequence', text: '\\keywords{a}' }] },
    };
    const { user } = renderApp(wsPath('/papers/W0001'), { backend });
    await user.click(await screen.findByRole('button', { name: 'Add the official template of NeurIPS…' }));
    await user.upload(screen.getByLabelText('The publisher\'s .zip file (up to 10 MB)'), zip());
    await user.click(await screen.findByRole('button', { name: 'Add and try it' }));
    const report = await screen.findByTestId('template-report');
    expect(report.textContent).toContain('The sample does not build yet');
    expect(report.textContent).toContain('main.tex:12: Undefined control sequence\\keywords{a}');
    expect(report.textContent).toContain('You can correct /home/ada/.orange/templates/neurips-2027/main.tex and try again.');
    expect(within(report).queryByRole('link')).toBeNull();
    expect(screen.queryByRole('button', { name: /^Use it for/ })).toBeNull();
    backend.state.templateReport = good;
    await user.click(within(report).getByRole('button', { name: 'Try again' }));
    await screen.findByRole('button', { name: 'Use it for W0001 and build' });
    expect(screen.getByTestId('template-report').textContent).toContain('The sample builds');
  });

  it('a class that needs more than Orange runs: no advice to repair', async () => {
    const backend = withVenue();
    backend.state.templateReport = { ...backend.state.templateReport, supported: false, trial: { ok: false, errors: [] } };
    const { user } = renderApp(wsPath('/papers/W0001'), { backend });
    await user.click(await screen.findByRole('button', { name: 'Add the official template of NeurIPS…' }));
    await user.upload(screen.getByLabelText('The publisher\'s .zip file (up to 10 MB)'), zip());
    await user.click(await screen.findByRole('button', { name: 'Add and try it' }));
    const report = await screen.findByTestId('template-report');
    expect(report.textContent).toContain('repairing main.tex will not help');
    expect(within(report).queryByRole('button', { name: 'Copy the path' })).toBeNull();
  });

  it('names a Word template before anything is sent, also in Chinese', async () => {
    localStorage.setItem(LOCALE_STORAGE_KEY, 'zh-CN');
    const backend = createMockBackend();
    const { user } = renderApp(wsPath('/papers'), { backend, locale: 'zh-CN' });
    await user.click(await screen.findByRole('button', { name: '论文模板…' }));
    await user.click(await screen.findByRole('button', { name: '添加官方模板…' }));
    await user.upload(screen.getByLabelText('出版方的 .zip 文件（不超过 10 MB）'), new File(['x'], '模板.docx'));
    expect((await screen.findByRole('alert')).textContent).toContain('模板.docx');
    expect(screen.getByRole<HTMLButtonElement>('button', { name: '添加并试编译' }).disabled).toBe(true);
    expect(requestsTo(backend, 'POST', /papers:templates/)).toEqual([]);
  });

  it('asks before it replaces a template of the same name', async () => {
    const backend = createMockBackend();
    const { user } = renderApp(wsPath('/papers'), { backend });
    await user.click(await screen.findByRole('button', { name: 'Paper templates…' }));
    await user.click(await screen.findByRole('button', { name: 'Add an official template…' }));
    await user.upload(screen.getByLabelText('Or the unpacked folder'), inFolder('NeurIPS 2027/a.tex', 'x'));
    await user.click(await screen.findByRole('button', { name: 'Add and try it' }));
    expect((await screen.findByRole('alert')).textContent).toContain('There is already a template “NeurIPS 2027”');
    await user.click(screen.getByRole('button', { name: 'Replace “NeurIPS 2027”' }));
    await screen.findByTestId('template-report');
    expect((requestsTo(backend, 'POST', /papers:templates$/)[1]?.body as AddPaperTemplateRequest).replace).toBe(true);
    expect(screen.queryByRole('button', { name: /^Use it for/ })).toBeNull(); // not opened from a paper
  });
});

describe('the list of templates', () => {
  it('shows what there is and its report, and deletes only after a question', async () => {
    const backend = createMockBackend();
    backend.state.templates[1]!.hides_user_template = true;
    backend.state.papers[0]!.detail.template = 'neurips-2027';
    const report = backend.state.templateReport;
    backend.state.templateReport = { ...report, notes: [...report.notes, { code: 'switches', items: ['4: %\\conffinal'], main: report.main }] };
    const { user } = renderApp(wsPath('/papers'), { backend });
    await user.click(await screen.findByRole('button', { name: 'Paper templates…' }));
    const own = await screen.findByTestId('template-neurips-2027');
    expect(own.textContent).toContain('The sample builds');
    expect(own.textContent).toContain('Official template of NeurIPS');
    const general = screen.getByTestId('template-article-zh-cn');
    expect(general.textContent).toContain('used instead of yours with the same id');
    expect(within(general).queryByRole('button')).toBeNull(); // Orange's own: nothing to show or delete
    await user.click(within(own).getByRole('button', { name: 'Details of NeurIPS 2027' }));
    expect((await within(own).findByTestId('template-report')).textContent).toContain('3 pages, two columns');
    // where the template decides between the versions: the file is named, and its path can be copied
    expect(within(own).getByTestId('template-report').textContent).toContain('and the final one, in /home/ada/.orange/templates/neurips-2027/main.tex: 4: %\\conffinal');
    expect(within(own).getByRole('button', { name: 'Copy the path' })).toBeTruthy();
    await user.click(within(own).getByRole('button', { name: 'Delete NeurIPS 2027' }));
    expect(own.textContent).toContain('Delete the template NeurIPS 2027? Used by W0001. Papers of other projects may use it too.');
    expect(requestsTo(backend, 'DELETE', /papers:templates/)).toEqual([]);
    await user.click(within(own).getByRole('button', { name: 'Delete' }));
    await screen.findByText('These papers used it and need another template now: W0001');
    await waitFor(() => expect(screen.queryByTestId('template-neurips-2027')).toBeNull());
  });
});

describe('templates of a paper', () => {
  it('a new paper names the automatic choice and can take another one', async () => {
    const backend = createMockBackend();
    backend.state.templates.push({ ...backend.state.templates[2]!, id: 'broken', name: 'Broken', venues: [], state: 'failed' });
    const { user } = renderApp(wsPath('/papers'), { backend });
    await user.click(await screen.findByRole('button', { name: 'New paper' }));
    const dialog = await screen.findByRole('dialog', { name: 'Start a paper' });
    const select = within(dialog).getByLabelText<HTMLSelectElement>('Template');
    await waitFor(() => expect(select.options[0]!.textContent).toBe('Automatic: General article'));
    await user.selectOptions(within(dialog).getByLabelText('Target venue'), 'neurips');
    await waitFor(() => expect(select.options[0]!.textContent).toBe('Automatic: NeurIPS 2027'));
    expect([...select.options].map((o) => o.value)).toEqual(['', 'neurips-2027', 'article-en', 'my-conf']); // not Chinese, not the broken one
    await user.selectOptions(select, 'my-conf');
    await user.type(within(dialog).getByLabelText('Title'), 'A title');
    await user.click(within(dialog).getByRole('button', { name: 'Create paper' }));
    await waitFor(() => expect(requestsTo(backend, 'POST', /\/papers$/)[0]?.body).toMatchObject({ venue: 'neurips', template: 'my-conf' }));
  });

  it('a short title is set from the finding, and only it is sent', async () => {
    const backend = withVenue();
    const detail = backend.state.papers[0]!.detail;
    detail.template = 'neurips-2027';
    detail.format = {
      ...detail.format!,
      verdict: 'within',
      issues: [{ code: 'title_suppressed', kind: 'page', page: 2 }],
      open_places: [{ code: 'english_title_abstract', items: ['\\englishtitle'] }],
    };
    const { user } = renderApp(wsPath('/papers/W0001'), { backend });
    const box = await screen.findByTestId('paper-format');
    expect(box.textContent).toContain('This template also prints an English title, abstract or keywords (\\englishtitle).');
    expect(box.textContent).toContain('The page head prints “Title Suppressed Due to Excessive Length”');
    expect(within(box).queryByRole('button', { name: /^Add the official template/ })).toBeNull();
    await user.click(within(box).getByRole('button', { name: 'Short title…' }));
    const dialog = await screen.findByRole('dialog');
    await user.type(within(dialog).getByLabelText('Short title for the page head (optional)'), ' Operators ');
    await user.click(within(dialog).getByRole('button', { name: 'Save' }));
    await screen.findByText('Saved. Build again to check the format.');
    expect(requestsTo(backend, 'PUT', /format$/)[0]?.body).toEqual({ short_title: 'Operators', toml_sha256: 'c'.repeat(64) });
  });

  it('a template whose sample does not build cannot be chosen, and one without a place for a short title says so', async () => {
    const backend = createMockBackend();
    backend.state.templates.find((x) => x.id === 'neurips-2027')!.state = 'changed';
    const { user } = renderApp(wsPath('/papers/W0001'), { backend });
    await user.click(await screen.findByRole('button', { name: 'Set a limit for this paper…' }));
    const dialog = await screen.findByRole('dialog');
    const option = await within(dialog).findByRole<HTMLOptionElement>('option', { name: 'NeurIPS 2027 (Not tried since the last change)' });
    expect(option.disabled).toBe(true);
    expect(dialog.textContent).toContain('This template has no place for a short title');
  });

  it('a template that was changed is tried again from the box of the paper', async () => {
    const backend = withVenue();
    const detail = backend.state.papers[0]!.detail;
    backend.state.templates.find((x) => x.id === 'neurips-2027')!.state = 'changed';
    detail.template = 'neurips-2027';
    const open = [{ code: 'ccs_concepts', items: [] }];
    detail.format = { ...detail.format!, verdict: 'template_not_ready', state: 'failed', problem: { reason: 'changed' }, template: 'neurips-2027', template_name: 'NeurIPS 2027', template_layer: 'user', open_places: open };
    const { user } = renderApp(wsPath('/papers/W0001'), { backend });
    const report = await within(await screen.findByTestId('paper-format')).findByTestId('template-report');
    expect(report.textContent).toContain('Not tried since the last change');
    detail.format = { ...detail.format!, verdict: 'within', state: 'passed', problem: undefined };
    await user.click(within(report).getByRole('button', { name: 'Try again' }));
    await waitFor(() => expect(screen.queryByTestId('template-report')).toBeNull());
    expect(requestsTo(backend, 'POST', /papers:templates\/neurips-2027\/trial$/)).toHaveLength(1);
  });

  it('a venue that is not in the list: the way to a profile, in a new tab, and the list is read again', async () => {
    const backend = createMockBackend();
    const { user } = renderApp(wsPath('/papers/W0001'), { backend });
    await user.click(await screen.findByRole('button', { name: 'Set a limit for this paper…' }));
    const link = within(await screen.findByRole('dialog')).getByRole('link', { name: 'Manage profiles' });
    expect([link.getAttribute('href'), link.getAttribute('target')]).toEqual([wsPath('/venues'), '_blank']);
    const read = () => requestsTo(backend, 'GET', /\/venues$/).length;
    const before = read();
    window.dispatchEvent(new Event('focus'));
    expect(read()).toBe(before);
    link.addEventListener('click', (e) => e.preventDefault()); // jsdom opens no tab
    await user.click(link);
    window.dispatchEvent(new Event('focus'));
    await waitFor(() => expect(read()).toBe(before + 1));
  });

  it('the checklist names a template that is not ready', async () => {
    const backend = withVenue();
    const paper = backend.state.papers[0]!;
    paper.gates = [{ gate: 'template_not_ready', items: ['my-conf'], problem: { reason: 'failed' } }];
    renderApp(wsPath('/papers/W0001'), { backend });
    await waitFor(() => expect(screen.getByTestId('gate-format').textContent).toContain('the template my-conf is not ready: its sample does not build yet'));
  });
});
