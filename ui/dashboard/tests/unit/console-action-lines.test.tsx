/**
 * Beside each of these controls stands the whole command line, built from what the form
 * holds, not only the command's name (#283). A run id never fills the place of a
 * directory, and a store the CLI would look for in the current folder is named.
 */
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import type { ReactNode } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  // Nothing answers: each line is on screen before anything is asked for.
  api: new Proxy({}, { get: () => () => new Promise(() => {}) }),
}));
// The query panel first waits to hear what the server serves; this file is about the lines.
vi.mock('@/components/ui/CapabilityGate', () => ({ default: ({ children }: { children: ReactNode }) => children }));

import AuditVerifyPanel from '@/components/dashboard/tabs/compliance/AuditVerifyPanel';
import SuggestionDraftDialog from '@/components/dashboard/tabs/registry/SuggestionDraftDialog';
import { ValidateSpecPanel } from '@/components/dashboard/tabs/registry/SpecPanels';
import { SuggestRegisterPanel } from '@/components/dashboard/tabs/registry/SuggestionsPanels';
import { CustomQueryPanel } from '@/components/dashboard/tabs/AnalyticsTab';
import CostTab from '@/components/dashboard/tabs/CostTab';
import StorageOpsCard from '@/components/dashboard/tabs/infra/StorageOpsCard';
import TopologyLayerPanel from '@/components/dashboard/tabs/kg/TopologyLayerPanel';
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

  it('spec validation and audit verify name a file after the pasted text', () => {
    render(<ValidateSpecPanel onFlash={() => {}} />);
    expect(line('nova validate')).toBe('nova validate spec.yaml');
    type('YAML spec', 'name: my-agent');
    expect(line('nova validate')).toBe('nova validate my-agent.yaml');
    expect(screen.getByText(/save the YAML as my-agent\.yaml first/)).toBeTruthy();
    cleanup();

    render(<AuditVerifyPanel />);
    type('AuditReport JSON', '{"report_id": "01J0REPORT"}');
    expect(line('nova audit verify')).toBe('nova audit verify 01J0REPORT.json');
  });

  const suggestion = {
    asset_type: 'agent', detected_name: 'bot', draft_spec_yaml: 'name: bot', warnings: [],
    detected_version: null, call_count: 1, confidence: 1,
  } as unknown as Parameters<typeof SuggestionDraftDialog>[0]['suggestion'];

  it('the draft dialog names the file after the edited spec', () => {
    render(<SuggestionDraftDialog suggestion={suggestion} busy={false} onRegister={() => {}} onClose={() => {}} />);
    expect(line('nova register')).toBe('nova register bot.yaml');
    type('YAML spec', 'name: renamed');
    expect(line('nova register')).toBe('nova register renamed.yaml');
  });

  it('a detected asset shows its spec and command on a press, not only on hover', () => {
    render(<SuggestRegisterPanel suggestions={[suggestion]} error={null} onRefresh={() => {}} />);
    expect(screen.queryByText('name: bot')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'In a terminal' }));
    expect(screen.getByText('name: bot')).toBeTruthy();
    expect(line('nova register')).toBe('nova register bot.yaml');
  });

  it('the custom query has its command before any run', () => {
    render(<CustomQueryPanel />);
    expect(line('nova query')).toBe("nova query --query-file query.yaml --capsule-dir <capsule_dir>");
  });

  it('storage validation and inspection carry their fields', () => {
    render(<StorageOpsCard runIds={[]} />);
    expect(line('nova storage validate')).toBe('nova storage validate --bucket nova-capsules');
    expect(line('nova storage inspect')).toBe('nova storage inspect --run-id <run_id>');
    type('S3 bucket name', 'audit');
    type('Run ID to inspect the dual-object split', '01JRUN');
    expect(line('nova storage validate')).toBe('nova storage validate --bucket audit');
    expect(line('nova storage inspect')).toBe('nova storage inspect --run-id 01JRUN');
  });

  it('the cost report has a command for a window, and says there is none for one run', () => {
    render(<CostTab />);
    expect(line('nova cost report')).toBe('nova cost report --since-days 7');
    type('Run ID (optional, empty means all runs)', '01JRUN');
    expect(screen.getByText(/No CLI command reports the cost of one run this way\./)).toBeTruthy();
  });

  it('the topology layers have no command, and say so', () => {
    render(<TopologyLayerPanel />);
    expect(screen.getByText(/No CLI command lists these topology layers\./)).toBeTruthy();
  });
});
