/**
 * Beside each of these controls stands the whole command line, built from what the form
 * holds, not only the command's name (#283). A run id never fills the place of a
 * directory, and a store the CLI would look for in the current folder is named.
 */
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  // Nothing answers: each line is on screen before anything is asked for.
  api: new Proxy({}, { get: () => () => new Promise(() => {}) }),
}));

import CostToolsPanel from '@/components/dashboard/CostToolsPanel';
import EvalTab from '@/components/dashboard/tabs/EvalTab';
import PolicyTab from '@/components/dashboard/tabs/PolicyTab';
import C2paExportPanel from '@/components/dashboard/tabs/compliance/C2paExportPanel';
import EuAiActExportPanel from '@/components/dashboard/tabs/governance/EuAiActExportPanel';
import ManualClassifyPanel from '@/components/dashboard/tabs/governance/ManualClassifyPanel';
import MCPRiskReportPanel from '@/components/dashboard/tabs/infra/MCPRiskReportPanel';
import MCPScanPanel from '@/components/dashboard/tabs/infra/MCPScanPanel';
import KGIngestPanel from '@/components/dashboard/tabs/kg/KGIngestPanel';
import KGInitPanel from '@/components/dashboard/tabs/kg/KGInitPanel';

afterEach(cleanup);

/** The one command line on screen that starts so. */
const line = (start: string) =>
  screen.getByText((_, el) => el?.tagName === 'CODE' && !!el.textContent?.startsWith(`${start} `)).textContent;

const type = (label: string, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });

describe('the command line beside a control', () => {
  it('knowledge graph init and ingest name the server store', () => {
    render(<KGInitPanel onDone={() => {}} />);
    expect(line('nova kg init')).toBe("nova kg init --path '<capsule_dir>/.nova/kg/nova_kg.kuzu'");
    cleanup();

    render(<KGIngestPanel capsuleDirs={[]} />);
    const store = "--path '<capsule_dir>/.nova/kg/nova_kg.kuzu'";
    type('Capsule path', '01JRUNID');
    expect(line('nova kg ingest')).toBe(`nova kg ingest '<capsule_to_ingest>' ${store}`);
    type('Capsule path', '/data/capsules/a b');
    expect(line('nova kg ingest')).toBe(`nova kg ingest '/data/capsules/a b' ${store}`);
  });

  it('MCP scan and risk report ask for the manifest as a file', () => {
    render(<MCPScanPanel />);
    expect(line('nova mcp scan')).toBe('nova mcp scan <manifest.json>');
    cleanup();
    render(<MCPRiskReportPanel />);
    expect(line('nova mcp risk-report')).toBe('nova mcp risk-report <manifest.json>');
  });

  it('EU AI Act export carries the two dates', () => {
    render(<EuAiActExportPanel />);
    expect(line('nova euaiact export')).toBe('nova euaiact export --capsules-dir <capsule_dir>');
    type('From (ISO 8601, optional)', '2026-01-01');
    type('To (ISO 8601, optional)', '2026-06-30');
    expect(line('nova euaiact export'))
      .toBe('nova euaiact export --from 2026-01-01 --to 2026-06-30 --capsules-dir <capsule_dir>');
  });

  it('C2PA export writes outside the capsule and never takes a run id for its directory', () => {
    render(<C2paExportPanel runIds={['01JRUNID']} />);
    type('Run ID', '01JRUNID');
    expect(line('nova export-c2pa')).toBe("nova export-c2pa '<capsule_dir>' --output c2pa-manifest.json");
    fireEvent.click(screen.getByRole('checkbox'));
    expect(line('nova export-c2pa')).toContain('--training-mining');
  });

  it('manual classification carries the fields and the ticked boxes', () => {
    render(<ManualClassifyPanel />);
    type('System name', 'scorer');
    type('Use case domain', 'finance');
    type('System description', "Scores the applicant's file");
    type('Deployment context', 'credit_scoring');
    fireEvent.click(screen.getByRole('checkbox', { name: /biometric/i }));
    const shown = line('nova classify run');
    expect(shown).toContain('--name scorer --domain finance --context credit_scoring');
    expect(shown).toContain("--description 'Scores the applicant'\\''s file' --biometrics");
  });

  it('eval run and compare', () => {
    render(<EvalTab />);
    expect(line('nova eval run')).toBe("nova eval run '<capsule_dir>' --suite <suite_id>");
    expect(line('nova eval compare')).toBe("nova eval compare '<baseline.json>' <candidate.json>");
    type('Alpha', '0.01');
    expect(line('nova eval compare')).toContain('--alpha 0.01');
  });

  it('cost tools name the document the command reads', () => {
    render(<CostToolsPanel />);
    expect(line('nova cost attribute')).toBe('nova cost attribute <document.json>');
    fireEvent.click(screen.getByRole('button', { name: 'Fairness' }));
    expect(line('nova cost fairness')).toBe('nova cost fairness <document.json>');
  });

  it('policy signing carries the paths and the subjects', () => {
    render(<PolicyTab />);
    expect(line('nova policy sign')).toBe(
      "nova policy sign --key '<key.pem>' --cert '<cert.pem>' --proposer-subjects '<proposers>' --approver-subjects <approvers>",
    );
    type('Signing key path', '~/keys/policy.key');
    type('Proposer subjects (comma-separated)', 'alice, bob');
    type('Bypass valid hours', '48');
    expect(line('nova policy sign')).toContain('--key ~/keys/policy.key');
    expect(line('nova policy sign')).toContain('--proposer-subjects alice,bob');
    expect(line('nova policy sign')).toContain('--bypass-valid-hours 48');
  });

  it('a single policy check has no command, and says so', () => {
    render(<PolicyTab />);
    expect(screen.getByText(/No CLI command evaluates one request the way this form does\./)).toBeTruthy();
  });
});
