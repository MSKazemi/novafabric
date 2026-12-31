/**
 * The resume list of Home is kept in localStorage. A run's command line can hold a
 * prompt or a key, so the entry keeps the program's name only, and what an earlier
 * version stored is removed.
 */
import { cleanup, fireEvent, render, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const KEY_ARGUMENT = 'sk-' + 'notarealkey0123456789';
const PROMPT = 'summarise the salary file';

const run = {
  run_id: 'run-abcdef12', status: 'success', created_at: '2026-09-20T00:00:00Z', finished_at: null,
  duration_ms: 5, exit_code: 0, model_call_count: 0, tool_call_count: 0, mutating_tool_count: 0,
  command: ['/opt/venv/bin/python', 'agent.py', '--api-key', KEY_ARGUMENT, PROMPT],
  novafabric_version: null, capsule_path: '/c/run-abcdef12',
};

vi.mock('@/lib/api', () => ({
  api: {
    searchRuns: async () => ({ items: [run], next_cursor: null, total_approx: 1 }),
    getRun: async (id: string) => ({
      run_id: id, capsule_path: `/c/${id}`, manifest: { run_id: id }, trace: [], model_calls: [],
      tool_calls: [], lineage: [], assets: [], inputs: [], outputs: [],
    }),
    suggestFilterValues: async () => ({ dimension: '', values: [], truncated: false, since: '', until: '' }),
  },
  FILTER_DIMENSIONS: ['status', 'model'],
  getConnection: () => ({ token: null, base: '' }),
  openManagedRunStream: () => ({ close: () => {} }),
  ServeApiError: class ServeApiError extends Error {},
}));

import RunsTab from '@/components/dashboard/tabs/RunsTab';
import { dropStoredInputs, RESUME_KEY } from '@/lib/signOutMemory';

beforeEach(() => {
  localStorage.clear();
  window.history.pushState({}, '', '/dashboard?tab=runs');
  vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(600);
  vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(1024);
  vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockReturnValue(40);
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

describe('the resume list', () => {
  it('stores the program of an opened run and none of its arguments', async () => {
    render(<RunsTab onFlash={() => {}} refreshTick={0} />);
    const row = await waitFor(() => {
      const found = document.querySelector<HTMLElement>('[data-run-row="run-abcdef12"]');
      expect(found).not.toBeNull();
      return found!;
    });
    fireEvent.click(row);

    const stored = localStorage.getItem(RESUME_KEY)!;
    expect(JSON.parse(stored)[0]).toMatchObject({ label: 'Inspecting run run-abcd', meta: 'python · success' });
    const all = JSON.stringify({ ...localStorage });
    for (const part of [KEY_ARGUMENT, PROMPT, 'agent.py', '/opt/venv']) expect(all).not.toContain(part);
  });

  it('removes the list an earlier version stored, commands included', () => {
    localStorage.setItem('novafabric.resume-items', JSON.stringify([{ meta: `agent ${KEY_ARGUMENT}` }]));
    dropStoredInputs();
    expect(JSON.stringify({ ...localStorage })).not.toContain(KEY_ARGUMENT);
  });
});
