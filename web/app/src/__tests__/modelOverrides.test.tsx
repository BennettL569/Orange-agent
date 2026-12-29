import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { parseModelOverrides } from '../components/ModelOverridesField';
import { renderApp, requestsTo, wsPath } from '../test/renderApp';

describe('task-level models (plan §5.7)', () => {
  it('parses one role per line; the judge panel takes several models', () => {
    expect(parseModelOverrides('')).toEqual({});
    expect(parseModelOverrides('\n  # just a note\n')).toEqual({});
    expect(
      parseModelOverrides(
        'explorer = deepseek:deepseek-v3.2\njudge= openai:gpt-5.1, anthropic:claude-opus-5-5 ,deepseek:deepseek-v3.2\nexplorer=zai:glm-5.3',
      ),
    ).toEqual({
      models: {
        explorer: 'zai:glm-5.3',
        judge: ['openai:gpt-5.1', 'anthropic:claude-opus-5-5', 'deepseek:deepseek-v3.2'],
      },
    });
    expect(parseModelOverrides('explorer = gpt-5.1')).toEqual({ invalid: { line: 1, text: 'explorer = gpt-5.1' } });
    expect(parseModelOverrides('\nwriter deepseek:x')).toEqual({ invalid: { line: 2, text: 'writer deepseek:x' } });
    expect(parseModelOverrides('writer = a:b, c:d')).toEqual({ invalid: { line: 1, text: 'writer = a:b, c:d' } });
  });

  it('reads the review panel as a list of models', () => {
    expect(parseModelOverrides('review_panel = openai:gpt-5.1, anthropic:claude-opus-5-5').models).toEqual({
      review_panel: ['openai:gpt-5.1', 'anthropic:claude-opus-5-5'],
    });
  });

  it('the exploration dialog sends them, and refuses a malformed line', async () => {
    const { user, backend } = renderApp(wsPath('/explore/J0003'));
    await screen.findByTestId('job-J0003');
    await user.click(screen.getByRole('button', { name: 'Start exploration' }));
    const dialog = await screen.findByRole('dialog', { name: 'Start an exploration window' });
    await user.click(within(dialog).getByText('Models for this job (optional)'));
    const box = within(dialog).getByLabelText('Model per role');
    await user.type(box, 'explorer deepseek');
    expect(within(dialog).getByRole('alert').textContent).toContain('Line 1 is not');
    expect((within(dialog).getByRole('button', { name: 'Start' }) as HTMLButtonElement).disabled).toBe(true);
    await user.clear(box);
    await user.type(box, 'explorer = deepseek:deepseek-v3.2');
    await user.click(within(dialog).getByRole('button', { name: 'Start' }));
    // (J0003 still runs, so the mock refuses the start: what matters here is the request)
    await waitFor(() => expect(requestsTo(backend, 'POST', /\/jobs$/)).toHaveLength(1));
    const [req] = requestsTo(backend, 'POST', /\/jobs$/);
    expect((req?.body as { params: { models?: unknown } }).params.models).toEqual({ explorer: 'deepseek:deepseek-v3.2' });
  });

  it('the self-check form validates and sends the reviewer override', async () => {
    const { user, backend } = renderApp(wsPath('/papers/W0001'));
    const form = within(await screen.findByRole('region', { name: /Self-check/ }));
    await user.click(form.getByText('Models for this job (optional)'));
    const box = form.getByLabelText('Model per role');
    const start = form.getByRole('button', { name: 'Start self-check' }) as HTMLButtonElement;
    await user.type(box, 'reviewer');
    expect(start.disabled).toBe(true);
    await user.type(box, '=zai:glm-5.3');
    await user.click(start);
    await waitFor(() => expect(requestsTo(backend, 'POST', /\/papers\/W0001\/review$/)[0]?.body).toEqual({
      rounds: null, revise: true, models: { reviewer: 'zai:glm-5.3' },
    }));
  });

  it('the writing dialog sends them with the job', async () => {
    const { user, backend } = renderApp(wsPath('/papers/W0001'));
    await user.click(await screen.findByRole('button', { name: 'Run the writing job again' }));
    const dialog = await screen.findByRole('dialog', { name: 'Writing job for W0001' });
    await user.click(within(dialog).getByText('Models for this job (optional)'));
    await user.type(within(dialog).getByLabelText('Model per role'), 'section_writer = zai:glm-5.3');
    await user.click(within(dialog).getByRole('button', { name: 'All' }));
    await user.click(within(dialog).getByRole('button', { name: 'Start the writing job' }));
    await waitFor(() => expect(requestsTo(backend, 'POST', /\/papers\/W0001\/write$/)).toHaveLength(1));
    const [req] = requestsTo(backend, 'POST', /\/papers\/W0001\/write$/);
    expect((req?.body as { models?: unknown }).models).toEqual({ section_writer: 'zai:glm-5.3' });
  });
});
