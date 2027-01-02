import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { ApiError } from '@orange/sdk';
import { useErrorText } from '../components/ui';
import { I18nProvider } from '../i18n/I18nProvider';

function Probe({ errors }: { errors: unknown[] }) {
  const text = useErrorText();
  return (
    <ul>
      {errors.map((e, i) => (
        <li key={i} data-testid={`e${i}`}>
          {text(e)}
        </li>
      ))}
    </ul>
  );
}

describe('useErrorText', () => {
  it('formats errors.<code> with the envelope details and falls back safely', () => {
    render(
      <I18nProvider initialLocale="en">
        <Probe
          errors={[
            new ApiError(400, 'models.role_unknown', 'server text', { role: 'scribe' }),
            new ApiError(409, 'models.provider_exists', 'provider x exists', { provider: 'deepseek' }),
            // placeholder value missing → the server's message, never a raw ICU pattern
            new ApiError(400, 'models.role_unknown', 'Unknown role (server message).'),
            new ApiError(409, 'point.invalid_transition', 'x', { reason: 'direction_not_confirmed' }),
            new ApiError(409, 'conflict', 'stale'),
            new ApiError(418, 'teapot.unknown', 'I am a teapot.'),
            new ApiError(0, 'network', 'Failed to fetch'),
            new ApiError(409, 'question.not_open', 'x'),
            new ApiError(422, 'papers.file_link', 'x', { file: 'sections/method.tex', reason: 'link', paper: 'W0001' }),
            // a score review refusal says why (details.reason), not only "cannot be reviewed"
            new ApiError(409, 'point.score_review_refused', 'x', { reason: 'legacy_scores' }),
            new ApiError(409, 'point.score_review_refused', 'x', { reason: 'no_such_reason' }),
          ]}
        />
      </I18nProvider>,
    );
    expect(screen.getByTestId('e0').textContent).toBe('“scribe” is not a known agent role.');
    expect(screen.getByTestId('e1').textContent).toBe('A provider named “deepseek” already exists.');
    expect(screen.getByTestId('e2').textContent).toBe('Unknown role (server message).');
    expect(screen.getByTestId('e3').textContent).toBe('Confirm the research direction when selecting a point.');
    expect(screen.getByTestId('e4').textContent).toMatch(/changed elsewhere/);
    expect(screen.getByTestId('e5').textContent).toBe('I am a teapot.');
    expect(screen.getByTestId('e6').textContent).toMatch(/Cannot reach the Orange server.*its address may have changed: copy what is not saved/);
    expect(screen.getByTestId('e7').textContent).toBe('This question was already answered or cancelled.');
    // a link in the paper folder is named as such, not "not a section" or "no outline is waiting"
    expect(screen.getByTestId('e8').textContent).toMatch(/^sections\/method\.tex is a link, or lies outside the paper folder\./);
    expect(screen.getByTestId('e9').textContent).toBe('The scores use an older rubric: re-score the point first.');
    expect(screen.getByTestId('e10').textContent).toBe('This score cannot be reviewed.');
  });

  it('shows the reason of a refused archive entry in words, in every locale', () => {
    const errors = [
      new ApiError(422, 'import.unsafe_member', 'x', { member: 'proj/x', reason: 'link' }),
      new ApiError(422, 'import.unsafe_member', 'x', { member: 'proj/.GIT/config', reason: 'repository_name' }),
    ];
    const { unmount } = render(
      <I18nProvider initialLocale="en">
        <Probe errors={errors} />
      </I18nProvider>,
    );
    expect(screen.getByTestId('e0').textContent).toBe(
      'The archive was refused: the entry proj/x is not allowed (a symbolic link).',
    );
    expect(screen.getByTestId('e1').textContent).toMatch(/another spelling of the “\.git” folder/);
    unmount();
    render(
      <I18nProvider initialLocale="zh-CN">
        <Probe errors={errors} />
      </I18nProvider>,
    );
    expect(screen.getByTestId('e0').textContent).toBe('已拒绝导入此压缩包：其中的条目 proj/x 不被允许（符号链接）。');
    expect(screen.getByTestId('e1').textContent).not.toMatch(/repository_name/);
  });
});
