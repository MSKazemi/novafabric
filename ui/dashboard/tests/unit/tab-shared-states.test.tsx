/**
 * A refused read in a tab reads as refused: it is not shown as an empty list, as "no data" or as
 * a figure.
 */
import { fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mocks = vi.hoisted(() => ({
  costPricing: vi.fn(), costReport: vi.fn(), analyticsSummary: vi.fn(),
  lineageEmitOpenLineage: vi.fn(), getRunSafetyCase: vi.fn(),
}));

vi.mock('@/lib/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api')>()),
  api: { ...mocks, listRuns: vi.fn(async () => ({ runs: [] })) },
}));

import AnalyticsTab from '@/components/dashboard/tabs/AnalyticsTab';
import CostTab from '@/components/dashboard/tabs/CostTab';
import { OpenLineageExportPanel } from '@/components/dashboard/tabs/LineageTab';
import SpineTab from '@/components/dashboard/tabs/SpineTab';

const refused = () => Object.assign(new Error("scope 'read' required"), { status: 403 });

describe('a refused read in a tab', () => {
  beforeEach(() => {
    for (const m of Object.values(mocks)) m.mockReset().mockRejectedValue(refused());
  });

  it('Cost: the price table is refused, not "no pricing entries"', async () => {
    render(<CostTab />);
    expect(await screen.findByText('Refused: the price table')).toBeInTheDocument();
    expect(screen.getByText('Refused: the cost report')).toBeInTheDocument();
    expect(screen.queryByText('no pricing entries')).toBeNull();
  });

  it('Analytics: the summary is refused, not an empty window or zero runs', async () => {
    const { container } = render(<AnalyticsTab />);
    expect(await screen.findByText('Refused: the analytics summary')).toBeInTheDocument();
    expect(screen.getByRole('alert')).toHaveTextContent("scope 'read' required");
    expect(container).not.toHaveTextContent(/No runs in the selected window/);
    expect(screen.queryByText('0')).toBeNull();
  });

  it('Lineage: a refused OpenLineage export is refused, not a failed load', async () => {
    render(<OpenLineageExportPanel runIds={[]} />);
    fireEvent.change(screen.getByLabelText('Run ID'), { target: { value: 'R1' } });
    fireEvent.click(screen.getByRole('button', { name: 'Export events' }));
    expect(await screen.findByText('Refused: the OpenLineage events')).toBeInTheDocument();
  });

  it('Spine: a refused safety case is refused, not a failed load', async () => {
    render(<SpineTab />);
    fireEvent.change(screen.getByPlaceholderText('01JABC…'), { target: { value: 'R1' } });
    fireEvent.click(screen.getByRole('button', { name: 'Build safety-case' }));
    expect(await screen.findByText('Refused: the safety case')).toBeInTheDocument();
  });
});
