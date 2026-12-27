import { screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createMockBackend } from '../mocks/backend';
import { renderApp, requestsTo, wsPath } from '../test/renderApp';

afterEach(() => vi.restoreAllMocks());

describe('compute servers (settings)', () => {
  it('lists this computer and the SSH server, tests them and shows what they have', async () => {
    const { user, backend } = renderApp(wsPath('/settings'));
    const section = await screen.findByRole('region', { name: 'Compute servers' });
    expect(within(section).getByText(/does not run experiments on them\./)).toBeTruthy();
    const local = (await within(section).findByText('This computer', { selector: 'th *, th' })).closest('tr')!;
    expect(within(local).getByText('Project default')).toBeTruthy();
    expect(within(local).queryByRole('button', { name: /Remove/ })).toBeNull(); // built in

    const gpu = within(section).getByText('Lab A100').closest('tr')!;
    expect(within(gpu).getByText('gpu-box · alice@gpu-box.lab.example.edu')).toBeTruthy();
    await user.click(within(gpu).getByRole('button', { name: 'Test connection to Lab A100' }));
    const status = await within(gpu).findByRole('status');
    expect(status.textContent).toContain('Connected (85 ms)');
    expect(status.textContent).toContain('Linux x86_64 · Python 3.11.9 · 64 CPUs');
    expect(status.textContent).toContain('2 × NVIDIA A100-SXM4-80GB');
    expect(requestsTo(backend, 'POST', /^\/compute\/backends\/gpu-box\/test$/)).toHaveLength(1);
  });

  it('adds a server without any password field and explains an unknown host key', async () => {
    const { user, backend } = renderApp(wsPath('/settings'));
    const section = await screen.findByRole('region', { name: 'Compute servers' });
    await user.click(within(section).getByRole('button', { name: 'Add server' }));
    const dialog = await screen.findByRole('dialog', { name: 'Add a compute server (SSH)' });
    expect(within(dialog).queryByLabelText(/password/i)).toBeNull();
    expect(dialog.querySelectorAll('input[type="password"]')).toHaveLength(0);
    await user.type(within(dialog).getByLabelText('ID'), 'new-box');
    await user.type(within(dialog).getByLabelText('Host'), 'new-box.example.org');
    await user.type(within(dialog).getByLabelText('User'), 'bob');
    await user.type(within(dialog).getByLabelText('Key file'), '~/.ssh/id_ed25519');
    await user.click(within(dialog).getByRole('button', { name: 'Add server' }));
    expect(await screen.findByText('Compute server new-box added.')).toBeTruthy();
    const [req] = requestsTo(backend, 'PUT', /^\/compute\/backends\/new-box$/);
    expect(req?.body).toEqual({ kind: 'ssh', host: 'new-box.example.org', user: 'bob', identity_file: '~/.ssh/id_ed25519', replace: false });

    const row = (await within(section).findByText('new-box')).closest('tr')!;
    await user.click(within(row).getByRole('button', { name: 'Test connection to new-box' }));
    const status = await within(row).findByRole('status');
    expect(status.textContent).toContain('Connect once in a terminal with “ssh bob@new-box.example.org”');

    vi.spyOn(window, 'confirm').mockReturnValue(true);
    await user.click(within(row).getByRole('button', { name: 'Remove the compute server new-box' }));
    expect(await screen.findByText('Compute server new-box removed.')).toBeTruthy();
    await waitFor(() => expect(within(section).queryByText('new-box')).toBeNull());
  });

  it('shows the Chinese texts', async () => {
    renderApp(wsPath('/settings'), { locale: 'zh-CN' });
    const section = await screen.findByRole('region', { name: '计算服务器' });
    expect(within(section).getByText(/从不保存密码或密钥/)).toBeTruthy();
    expect(await within(section).findByText('这台电脑', { selector: 'th *, th' })).toBeTruthy();
  });
});

