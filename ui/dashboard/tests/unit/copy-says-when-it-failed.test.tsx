/**
 * A button says "copied" only when the clipboard took the text. A refused or missing
 * clipboard (a console served over plain HTTP) is said, not passed over.
 */
import { act, fireEvent, render, renderHook, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { OpenLineageExportPanel } from '@/components/dashboard/tabs/LineageTab';
import { COPY_FAILED_MESSAGE, COPY_OK_MESSAGE } from '@/components/ui/CopyButton';
import { useCopyText } from '@/lib/useCopyText';

const emit = vi.fn();
vi.mock('@/lib/api', async (original) => ({
  ...(await original<typeof import('@/lib/api')>()),
  api: { lineageEmitOpenLineage: (...a: unknown[]) => emit(...a) },
}));

const clipboard = (writeText: unknown) =>
  Object.defineProperty(navigator, 'clipboard', { configurable: true, value: writeText ? { writeText } : undefined });

afterEach(() => clipboard(vi.fn()));

describe('useCopyText', () => {
  it('reads copied after the clipboard took the text', async () => {
    clipboard(vi.fn(async () => {}));
    const { result } = renderHook(() => useCopyText());
    await act(() => result.current.copy('a', 'row-1'));
    expect(result.current.stateOf('row-1')).toBe('copied');
    expect(result.current.stateOf('row-2')).toBe('idle');
    expect(result.current.message).toBe(COPY_OK_MESSAGE);
  });

  it.each([
    ['refuses', vi.fn(async () => { throw new Error('denied'); })],
    ['is missing', null],
  ])('reads failed when the clipboard %s', async (_, writeText) => {
    clipboard(writeText);
    const { result } = renderHook(() => useCopyText());
    await act(() => result.current.copy('a'));
    expect(result.current.stateOf()).toBe('failed');
    expect(result.current.message).toBe(COPY_FAILED_MESSAGE);
  });
});

describe('OpenLineage export', () => {
  it('does not say copied when nothing was copied', async () => {
    emit.mockResolvedValue({ ok: true, event_count: 1, events: [{ eventType: 'COMPLETE' }] });
    clipboard(vi.fn(async () => { throw new Error('denied'); }));
    render(<OpenLineageExportPanel runIds={['run-a']} />);
    fireEvent.change(screen.getByLabelText('Run ID'), { target: { value: 'run-a' } });
    fireEvent.click(screen.getByRole('button', { name: 'Export events' }));
    fireEvent.click(await screen.findByRole('button', { name: 'copy JSON' }));
    expect(await screen.findByRole('button', { name: 'copy failed' })).toBeTruthy();
    expect(screen.queryByText('copied!')).toBeNull();
  });
});
