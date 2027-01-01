/** A panel with a chosen run names that run's capsule directory in its command line. */
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import type { ReactElement } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';

const getRunManifest = vi.hoisted(() => vi.fn());

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: { getRunManifest },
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

/** The innermost element whose text is the command *name*, without a leading prompt. */
const line = (name: string) =>
  screen.getByText((_, el) =>
    !!el && el.childElementCount === 0 && !!el.textContent?.replace(/^\$\s*/, '').startsWith(`${name} `),
  ).textContent;

describe('the command line of a panel with a listed run', () => {
  it.each<[string, (ids: string[]) => ReactElement, string]>([
    ['nova export-aibom', (ids) => <AibomExportPanel runIds={ids} />, 'Run ID'],
    ['nova aibom generate', (ids) => <AibomGeneratePanel runIds={ids} />, 'Run ID'],
    ['nova export-annex-iv', (ids) => <AnnexIVPanel runIds={ids} />, 'Capsule run ID'],
    ['nova export-c2pa', (ids) => <C2paExportPanel runIds={ids} />, 'Run ID'],
    ['nova export-hipaa-proof', (ids) => <HipaaProofPanel runIds={ids} />, 'Run ID'],
    ['nova export-nis2', (ids) => <NisPanel runIds={ids} />, 'Capsule run ID'],
    ['nova export-nist-rmf', (ids) => <NistRmfPanel runIds={ids} />, 'Run ID'],
    ['nova export-rocrate', (ids) => <RoCratePanel runIds={ids} />, 'Run ID'],
    ['nova export-ropa', (ids) => <RopaPanel runIds={ids} />, 'Run ID'],
    ['nova lineage emit-openlineage', (ids) => <OpenLineageExportPanel runIds={ids} />, 'Run ID'],
  ])('%s names its capsule', async (name, panel, field) => {
    getRunManifest.mockResolvedValue({ capsule_path: '/c/my runs/R1' });
    render(panel(['R1']));
    fireEvent.change(screen.getByLabelText(field, { selector: 'input' }), { target: { value: 'R1' } });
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
