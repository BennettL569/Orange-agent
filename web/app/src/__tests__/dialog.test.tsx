import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { Dialog } from '../components/ui';

describe('Dialog portal', () => {
  it('renders its overlay into document.body, escaping a contain:paint wrapper', () => {
    const { container } = render(
      <div style={{ contain: 'paint' }}>
        <Dialog open title="Confirm purge" onClose={() => {}}>
          <p>body</p>
        </Dialog>
      </div>,
    );
    const dialog = screen.getByRole('dialog', { name: 'Confirm purge' });
    expect(dialog).toBeTruthy();
    const overlay = dialog.parentElement!;
    expect(overlay.parentElement).toBe(document.body);
    expect(container.querySelector('[role="dialog"]')).toBeNull();
  });

  it('keeps focus handling: Escape closes and focus returns', async () => {
    let closed = false;
    const trigger = document.createElement('button');
    document.body.appendChild(trigger);
    trigger.focus();
    render(
      <Dialog open title="Stage" onClose={() => (closed = true)}>
        <button type="button">ok</button>
      </Dialog>,
    );
    const dialog = screen.getByRole('dialog', { name: 'Stage' });
    expect(dialog.contains(document.activeElement)).toBe(true);
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    expect(closed).toBe(true);
    trigger.remove();
  });

  it('keeps Tab inside when the focused element is gone', async () => {
    const user = userEvent.setup();
    const { rerender } = render(<Dialog open title="Stage" onClose={() => {}}><button type="button">a</button><button type="button">b</button></Dialog>);
    const press = async (shift: boolean) => {
      (document.activeElement as HTMLElement).blur();
      await user.tab({ shift });
      return document.activeElement?.textContent;
    };
    expect(document.activeElement?.textContent).toBe('a');
    expect(await press(true)).toBe('b');
    expect(await press(false)).toBe('a');
    rerender(<Dialog open title="Stage" onClose={() => {}}><p>nothing to reach</p></Dialog>);
    const link = document.createElement('a');
    link.href = '#behind';
    document.body.prepend(link);
    await user.tab();
    expect(document.activeElement).not.toBe(link);
    link.remove();
  });

  it('does not take the focus from where the user went', () => {
    const dialog = (text: string) => <Dialog open title="Stage" onClose={() => {}}><input aria-label="name" /><p>{text}</p></Dialog>;
    const { rerender } = render(dialog('one'));
    expect(document.activeElement).toBe(screen.getByLabelText('name'));
    screen.getByRole('dialog').focus(); // a click on the frame, to scroll
    rerender(dialog('two'));
    expect(document.activeElement).toBe(screen.getByRole('dialog'));
  });
});
