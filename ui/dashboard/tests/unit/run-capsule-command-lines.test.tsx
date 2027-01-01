/** A panel with a chosen run names that run's capsule directory in its command line. */
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import type { ReactElement } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';

const getRunManifest = vi.hoisted(() => vi.fn());

// Several panels draw their line only after an action, so each action gets an answer.
const answer = vi.hoisted(() => ({
  ok: true, completeness: 'complete', components: [], categories: [], metrics: [], missing_evidence: [],
  missing_fields: [], document: {}, overall_score: null, risk_level: 'low', written: 1, skipped: 0, failed: 0,
}));

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: {
    getRunManifest,
    exportAibom: async () => answer,
    aibomGenerate: async () => answer,
    exportHipaaProof: async () => answer,
    exportNistRmf: async () => answer,
    exportRopa: async () => answer,
    exportRoCrate: async () => { throw new Error('set allow_unsafe_skips'); },
  },
}));
vi.mock('@/components/ui/CapabilityGate', () => ({ default: ({ children }: { children: React.ReactNode }) => children }));

import AibomExportPanel from '@/components/dashboard/tabs/compliance/AIBOMExportPanel';
import AibomGeneratePanel from '@/components/dashboard/tabs/compliance/AibomGeneratePanel';
import AnnexIVPanel from '@/components/dashboard/tabs/compliance/AnnexIVPanel';
import C2paExportPanel from '@/components/dashboard/tabs/compliance/C2paExportPanel';
import HipaaProofPanel from '@/components/dashboard/tabs/compliance/HIPAAProofPanel';
import NisPanel from '@/components/dashboard/tabs/compliance/NIS2Panel';
import NistRmfPanel from '@/components/dashboard/tabs/compliance/NISTRMFExportPanel';
import RoCratePanel from '@/components/dashboard/tabs/compliance/RoCrateExportPanel';
import RopaPanel from '@/components/dashboard/tabs/compliance/RoPAExportPanel';
import EvalComparePanel from '@/components/dashboard/tabs/governance/EvalComparePanel';
import { OpenLineageExportPanel } from '@/components/dashboard/tabs/LineageTab';
import SigstoreSignPanel from '@/components/dashboard/tabs/seal/SigstoreSignPanel';
import SigstoreVerifyPanel from '@/components/dashboard/tabs/seal/SigstoreVerifyPanel';

afterEach(() => { cleanup(); getRunManifest.mockReset(); });

/** The command line of *name*: the innermost element that starts with it, without a leading prompt. */
const line = (name: string) =>
  screen.getByText((_, el) =>
    !!el && el.childElementCount === 0 && !!el.textContent?.replace(/^\$\s*/, '').startsWith(`${name} `),
  ).textContent?.replace(/^\$\s*/, '');

describe('the command line of a panel with a listed run', () => {
  it.each<[string, (ids: string[]) => ReactElement, string, string?]>([
    ['nova export-aibom', (ids) => <AibomExportPanel runIds={ids} />, 'Run ID', 'Export AI-SBOM'],
    ['nova aibom generate', (ids) => <AibomGeneratePanel runIds={ids} />, 'Run ID', 'Generate'],
    ['nova export-annex-iv', (ids) => <AnnexIVPanel runIds={ids} />, 'Capsule run ID'],
    ['nova export-c2pa', (ids) => <C2paExportPanel runIds={ids} />, 'Run ID'],
    ['nova export-hipaa-proof', (ids) => <HipaaProofPanel runIds={ids} />, 'Run ID', 'Generate Proof'],
    ['nova export-nis2', (ids) => <NisPanel runIds={ids} />, 'Capsule run ID'],
    ['nova export-nist-rmf', (ids) => <NistRmfPanel runIds={ids} />, 'Run ID', 'Generate RMF Report'],
    ['nova export-rocrate', (ids) => <RoCratePanel runIds={ids} />, 'Run ID', 'Export RO-Crate'],
    ['nova export-ropa', (ids) => <RopaPanel runIds={ids} />, 'Run ID', 'Export RoPA'],
    ['nova lineage emit-openlineage', (ids) => <OpenLineageExportPanel runIds={ids} />, 'Run ID'],
  ])('%s names its capsule', async (name, panel, field, button) => {
    getRunManifest.mockResolvedValue({ capsule_path: '/c/my runs/R1' });
    render(panel(['R1']));
    fireEvent.change(screen.getByLabelText(field, { selector: 'input' }), { target: { value: 'R1' } });
    if (button) fireEvent.click(screen.getByRole('button', { name: button }));
    await waitFor(() => expect(line(name)).toContain("'/c/my runs/R1'"));
  });

  it.each<[string, ReactElement]>([
    ['nova verify', <SigstoreVerifyPanel runIds={['R1']} />],
    ['nova seal sign', <SigstoreSignPanel runIds={['R1']} />],
  ])('%s names its capsule', async (name, panel) => {
    getRunManifest.mockResolvedValue({ capsule_path: '/c/R1' });
    render(panel);
    fireEvent.change(screen.getByRole('combobox'), { target: { value: 'R1' } });
    await waitFor(() => expect(line(name)).toContain('/c/R1'));
  });
});

it('keeps the alpha and the minimum samples in the eval compare command', () => {
  render(<EvalComparePanel />);
  expect(line('nova eval compare')).toBe('nova eval compare baseline.json candidate.json');
  fireEvent.change(screen.getByLabelText('Alpha'), { target: { value: '0.01' } });
  fireEvent.change(screen.getByLabelText('Minimum samples'), { target: { value: '9' } });
  expect(line('nova eval compare')).toBe('nova eval compare baseline.json candidate.json --alpha 0.01 --min-samples 9');
});
