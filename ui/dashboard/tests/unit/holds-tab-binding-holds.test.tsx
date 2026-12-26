/**
 * Holds tab: a retention binding with `legal_hold: true` holds evidence too. The tab listed
 * registry holds only, so it said "No active holds" while such a binding was in force. An
 * unknown state (unreadable policy, or a server that does not report it) is never "none".
 */
import { render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const listHolds = vi.fn();

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: {
    listHolds: (...a: unknown[]) => listHolds(...a),
    listAssets: vi.fn(async () => ({ assets: [] })),
    releaseHold: vi.fn(),
    createHold: vi.fn(),
  },
}));

import HoldsTab from '@/components/dashboard/tabs/HoldsTab';
import { holdBadgeCount } from '@/lib/holdSummary';

const binding = { hold_id: 'binding:prod/keep-7y', registry: 'prod', binding_id: 'keep-7y' };
const unread = { registry: 'eu', binding_id: null, reason: 'the retention policy cannot be read' };
const hold = {
  hold_id: 'hold-77', registry: 'main', reason: 'litigation', duration_days: null,
  created_at: '2026-10-01T00:00:00', released_at: null,
};
const served = (over: Record<string, unknown> = {}) => ({
  total_active: 0, registries: [], binding_holds: [], binding_holds_unknown: [], ...over,
});

const show = async (answer: unknown, onCountChange = vi.fn()) => {
  listHolds.mockResolvedValue(answer);
  const view = render(<HoldsTab refreshTick={0} onCountChange={onCountChange} />);
  await screen.findByRole('button', { name: 'refresh' });
  return { text: view.container.textContent!, onCountChange };
};

beforeEach(() => {
  listHolds.mockReset();
});

describe('HoldsTab binding holds', () => {
  it('says "no active holds" only when neither kind of hold exists', async () => {
    const { text, onCountChange } = await show(served());
    expect(text).toContain('No active legal holds');
    expect(screen.getByText('No active holds.')).toBeTruthy();
    expect(screen.queryByRole('list', { name: 'Retention bindings with a legal hold' })).toBeNull();
    await waitFor(() => expect(onCountChange).toHaveBeenCalledWith(0));
  });

  it('lists a binding hold and never says that there is no hold', async () => {
    const { text, onCountChange } = await show(served({ binding_holds: [binding] }));
    const list = screen.getByRole('list', { name: 'Retention bindings with a legal hold' });
    expect(within(list).getByText('binding:prod/keep-7y')).toBeTruthy();
    expect(within(list).queryByRole('button')).toBeNull();
    expect(text).toContain('No active registry holds · 1 retention binding with a legal hold');
    expect(text).not.toContain('No active holds.');
    expect(text).not.toContain('No active legal holds');
    await waitFor(() => expect(onCountChange).toHaveBeenCalledWith(undefined));
  });

  it('counts both kinds apart', async () => {
    const { text } = await show(served({
      total_active: 1, registries: [{ name: 'main', holds: [hold] }],
      binding_holds: [binding, { ...binding, hold_id: 'binding:prod/b', binding_id: 'b' }],
    }));
    expect(text).toContain('1 active legal hold across 1 registry · 2 retention bindings with a legal hold');
  });

  it('says what could not be read, and no count of zero', async () => {
    const { text, onCountChange } = await show(served({ binding_holds_unknown: [unread] }));
    expect(text).toContain('No active registry holds · holds of retention bindings not known');
    expect(text).toContain('eu: the retention policy cannot be read');
    expect(text).not.toContain('No active holds.');
    await waitFor(() => expect(onCountChange).toHaveBeenCalledWith(undefined));
  });

  it('names a location that belongs to no registry', async () => {
    const { text } = await show(served({ binding_holds_unknown: [{ ...unread, registry: '*' }] }));
    expect(text).toContain('a hold location: the retention policy cannot be read');
  });

  it('treats an answer without the two lists as not known', async () => {
    const { text, onCountChange } = await show({ total_active: 0, registries: [] });
    expect(text).toContain('holds of retention bindings not known');
    expect(text).toContain('This server does not report the holds of retention bindings');
    expect(text).not.toContain('No active holds.');
    await waitFor(() => expect(onCountChange).toHaveBeenCalledWith(undefined));
  });
});

describe('holdBadgeCount', () => {
  it('shows a zero only when nothing at all can hold', () => {
    expect(holdBadgeCount(served())).toBe(0);
    expect(holdBadgeCount(served({ total_active: 2, binding_holds_unknown: [unread] }))).toBe(2);
    expect(holdBadgeCount(served({ binding_holds: [binding] }))).toBeUndefined();
    expect(holdBadgeCount(served({ binding_holds_unknown: [unread] }))).toBeUndefined();
    expect(holdBadgeCount({ total_active: 0, registries: [] })).toBeUndefined();
  });
});
