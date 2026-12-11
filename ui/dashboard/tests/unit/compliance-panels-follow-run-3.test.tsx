/**
 * Compliance panels (audit, EU AI Act Annex IV, OWASP assurance, examiner export): a
 * result or an error stayed on screen after the run field changed, without saying which
 * run it was for — one capsule's coverage score, Annex IV export, PASS verdict or
 * "Export generated" sat under another run's ID. Each result now names its run and shows
 * only while the field names that run.
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import type { ComponentType } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const auditReport = vi.fn();
const exportAnnexIV = vi.fn();
const assureRun = vi.fn();
const exportExaminer = vi.fn();

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: {
    auditReport: (...a: unknown[]) => auditReport(...a),
    exportAnnexIV: (...a: unknown[]) => exportAnnexIV(...a),
    assureRun: (...a: unknown[]) => assureRun(...a),
    exportExaminer: (...a: unknown[]) => exportExaminer(...a),
  },
}));

import AuditPanel from '@/components/dashboard/tabs/compliance/AuditPanel';
import AnnexIVPanel from '@/components/dashboard/tabs/compliance/AnnexIVPanel';
import AssurancePanel from '@/components/dashboard/tabs/compliance/AssurancePanel';
import ExaminerPanel from '@/components/dashboard/tabs/compliance/ExaminerPanel';

type Case = {
  name: string;
  Panel: ComponentType<{ runIds: string[] }>;
  mock: ReturnType<typeof vi.fn>;
  runLabel: string;
  button: string;
  /** The run label the result carries (some name more than the run). */
  label: RegExp;
  prepare?: () => void;
  result: unknown;
};

const CASES: Case[] = [
  {
    name: 'AuditPanel', Panel: AuditPanel, mock: auditReport,
    runLabel: 'Capsule run ID', button: 'Run Audit', label: /^for run run-A · profile /,
    result: { overall_score: 0.9, total_controls: 1, covered_controls: 1, coverages: [] },
  },
  {
    name: 'AnnexIVPanel', Panel: AnnexIVPanel, mock: exportAnnexIV,
    runLabel: 'Capsule run ID', button: 'Export', label: /^for run run-A · deployment DEP-1$/,
    prepare: () => fireEvent.change(screen.getByLabelText('Deployment ID'), { target: { value: 'DEP-1' } }),
    result: { complete_elements: 15, total_elements: 15 },
  },
  {
    name: 'AssurancePanel', Panel: AssurancePanel, mock: assureRun,
    runLabel: 'Run ID', button: 'Run Assurance Checks', label: /^for run run-A$/,
    result: {
      ok: true, overall_status: 'PASS', pass_count: 10, warn_count: 0, fail_count: 0, skip_count: 0, results: [],
    },
  },
  {
    name: 'ExaminerPanel', Panel: ExaminerPanel, mock: exportExaminer,
    runLabel: 'Capsule run ID', button: 'Export', label: /^for run run-A$/,
    result: { ok: true, format: 'bagit', size_bytes: 2048, note: '' },
  },
];

beforeEach(() => {
  for (const c of CASES) c.mock.mockReset();
  try { localStorage.clear(); } catch { /* jsdom */ }
});

describe.each(CASES)('$name follows the run field', ({ Panel, mock, runLabel, button, label, prepare, result }) => {
  it('names the run on the result and hides it when the field names another run', async () => {
    mock.mockResolvedValue(result);
    render(<Panel runIds={[]} />);
    const input = screen.getByLabelText(runLabel);
    prepare?.();
    fireEvent.change(input, { target: { value: 'run-A' } });
    fireEvent.click(screen.getByRole('button', { name: button }));
    await waitFor(() => expect(mock).toHaveBeenCalled());
    expect(mock.mock.calls[0][0]).toBe('run-A');
    expect(await screen.findByText(label)).toBeTruthy();

    fireEvent.change(input, { target: { value: 'run-B' } });
    expect(screen.queryByText(label)).toBeNull();

    fireEvent.change(input, { target: { value: 'run-A' } });
    expect(screen.getByText(label)).toBeTruthy();
  });

  it("hides the previous run's error once the field names another run", async () => {
    mock.mockRejectedValue(new Error('capsule not found'));
    render(<Panel runIds={[]} />);
    const input = screen.getByLabelText(runLabel);
    prepare?.();
    fireEvent.change(input, { target: { value: 'run-A' } });
    fireEvent.click(screen.getByRole('button', { name: button }));
    expect(await screen.findByText('capsule not found')).toBeTruthy();

    fireEvent.change(input, { target: { value: 'run-B' } });
    expect(screen.queryByText('capsule not found')).toBeNull();
  });
});

describe('AssurancePanel ok:false body', () => {
  it("hides the previous run's 'not found' reason too", async () => {
    assureRun.mockResolvedValue({ ok: false, reason: 'Capsule not found for run-A' });
    render(<AssurancePanel runIds={[]} />);
    const input = screen.getByLabelText('Run ID');
    fireEvent.change(input, { target: { value: 'run-A' } });
    fireEvent.click(screen.getByRole('button', { name: 'Run Assurance Checks' }));
    expect(await screen.findByText('Capsule not found for run-A')).toBeTruthy();
    fireEvent.change(input, { target: { value: 'run-B' } });
    expect(screen.queryByText('Capsule not found for run-A')).toBeNull();
  });
});
