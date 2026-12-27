/**
 * A command the console prints for a command that takes a capsule directory never fills
 * that place with a run id: the CLI would answer that the path does not exist. The
 * console does not know the directory, so it leaves a gap for it.
 */
import { fireEvent, render, screen } from '@testing-library/react';
import type { ReactElement } from 'react';
import { describe, expect, it, vi } from 'vitest';

const answer = vi.hoisted(() => () => Promise.resolve({
  ok: true, categories: [], components: [], metrics: [], missing_evidence: [], missing_fields: [], errors: [],
  document: {}, overall_score: null, risk_level: 'low', written: 1, skipped: 0, failed: 0,
}));

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: {
    exportAibom: answer, exportHipaaProof: answer, exportNistRmf: answer, exportRopa: answer,
    aibomGenerate: answer,
  },
}));

import AibomExportPanel from '@/components/dashboard/tabs/compliance/AIBOMExportPanel';
import AibomGeneratePanel from '@/components/dashboard/tabs/compliance/AibomGeneratePanel';
import AnnexIVPanel from '@/components/dashboard/tabs/compliance/AnnexIVPanel';
import HipaaProofPanel from '@/components/dashboard/tabs/compliance/HIPAAProofPanel';
import NisPanel from '@/components/dashboard/tabs/compliance/NIS2Panel';
import NistRmfPanel from '@/components/dashboard/tabs/compliance/NISTRMFExportPanel';
import RopaPanel from '@/components/dashboard/tabs/compliance/RoPAExportPanel';
import { LineageImportPanel, OpenLineageExportPanel } from '@/components/dashboard/tabs/LineageTab';

const RUN = '01HZY0000000000000000000AB';

/** The shown line that holds the command *name*. */
const line = async (name: string) =>
  (await screen.findByText((_, el) =>
    !!el && el.childElementCount === 0 && !!el.textContent?.replace(/^\$\s*/, '').startsWith(`${name} `),
  )).textContent;

const type = (label: string, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });

describe('a printed command for a capsule directory', () => {
  it.each<[string, ReactElement, string, string | null]>([
    ['nova export-aibom', <AibomExportPanel runIds={[]} />, 'Run ID', 'Export AI-SBOM'],
    ['nova export-hipaa-proof', <HipaaProofPanel runIds={[]} />, 'Run ID', 'Generate Proof'],
    ['nova export-nist-rmf', <NistRmfPanel runIds={[]} />, 'Run ID', 'Generate RMF Report'],
    ['nova export-ropa', <RopaPanel runIds={[]} />, 'Run ID', 'Export RoPA'],
    ['nova aibom generate', <AibomGeneratePanel runIds={[]} />, 'Run ID', '^Generate$'],
    ['nova export-annex-iv', <AnnexIVPanel runIds={[]} />, 'Capsule run ID', null],
    ['nova export-nis2', <NisPanel runIds={[]} />, 'Capsule run ID', null],
    ['nova lineage emit-openlineage', <OpenLineageExportPanel runIds={[]} />, 'Run ID', null],
    ['nova lineage import', <LineageImportPanel runIds={[]} />, 'Capsule path or run ID', null],
  ])('%s leaves a gap for the directory of a run id', async (name, panel, field, button) => {
    render(panel);
    type(field, RUN);
    if (button) {
      fireEvent.click(screen.getByRole('button', { name: new RegExp(button, 'i') }));
    }
    const shown = await line(name);
    expect(shown).not.toContain(RUN);
    expect(shown).toMatch(/<capsule_dir>/);
  });

  it('keeps a path typed for the lineage import', async () => {
    render(<LineageImportPanel runIds={[]} />);
    type('Capsule path or run ID', '/srv/runs/one run');
    expect(await line('nova lineage import')).toContain("'/srv/runs/one run'");
  });
});
