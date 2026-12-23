/** A manifest may name two tools alike, so the tool name alone is not a React key. */
import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

const report = {
  ok: true, server_name: 's', overall_risk_level: 'HIGH', total_findings: 2,
  tools: [0, 1].map(() => ({
    tool_name: 'unknown', risk_score: 5, highest_severity: 'HIGH',
    findings: [{ severity: 'HIGH', message: 'bad tool' }],
  })),
};

vi.mock('@/lib/api', () => ({
  api: { mcpScan: vi.fn(async () => report), mcpRiskReport: vi.fn(async () => report) },
}));

import MCPRiskReportPanel from '@/components/dashboard/tabs/infra/MCPRiskReportPanel';
import MCPScanPanel from '@/components/dashboard/tabs/infra/MCPScanPanel';

afterEach(() => {
  vi.restoreAllMocks();
});

describe.each([
  ['scan', MCPScanPanel, 'Scan Manifest'],
  ['risk report', MCPRiskReportPanel, 'Generate Report'],
] as const)('MCP %s panel', (_name, Panel, button) => {
  it('lists same-named tools without a duplicate key warning', async () => {
    const error = vi.spyOn(console, 'error');
    render(<Panel />);
    fireEvent.click(screen.getByRole('button', { name: button }));
    expect(await screen.findAllByText('unknown')).toHaveLength(2);
    expect(error.mock.calls.filter(c => String(c[0]).includes('same key'))).toEqual([]);
  });
});
