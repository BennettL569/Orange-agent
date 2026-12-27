import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { createMockBackend } from '../mocks/backend';
import { renderApp, requestsTo, wsPath } from '../test/renderApp';

describe('privacy settings (plan §5.18)', () => {
  it('shows the data flow: telemetry none, hosts, what is sent, and hides roles without a model', async () => {
    const backend = createMockBackend();
    backend.state.appConfig.telemetry = { crash_reports: true };
    const { user } = renderApp(wsPath('/settings'), { backend });
    const flow = await screen.findByTestId('dataflow');
    expect(await within(flow).findByText(/No usage statistics are sent/)).toBeTruthy();
    expect(within(flow).getByText('Stays on this computer')).toBeTruthy();
    expect(within(flow).getByText('External literature search: keywords only')).toBeTruthy();
    const orchestrator = within(flow).getByText('Orchestrator').closest('tr')!;
    expect(orchestrator.textContent).toContain('api.anthropic.com');
    expect(orchestrator.textContent).toContain('Prompts built from your project');
    expect(within(orchestrator).getByText('When you chat with Orange')).toBeTruthy();
    const openalex = within(flow).getByText('Literature search: OpenAlex').closest('tr')!;
    expect(openalex.textContent).toContain('your contact e-mail');
    // the unrouted reviewer is hidden until asked for
    expect(within(flow).queryByText('Reviewer')).toBeNull();
    await user.click(within(flow).getByRole('button', { name: 'Show 1 role without a model' }));
    expect(within(flow).getByText('Reviewer')).toBeTruthy();
  });

  it('previews the roles a privacy mode would refuse before saving it, and saves after confirming', async () => {
    const { user, backend } = renderApp(wsPath('/settings'));
    const modes = await screen.findByTestId('privacy-modes');
    await screen.findByTestId('dataflow');
    await user.click(within(modes).getByRole('checkbox', { name: /Only local models/ }));
    const dialog = await screen.findByRole('dialog', { name: 'Turn on this privacy mode?' });
    const refused = within(dialog).getByTestId('privacy-refused-roles');
    expect(within(refused).getByText('Orchestrator')).toBeTruthy();
    expect(within(refused).getByText('Explorer')).toBeTruthy();
    expect(within(refused).queryByText('Embedder')).toBeNull(); // local: still allowed
    expect(requestsTo(backend, 'PATCH', /\/workspaces\/.*\/config$/)).toHaveLength(0);

    await user.click(within(dialog).getByRole('button', { name: 'Turn on' }));
    await waitFor(() => expect(requestsTo(backend, 'PATCH', /\/workspaces\/.*\/config$/)).toHaveLength(1));
    expect(requestsTo(backend, 'PATCH', /\/workspaces\/.*\/config$/)[0]?.body).toEqual({ privacy: { local_models_only: true } });
    // the data flow follows: the remote models are refused now
    const flow = screen.getByTestId('dataflow');
    await waitFor(() => expect(within(flow).getAllByText('Refused by a privacy mode').length).toBeGreaterThan(0));
  });

  it('turns a mode off without asking', async () => {
    const backend = createMockBackend();
    backend.state.config.privacy = { local_models_only: false, zdr_only: true };
    const { user } = renderApp(wsPath('/settings'), { backend });
    const modes = await screen.findByTestId('privacy-modes');
    const zdr = within(modes).getByRole('checkbox', { name: /Only zero-data-retention providers/ }) as HTMLInputElement;
    await waitFor(() => expect(zdr.checked).toBe(true));
    await user.click(zdr);
    await waitFor(() => expect(requestsTo(backend, 'PATCH', /\/workspaces\/.*\/config$/)[0]?.body).toEqual({ privacy: { zdr_only: false } }));
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('lists local crash reports, shows one, and deletes them after confirming', async () => {
    const { user, backend } = renderApp(wsPath('/settings'));
    const crash = await screen.findByTestId('crash-reports');
    expect(await within(crash).findByText(/Recording is off/)).toBeTruthy();
    expect(within(crash).getByText('KeyError')).toBeTruthy();
    await user.click(within(crash).getByRole('button', { name: 'View' }));
    const detail = await screen.findByTestId('crash-detail');
    expect(detail.textContent).toContain('KeyError ← ValueError');
    expect(detail.textContent).toContain('orange_core.points.service.record_scores:455');
    await user.keyboard('{Escape}');

    await user.click(within(crash).getByRole('button', { name: 'Delete all crash reports' }));
    const confirm = await screen.findByRole('dialog', { name: 'Delete all crash reports' });
    await user.click(within(confirm).getByRole('button', { name: 'Delete' }));
    expect(await screen.findByText('1 crash report deleted.')).toBeTruthy();
    expect(requestsTo(backend, 'DELETE', /^\/crash-reports$/)).toHaveLength(1);
    expect(await within(crash).findByText('No crash reports.')).toBeTruthy();
  });

  it('records a zero-data-retention statement for a provider and shows its data policy', async () => {
    const backend = createMockBackend();
    backend.state.providers[1] = { ...backend.state.providers[1]!, locality: 'remote', data_policy: { basis: 'vendor_policy', training_use: 'no', retention: 'Thirty days for moderation', source_url: 'https://example.com/policy', checked_at: '2026-11-01' } };
    const { user } = renderApp(wsPath('/settings'), { backend });
    const section = await screen.findByRole('region', { name: 'Model providers' });
    const row = (await within(section).findByText('Anthropic')).closest('tr')!;
    expect(within(row).getByText('The vendor specifies a retention period. See the policy source.')).toBeTruthy();
    expect(row.textContent).not.toContain('Thirty days');
    expect(within(row).getByText('Not used for training')).toBeTruthy();
    expect(within(row).getByText('Checked on 2026-11-01 against https://example.com/policy')).toBeTruthy();
    await user.click(within(row).getByRole('button', { name: 'Mark zero data retention' }));
    await waitFor(() => expect(within(row).getByRole('button', { name: 'Unmark zero data retention' })).toBeTruthy());
    expect(requestsTo(backend, 'PUT', /^\/providers\/anthropic\/zero_data_retention$/)[0]?.body).toEqual({ zero_data_retention: true });
    expect(within(row).getByText('zero data retention (your statement)')).toBeTruthy();
  });

  it('distinguishes unchecked unknown, checked-but-unstated unknown, and unpaid_only policies, and shows the built-in disclaimer', async () => {
    const backend = createMockBackend();
    backend.state.providers[0] = {
      ...backend.state.providers[0]!,
      data_policy: {
        basis: 'vendor_policy',
        training_use: 'unknown',
        source_url: 'https://cdn.deepseek.com/policies/en-US/deepseek-privacy-policy.html',
        checked_at: '2026-12-27',
      },
    };
    backend.state.providers[1] = {
      ...backend.state.providers[1]!,
      data_policy: {
        basis: 'vendor_policy',
        training_use: 'unpaid_only',
        source_url: 'https://aistudio.google.com/docs/terms',
        checked_at: '2026-12-27',
      },
    };
    backend.state.providers[2] = {
      ...backend.state.providers[2]!,
      data_policy: {
        basis: 'vendor_policy',
        training_use: 'unknown',
        source_url: 'https://unchecked.example/terms',
        checked_at: null,
      },
    };
    renderApp(wsPath('/settings'), { backend });
    const section = await screen.findByRole('region', { name: 'Model providers' });
    const note = await within(section).findByTestId('builtin-policy-note');
    expect(note.textContent).toMatch(/official API/i);
    expect(note.textContent).toMatch(/relays/i);

    const deepseek = within(section).getByTestId('data-policy-deepseek');
    expect(within(deepseek).getByText('Checked: the policy does not say whether API content is used for training')).toBeTruthy();
    expect(within(deepseek).queryByText('Not checked')).toBeNull();

    const unpaid = within(section).getByTestId('data-policy-anthropic');
    expect(within(unpaid).getByText('Used to improve products on the free tier, not when you pay')).toBeTruthy();

    const unchecked = within(section).getByTestId('data-policy-qwen');
    expect(within(unchecked).getByText('Not checked')).toBeTruthy();
    expect(within(unchecked).queryByText(/policy does not say/)).toBeNull();
  });
});

describe('agent permissions (plan D1′)', () => {
  it('shows each tool’s decision and changes the project mode', async () => {
    const { user, backend } = renderApp(wsPath('/settings'));
    const section = await screen.findByRole('region', { name: 'Agent permissions' });
    const tools = await within(section).findByTestId('permission-tools');
    const update = within(tools).getByText('Edit a research point').closest('tr')!;
    expect(within(update).getByText('ask')).toBeTruthy();

    await user.selectOptions(within(section).getByRole('combobox', { name: 'Mode' }), 'read_only');
    await waitFor(() => expect(requestsTo(backend, 'PATCH', /\/workspaces\/.*\/config$/)[0]?.body).toEqual({ permissions: { mode: 'read_only' } }));
    const updated = within(within(section).getByTestId('permission-tools')).getByText('Edit a research point').closest('tr')!;
    await waitFor(() => expect(within(updated).getByText('deny')).toBeTruthy());
  });

  it('adds a deny rule for all projects and removes it again', async () => {
    const { user, backend } = renderApp(wsPath('/settings'));
    const section = await screen.findByRole('region', { name: 'Agent permissions' });
    await within(section).findByTestId('permission-tools');
    await user.click(within(section).getByRole('radio', { name: 'All projects (default)' }));
    const rules = within(section).getByTestId('permission-rules');
    await user.selectOptions(within(rules).getByRole('combobox', { name: 'Tool' }), 'start_exploration');
    await user.selectOptions(within(rules).getByRole('combobox', { name: 'Decision' }), 'deny');
    await user.click(within(rules).getByRole('button', { name: 'Add rule' }));
    await waitFor(() =>
      expect(requestsTo(backend, 'PATCH', /^\/config$/)[0]?.body).toEqual({ permissions: { rules: [{ tool: 'start_exploration', resource: '*', action: 'deny' }] } }),
    );
    expect(backend.state.appConfig.permissions?.rules).toHaveLength(1);
    await user.click(await within(rules).findByRole('button', { name: 'Delete rule 1' }));
    await waitFor(() => expect(requestsTo(backend, 'PATCH', /^\/config$/)[1]?.body).toEqual({ permissions: { rules: [] } }));
  });

  it('shows ignored project settings and applies them after app-level opt-in', async () => {
    const backend = createMockBackend();
    backend.state.appConfig.permissions = { mode: 'read_only', rules: [], approvals_reviewer: 'user', project_may_relax: false };
    backend.state.config.permissions = { mode: 'bypass', approvals_reviewer: 'auto_review', rules: [{ tool: 'start_exploration', resource: 'explore', action: 'allow' }] };
    const { user } = renderApp(wsPath('/settings'), { backend });
    const section = await screen.findByRole('region', { name: 'Agent permissions' });
    const notice = await within(section).findByTestId('ignored-permissions');
    expect(within(notice).getAllByRole('listitem')).toHaveLength(3);
    expect(notice.textContent).toContain('start_exploration');
    const tool = within(section).getByTestId('permission-tools');
    const decision = () => within(tool).getByText('start_exploration').closest('tr')!;
    expect(within(decision()).getByText('deny')).toBeTruthy();
    expect(within(section).queryByRole('checkbox', { name: /Let projects relax permissions/ })).toBeNull();
    await user.click(within(section).getByRole('radio', { name: 'All projects (default)' }));
    await user.click(within(section).getByRole('checkbox', { name: /Let projects relax permissions/ }));
    await waitFor(() => expect(within(section).queryByTestId('ignored-permissions')).toBeNull());
    expect(requestsTo(backend, 'PATCH', /^\/config$/)[0]?.body).toEqual({ permissions: { project_may_relax: true } });
    expect(within(decision()).getByText('allow')).toBeTruthy();
  });

  it('warns about a rule naming an unknown tool (side-effect tools are refused)', async () => {
    const backend = createMockBackend();
    backend.state.config.permissions = { mode: null, approvals_reviewer: null, rules: [{ tool: 'no_such_tool', resource: '*', action: 'allow' }] };
    renderApp(wsPath('/settings'), { backend });
    const section = await screen.findByRole('region', { name: 'Agent permissions' });
    const alert = await within(section).findByRole('alert');
    expect(alert.textContent).toContain('no_such_tool');
    const add = within(within(section).getByTestId('permission-tools')).getByText('Add a research point').closest('tr')!;
    expect(within(add).getByText('deny')).toBeTruthy();
  });
});

describe('job contracts and assumptions', () => {
  it('shows who started a job and its receipt', async () => {
    renderApp(wsPath('/explore/J0002'));
    const view = await screen.findByTestId('job-J0002');
    expect(within(view).getByTestId('job-started-by').textContent).toBe('started automatically (automatic verification)');
    const receipt = within(view).getByTestId('job-receipt');
    expect(within(receipt).getByText('Acceptance criteria not met')).toBeTruthy();
    expect(within(receipt).getByText('Every score of the verified points carries evidence')).toBeTruthy();
    expect(within(receipt).getAllByText('not met')).toHaveLength(1);
  });

  it('shows a queued job and the pending check of a running one', async () => {
    const backend = createMockBackend();
    backend.state.jobs[0] = { ...backend.state.jobs[0]!, state: 'running', queued: true };
    renderApp(wsPath('/explore/J0003'), { backend });
    expect((await screen.findByTestId('job-queued')).textContent).toContain('at most 4 jobs');
    const receipt = screen.getByTestId('job-receipt');
    expect(within(receipt).getByText('Not checked yet (the job has not ended)')).toBeTruthy();
    expect(within(receipt).getByText("The job's report was written")).toBeTruthy();
  });

  it('shows an explicit missing receipt for a terminal job from an older workspace', async () => {
    const backend = createMockBackend();
    backend.state.jobs[0] = { ...backend.state.jobs[0]!, state: 'failed', receipt: null, queued: false };
    renderApp(wsPath('/explore/J0003'), { backend });
    const receipt = await screen.findByTestId('job-receipt');
    expect(within(receipt).getByText('No receipt recorded')).toBeTruthy();
    expect(receipt.textContent).not.toContain('Not checked yet');
  });

  it('shows a muted reason line under a not_applicable criterion with evidence.reason', async () => {
    const backend = createMockBackend();
    backend.state.jobs[0] = {
      ...backend.state.jobs[0]!,
      kind: 'write',
      state: 'completed',
      contract: {
        version: 1,
        acceptance_criteria: [
          { id: 'outline_confirmed', description_key: 'jobs.criterion.outline_confirmed' },
          { id: 'sections_written', description_key: 'jobs.criterion.sections_written' },
          { id: 'build_attempted', description_key: 'jobs.criterion.build_attempted' },
          { id: 'within_budget', description_key: 'jobs.criterion.within_budget' },
        ],
      },
      receipt: {
        contract_version: 1,
        state: 'completed',
        passed: true,
        status: 'ok',
        checked_at: '2026-12-11T00:00:00Z',
        criteria: [
          { id: 'outline_confirmed', status: 'passed', evidence: {} },
          { id: 'sections_written', status: 'passed', evidence: {} },
          { id: 'build_attempted', status: 'not_applicable', evidence: { build: null, reason: 'no_tex' } },
          { id: 'within_budget', status: 'passed', evidence: {} },
        ],
      },
    };
    renderApp(wsPath('/explore/J0003'), { backend });
    const receipt = await screen.findByTestId('job-receipt');
    expect(within(receipt).getByText('All acceptance criteria met')).toBeTruthy();
    expect(within(receipt).getByText('A build of the paper was attempted')).toBeTruthy();
    expect(within(receipt).getByText('not applicable')).toBeTruthy();
    expect(
      within(receipt).getByText(
        "No TeX installation was found, so no PDF was built (TeX is optional; install TeX Live and run `orange paper build`)",
      ),
    ).toBeTruthy();
  });

  it('lists the assumptions of a point with their basis', async () => {
    renderApp(wsPath('/points/P0001'));
    const list = await screen.findByTestId('point-assumptions');
    expect(within(list).getByText(/Report the error as mean ± std over 3 seeds/)).toBeTruthy();
    expect(list.textContent).toContain('doi:10.1016/j.ijfatigue.2024.108123');
    expect(list.textContent).toContain('All results are averaged over three seeds.');
  });
});
