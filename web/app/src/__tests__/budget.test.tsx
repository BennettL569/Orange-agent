import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { createMockBackend } from '../mocks/backend';
import { renderApp, requestsTo, wsPath } from '../test/renderApp';

describe('add budget and continue: jobs', () => {
  it('shows the notice only for a budget-paused job; an active job offers plain Add budget', async () => {
    const paused = renderApp(wsPath('/explore/J0005'));
    expect(await screen.findByTestId('job-budget-paused')).toBeTruthy();
    expect(within(screen.getByTestId('job-budget-paused')).getByRole('button', { name: 'Add budget and continue' })).toBeTruthy();
    paused.unmount();

    const active = renderApp(wsPath('/explore/J0003'));
    await screen.findByTestId('job-J0003');
    expect(screen.queryByTestId('job-budget-paused')).toBeNull();
    expect(screen.getByRole('button', { name: 'Add budget' })).toBeTruthy();
    active.unmount();
  });

  it('raises the job budget then resumes the job', async () => {
    const { user, backend } = renderApp(wsPath('/explore/J0005'));
    await user.click(await screen.findByRole('button', { name: 'Add budget and continue' }));
    const dialog = await screen.findByRole('dialog', { name: 'Add budget' });
    expect(within(dialog).getByTestId('raise-job-budget').textContent).toMatch(/20.*20/);
    expect(within(dialog).getByTestId('raise-project-budget').textContent).toMatch(/200/);
    // the job is exhausted, so its scope is preselected
    expect((within(dialog).getByRole('radio', { name: 'This job' }) as HTMLInputElement).checked).toBe(true);
    await user.type(within(dialog).getByLabelText('Amount to add (CNY)'), '10');
    await user.click(within(dialog).getByRole('button', { name: 'Add budget and continue' }));

    await waitFor(() => expect(requestsTo(backend, 'POST', /\/budget\/raise$/)).toHaveLength(1));
    expect(requestsTo(backend, 'POST', /\/budget\/raise$/)[0]?.body).toEqual({ scope: 'job', scope_id: 'J0005', amount: 10, currency: 'CNY' });
    await waitFor(() => expect(requestsTo(backend, 'POST', /\/jobs\/J0005\/resume$/)).toHaveLength(1));
    expect(await screen.findByText('Budget added.')).toBeTruthy();
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  });

  it('keeps the dialog open with the error when the other scope is still used up', async () => {
    const backend = createMockBackend();
    backend.state.budget = { ...backend.state.budget, spent: 200 }; // project exhausted too
    const { user } = renderApp(wsPath('/explore/J0005'), { backend });
    await user.click(await screen.findByRole('button', { name: 'Add budget and continue' }));
    const dialog = await screen.findByRole('dialog', { name: 'Add budget' });
    await user.type(within(dialog).getByLabelText('Amount to add (CNY)'), '10');
    await user.click(within(dialog).getByRole('button', { name: 'Add budget and continue' }));
    const error = await within(dialog).findByTestId('raise-error');
    expect(error.textContent).toMatch(/project budget is still used up/);
    expect(screen.getByRole('dialog')).toBeTruthy(); // still open: raise the project next
  });

  it('explains the single available scope', async () => {
    const backend = createMockBackend();
    backend.state.budget = { ...backend.state.budget, limit: null }; // only the job has a limit
    const { user } = renderApp(wsPath('/explore/J0005'), { backend });
    await user.click(await screen.findByRole('button', { name: 'Add budget and continue' }));
    const dialog = await screen.findByRole('dialog', { name: 'Add budget' });
    expect(within(dialog).getByTestId('raise-scope-only').textContent).toMatch(/This adds to this job's budget/);
    expect(within(dialog).queryByRole('radio')).toBeNull();
  });

  it('says there is nothing to raise when neither scope has a limit', async () => {
    const backend = createMockBackend();
    backend.state.budget = { ...backend.state.budget, limit: null };
    const j = backend.state.jobs.find((x) => x.id === 'J0005')!;
    j.progress = { ...j.progress!, budget: null };
    const { user } = renderApp(wsPath('/explore/J0005'), { backend });
    await user.click(await screen.findByRole('button', { name: 'Add budget and continue' }));
    const dialog = await screen.findByRole('dialog', { name: 'Add budget' });
    expect(within(dialog).getByTestId('raise-no-scope').textContent).toMatch(/nothing to raise/);
    await user.type(within(dialog).getByLabelText('Amount to add (CNY)'), '10');
    expect((within(dialog).getByRole('button', { name: 'Add budget and continue' }) as HTMLButtonElement).disabled).toBe(true);
  });
});

describe('add budget and continue: points', () => {
  it('raises the point budget and reports that the point continues', async () => {
    const backend = createMockBackend();
    const p = backend.state.points.find((x) => x.id === 'P0001')!;
    p.flags = { ...p.flags, paused: true, paused_reason: 'budget' };
    const { user } = renderApp(wsPath('/points/P0001'), { backend });
    const notice = await screen.findByTestId('paused-budget');
    await user.click(within(notice).getByRole('button', { name: 'Add budget and continue' }));
    const dialog = await screen.findByRole('dialog', { name: 'Add budget' });
    // point mode: no scope choice, amount in the project currency
    expect(within(dialog).queryByRole('radio')).toBeNull();
    await user.type(within(dialog).getByLabelText('Amount to add (CNY)'), '5');
    await user.click(within(dialog).getByRole('button', { name: 'Add budget' }));
    await waitFor(() => expect(requestsTo(backend, 'POST', /\/budget\/raise$/)).toHaveLength(1));
    expect(requestsTo(backend, 'POST', /\/budget\/raise$/)[0]?.body).toEqual({ scope: 'point', scope_id: 'P0001', amount: 5, currency: 'CNY' });
    expect(await screen.findByText('P0001 continues: the next verification takes it.')).toBeTruthy();
  });

  it('point mode can be submitted even when the project has no limit', async () => {
    const backend = createMockBackend();
    backend.state.budget = { ...backend.state.budget, limit: null };
    const p = backend.state.points.find((x) => x.id === 'P0001')!;
    p.flags = { ...p.flags, paused: true, paused_reason: 'budget' };
    const { user } = renderApp(wsPath('/points/P0001'), { backend });
    const notice = await screen.findByTestId('paused-budget');
    await user.click(within(notice).getByRole('button', { name: 'Add budget and continue' }));
    const dialog = await screen.findByRole('dialog', { name: 'Add budget' });
    await user.type(within(dialog).getByLabelText('Amount to add (CNY)'), '5');
    const submit = within(dialog).getByRole('button', { name: 'Add budget' });
    expect((submit as HTMLButtonElement).disabled).toBe(false);
    await user.click(submit);
    await waitFor(() => expect(requestsTo(backend, 'POST', /\/budget\/raise$/)).toHaveLength(1));
    expect(requestsTo(backend, 'POST', /\/budget\/raise$/)[0]?.body).toEqual({ scope: 'point', scope_id: 'P0001', amount: 5, currency: 'CNY' });
  });
});
