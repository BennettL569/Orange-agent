import { screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { LOCALE_STORAGE_KEY } from '../i18n/I18nProvider';
import { createMockBackend } from '../mocks/backend';
import { entry } from '../mocks/referenceFixtures';
import { renderApp, requestsTo, wsPath } from '../test/renderApp';

afterEach(() => localStorage.removeItem(LOCALE_STORAGE_KEY));

const library = () => screen.findByRole('region', { name: 'Library' });

const SAMPLE_RIS = [
  'TY  - JOUR',
  'TI  - Constructed sample one',
  'AU  - Ada Example, et al.',
  'T2  - Constructed Journal',
  'PY  - 2024',
  'VL  - 12',
  'IS  - 3',
  'SP  - 10',
  'EP  - 20',
  'DO  - 10.5555/web-01',
  'N1  - secret note',
  'L1  - file:///private.pdf',
  'ER  -',
  '',
  'TY  - JOUR',
  'TI  - Constructed sample unknown',
  'AU  - Ada Example',
  'PY  - 2023',
  'DO  - 10.9999/not-found',
  'ER  -',
  '',
  'TY  - JOUR',
  'TI  - Duplicate of PINN',
  'DO  - 10.1016/j.jcp.2018.10.045',
  'ER  -',
  '',
  'TY  - JOUR',
  'AU  - Ada Example',
  'PY  - 2022',
  'ER  -',
].join('\n');

function makeFile(content: string, name = 'sample.ris'): File {
  return new File([content], name, { type: 'text/plain' });
}

describe('importing reference lists and verifying entries', () => {
  it('previews, selects, imports, verifies in batches and links to version history', async () => {
    const { user, backend } = renderApp(wsPath('/references'));
    const lib = await library();
    await user.click(within(lib).getByRole('button', { name: 'Import a file…' }));

    const dialog = await screen.findByRole('dialog', { name: 'Import a reference list' });
    expect(dialog.textContent).toContain('stays on this computer');

    const input = within(dialog).getByLabelText('Exported reference file') as HTMLInputElement;
    expect(input.accept).toBe('.ris,.enw,.xml,.net,.txt,.bib,.bibtex');

    await user.upload(input, makeFile(SAMPLE_RIS));

    const preview = await within(dialog).findByTestId('import-preview');
    expect(within(preview).getByTestId('import-preview-counts').textContent).toContain('4 entries: 2 new, 1 duplicate, 1 not readable');
    expect(preview.textContent).toContain('1 note, 1 attachment');

    // Duplicate & invalid checkboxes are disabled; duplicate shows matching citekey
    const dupRow = within(preview).getByTestId('import-item-3');
    expect((within(dupRow).getByRole('checkbox') as HTMLInputElement).disabled).toBe(true);
    expect(dupRow.textContent).toContain('raissi2019physics');

    const invRow = within(preview).getByTestId('import-item-4');
    expect((within(invRow).getByRole('checkbox') as HTMLInputElement).disabled).toBe(true);
    expect(invRow.textContent).toContain('Missing title.');

    // Select none -> submit disabled; select all -> 2 selected
    await user.click(within(preview).getByRole('button', { name: 'Select none' }));
    expect((within(dialog).getByRole('button', { name: 'Import works' }) as HTMLButtonElement).disabled).toBe(true);
    await user.click(within(preview).getByRole('button', { name: 'Select all' }));
    expect(within(preview).getByTestId('import-selected-count').textContent).toBe('2 of 2 selected');

    // Import the 2 selected works
    await user.click(within(dialog).getByRole('button', { name: 'Import 2 works' }));
    const result = await within(dialog).findByTestId('import-result');
    expect(result.textContent).toContain('Added 2, already in library 0, not readable 0.');
    expect(result.textContent).toContain('These works are not verified and cannot be cited yet.');
    expect(within(result).getByRole('link', { name: 'Version history' }).getAttribute('href')).toContain('/history');

    // Verify the imported works right inside the dialog
    const verifyBox = within(result).getByTestId('verify-references');
    expect(verifyBox.textContent).toContain('title keywords');
    await user.click(within(verifyBox).getByRole('button', { name: 'Verify 2 works' }));

    const verifyResults = await within(verifyBox).findByTestId('verify-results');
    expect(verifyResults.textContent).toContain('Verified 1, not verified 1, not checked 0 (out of 2).');
    expect(verifyResults.textContent).toContain('not found');

    expect(requestsTo(backend, 'POST', /\/references:import-preview$/)).toHaveLength(1);
    expect(requestsTo(backend, 'POST', /\/references:import$/)).toHaveLength(1);
    expect(requestsTo(backend, 'POST', /\/references:verify$/)).toHaveLength(1);
  });

  it('uses one word for verification in zh-CN and ends the history sentence with a Chinese full stop', async () => {
    localStorage.setItem(LOCALE_STORAGE_KEY, 'zh-CN');
    const { user } = renderApp(wsPath('/references'), { locale: 'zh-CN' });
    await user.click(await screen.findByRole('button', { name: '导入文件…' }));
    const dialog = await screen.findByRole('dialog', { name: '导入参考文献列表' });
    await user.upload(within(dialog).getByLabelText('导出的参考文献文件') as HTMLInputElement, makeFile(SAMPLE_RIS));
    await user.click(await within(dialog).findByRole('button', { name: '导入 2 篇文献' }));
    const result = await within(dialog).findByTestId('import-result');
    expect(result.textContent).toContain('版本历史。');

    await user.click(within(result).getByRole('button', { name: '核验这 2 篇文献' }));
    const verifyResults = await within(result).findByTestId('verify-results');
    expect(within(verifyResults).getByText('未通过核验')).toBeTruthy();
    expect(verifyResults.textContent).not.toContain('未通过验证');
  });

  it('checks size in the browser, ignores stale preview responses and handles errors', async () => {
    const backend = createMockBackend();
    let resolveFirst!: (resp: Response) => void;
    const origFetch = backend.fetch;
    let previewCalls = 0;
    backend.fetch = (input, init) => {
      const url = String(input);
      if (url.endsWith('/references:import-preview')) {
        previewCalls += 1;
        if (previewCalls === 1) {
          return new Promise<Response>((resolve) => {
            resolveFirst = resolve;
          });
        }
      }
      return origFetch(input, init);
    };

    const { user } = renderApp(wsPath('/references'), { backend });
    const lib = await library();
    await user.click(within(lib).getByRole('button', { name: 'Import a file…' }));
    const dialog = await screen.findByRole('dialog', { name: 'Import a reference list' });
    const input = within(dialog).getByLabelText('Exported reference file') as HTMLInputElement;

    // Oversized file rejected in browser without hitting server
    const big = new File(['x'], 'big.ris', { type: 'text/plain' });
    Object.defineProperty(big, 'size', { value: 11 * 1024 * 1024 });
    await user.upload(input, big);
    expect((await within(dialog).findByTestId('import-file-error')).textContent).toContain('10 MB');
    expect(previewCalls).toBe(0);

    // Start preview for file A (held pending), then pick file B immediately
    const fileA = makeFile('TY  - JOUR\nTI  - Constructed sample FIRST\nER  -\n', 'a.ris');
    const fileB = makeFile('TY  - JOUR\nTI  - Constructed sample SECOND\nER  -\n', 'b.ris');
    await user.upload(input, fileA);
    await waitFor(() => expect(previewCalls).toBe(1));
    await user.upload(input, fileB);

    const preview = await within(dialog).findByTestId('import-preview');
    expect(preview.textContent).toContain('Constructed sample SECOND');

    // Now resolve the late response from file A — it must be ignored
    resolveFirst(
      new Response(
        JSON.stringify({
          sha256: 'stale',
          format: 'ris',
          encoding: 'utf-8',
          counts: { total: 1, new: 1, duplicate: 0, invalid: 0 },
          ignored: { attachments: 0, notes: 0 },
          problems: [],
          items: [
            {
              index: 1,
              line: 1,
              status: 'new',
              type: 'article-journal',
              title: 'Constructed sample STALE',
              authors: [],
              author_count: 0,
              authors_incomplete: false,
              year: 2024,
              venue: null,
              volume: null,
              issue: null,
              pages: null,
              language: null,
              doi: null,
              arxiv: null,
              pmid: null,
              duplicate: null,
              problems: [],
            },
          ],
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      ),
    );
    await new Promise((r) => setTimeout(r, 20));
    expect(within(dialog).getByTestId('import-preview').textContent).toContain('Constructed sample SECOND');
    expect(within(dialog).getByTestId('import-preview').textContent).not.toContain('STALE');

    // Server error on formatted GB/T list
    await user.upload(input, makeFile('[1] 张三. 构造样例[J]. 样例学报, 2024.\n', 'gbt.txt'));
    const errEl = await within(dialog).findByTestId('import-preview-error');
    expect(errEl.textContent).toContain('EndNote, RefWorks, NoteExpress or RIS');
  });

  it('paginates 100 rows at a time while keeping full selection, and wraps a 2000-char title', async () => {
    const longTitle = `Constructed sample ${'word '.repeat(390)}end`.slice(0, 2000);
    const records = [
      `TY  - JOUR\nTI  - ${longTitle}\nPY  - 2024\nER  -`,
      ...Array.from({ length: 119 }, (_, i) => `TY  - JOUR\nTI  - Constructed sample #${i + 2}\nPY  - 2024\nER  -`),
    ].join('\n');

    const { user } = renderApp(wsPath('/references'));
    const lib = await library();
    await user.click(within(lib).getByRole('button', { name: 'Import a file…' }));
    const dialog = await screen.findByRole('dialog', { name: 'Import a reference list' });
    const input = within(dialog).getByLabelText('Exported reference file') as HTMLInputElement;
    await user.upload(input, makeFile(records, 'biglist.ris'));

    const preview = await within(dialog).findByTestId('import-preview');
    expect(within(preview).getByTestId('import-selected-count').textContent).toBe('120 of 120 selected');
    expect(within(preview).getAllByRole('checkbox')).toHaveLength(100);
    expect(within(dialog).getByRole('button', { name: 'Import 120 works' })).toBeTruthy();

    // Long title rendered as plain text with break-words class
    const item1 = within(preview).getByTestId('import-item-1');
    const titleEl = within(item1).getByText(longTitle);
    expect(titleEl.className).toContain('break-words');

    await user.click(within(preview).getByRole('button', { name: 'Show more (20 remaining)' }));
    expect(within(preview).getAllByRole('checkbox')).toHaveLength(120);
  });

  it('shows Verify in ReferenceRow, meta locator with et al., VerifyReferences under Not verified, and disables import when read-only', async () => {
    const backend = createMockBackend();
    backend.state.references.push(
      entry({
        citekey: 'zhang2024sample',
        title: '构造样例：扩展元信息',
        authors: ['张三', '李四'],
        authors_incomplete: true,
        year: 2024,
        venue: '构造样例学报',
        volume: '12',
        issue: '3',
        pages: '10-20',
        doi: '10.5555/row-verify',
        status: 'unverified',
        verified: false,
        citable: false,
        method: null,
        checked_at: null,
      }),
    );

    const { user } = renderApp(wsPath('/references'), { backend });
    const lib = await library();
    const row = await within(lib).findByTestId('reference-zhang2024sample');
    expect(row.textContent).toContain('张三, 李四, et al. · 构造样例学报 · 2024 · 12(3): 10-20');

    // Filter to Not verified -> VerifyReferences appears above the list
    await user.selectOptions(within(lib).getByRole('combobox'), 'unverified');
    expect(await within(lib).findByTestId('verify-references')).toBeTruthy();

    // Verify single entry from ReferenceRow button (re-query after filter re-render)
    const unvRow = await within(lib).findByTestId('reference-zhang2024sample');
    await user.click(within(unvRow).getByRole('button', { name: 'Verify zhang2024sample' }));
    expect(await screen.findByText('zhang2024sample verified.')).toBeTruthy();
  });

  it('disables Import a file… when the workspace is read-only and shows 等 in zh-CN', async () => {
    localStorage.setItem(LOCALE_STORAGE_KEY, 'zh-CN');
    const backend = createMockBackend();
    backend.state.workspaces[0]!.read_only = true;
    backend.state.references.push(
      entry({
        citekey: 'zhang2024zh',
        title: '构造样例：中文元信息',
        authors: ['张三', '李四'],
        authors_incomplete: true,
        year: 2024,
        venue: '构造样例学报',
        volume: '12',
        issue: '3',
        pages: '10-20',
        status: 'unverified',
        verified: false,
        citable: false,
        method: null,
        checked_at: null,
      }),
    );
    renderApp(wsPath('/references'), { backend, locale: 'zh-CN' });
    const row = await screen.findByTestId('reference-zhang2024zh');
    expect(row.textContent).toContain('张三, 李四 等 · 构造样例学报 · 2024 · 12(3): 10-20');
    const btn = screen.getByRole('button', { name: '导入文件…' }) as HTMLButtonElement;
    await waitFor(() => expect(btn.disabled).toBe(true));
  });

  it('supports stop-after-this-batch during multi-batch verification', async () => {
    const backend = createMockBackend();
    // Add 25 unverified entries -> 2 batches (20 + 5)
    for (let i = 1; i <= 25; i += 1) {
      backend.state.references.push(
        entry({
          citekey: `imp2024_${i}`,
          title: `Constructed sample ${i}`,
          doi: `10.5555/batch-${i}`,
          status: 'unverified',
          verified: false,
          citable: false,
          method: null,
          checked_at: null,
        }),
      );
    }
    let releaseBatch1!: (resp: Response) => void;
    const origFetch = backend.fetch;
    let verifyCalls = 0;
    backend.fetch = (input, init) => {
      const url = String(input);
      if (url.endsWith('/references:verify')) {
        verifyCalls += 1;
        if (verifyCalls === 1) {
          return new Promise<Response>((resolve) => {
            releaseBatch1 = resolve;
          });
        }
      }
      return origFetch(input, init);
    };

    const { user } = renderApp(wsPath('/references'), { backend });
    const lib = await library();
    await user.selectOptions(within(lib).getByRole('combobox'), 'unverified');
    const box = await within(lib).findByTestId('verify-references');
    await user.click(within(box).getByRole('button', { name: /Verify 26 works/ }));

    await waitFor(() => expect(verifyCalls).toBe(1));
    await user.click(within(box).getByRole('button', { name: 'Stop after this batch' }));
    releaseBatch1(
      new Response(
        JSON.stringify({
          items: Array.from({ length: 20 }, (_, i) => ({ citekey: `k${i}`, outcome: 'verified' })),
          offline: false,
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      ),
    );

    const res = await within(box).findByTestId('verify-results');
    expect(res.textContent).toContain('Stopped after 20 of 26.');
    expect(verifyCalls).toBe(1);
  });

  it('keeps VerifyReferences results visible under Not verified when the last batch verifies everything', async () => {
    const backend = createMockBackend();
    // Leave only one unverified entry (which will verify successfully via mock backend)
    backend.state.references = [
      entry({
        citekey: 'sole2024',
        title: 'Constructed sample sole unverified',
        doi: '10.5555/sole-unverified',
        status: 'unverified',
        verified: false,
        citable: false,
        method: null,
        checked_at: null,
      }),
    ];

    const { user } = renderApp(wsPath('/references'), { backend });
    const lib = await library();
    await user.selectOptions(within(lib).getByRole('combobox'), 'unverified');
    const box = await within(lib).findByTestId('verify-references');
    await user.click(within(box).getByRole('button', { name: /Verify 1 work/ }));

    // The unverified list empties, but VerifyReferences stays mounted so its result summary remains visible.
    const res = await within(lib).findByTestId('verify-results');
    expect(res.textContent).toContain('Verified 1, not verified 0, not checked 0 (out of 1).');
    await waitFor(() => expect(within(lib).getByTestId('references-counts').textContent).toContain('0 not verified'));
    expect(within(lib).getByTestId('verify-results').textContent).toContain('Verified 1, not verified 0, not checked 0 (out of 1).');
    expect(within(lib).queryByRole('button', { name: /Verify 0/ })).toBeNull();
  });

  it('formats references_imported and references_verified history reasons', async () => {
    const backend = createMockBackend();
    backend.state.history.items.unshift({
      commit: 'deadbeef1234567890abcdef1234567890abcdef',
      short: 'deadbee',
      at: '2026-12-01T10:00:00Z',
      subject: 'Orange snapshot: 3 references imported, 1 references verified',
      author_name: 'Orange',
      by_orange: true,
      reasons: [
        { kind: 'references_imported', value: '3' },
        { kind: 'references_verified', value: '1' },
      ],
    });
    renderApp(wsPath('/history'), { backend });
    expect(await screen.findByText(/3 references imported/)).toBeTruthy();
    expect(screen.getByText(/1 reference verified/)).toBeTruthy();
  });

  it('lets a long unbroken title and citekey wrap in the library row', async () => {
    const title = 'L'.repeat(2000);
    const { user } = renderApp(wsPath('/references'));
    const lib = await library();
    await user.click(within(lib).getByRole('button', { name: 'Import a file…' }));
    const dialog = await screen.findByRole('dialog', { name: 'Import a reference list' });
    const input = within(dialog).getByLabelText('Exported reference file') as HTMLInputElement;
    await user.upload(input, makeFile(`TY  - JOUR\nTI  - ${title}\nPY  - 2024\nER  -`));
    await user.click(await within(dialog).findByRole('button', { name: 'Import 1 work' }));
    await within(dialog).findByTestId('import-result');
    await user.click(within(dialog).getAllByRole('button', { name: 'Close' }).at(-1) as HTMLElement);

    const row = (await screen.findByText(title)).closest('li') as HTMLElement;
    expect(row.getAttribute('data-testid')).toMatch(/^reference-/);
    expect(row.className).toContain('min-w-0');
    expect(within(row).getByText(title).closest('p')?.className).toContain('break-words');
    const citekey = row.getAttribute('data-testid')!.replace('reference-', '');
    expect(within(row).getByText(citekey).className).toContain('break-all');
  });

  it('wraps a 2000-char title and a 200-char citekey in the issue list and the row dialogs', async () => {
    const title = 'L'.repeat(2000);
    const citekey = 'k'.repeat(200);
    const note = 'n'.repeat(500);
    const backend = createMockBackend();
    backend.state.references = [
      entry({
        citekey,
        title,
        status: 'unverified',
        verified: false,
        citable: false,
        method: 'user_confirmed',
        note,
        checked_at: null,
        issues: [{ code: 'not_found', blocking: true, details: { identifier: title } }],
      }),
    ];
    const { user } = renderApp(wsPath('/references'), { backend });
    const row = await screen.findByTestId(`reference-${citekey}`);
    expect(within(row).getByRole('listitem').textContent).toContain(title);
    expect(within(row).getByRole('listitem').closest('.break-words')).not.toBeNull();
    expect(within(row).getByText((text) => text.includes(note)).closest('.break-words')).not.toBeNull();

    await user.click(within(row).getByRole('button', { name: 'Confirm by hand' }));
    let dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText((text) => text.includes(title)).closest('.break-words')).not.toBeNull();
    expect(within(dialog).getByRole('heading').className).toContain('break-words');
    await user.click(within(dialog).getByRole('button', { name: 'Cancel' }));

    await user.click(within(row).getByRole('button', { name: `Remove ${citekey}` }));
    dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText((text) => text.includes(title)).closest('.break-words')).not.toBeNull();
    expect(within(dialog).getByRole('heading').className).toContain('break-words');
  });

  it('wraps verification duplicates, issues and retracted keys', async () => {
    const backend = createMockBackend();
    const fetch = backend.fetch;
    backend.fetch = async (input, init) => {
      const res = await fetch(input, init);
      if (String(input).endsWith('/references:verify')) {
        const data = await res.json();
        Object.assign(data.items[0], { duplicate_of: 'otherkey', issues: ['longissue'] });
        return Response.json(data);
      }
      if (String(input).endsWith('/references:check-retractions')) {
        return Response.json({ ...(await res.json()), newly_retracted: ['newkey'] });
      }
      return res;
    };
    const { user } = renderApp(wsPath('/references'), { backend });
    const lib = await library();
    await user.click(screen.getByRole('button', { name: 'Re-check retractions' }));
    expect((await screen.findByText(/newkey/)).className).toContain('break-all');
    await user.selectOptions(within(lib).getByRole('combobox'), 'unverified');
    const box = await within(lib).findByTestId('verify-references');
    await user.click(within(box).getByRole('button', { name: /Verify 1 work/ }));
    for (const text of [/otherkey/, /longissue/]) {
      const item = await within(box).findByText(text);
      expect(item.className).toContain('min-w-0');
      expect(item.className).toContain('break-all');
    }
  });

  it('wraps the typed title that a refused "Add a work" echoes', async () => {
    const title = 'L'.repeat(1000);
    const backend = createMockBackend();
    const origFetch = backend.fetch;
    backend.fetch = (input, init) => {
      if (String(input).endsWith('/references') && init?.method === 'POST') {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              error: {
                code: 'references.not_verified',
                message: 'not verified',
                details: { issue_details: [{ code: 'not_found', blocking: true, details: { identifier: title } }],
                  candidates: [{ key: 'otherkey', title: 'candidate', authors: [] }] },
              },
            }),
            { status: 422, headers: { 'Content-Type': 'application/json' } },
          ),
        );
      }
      return origFetch(input, init);
    };
    const { user } = renderApp(wsPath('/references'), { backend });
    const form = await screen.findByRole('form', { name: 'Add a work' });
    await user.type(within(form).getByLabelText(/^DOI, arXiv id/), 'x');
    await user.click(within(form).getByRole('button', { name: 'Verify and add' }));
    const alert = await screen.findByTestId('add-reference-error');
    const issue = within(alert).getByText((text) => text.includes(title));
    expect(issue.closest('li')?.textContent).toContain(title);
    expect(issue.closest('.break-words')).not.toBeNull();
    expect(within(alert).getByText('candidate').closest('li')?.className).toContain('break-words');
  });

  it('breaks a 200-char unbroken citekey in toasts and Version history and translates reference/dataset reasons in Chinese', async () => {
    const citekey = 'k'.repeat(200);
    const backend = createMockBackend();
    backend.state.references = [
      entry({ citekey, title: 'Sample work', status: 'verified', verified: true, citable: true }),
    ];
    const { user, unmount } = renderApp(wsPath('/references'), { backend });
    const row = await screen.findByTestId(`reference-${citekey}`);
    await user.click(within(row).getByRole('button', { name: `Remove ${citekey}` }));
    const dialog = await screen.findByRole('dialog');
    await user.click(within(dialog).getByRole('button', { name: 'Remove' }));
    const toast = (await screen.findByText(`${citekey} removed.`)).closest('[role="status"]') as HTMLElement;
    expect(toast).not.toBeNull();
    const msg = toast.querySelector('p')!;
    expect(msg.className).toContain('min-w-0');
    expect(msg.className).toContain('break-words');
    const dismiss = within(toast).getByRole('button', { name: 'Dismiss' });
    expect(dismiss.className).toContain('shrink-0');
    unmount();

    localStorage.setItem(LOCALE_STORAGE_KEY, 'zh-CN');
    backend.state.history.items.unshift({
      commit: 'beef1234567890abcdef1234567890abcdef1234',
      short: 'beef123',
      at: '2026-12-01T11:00:00Z',
      subject: `Orange snapshot: reference ${citekey} confirmed, reference a1 added, reference a2 removed, reference retraction status changed, dataset D0001 created`,
      author_name: 'Orange',
      by_orange: true,
      reasons: [
        { kind: 'reference', subject: citekey, value: 'confirmed' },
        { kind: 'reference', subject: 'a1', value: 'added' },
        { kind: 'reference', subject: 'a2', value: 'removed' },
        { kind: 'reference_retractions' },
        { kind: 'dataset', subject: 'D0001', value: 'created' },
      ],
    });
    renderApp(wsPath('/history'), { backend, locale: 'zh-CN' });
    const item = await screen.findByTestId('history-item-0');
    const desc = item.querySelector('p')!;
    expect(desc.className).toContain('break-words');
    expect(desc.textContent).toContain(`确认了参考文献 ${citekey}`);
    expect(desc.textContent).toContain('添加了参考文献 a1');
    expect(desc.textContent).toContain('移除了参考文献 a2');
    expect(desc.textContent).toContain('参考文献撤稿状态已更新');
    expect(desc.textContent).toContain('登记了数据集 D0001');
    expect(desc.textContent).not.toMatch(/confirmed|added|removed|created/i);
  });

  it('matches the verify privacy note to external_search=off and demo mode in unverified list and import dialog', async () => {
    for (const [mode, locale, expected] of [
      ['off', 'en', /Literature access is off.*nothing is sent/],
      ['demo', 'en', /Demo mode: nothing is sent/],
      ['off', 'zh-CN', /本项目的文献检索已关闭：不会发送任何数据/],
      ['demo', 'zh-CN', /演示模式：不会发送任何数据/],
    ] as const) {
      const backend = createMockBackend();
      backend.state.config.locale.ui_locale = locale;
      if (mode === 'off') backend.state.config.literature!.external_search = 'off';
      if (mode === 'demo') backend.state.updates.canCheck = false;
      localStorage.setItem(LOCALE_STORAGE_KEY, locale);
      const { user, unmount } = renderApp(wsPath('/references'), { backend, locale });
      const lib = await screen.findByRole('region', { name: locale === 'en' ? 'Library' : '文献列表' });
      await user.selectOptions(within(lib).getByRole('combobox'), 'unverified');
      const box = await within(lib).findByTestId('verify-references');
      expect(box.textContent).toMatch(expected);
      expect(box.textContent).not.toMatch(/Sends identifiers|发送标识符/);

      await user.click(screen.getByRole('button', { name: locale === 'en' ? 'Import a file…' : '导入文件…' }));
      const dialog = await screen.findByRole('dialog');
      const input = dialog.querySelector('input[type="file"]') as HTMLInputElement;
      const ris = 'TY  - JOUR\nTI  - Offline privacy check work\nAU  - Ada Example\nPY  - 2024\nER  -\n';
      await user.upload(input, new File([ris], 'refs.ris', { type: 'text/plain' }));
      await within(dialog).findByTestId('import-preview');
      await user.click(within(dialog).getByRole('button', { name: locale === 'en' ? /Import 1 work/ : /导入 1 篇文献/ }));
      const result = await within(dialog).findByTestId('import-result');
      const dialogVerify = within(result).getByTestId('verify-references');
      expect(dialogVerify.textContent).toMatch(expected);
      expect(dialogVerify.textContent).not.toMatch(/Sends identifiers|发送标识符/);
      unmount();
    }
  });
});
