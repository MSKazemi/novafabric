/**
 * NIST AI RMF panel: the bars are the server's function scores, and a count (MG-2.2) is
 * shown as a count. The panel read metric fields the server never sends, so it drew no
 * bar at all, and it would have averaged a count as a score.
 */
import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

const exportNistRmf = vi.fn();

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: { exportNistRmf: (...a: unknown[]) => exportNistRmf(...a) },
}));

import NISTRMFExportPanel from '@/components/dashboard/tabs/compliance/NISTRMFExportPanel';

describe('NISTRMFExportPanel scores', () => {
  it('draws the server scores and shows the count apart from them', async () => {
    exportNistRmf.mockResolvedValue({
      ok: true, run_id: 'run-a', risk_level: 'critical', overall_score: 0.2,
      govern_score: 0, map_score: null, measure_score: null, manage_score: 0.4,
      metrics: [
        { metric_id: 'MG-2.2', name: 'PII Redaction Records', rmf_function: 'MANAGE', value: 12, unit: 'count' },
        { metric_id: 'MG-4.1', name: 'Lifecycle Management Score', rmf_function: 'MANAGE', value: 0.4, unit: 'score_0_1' },
      ],
      missing_evidence: [], generated_at: '2026-12-11T00:00:00Z', note: '',
    });
    render(<NISTRMFExportPanel runIds={[]} />);
    fireEvent.change(screen.getByLabelText('Run ID'), { target: { value: 'run-a' } });
    fireEvent.click(screen.getByRole('button', { name: 'Generate RMF Report' }));

    expect((await screen.findByTestId('rmf-MANAGE')).textContent).toContain('40%');
    expect(screen.getByTestId('rmf-GOVERN').textContent).toContain('0%');
    expect(screen.getByTestId('rmf-MAP').textContent).toContain('not scored');
    expect(screen.getByText(/PII Redaction Records/).textContent).toContain('12 (a count, in no score)');
  });

  it('shows an unscored MANAGE function and overall score without a bar or a number', async () => {
    exportNistRmf.mockResolvedValue({
      ok: true, run_id: 'run-b', risk_level: 'high', overall_score: null,
      govern_score: null, map_score: null, measure_score: null, manage_score: null,
      metrics: [
        { metric_id: 'MG-4.1', name: 'Lifecycle Management Score', rmf_function: 'MANAGE', value: null, unit: 'score_0_1' },
      ],
      missing_evidence: [], generated_at: '2026-12-11T00:00:00Z', note: '',
    });
    render(<NISTRMFExportPanel runIds={[]} />);
    fireEvent.change(screen.getByLabelText('Run ID'), { target: { value: 'run-b' } });
    fireEvent.click(screen.getByRole('button', { name: 'Generate RMF Report' }));

    const manage = await screen.findByTestId('rmf-MANAGE');
    expect(manage.textContent).toContain('not scored');
    expect(manage.textContent).not.toContain('%');
    expect(screen.getByText('unknown')).toBeDefined();
  });
});
