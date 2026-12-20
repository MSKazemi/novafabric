/**
 * The report and analytics views say how many runs have a seal that does not
 * verify, and how many sealed runs were not checked, beside the numbers.
 */
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const analyticsSummary = vi.fn();
const fetchReport = vi.fn();

vi.mock('@/lib/api', () => ({
  api: {
    analyticsSummary: (...a: unknown[]) => analyticsSummary(...a),
    reports: {
      catalog: () => Promise.resolve({ reports: [] }),
      fetch: (...a: unknown[]) => fetchReport(...a),
    },
  },
}));

import ReportsTab from '@/components/dashboard/tabs/ReportsTab';
import AnalyticsTab from '@/components/dashboard/tabs/AnalyticsTab';
import AggregateStrip from '@/components/dashboard/tabs/runs/AggregateStrip';

const INVALID = /2 runs have a seal that does not verify/;
const UNCHECKED = /5 sealed runs were not checked/;

const summary = (extra: Record<string, number> = {}) => ({
  buckets: [{
    bucket: '2026-12-01', run_count: 9, failed_count: 0, model_call_count: 0, tool_call_count: 0,
    duration_ms_p50: 1, duration_ms_p95: 1, duration_ms_max: 1, duration_samples: 9,
  }],
  totals: { run_count: 9, failed_count: 0, model_call_count: 0, tool_call_count: 0 },
  since: null, until: null,
  aggregate: { computable: true, value: {}, notes: {} },
  ...extra,
});

const report = (extra: Record<string, number> = {}) => ({
  columns: ['run_id'], rows: [{ run_id: 'R1' }], count: 1, ...extra,
});

const counts = { seal_invalid_count: 2, seal_unchecked_count: 5 };
const stripProps = {
  since: '', until: '', filterText: '', statusFilter: 'all', search: '', refreshTick: 0,
};

beforeEach(() => {
  analyticsSummary.mockReset();
  fetchReport.mockReset();
});

describe('reports view', () => {
  it('states both counts beside the rows', async () => {
    fetchReport.mockResolvedValue(report(counts));
    render(<ReportsTab />);
    expect(await screen.findByText(INVALID)).toBeInTheDocument();
    expect(screen.getByText(UNCHECKED)).toBeInTheDocument();
  });

  it.each([
    ['Cost Burn', 'cost-burn'],
    ['Throughput', 'throughput'],
  ])('states both counts on the %s report', async (label, endpoint) => {
    fetchReport.mockImplementation((name: string) =>
      Promise.resolve(report(name === endpoint ? counts : {})),
    );
    render(<ReportsTab />);
    await userEvent.setup().click(screen.getByText(label, { selector: 'span' }));
    expect(await screen.findByText(INVALID)).toBeInTheDocument();
    expect(screen.getByText(UNCHECKED)).toBeInTheDocument();
  });

  it('drops the notice when another report is selected', async () => {
    fetchReport.mockResolvedValueOnce(report(counts)).mockResolvedValue(report());
    render(<ReportsTab />);
    await screen.findByText(INVALID);
    await userEvent.setup().click(screen.getByText('Executive Summary'));
    await waitFor(() => expect(screen.queryByText(INVALID)).not.toBeInTheDocument());
  });
});

describe('analytics views', () => {
  it('states both counts on the analytics tab', async () => {
    analyticsSummary.mockResolvedValue(summary(counts));
    render(<AnalyticsTab />);
    expect(await screen.findByText(INVALID)).toBeInTheDocument();
    expect(screen.getByText(UNCHECKED)).toBeInTheDocument();
  });

  it('states the invalid runs on the runs aggregate strip', async () => {
    analyticsSummary.mockResolvedValue(summary({ seal_invalid_count: 1 }));
    render(<AggregateStrip {...stripProps} />);
    expect(await screen.findByRole('alert')).toHaveTextContent(
      '1 run has a seal that does not verify',
    );
  });

  it('adds nothing when the answer carries no count', async () => {
    analyticsSummary.mockResolvedValue(summary());
    render(<AggregateStrip {...stripProps} />);
    await screen.findByTestId('aggregate-totals');
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });
});
