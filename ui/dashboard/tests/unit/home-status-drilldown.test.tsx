/**
 * Each count in Home's status line opens the list it is taken from, or says why it cannot:
 * the failed count is every run that is not a success, which Runs cannot filter for.
 */
import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

const stats = vi.hoisted(() => ({ value: {} as Record<string, unknown> }));

vi.mock('@/lib/api', async (original) => ({
  ...(await original<typeof import('@/lib/api')>()),
  api: {
    getStats: async () => ({
      run_count: 9, failed_run_count: 2, passed_run_count: 7, incomplete_run_count: 1,
      asset_count: 4, pending_eval_count: 3, production_asset_count: 1, ...stats.value,
    }),
    listRuns: async () => ({ runs: [] }),
    listEvidence: () => new Promise(() => {}),
  },
  getConnection: () => ({ token: '', base: 'http://nova.test' }),
}));

import HomeTab from '@/components/dashboard/tabs/HomeTab';

afterEach(() => {
  cleanup();
  stats.value = {};
});

describe('the counts in the Home status line', () => {
  it.each([
    ['2 failed runs', 'runs'],
    ['1 capture incomplete', 'runs'],
    ['3 pending eval', 'registry'],
  ])('%s opens %s', async (label, tab) => {
    const opened = vi.fn();
    render(<HomeTab onNavigate={opened} />);
    (await screen.findByRole('button', { name: label })).click();
    expect(opened.mock.calls).toEqual([[tab]]);
  });

  it('says what each count counts and what it cannot filter', async () => {
    render(<HomeTab onNavigate={() => {}} />);
    const what = (await screen.findByText('What these counts mean')).closest('details')!;
    expect(what.textContent).toContain('every run whose recorded status is not success');
    expect(what.textContent).toContain('still running');
    expect(what.textContent).toContain('assets in staging');
    expect(what.textContent).toContain('says nothing about its integrity');
  });

  it('offers no button for a count of zero', async () => {
    stats.value = { failed_run_count: 0, pending_eval_count: 0, incomplete_run_count: 0 };
    render(<HomeTab onNavigate={() => {}} />);
    expect(await screen.findByText('No failed runs')).toBeTruthy();
    expect(screen.queryByRole('button', { name: /^(No|\d+) (failed run|pending eval)/ })).toBeNull();
  });
});
