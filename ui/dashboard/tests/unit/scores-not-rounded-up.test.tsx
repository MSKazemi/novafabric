/**
 * A score reads as complete only when it is, and the compliance audit is green
 * only when its gate passed: a failed seal can leave the score at 100%.
 */
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

const answers = vi.hoisted(() => ({ audit: {} as Record<string, unknown>, xray: {} as Record<string, unknown> }));

vi.mock('@/lib/api', async (original) => ({
  ...(await original<typeof import('@/lib/api')>()),
  api: {
    auditReport: async () => answers.audit,
    getRunRedactionXray: async () => answers.xray,
  },
  getConnection: () => ({ token: 'tok', base: 'http://nova.test' }),
}));
vi.mock('@/components/ui/CapabilityGate', () => ({
  default: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));

import AuditPanel from '@/components/dashboard/tabs/compliance/AuditPanel';
import RedactionXrayPanel from '@/components/dashboard/tabs/seal/RedactionXrayPanel';
import { wholePercent } from '@/lib/chartFormat';

afterEach(cleanup);

const report = {
  overall_score: 1, threshold: 0.8, threshold_met: true, gate_passed: false,
  total_controls: 2, covered_controls: 2, partial_controls: 0, missing_controls: 0, coverages: [],
  findings: [{ code: 'seal_invalid', capsule_id: 'run_a', message: 'the seal does not verify' }],
};

async function audit(answer: Record<string, unknown>) {
  answers.audit = answer;
  render(<AuditPanel runIds={[]} />);
  fireEvent.change(screen.getByLabelText('Capsule run ID'), { target: { value: 'run_a' } });
  fireEvent.click(screen.getByRole('button', { name: 'Run Audit' }));
}

describe('wholePercent', () => {
  it('reads 100 only for the whole', () => {
    expect(wholePercent(199 / 200)).toBe(99);
    expect(wholePercent(1)).toBe(100);
    expect(wholePercent(0.9999999999999999)).toBe(100);
    expect(wholePercent(2 / 3)).toBe(67);
  });
});

describe('the compliance audit panel', () => {
  it('fails a full score whose seal does not verify, and says why', async () => {
    await audit(report);
    const gate = await screen.findByTestId('audit-gate');
    expect(gate).toHaveTextContent('gate failed: see the findings (threshold 80%)');
    expect(gate.className).toContain('status-failure');
    expect(screen.getByText('100%').className).toContain('status-failure');
    expect(screen.getByRole('list', { name: 'Audit findings' })).toHaveTextContent('the seal does not verify');
  });

  it('says not scored when no control could be scored', async () => {
    await audit({
      ...report, overall_score: 0, threshold_met: false, findings: [], covered_controls: 0,
      coverages: [1, 2].map((n) => ({ control_id: `C${n}`, control_title: 'c', status: 'not_applicable' })),
    });
    expect(await screen.findByText('not scored')).toBeInTheDocument();
    expect(screen.queryByText('0%')).toBeNull();
  });
});

describe('the redaction X-ray meter', () => {
  it('does not call 199 of 200 protected fields 100%', async () => {
    answers.xray = { fields: [], counts: {}, coverage: 199 / 200, sensitive_total: 200, sensitive_protected: 199 };
    render(<RedactionXrayPanel runIds={[]} />);
    fireEvent.change(screen.getByLabelText('Run ID for the redaction X-ray'), { target: { value: 'run_a' } });
    fireEvent.click(screen.getByRole('button', { name: 'Scan fields' }));
    expect(await screen.findByRole('meter', { name: 'Protection coverage' })).toHaveAttribute('aria-valuenow', '99');
  });
});
