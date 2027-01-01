/**
 * The resume list of Home is kept in the browser, so after an upgrade or a
 * rollback of the console it can hold what another version wrote. Home shows the
 * entries it can read and open, and never breaks on the rest.
 */
import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('@/lib/api', () => ({
  api: {
    getStats: () => new Promise(() => {}),
    listRuns: () => new Promise(() => {}),
    listEvidence: () => new Promise(() => {}),
  },
  getConnection: () => ({ token: null, base: 'http://127.0.0.1:4321' }),
}));

import HomeTab from '@/components/dashboard/tabs/HomeTab';
import { RESUME_KEY } from '@/lib/signOutMemory';

const readable = { tab: 'runs', label: 'Inspecting run run-abcd', meta: 'python · success', icon: '▶' };

function home(stored: string, onNavigate = vi.fn()) {
  localStorage.setItem(RESUME_KEY, stored);
  render(<HomeTab onNavigate={onNavigate} />);
  return onNavigate;
}

describe('the resume list written by another console version', () => {
  beforeEach(() => {
    localStorage.clear();
    vi.stubGlobal('fetch', vi.fn(async () => { throw new Error('offline'); }));
  });
  afterEach(() => vi.unstubAllGlobals());

  it.each([
    ['not JSON', 'run-abcd'],
    ['a string', '"run-abcd"'],
    ['another shape', '{"version":3,"items":[]}'],
    ['nothing at all', 'null'],
  ])('reads %s as an empty list', (_what, stored) => {
    home(stored);
    expect(screen.getByText(/Nothing to resume yet/)).toBeTruthy();
  });

  it('keeps the entries it can open and leaves out the rest', () => {
    const onNavigate = home(JSON.stringify([
      null,
      'run-abcd',
      { ...readable, tab: 'a-tab-of-a-newer-console', label: 'newer' },
      { ...readable, label: { text: 'not a string' } },
      readable,
    ]));
    expect(screen.queryByText('newer')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: /Inspecting run run-abcd/ }));
    expect(onNavigate).toHaveBeenCalledWith('runs');
  });
});
