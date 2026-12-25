/**
 * Compliance hub run list: a failed read was swallowed (`.catch(() => {})`), so every run
 * picker looked like "there are no runs"; a first page of runs looked like all of them.
 */
import { render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ToastProvider } from '@/lib/ToastContext';

const listRuns = vi.fn();

vi.mock('@/lib/api', () => ({
  api: {
    listRuns: (...a: unknown[]) => listRuns(...a),
  },
  // useMutation imports ServeApiError from the same module.
  ServeApiError: class ServeApiError extends Error {},
}));

import ComplianceTab from '@/components/dashboard/tabs/ComplianceTab';

function page(ids: string[], extra: Record<string, unknown> = {}) {
  return {
    count: ids.length, total: ids.length, has_more: false, limit: 100, offset: 0,
    capsule_dir: '/data', runs: ids.map((run_id) => ({ run_id })), ...extra,
  };
}

function renderHub() {
  return render(
    <ToastProvider>
      <ComplianceTab />
    </ToastProvider>,
  );
}

beforeEach(() => {
  listRuns.mockReset();
  // The default (frameworks) group does not auto-load panels on mount.
  window.history.replaceState({}, '', '/');
});

describe('ComplianceTab run list', () => {
  it('a failed read says it failed', async () => {
    listRuns.mockRejectedValue(new Error('503 Service Unavailable'));
    renderHub();
    expect(await screen.findByTestId('load-failed')).toHaveTextContent('Could not load the run list (503 Service Unavailable)');
  });

  it('an ok:false body is a failure too', async () => {
    listRuns.mockResolvedValue({ ok: false, error: 'capsule dir unreadable' });
    renderHub();
    expect(await screen.findByText(/Could not load the run list/)).toBeTruthy();
  });

  it('a partial page says how many runs exist', async () => {
    listRuns.mockResolvedValue(page(['r1', 'r2'], { has_more: true, total: 250 }));
    renderHub();
    expect(await screen.findByText('Run pickers list the first 2 of 250 runs.')).toBeTruthy();
    expect(screen.queryByText(/Could not load the run list/)).toBeNull();
  });

  it('a complete list adds no note', async () => {
    listRuns.mockResolvedValue(page(['r1']));
    renderHub();
    await waitFor(() => expect(listRuns).toHaveBeenCalled());
    // Let the resolved promise settle before asserting absence.
    await Promise.resolve();
    expect(screen.queryByText(/Could not load the run list/)).toBeNull();
    expect(screen.queryByText(/Run pickers list the first/)).toBeNull();
  });
});
