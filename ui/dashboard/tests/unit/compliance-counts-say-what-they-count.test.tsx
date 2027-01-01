/**
 * - A control whose evidence this version does not capture was drawn as a failed one.
 * - A truncated permission list read as the run's totals.
 */
import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

const auditReport = vi.fn();
const getToolPermissionEvents = vi.fn();

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: {
    auditReport: (...a: unknown[]) => auditReport(...a),
    getToolPermissionEvents: (...a: unknown[]) => getToolPermissionEvents(...a),
  },
}));

import AuditPanel from '@/components/dashboard/tabs/compliance/AuditPanel';
import ToolPermissionPanel from '@/components/dashboard/tabs/compliance/ToolPermissionPanel';

function load(button: string): void {
  fireEvent.change(screen.getByLabelText('Capsule run ID'), { target: { value: 'run-1' } });
  fireEvent.click(screen.getByRole('button', { name: button }));
}

describe('compliance counts', () => {
  it('an uncaptured control is counted as not captured, not drawn as failed', async () => {
    auditReport.mockResolvedValue({
      overall_score: 1,
      total_controls: 2,
      covered_controls: 1,
      partial_controls: 0,
      missing_controls: 0,
      coverages: [
        { control_id: 'A', control_title: 'kept', status: 'covered' },
        { control_id: 'B', control_title: 'unseen', status: 'not_applicable' },
      ],
    });
    render(<AuditPanel runIds={[]} />);
    load('Run Audit');
    expect(await screen.findByText('1 not captured')).toBeTruthy();
    expect(screen.queryByText('✗')).toBeNull();
  });

  it('a truncated permission list says how many events there are', async () => {
    getToolPermissionEvents.mockResolvedValue({
      run_id: 'run-1', events: [], events_total: 12_000, events_truncated: true,
    });
    render(<ToolPermissionPanel runIds={[]} />);
    load('Load');
    expect(await screen.findByText(/0 of 12000 events listed/)).toBeTruthy();
  });
});
