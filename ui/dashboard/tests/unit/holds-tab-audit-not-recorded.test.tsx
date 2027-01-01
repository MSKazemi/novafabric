/**
 * Holds tab: the server answers `audit_recorded: false` when a hold was placed or
 * released but its audit record was not written. That must not read as plain success.
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const listHolds = vi.fn();
const createHold = vi.fn();
const releaseHold = vi.fn();

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: {
    listHolds: (...a: unknown[]) => listHolds(...a),
    listAssets: vi.fn(async () => ({ assets: [] })),
    createHold: (...a: unknown[]) => createHold(...a),
    releaseHold: (...a: unknown[]) => releaseHold(...a),
  },
}));

import HoldsTab from '@/components/dashboard/tabs/HoldsTab';

const HOLD = {
  hold_id: 'hold-77', registry: 'main', reason: 'litigation', duration_days: null,
  created_at: '2026-10-01T00:00:00', released_at: null,
};
const ONE_HOLD = { total_active: 1, registries: [{ name: 'main', holds: [HOLD] }] };

beforeEach(() => {
  listHolds.mockReset().mockResolvedValue(ONE_HOLD);
  createHold.mockReset();
  releaseHold.mockReset();
});

async function place() {
  render(<HoldsTab refreshTick={0} />);
  await screen.findByText('hold-77');
  fireEvent.change(screen.getByLabelText('Registry'), { target: { value: 'main' } });
  fireEvent.change(screen.getByLabelText('Reason'), { target: { value: 'exam' } });
  fireEvent.click(screen.getByRole('button', { name: 'place hold' }));
  await waitFor(() => expect(listHolds).toHaveBeenCalledTimes(2));
}

async function release() {
  render(<HoldsTab refreshTick={0} />);
  await screen.findByText('hold-77');
  fireEvent.click(screen.getByRole('button', { name: 'release' }));
  fireEvent.click(screen.getByRole('button', { name: 'Release hold' }));
  await waitFor(() => expect(listHolds).toHaveBeenCalledTimes(2));
}

describe('HoldsTab place form', () => {
  it('shows the command that places the same hold', async () => {
    render(<HoldsTab refreshTick={0} />);
    await screen.findByText('hold-77');
    fireEvent.change(screen.getByLabelText('Registry'), { target: { value: 'main' } });
    fireEvent.change(screen.getByLabelText('Reason'), { target: { value: 'SEC exam' } });
    fireEvent.change(screen.getByLabelText('Days (optional)'), { target: { value: '30' } });
    expect(screen.getByText("nova hold create main --reason 'SEC exam' --duration-days 30")).toBeInTheDocument();
  });
});

describe('HoldsTab change without an audit record', () => {
  it('says that a hold was placed and its audit record was not written', async () => {
    createHold.mockResolvedValue({ ...HOLD, hold_id: 'hold-99', audit_recorded: false });
    await place();
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('hold-99 was placed');
    expect(alert.textContent).toContain('audit record was not written');
  });

  it('says that a hold was released and its audit record was not written', async () => {
    listHolds.mockReset()
      .mockResolvedValueOnce(ONE_HOLD)
      .mockResolvedValue({ total_active: 0, registries: [] });
    releaseHold.mockResolvedValue({ released: true, hold_id: 'hold-77', registry: 'main', audit_recorded: false });
    await release();
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('hold-77 was released');
    expect(alert.textContent).toContain('audit record was not written');
  });

  it('keeps the notice until it is dismissed', async () => {
    createHold.mockResolvedValue({ ...HOLD, hold_id: 'hold-99', audit_recorded: false });
    await place();
    await screen.findByRole('alert');
    fireEvent.click(screen.getByRole('button', { name: 'refresh' }));
    await waitFor(() => expect(listHolds).toHaveBeenCalledTimes(3));
    expect(screen.getByRole('alert').textContent).toContain('hold-99');
    fireEvent.click(screen.getByRole('button', { name: 'dismiss' }));
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('shows no notice when the change was recorded', async () => {
    createHold.mockResolvedValue({ ...HOLD, hold_id: 'hold-99' });
    await place();
    expect(screen.queryByRole('alert')).toBeNull();
  });
});
