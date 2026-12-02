/**
 * The shared CopyButton announces its result to screen readers (WCAG 4.1.3).
 *
 * Acceptance criteria pinned here:
 * - A polite live region is mounted before any click (a region added together
 *   with its text is often not spoken) and has no `status` role, so views with
 *   their own status region still hold exactly one.
 * - A successful copy is announced; a failed one (Clipboard API missing or
 *   refused) says to copy the text manually.
 * - The message belongs to the text that was copied: it is gone once the
 *   button's text changes, and a copy that finishes after the text changed
 *   announces nothing for the new text.
 * - The "Copied" state ends after COPIED_MS, and an earlier click's timer does
 *   not cut a later confirmation short.
 * - The accessible name stays `<label> <text>` after a click.
 * - Copying the same text twice changes the live region's text again, so the
 *   second result is announced too.
 */
import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import CopyButton, { COPIED_MS, COPY_FAILED_MESSAGE, COPY_OK_MESSAGE } from '@/components/ui/CopyButton';

const clipboardDescriptor = Object.getOwnPropertyDescriptor(navigator, 'clipboard');

function setClipboard(value: unknown) {
  Object.defineProperty(navigator, 'clipboard', { configurable: true, value });
}

afterEach(() => {
  vi.useRealTimers();
  if (clipboardDescriptor) Object.defineProperty(navigator, 'clipboard', clipboardDescriptor);
  else Reflect.deleteProperty(navigator, 'clipboard');
});

const announcement = () => screen.getByTestId('copy-announcement');

/** Click and let the clipboard promise settle. */
async function click(name: string) {
  await act(async () => { fireEvent.click(screen.getByRole('button', { name })); });
}

describe('CopyButton', () => {
  it('has an always-mounted polite live region without a status role', () => {
    render(<CopyButton text="nova verify ./run" label="CLI" />);
    const region = announcement();
    expect(region).toHaveAttribute('aria-live', 'polite');
    expect(region).toHaveAttribute('aria-atomic', 'true');
    expect(region).toHaveTextContent('');
    expect(screen.queryByRole('status')).toBeNull();
  });

  it('announces a successful copy and keeps its accessible name', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    setClipboard({ writeText });
    render(<CopyButton text="nova verify ./run" label="CLI" />);
    await click('CLI nova verify ./run');
    expect(writeText).toHaveBeenCalledWith('nova verify ./run');
    expect(announcement()).toHaveTextContent(COPY_OK_MESSAGE);
    const button = screen.getByRole('button', { name: 'CLI nova verify ./run' });
    expect(button).toHaveTextContent('Copied');
  });

  it('falls back to a manual-copy message when the Clipboard API is missing', async () => {
    setClipboard(undefined);
    render(<CopyButton text="nova doctor" />);
    await click('Copy nova doctor');
    expect(announcement()).toHaveTextContent(COPY_FAILED_MESSAGE);
    const button = screen.getByRole('button', { name: 'Copy nova doctor' });
    expect(button).toHaveTextContent('Copy manually');
    expect(button).toHaveAttribute('title', COPY_FAILED_MESSAGE);
  });

  it('falls back to a manual-copy message when the clipboard write is refused', async () => {
    setClipboard({ writeText: vi.fn().mockRejectedValue(new DOMException('denied', 'NotAllowedError')) });
    render(<CopyButton text="nova doctor" />);
    await click('Copy nova doctor');
    expect(announcement()).toHaveTextContent(COPY_FAILED_MESSAGE);
  });

  it('ties the message to the copied text: a new text clears it', async () => {
    setClipboard(undefined);
    const { rerender } = render(<CopyButton text="nova doctor" />);
    await click('Copy nova doctor');
    expect(announcement()).toHaveTextContent(COPY_FAILED_MESSAGE);
    rerender(<CopyButton text="nova support-bundle" />);
    expect(announcement()).toHaveTextContent('');
    expect(screen.getByRole('button', { name: 'Copy nova support-bundle' })).toHaveTextContent('Copy');
  });

  it('does not announce a copy that finished after the text changed', async () => {
    let resolve: () => void = () => {};
    setClipboard({ writeText: vi.fn(() => new Promise<void>(r => { resolve = r; })) });
    const { rerender } = render(<CopyButton text="old command" />);
    fireEvent.click(screen.getByRole('button', { name: 'Copy old command' }));
    rerender(<CopyButton text="new command" />);
    await act(async () => { resolve(); });
    expect(announcement()).toHaveTextContent('');
  });

  it('changes the live region on a repeated copy of the same text', async () => {
    setClipboard({ writeText: vi.fn().mockResolvedValue(undefined) });
    render(<CopyButton text="nova doctor" />);
    await click('Copy nova doctor');
    const first = announcement().textContent;
    await click('Copy nova doctor');
    const second = announcement().textContent;
    expect(second).not.toBe(first);
    expect(announcement()).toHaveTextContent(COPY_OK_MESSAGE);
    await click('Copy nova doctor');
    expect(announcement().textContent).not.toBe(second);
  });

  it('changes the live region on a repeated failed copy too', async () => {
    setClipboard(undefined);
    render(<CopyButton text="nova doctor" />);
    await click('Copy nova doctor');
    const first = announcement().textContent;
    await click('Copy nova doctor');
    expect(announcement().textContent).not.toBe(first);
    expect(announcement()).toHaveTextContent(COPY_FAILED_MESSAGE);
  });

  it('ends the Copied state after COPIED_MS, measured from the latest click', async () => {
    vi.useFakeTimers();
    setClipboard({ writeText: vi.fn().mockResolvedValue(undefined) });
    render(<CopyButton text="abc" label="ID" />);
    await click('ID abc');
    expect(announcement()).toHaveTextContent(COPY_OK_MESSAGE);

    await act(async () => { vi.advanceTimersByTime(COPIED_MS - 400); });
    await click('ID abc');
    // The first click's timer would have fired here; the second click's confirmation stays.
    await act(async () => { vi.advanceTimersByTime(600); });
    expect(announcement()).toHaveTextContent(COPY_OK_MESSAGE);
    expect(screen.getByRole('button', { name: 'ID abc' })).toHaveTextContent('Copied');

    await act(async () => { vi.advanceTimersByTime(COPIED_MS); });
    expect(announcement()).toHaveTextContent('');
    expect(screen.getByRole('button', { name: 'ID abc' })).toHaveTextContent('ID');
  });
});
