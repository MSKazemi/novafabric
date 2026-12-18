/**
 * Issue #276 — a report that carries `notes` (the alert digest with alerting off) shows them,
 * and its empty state no longer reads as "nothing matched".
 */
import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

const fetchReport = vi.fn();
vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: {
    reports: {
      catalog: () => Promise.resolve({ reports: [] }),
      fetch: (...a: unknown[]) => fetchReport(...a),
    },
  },
}));

import ReportsTab from '@/components/dashboard/tabs/ReportsTab';

const NOTE = 'No alert endpoint is configured, so sources record no alert.';
const EMPTY = { columns: ['ts'], rows: [], count: 0 };

describe('ReportsTab notes', () => {
  afterEach(() => { fetchReport.mockReset(); });

  it('shows the note and does not call the empty digest a filter miss', async () => {
    fetchReport.mockImplementation((endpoint: string) =>
      Promise.resolve(endpoint === 'alert-digest' ? { ...EMPTY, notes: [NOTE] } : EMPTY));
    render(<ReportsTab />);
    fireEvent.click(screen.getByRole('button', { name: 'Alert Digest' }));
    expect(await screen.findByRole('note', { name: 'About these rows' })).toHaveTextContent(NOTE);
    expect(screen.getByText('No rows.')).toBeInTheDocument();
    expect(screen.queryByText('No data matches the current filters.')).not.toBeInTheDocument();
  });

  it('drops the note when another report is selected', async () => {
    fetchReport.mockImplementation((endpoint: string) =>
      Promise.resolve(endpoint === 'alert-digest' ? { ...EMPTY, notes: [NOTE] } : EMPTY));
    render(<ReportsTab />);
    fireEvent.click(screen.getByRole('button', { name: 'Alert Digest' }));
    await screen.findByRole('note', { name: 'About these rows' });
    fireEvent.click(screen.getByRole('button', { name: 'Cost Burn' }));
    expect(await screen.findByText('No data matches the current filters.')).toBeInTheDocument();
    expect(screen.queryByRole('note', { name: 'About these rows' })).not.toBeInTheDocument();
  });
});
