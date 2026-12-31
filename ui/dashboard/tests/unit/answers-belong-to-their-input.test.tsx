/**
 * A verdict is shown only while the form still holds what it was asked about. It used to
 * stay on screen after an edit, and read as the verdict on the new input.
 */
import { act, cleanup, fireEvent, render, renderHook, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

const auditVerify = vi.fn();
vi.mock('@/lib/api', async (original) => ({
  ...(await original<typeof import('@/lib/api')>()),
  api: { auditVerify: (...a: unknown[]) => auditVerify(...a) },
}));

import AuditVerifyPanel from '@/components/dashboard/tabs/compliance/AuditVerifyPanel';
import { useAskedFor } from '@/lib/useAskedFor';

afterEach(cleanup);

describe('useAskedFor', () => {
  it('matches only the inputs that were asked for', () => {
    const { result, rerender } = renderHook(({ id }) => useAskedFor([id]), { initialProps: { id: 'a' } });
    expect(result.current.matches).toBe(false);
    act(() => result.current.remember());
    expect(result.current.matches).toBe(true);
    rerender({ id: 'b' });
    expect(result.current.matches).toBe(false);
    rerender({ id: 'a' });
    expect(result.current.matches).toBe(true);
  });

  it('can start as the answer to the first load', () => {
    const { result } = renderHook(() => useAskedFor(['', 7], ['', 7]));
    expect(result.current.matches).toBe(true);
  });
});

it('drops the report verdict when the report is edited', async () => {
  auditVerify.mockResolvedValue({ ok: true, valid: true, errors: [], report_id: 'r-1' });
  render(<AuditVerifyPanel />);
  const box = screen.getByLabelText('AuditReport JSON');
  fireEvent.change(box, { target: { value: '{"report_id": "r-1"}' } });
  fireEvent.click(screen.getByRole('button', { name: 'Verify' }));
  expect(await screen.findByText('well-formed')).toBeTruthy();

  fireEvent.change(box, { target: { value: '{"report_id": "r-2"}' } });
  expect(screen.queryByText('well-formed')).toBeNull();
});
