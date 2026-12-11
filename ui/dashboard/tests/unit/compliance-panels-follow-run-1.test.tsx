/**
 * Compliance export panels (AI-SBOM, HIPAA proof, NIST AI RMF, RO-Crate): a result or an
 * error stayed on screen after the Run ID field changed, without saying which run it was
 * for — one run's export, score or ZIP sat under another run's ID. Each result now names
 * its run and shows only while the field names that run.
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import type { ComponentType } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const exportAibom = vi.fn();
const exportHipaaProof = vi.fn();
const exportNistRmf = vi.fn();
const exportRoCrate = vi.fn();

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: {
    exportAibom: (...a: unknown[]) => exportAibom(...a),
    exportHipaaProof: (...a: unknown[]) => exportHipaaProof(...a),
    exportNistRmf: (...a: unknown[]) => exportNistRmf(...a),
    exportRoCrate: (...a: unknown[]) => exportRoCrate(...a),
  },
}));

import AIBOMExportPanel from '@/components/dashboard/tabs/compliance/AIBOMExportPanel';
import HIPAAProofPanel from '@/components/dashboard/tabs/compliance/HIPAAProofPanel';
import NISTRMFExportPanel from '@/components/dashboard/tabs/compliance/NISTRMFExportPanel';
import RoCrateExportPanel from '@/components/dashboard/tabs/compliance/RoCrateExportPanel';

type Case = {
  name: string;
  Panel: ComponentType<{ runIds: string[] }>;
  mock: ReturnType<typeof vi.fn>;
  button: string;
  result: (runId: string) => unknown;
};

const CASES: Case[] = [
  {
    name: 'AIBOMExportPanel', Panel: AIBOMExportPanel, mock: exportAibom, button: 'Export AI-SBOM',
    result: (run_id) => ({
      ok: true, run_id, bom_format: 'CycloneDX', serial_number: 'urn:uuid:1', component_count: 0,
      components: [], generated_at: '2026-12-11T00:00:00Z', note: '',
    }),
  },
  {
    name: 'HIPAAProofPanel', Panel: HIPAAProofPanel, mock: exportHipaaProof, button: 'Generate Proof',
    result: (run_id) => ({
      ok: true, run_id, proof_digest: 'sha256:abc', disclaimer: 'not legal advice',
      assessed_at: '2026-12-11T00:00:00Z', identifier_count: 18, categories: [],
    }),
  },
  {
    name: 'NISTRMFExportPanel', Panel: NISTRMFExportPanel, mock: exportNistRmf, button: 'Generate RMF Report',
    result: (run_id) => ({
      ok: true, run_id, overall_score: 0.9, risk_level: 'low', metrics: [],
      missing_evidence: [], generated_at: '2026-12-11T00:00:00Z', note: '',
    }),
  },
  {
    name: 'RoCrateExportPanel', Panel: RoCrateExportPanel, mock: exportRoCrate, button: 'Export RO-Crate',
    result: (run_id) => ({
      ok: true, run_id, filename: `${run_id}.zip`, zip_base64: '', size_bytes: 1024, note: '',
    }),
  },
];

beforeEach(() => {
  for (const c of CASES) c.mock.mockReset();
});

describe.each(CASES)('$name follows the Run ID field', ({ Panel, mock, button, result }) => {
  it('names the run on the result and hides it when the field names another run', async () => {
    mock.mockImplementation(async (runId: string) => result(runId));
    render(<Panel runIds={[]} />);
    const input = screen.getByLabelText('Run ID');
    fireEvent.change(input, { target: { value: 'run-A' } });
    fireEvent.click(screen.getByRole('button', { name: button }));
    await waitFor(() => expect(mock).toHaveBeenCalledWith('run-A'));
    expect(await screen.findByText('for run run-A')).toBeTruthy();

    fireEvent.change(input, { target: { value: 'run-B' } });
    expect(screen.queryByText('for run run-A')).toBeNull();

    // Back to run-A: its result is still the right one to show.
    fireEvent.change(input, { target: { value: 'run-A' } });
    expect(screen.getByText('for run run-A')).toBeTruthy();
  });

  it("hides the previous run's error once the field names another run", async () => {
    mock.mockRejectedValue(new Error('capsule not found'));
    render(<Panel runIds={[]} />);
    const input = screen.getByLabelText('Run ID');
    fireEvent.change(input, { target: { value: 'run-A' } });
    fireEvent.click(screen.getByRole('button', { name: button }));
    expect(await screen.findByText('capsule not found')).toBeTruthy();

    fireEvent.change(input, { target: { value: 'run-B' } });
    expect(screen.queryByText('capsule not found')).toBeNull();
  });
});
