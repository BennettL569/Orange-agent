import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { createMockBackend } from '../mocks/backend';
import { renderApp, requestsTo, wsPath } from '../test/renderApp';

describe('fine venue assessment (plan D11a option C)', () => {
  it('shows the plan, lets the user pick a venue and starts an assess job', async () => {
    const { user, backend } = renderApp(wsPath('/points/P0001'));
    const venues = await screen.findByRole('region', { name: 'Venue fit' });
    await user.click(within(venues).getByTestId('assess-venues'));
    const dialog = await screen.findByRole('dialog', { name: 'Fine venue assessment' });
    // default targets: the point's primary venue (none yet), then the configured targets with a profile
    const summary = await within(dialog).findByTestId('assess-summary');
    await waitFor(() => expect(summary.textContent).toMatch(/P0001: CCF-B, CCF-A, CAS Q2/));
    expect(requestsTo(backend, 'POST', /\/points:assess$/)[0]!.body).toEqual({ ids: ['P0001'], dry_run: true });

    await user.selectOptions(within(dialog).getByTestId('assess-venue'), 'neurips');
    await waitFor(() => expect(within(dialog).getByTestId('assess-summary').textContent).toMatch(/P0001: NeurIPS$/));
    expect(requestsTo(backend, 'POST', /\/points:assess$/).at(-1)!.body).toEqual({ ids: ['P0001'], targets: ['neurips'], dry_run: true });
    await user.click(within(dialog).getByTestId('assess-start'));
    await waitFor(() => expect(requestsTo(backend, 'POST', /\/points:assess$/).at(-1)!.body).toMatchObject({ dry_run: false }));
    expect(requestsTo(backend, 'POST', /\/points:assess$/).at(-1)!.body).toEqual({ ids: ['P0001'], targets: ['neurips'], dry_run: false });
    expect(await screen.findByText(/Assessing 1 point in job/)).toBeTruthy();
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('offers no assessment for points that cannot be assessed', async () => {
    renderApp(wsPath('/points/P0003'));
    const venues = await screen.findByRole('region', { name: 'Venue fit' });
    expect(within(venues).queryByTestId('assess-venues')).toBeNull();
  });

  it('says that selecting a point starts the fine assessment against a specific venue', async () => {
    const backend = createMockBackend();
    backend.state.venues.targets.push({ id: 'neurips', priority: 'secondary', profile_id: 'neurips' });
    const { user } = renderApp(wsPath('/points'), { backend });
    const card = await screen.findByTestId('card-P0001');
    await user.click(within(card).getByRole('button', { name: /Select P0001/ }));
    const dialog = await screen.findByRole('dialog', { name: 'Select P0001' });
    await user.click(await within(dialog).findByRole('radio', { name: /NeurIPS/ }));
    await user.click(within(dialog).getByLabelText('This is still my research direction.'));
    await user.click(within(dialog).getByRole('button', { name: 'Select point' }));
    expect(await screen.findByText(/Orange now assesses P0001 against its primary venue/)).toBeTruthy();
  });

  it('starts no automatic fine assessment for a tier primary target', async () => {
    const { user } = renderApp(wsPath('/points'));
    const card = await screen.findByTestId('card-P0001');
    await user.click(within(card).getByRole('button', { name: /Select P0001/ }));
    const dialog = await screen.findByRole('dialog', { name: 'Select P0001' });
    await within(dialog).findByRole('radio', { name: /CCF-B/ });
    await user.click(within(dialog).getByLabelText('This is still my research direction.'));
    await user.click(within(dialog).getByRole('button', { name: 'Select point' }));
    expect(await screen.findByText(/No automatic fine assessment: the primary target is a tier/)).toBeTruthy();
    expect(screen.queryByText(/Orange now assesses P0001/)).toBeNull();
  });

  it('names the basis of the scope similarity in the judgment record', async () => {
    const backend = createMockBackend();
    const point = backend.state.points.find((p) => p.id === 'P0001')!;
    const fit = point.venue_fit.find((f) => f.target_id === 'ccf-b')!;
    fit.record = {
      ...fit.record!,
      scope: {
        ...fit.record!.scope!,
        similarity_works: 40,
        similarity_model: 'openai:text-embedding-3-small',
        similarity_window: '2023-12-04..2026-12-04',
      },
    };
    const { user } = renderApp(wsPath('/points/P0001'), { backend });
    const venues = await screen.findByRole('region', { name: 'Venue fit' });
    const ccfb = await within(venues).findByTestId('venue-ccf-b');
    await user.click(within(ccfb).getByText('2 gaps'));
    const record = within(ccfb).getByTestId('venue-record');
    await user.click(within(record).getByText('Judgment record'));
    expect(record.textContent).toMatch(
      /Similarity to 40 recently accepted papers \(2023-12-04 – 2026-12-04, model openai:text-embedding-3-small\): 0\.62/,
    );
  });

  it('switches the fine assessment off in the settings', async () => {
    const { user, backend } = renderApp(wsPath('/settings'));
    const box = (await screen.findByTestId('assess-on-select')).querySelector('input') as HTMLInputElement;
    expect(box.checked).toBe(true);
    await user.click(box);
    await waitFor(() => expect(requestsTo(backend, 'PATCH', /\/config$/).length).toBeGreaterThan(0));
    expect(requestsTo(backend, 'PATCH', /\/config$/).at(-1)!.body).toEqual({ venues: { assess_on_select: false } });
  });
});
