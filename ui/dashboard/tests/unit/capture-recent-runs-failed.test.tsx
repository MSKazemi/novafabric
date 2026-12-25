/**
 * Capture tab: a failed recent-runs read hid the "Recent capsules" section, which looks
 * the same as a store with no capsules. It now says the read failed.
 */
import { render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const listRuns = vi.fn();

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: {
    listRuns: (...a: unknown[]) => listRuns(...a),
    listAdapters: async () => ({ adapters: [], count: 0 }),
  },
}));

import CaptureTab from '@/components/dashboard/tabs/CaptureTab';

beforeEach(() => {
  listRuns.mockReset();
});

describe('CaptureTab recent capsules', () => {
  it('a failed read says so instead of hiding the section', async () => {
    listRuns.mockRejectedValue(new Error('502 Bad Gateway'));
    render(<CaptureTab />);
    expect(await screen.findByRole('alert')).toHaveTextContent(/Could not load the recent capsules.*502 Bad Gateway/);
    expect(screen.getByText('Recent capsules')).toBeTruthy();
  });

  it('an ok:false body is a failed read too', async () => {
    listRuns.mockResolvedValue({ ok: false, error: 'store unavailable' });
    render(<CaptureTab />);
    expect(await screen.findByRole('alert')).toHaveTextContent(/Could not load the recent capsules.*the server reported a failure/);
  });

  it('a good read lists the runs and shows no failure', async () => {
    listRuns.mockResolvedValue({ runs: [{ run_id: 'run-123' }] });
    render(<CaptureTab />);
    expect(await screen.findByText('run-123')).toBeTruthy();
    expect(screen.queryByText(/Could not load the recent capsules/)).toBeNull();
  });

  it('an empty good read still shows no section and no failure', async () => {
    listRuns.mockResolvedValue({ runs: [] });
    render(<CaptureTab />);
    await waitFor(() => expect(listRuns).toHaveBeenCalled());
    expect(screen.queryByText('Recent capsules')).toBeNull();
    expect(screen.queryByText(/Could not load the recent capsules/)).toBeNull();
  });
});
