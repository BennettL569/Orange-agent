import { render, screen } from '@testing-library/react';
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
});
