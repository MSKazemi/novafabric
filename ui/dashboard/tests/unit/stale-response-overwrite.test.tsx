/**
 * A slower, superseded request must not replace what the newer one showed: the
 * screen would then put one selection's data under another selection's label.
 */
import { act, fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const fetchReport = vi.fn();
const analyticsSummary = vi.fn();
const getRunFile = vi.fn();

vi.mock('@/lib/api', () => ({
  api: {
    reports: {
      catalog: vi.fn(async () => ({ reports: [] })),
      fetch: (...a: unknown[]) => fetchReport(...a),
    },
    analyticsSummary: (...a: unknown[]) => analyticsSummary(...a),
    getRunFile: (...a: unknown[]) => getRunFile(...a),
    listRuns: vi.fn(async () => ({ runs: [] })),
  },
  getConnection: () => ({ token: null, base: 'http://127.0.0.1:4321' }),
}));

import CapsuleInspector from '@/components/capsule/CapsuleInspector';
import AnalyticsTab from '@/components/dashboard/tabs/AnalyticsTab';
import ReportsTab from '@/components/dashboard/tabs/ReportsTab';

function deferred<T>() {
  let resolve!: (v: T) => void;
  let reject!: (e: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

describe('superseded responses', () => {
  beforeEach(() => {
    fetchReport.mockReset();
    analyticsSummary.mockReset();
    getRunFile.mockReset();
  });

  it('Reports: a late answer for the previous report is dropped', async () => {
    const first = deferred<unknown>();
    const second = deferred<unknown>();
    fetchReport.mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);
    render(<ReportsTab />);
    fireEvent.click(screen.getByRole('button', { name: 'Cost Burn' }));
    await act(async () => second.resolve({ columns: ['c'], rows: [{ c: 'cost-row' }], count: 1 }));
    await act(async () => first.resolve({ columns: ['c'], rows: [{ c: 'history-row' }], count: 1 }));
    expect(screen.getByText('cost-row')).toBeTruthy();
    expect(screen.queryByText('history-row')).toBeNull();
  });

  it('Reports: a late failure of the previous report is not shown on the current one', async () => {
    const first = deferred<unknown>();
    fetchReport
      .mockReturnValueOnce(first.promise)
      .mockResolvedValueOnce({ columns: ['c'], rows: [{ c: 'cost-row' }], count: 1 });
    render(<ReportsTab />);
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Cost Burn' }));
    });
    await act(async () => first.reject(new Error('history boom')));
    expect(screen.queryByText(/history boom/)).toBeNull();
    expect(screen.getByText('cost-row')).toBeTruthy();
  });

  const summary = (runs: number) => ({
    totals: { run_count: runs, failed_count: 0, model_call_count: 0, tool_call_count: 0 },
    buckets: [{
      bucket: '2026-12-01', run_count: runs, failed_count: 0, model_call_count: 0,
      tool_call_count: 0, duration_ms_p50: null, duration_ms_p95: null,
    }],
  });

  it('Analytics: a late answer for the previous range is dropped', async () => {
    const wide = deferred<unknown>();
    const narrow = deferred<unknown>();
    analyticsSummary.mockReturnValueOnce(wide.promise).mockReturnValueOnce(narrow.promise);
    render(<AnalyticsTab />);
    fireEvent.click(screen.getByRole('button', { name: '7d' }));
    await act(async () => narrow.resolve(summary(7)));
    await act(async () => wide.resolve(summary(3000)));
    expect(screen.queryByText('3000')).toBeNull();
    expect(screen.getByText('last 7 days')).toBeTruthy();
  });

  it('Analytics: numbers kept after a failed range switch keep their own range label', async () => {
    analyticsSummary
      .mockResolvedValueOnce(summary(3000))
      .mockRejectedValueOnce(new Error('boom'));
    await act(async () => {
      render(<AnalyticsTab />);
    });
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: '7d' }));
    });
    expect(screen.getByText('boom')).toBeTruthy();
    expect(screen.getByText('last 30 days')).toBeTruthy();
    expect(screen.queryByText('last 7 days')).toBeNull();
  });

  it('Capsule inspector: a late file answer is not shown under another file', async () => {
    const slow = deferred<unknown>();
    const fast = deferred<unknown>();
    getRunFile.mockReturnValueOnce(slow.promise).mockReturnValueOnce(fast.promise);
    render(
      <CapsuleInspector
        capsuleData={{
          capsule: { run_id: '01LIVE00000000000000000001', schema_version: '0.1.0' },
          capsuleYaml: '',
          modelCalls: [],
          toolCalls: [],
          trace: [],
          inputs: [
            { name: 'big.txt', size_bytes: 10 },
            { name: 'small.txt', size_bytes: 1 },
          ],
        }}
      />,
    );
    fireEvent.click(screen.getByRole('button', { name: /big\.txt/ }));
    fireEvent.click(screen.getByRole('button', { name: /small\.txt/ }));
    await act(async () => fast.resolve({ filename: 'small.txt', content: 'SMALL BODY' }));
    await act(async () => slow.resolve({ filename: 'big.txt', content: 'BIG BODY' }));
    expect(screen.getByText('SMALL BODY')).toBeTruthy();
    expect(screen.queryByText('BIG BODY')).toBeNull();
  });
});
