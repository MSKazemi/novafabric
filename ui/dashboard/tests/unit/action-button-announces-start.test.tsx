/**
 * An action button shows only a spinner while it runs; its label does not change. A screen
 * reader was told how the action ended (the toast region) but not that it had started.
 */
import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import ActionButton from '@/components/ui/ActionButton';
import { ToastProvider } from '@/lib/ToastContext';

const said = () => screen.getByTestId('announcer').textContent;

/** Two buttons that share one pending flag, as export buttons of one mutation do. */
const buttons = (pending: boolean, confirm?: { title: string }) => (
  <ToastProvider>
    <ActionButton onClick={vi.fn()} pending={pending} confirm={confirm}>Scan secrets</ActionButton>
    <ActionButton onClick={vi.fn()} pending={pending}>Diagnose</ActionButton>
  </ToastProvider>
);

describe('an action button', () => {
  it('announces in a polite region that the action it started is in progress', () => {
    const { rerender } = render(buttons(false));
    expect(screen.getByTestId('announcer').getAttribute('aria-live')).toBe('polite');
    fireEvent.click(screen.getByRole('button', { name: 'Scan secrets' }));
    rerender(buttons(true));
    expect(said()).toBe('Scan secrets: in progress.');
  });

  it('says nothing for a button that shares the pending flag but was not pressed', () => {
    const { rerender } = render(buttons(false));
    rerender(buttons(true));
    expect(said()).toBe('');
  });

  it('announces after a confirmation too', () => {
    const { rerender } = render(buttons(false, { title: 'Scan the run?' }));
    fireEvent.click(screen.getByRole('button', { name: 'Scan secrets' }));
    fireEvent.click(screen.getByRole('button', { name: 'Confirm' }));
    rerender(buttons(true, { title: 'Scan the run?' }));
    expect(said()).toBe('Scan secrets: in progress.');
  });

  it('empties the region when the action ends, so the next press is announced again', () => {
    const { rerender } = render(buttons(false));
    fireEvent.click(screen.getByRole('button', { name: 'Scan secrets' }));
    rerender(buttons(true));
    rerender(buttons(false));
    expect(said()).toBe('');
    fireEvent.click(screen.getByRole('button', { name: 'Scan secrets' }));
    rerender(buttons(true));
    expect(said()).toBe('Scan secrets: in progress.');
  });
});