describe('self-hosted model servers (settings → providers)', () => {
  it('shows where prompts go and sends the self-hosted flag', async () => {
    const { user, backend } = renderApp(wsPath('/settings'));
    const section = await screen.findByRole('region', { name: 'Model providers' });
    const local = (await within(section).findByText('Local (Ollama)')).closest('tr')!;
    expect(within(local).getByText('This computer')).toBeTruthy();

    await user.click(within(section).getByRole('button', { name: 'Add relay' }));
    const dialog = await screen.findByRole('dialog', { name: 'Add a relay or custom endpoint' });
    await user.type(within(dialog).getByLabelText('API URL'), 'http://gpu-box:8000/v1');
    await user.click(within(dialog).getByRole('button', { name: 'Advanced' }));
    const idInput = within(dialog).getByLabelText('ID');
    await user.clear(idInput);
    await user.type(idInput, 'lab');
    await user.selectOptions(within(dialog).getByLabelText('Protocol'), 'local');
    const flag = within(dialog).getByLabelText('This is a model server I run myself (lab or cloud machine)');
    expect(flag.getAttribute('aria-describedby')).toBe('pv-self-hosted-hint');
    await user.click(flag);
    await user.click(within(dialog).getByRole('button', { name: 'Add relay' }));
    await screen.findByText('lab added.');
    expect(requestsTo(backend, 'POST', /^\/providers$/)[0]?.body).toMatchObject({ id: 'lab', kind: 'local', self_hosted: true });

    // the mock answers unflagged; mark it as the user's own server from the custom entry
    const row = (await within(section).findByTestId('provider-lab'));
    expect(within(row).getByText('Server on the network (not marked as yours)')).toBeTruthy();
    await user.click(within(row).getByRole('button', { name: 'Mark as my server' }));
    expect(await within(row).findByText('Your server gpu-box')).toBeTruthy();
    expect(requestsTo(backend, 'PUT', /^\/providers\/lab\/self_hosted$/)[0]?.body).toEqual({ self_hosted: true });
  });

  it('offers the toggle for a lab server added from the vLLM preset and explains a stale flag', async () => {
    const backend = createMockBackend();
    backend.state.providers.push(
      // created from the vllm preset with the lab's address: the server says it may be marked
      { id: 'vllm', label: 'vLLM', kind: 'local', base_url: 'http://gpu-box:8000/v1', configured: true, key_present: false, enabled: true, region: null, preset: 'vllm', locality: 'remote', can_self_host: true },
      // marked for another address; its base_url was changed later, so it no longer counts
      { id: 'lab', label: 'Lab', kind: 'openai-compatible', base_url: 'https://api.example-cloud.com/v1', configured: true, key_present: true, enabled: true, region: null, locality: 'remote', self_hosted: true, self_hosted_issue: 'stale', can_self_host: true },
    );
    const { user } = renderApp(wsPath('/settings'), { backend });
    const section = await screen.findByRole('region', { name: 'Model providers' });
    const vllm = (await within(section).findByText('http://gpu-box:8000/v1')).closest('tr')!;
    expect(within(vllm).getByText('Server on the network (not marked as yours)')).toBeTruthy();
    await user.click(within(vllm).getByRole('button', { name: 'Mark as my server' }));
    expect(await within(vllm).findByText('Your server gpu-box')).toBeTruthy();
    expect(requestsTo(backend, 'PUT', /^\/providers\/vllm\/self_hosted$/)[0]?.body).toEqual({ self_hosted: true });

    const lab = within(section).getByTestId('provider-lab');
    expect(within(lab).getByText(/Marked as your server for a different address/)).toBeTruthy();
    expect(within(lab).getByRole('button', { name: 'Mark as my server' })).toBeTruthy(); // confirm again
    // DeepSeek (a vendor's own address) gets no toggle
    const ds = within(section).getByText('https://api.deepseek.com').closest('tr')!;
    expect(within(ds).queryByRole('button', { name: 'Mark as my server' })).toBeNull();
  });
});

describe('runs on the point detail page', () => {
  it('lists the imported runs of the point, read-only, with marks and provenance', async () => {
    renderApp(wsPath('/points/P0001'));
    const section = await screen.findByRole('region', { name: 'Runs' });
    const ok = await within(section).findByTestId('run-R0002');
    expect(within(ok).getByText('For paper')).toBeTruthy();
    expect(within(ok).getByText('Provenance: Complete')).toBeTruthy();
    expect(ok.textContent).toContain('rel_l2 = 0.0123');
    expect(within(ok).getByText('Computed on gpu-box.lab.example.edu')).toBeTruthy();
    const voided = within(section).getByTestId('run-R0001');
    expect(within(voided).getByText('Void')).toBeTruthy();
    expect(within(voided).getByText('Provenance: Partial')).toBeTruthy();
    expect(within(voided).getByText('Void: wrong boundary conditions')).toBeTruthy();
    expect(within(voided).getByText('R0001').className).toContain('line-through');
    expect(within(section).queryByRole('button')).toBeNull();
    // each run id links to the run page; the hint links to the Experiments page filtered by point
    expect(within(ok).getByRole('link', { name: 'R0002' }).getAttribute('href')).toContain('/runs/R0002');
    const open = within(section).getByRole('link', { name: 'Open in Experiments' });
    expect(open.getAttribute('href')).toContain('/runs?point=P0001');
    expect(section.textContent).toContain('runs are marked for paper or void there');
  });
});
