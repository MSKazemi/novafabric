/**
 * The Admin diagnostics, the WORM check and the collector figures say what they are worth: they
 * have no drill-down and state that, and what was read before an outage is never shown green.
 */
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const doctor = vi.fn();
const collectorStatus = vi.fn();

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: {
    doctor: () => doctor(),
    storageStats: async () => ({ configured: false }),
    collectorStatus: () => collectorStatus(),
    storageManifestChain: async () => ({ configured: true, available: true, entries: [] }),
    storageValidate: async () => ({ ok: true, bucket: 'nova-capsules' }),
  },
}));

import DoctorPanel from '@/components/dashboard/tabs/admin/DoctorPanel';
import StorageTab from '@/components/dashboard/tabs/StorageTab';
import { ToastProvider } from '@/lib/ToastContext';

const flush = () => act(async () => { await new Promise((r) => setTimeout(r, 20)); });
const run = async () => {
  fireEvent.click(screen.getByRole('button', { name: 'nova doctor' }));
  await flush();
};
const okClass = () => screen.getByText('ok').className;

beforeEach(() => {
  doctor.mockReset().mockResolvedValue({ ok: true, checks: [{ name: 'capsule dir', ok: true, detail: '/x' }] });
  collectorStatus.mockReset();
});
afterEach(cleanup);

describe('Admin diagnostics', () => {
  it('says that a check row has nothing to open', async () => {
    render(<DoctorPanel />);
    await run();
    expect(screen.getByText('No drill-down: each row is all the server returns for a check.')).toBeInTheDocument();
  });

  it('keeps no green row from before an outage, until a new run answers', async () => {
    const panel = render(<DoctorPanel serverReachable />);
    await run();
    expect(okClass()).toContain('status-success');

    panel.rerender(<DoctorPanel serverReachable={false} />);
    expect(okClass()).not.toContain('status-success');
    expect(screen.getByTestId('data-state-stale')).toBeInTheDocument();
    expect(screen.getByRole('status', { name: 'Server unreachable' })).toHaveTextContent('not current');

    panel.rerender(<DoctorPanel serverReachable />);
    expect(okClass()).not.toContain('status-success');
    expect(screen.getByRole('status', { name: 'Read before an outage' })).toHaveTextContent('Run nova doctor again');

    await run();
    expect(okClass()).toContain('status-success');
    expect(screen.queryByTestId('data-state-stale')).toBeNull();
  });
});

describe('Storage', () => {
  const view = () => render(<ToastProvider><StorageTab /></ToastProvider>);
  const collector = (over: Record<string, unknown>) =>
    collectorStatus.mockResolvedValue({ detected: true, spool_lag: 3, age_seconds: 900, ...over });
  const tile = (label: string) => screen.getByText(label).parentElement!;

  it('says what the WORM check read, beside its result', async () => {
    collector({ stale: false });
    view();
    await flush();
    expect(screen.queryByTestId('worm-check-limit')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Validate WORM setup' }));
    await flush();
    expect(screen.getByTestId('worm-check-limit')).toHaveTextContent(
      'No drill-down: the check reads the default Object Lock retention of bucket nova-capsules',
    );
  });

  it.each([
    ['a current report', false, null],
    ['an old report', true, 'stale'],
    ['a report of unknown age', null, 'age unknown'],
  ])('marks the spool lag of %s', async (_name, stale, mark) => {
    collector({ stale });
    view();
    await flush();
    const text = tile('Spool lag').textContent ?? '';
    expect(text).toContain('3');
    expect(text.includes('stale')).toBe(mark === 'stale');
    expect(text.includes('age unknown')).toBe(mark === 'age unknown');
  });
});
