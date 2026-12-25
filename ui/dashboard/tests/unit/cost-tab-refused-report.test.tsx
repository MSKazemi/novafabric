/**
 * Review frontend-dashboard-07 (second half) — a refused cost report (`ok:false`, the
 * total withheld as "absent is not zero", ADR-0234) threw `.toFixed` on null and
 * crashed the tab; the per-model chart looked for `model` / `model_name` / `name`
 * while the server's row key is `model_id`, so it had no x axis.
 */
import { render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const costReport = vi.fn();
const costPricing = vi.fn();

vi.mock('@/lib/api', () => ({
  api: {
    costPricing: (...a: unknown[]) => costPricing(...a),
    listRuns: vi.fn(async () => ({ runs: [] })),
    costReport: (...a: unknown[]) => costReport(...a),
  },
}));

import CostTab from '@/components/dashboard/tabs/CostTab';

describe('CostTab', () => {
  beforeEach(() => {
    costReport.mockReset();
    costPricing.mockReset();
    costPricing.mockResolvedValue({ pricing: [], source: 's', note: '' });
  });

  it('shows the source the server reports and the cache-read price', async () => {
    costReport.mockResolvedValue({
      ok: true, backend: 'capsules', run_id: null, days: 7, note: '', totals: null, by_model: [],
    });
    costPricing.mockResolvedValue({
      pricing: [
        { model: 'm-cached', input_price_per_1k_usd: 0.003, output_price_per_1k_usd: 0.015, cached_price_per_1k_usd: 0.0003 },
        { model: 'm-plain', input_price_per_1k_usd: 0.001, output_price_per_1k_usd: 0.002, cached_price_per_1k_usd: null },
      ],
      source: 'merged price catalog (test)', note: '',
    });
    render(<CostTab />);
    await waitFor(() => expect(screen.getByText('merged price catalog (test)')).toBeTruthy());
    expect(screen.getByText('cache read / 1k tokens')).toBeTruthy();
    expect(screen.getByText('$0.00030')).toBeTruthy();
    expect(screen.getByText('not set')).toBeTruthy();
    expect(screen.queryByText(/CostInterceptor/)).toBeNull();
  });

  it('renders a refused report as unknown instead of crashing', async () => {
    costReport.mockResolvedValue({
      ok: true, backend: 'clickhouse', run_id: null, days: 7, note: '',
      totals: { input_tokens: 10, completion_tokens: 5, cost_usd: null },
      by_model: [],
    });
    render(<CostTab />);
    await waitFor(() => expect(screen.getByText(/backend: clickhouse/)).toBeTruthy());
    expect(screen.getByText('unknown')).toBeTruthy();
    expect(screen.queryByText(/\$null/)).toBeNull();
  });

  it('does not crash when the whole totals block is withheld', async () => {
    costReport.mockResolvedValue({
      ok: false, backend: 'none', run_id: null, days: 7, note: '', reason: 'no data',
      totals: null, by_model: [],
    });
    render(<CostTab />);
    await waitFor(() => expect(screen.getByText(/backend: none/)).toBeTruthy());
    expect(screen.getAllByText('unknown').length).toBeGreaterThan(0);
  });

  it('still shows a priced total', async () => {
    costReport.mockResolvedValue({
      ok: true, backend: 'sqlite', run_id: null, days: 7, note: '',
      totals: { input_tokens: 1200, completion_tokens: 5, cost_usd: 0.015 },
      by_model: [],
    });
    render(<CostTab />);
    await waitFor(() => expect(screen.getByText('$0.0150')).toBeTruthy());
  });
});
