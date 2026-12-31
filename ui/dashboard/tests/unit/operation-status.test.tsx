/**
 * A long operation changed only its button's label ("Exporting…", or a bare "…"), and its
 * result appeared below without a word to a screen reader. Each one now says that it
 * started and that it ended; a failure stays with the error box, which is an alert.
 */
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { readdirSync, readFileSync } from 'node:fs';
import { join, relative } from 'node:path';
import type { ComponentType } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const answers = vi.hoisted(() => new Map<string, () => Promise<unknown>>());
/** What every call without an answer of its own does; unset, it never ends. */
const otherwise = vi.hoisted(() => ({ call: null as null | (() => Promise<unknown>) }));

vi.mock('@/lib/api', async (orig) => {
  const never = () => new Promise(() => {});
  const any = (name: string): unknown => new Proxy(never, {
    get: (_t, key) => (typeof key === 'string' && key !== 'then' ? any(key) : undefined),
    apply: (_t, _this, args) => (answers.get(name) ?? otherwise.call ?? never)(...(args as [])),
  });
  return { ...(await orig<typeof import('@/lib/api')>()), api: any('api') };
});

import OperationStatus, { BusyDots } from '@/components/ui/OperationStatus';
import { ServeApiError } from '@/lib/api';
import RoCrate from '@/components/dashboard/tabs/compliance/RoCrateExportPanel';
import C2pa from '@/components/dashboard/tabs/compliance/C2paExportPanel';
import Nist from '@/components/dashboard/tabs/compliance/NISTRMFExportPanel';
import Ropa from '@/components/dashboard/tabs/compliance/RoPAExportPanel';
import Hipaa from '@/components/dashboard/tabs/compliance/HIPAAProofPanel';
import Aibom from '@/components/dashboard/tabs/compliance/AIBOMExportPanel';
import AibomGenerate from '@/components/dashboard/tabs/compliance/AibomGeneratePanel';
import AibomStatus from '@/components/dashboard/tabs/compliance/AIBOMStatusPanel';
import AnnexIV from '@/components/dashboard/tabs/compliance/AnnexIVPanel';
import SubjectProof from '@/components/dashboard/tabs/compliance/SubjectProofPanel';
import Assurance from '@/components/dashboard/tabs/compliance/AssurancePanel';
import Examiner from '@/components/dashboard/tabs/compliance/ExaminerPanel';
import ToolPermission from '@/components/dashboard/tabs/compliance/ToolPermissionPanel';
import Audit from '@/components/dashboard/tabs/compliance/AuditPanel';
import Nis2 from '@/components/dashboard/tabs/compliance/NIS2Panel';
import EuAiAct from '@/components/dashboard/tabs/governance/EuAiActExportPanel';
import StoreProfile from '@/components/dashboard/tabs/infra/LineageStoreProfilePanel';
import McpRisk from '@/components/dashboard/tabs/infra/MCPRiskReportPanel';
import McpScan from '@/components/dashboard/tabs/infra/MCPScanPanel';
import DatabaseOps from '@/components/dashboard/tabs/admin/DatabaseOpsPanel';
import TopologyLayer from '@/components/dashboard/tabs/kg/TopologyLayerPanel';
import { CapsuleTreePanel, RunSpoolLineagePanel, ScanSecretsPanel } from '@/components/dashboard/tabs/runs/ParityPanels';

beforeEach(() => { answers.clear(); otherwise.call = null; });

describe('OperationStatus', () => {
  const view = (busy: boolean, done?: boolean | string | null) => <OperationStatus busy={busy} name="Export" done={done} />;

  it('is silent until the operation starts, then says that it started and finished', () => {
    const { rerender } = render(view(false, true));
    expect(screen.getByRole('status').textContent).toBe('');
    rerender(view(true));
    expect(screen.getByRole('status').textContent).toBe('Export: in progress.');
    rerender(view(false, true));
    expect(screen.getByRole('status').textContent).toBe('Export: finished.');
  });

  it('claims no finish for an operation that left no result', () => {
    const { rerender } = render(view(true));
    rerender(view(false, false));
    expect(screen.getByRole('status').textContent).toBe('');
  });

  it('says the verdict when there is one', () => {
    const { rerender } = render(view(true));
    rerender(view(false, 'The spec is invalid.'));
    expect(screen.getByRole('status').textContent).toBe('The spec is invalid.');
  });

  it('leaves the button its name while it shows dots', () => {
    render(<button type="button"><BusyDots label="Query" /></button>);
    expect(screen.getByRole('button', { name: 'Query' }).textContent).toContain('…');
  });
});

const runIds = ['run_a'];
const CASES: [string, ComponentType<{ runIds: string[] }>, string, string][] = [
  ['RO-Crate', RoCrate, 'Export RO-Crate', 'RO-Crate export'],
  ['C2PA', C2pa, 'Export C2PA Manifest', 'C2PA export'],
  ['NIST', Nist, 'Generate RMF Report', 'NIST AI RMF report'],
  ['RoPA', Ropa, 'Export RoPA', 'RoPA export'],
  ['HIPAA', Hipaa, 'Generate Proof', 'HIPAA proof'],
  ['AI-SBOM export', Aibom, 'Export AI-SBOM', 'AI-SBOM export'],
  ['AI-SBOM generate', AibomGenerate, 'Generate', 'AI-SBOM generation'],
  ['AI-SBOM status', AibomStatus, 'Refresh', 'AI-SBOM status'],
  ['Annex IV', AnnexIV, 'Export', 'Annex IV export'],
  ['Subject proof', SubjectProof, 'Lookup', 'Subject lookup'],
  ['Assurance', Assurance, 'Run Assurance Checks', 'Assurance checks'],
  ['Examiner', Examiner, 'Export', 'Examiner export'],
  ['Tool permission', ToolPermission, 'Load', 'Tool permissions'],
  ['Audit', Audit, 'Run Audit', 'Run audit'],
  ['NIS2', Nis2, 'Export', 'NIS2 export'],
  ['EU AI Act', EuAiAct, 'Export', 'EU AI Act export'],
  ['Store profile', StoreProfile, 'Generate', 'Lineage store profile'],
  ['MCP risk', McpRisk, 'Generate Report', 'MCP risk report'],
  ['MCP scan', McpScan, 'Scan Manifest', 'MCP manifest scan'],
  ['Topology layer', TopologyLayer, 'Load topology', 'Topology layer'],
  ['Capsule tree', CapsuleTreePanel, 'Load tree', 'Capsule tree'],
  ['Spool lineage', RunSpoolLineagePanel, 'Query', 'Run lineage query'],
  ['Secret scan', ScanSecretsPanel, 'Scan', 'Secret scan'],
];

describe.each(CASES)('%s panel', (_label, Panel, button, name) => {
  it('announces that the operation is in progress and keeps the button named', async () => {
    const { container } = render(<Panel runIds={runIds} />);
    for (const field of container.querySelectorAll<HTMLInputElement>('input:not([type="checkbox"]):not([type="radio"]), textarea')) {
      // A manifest box takes JSON; the other fields take any text.
      fireEvent.change(field, { target: { value: field.tagName === 'TEXTAREA' ? '{}' : 'x' } });
    }
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: button })); });
    await waitFor(() => expect(screen.getAllByRole('status').map((s) => s.textContent)).toContain(`${name}: in progress.`));
  });
});

const said = () => screen.getAllByRole('status').map((s) => s.textContent);

// An HTTP 200 answer can still refuse or fail in its body (`ok: false`).
describe('an answer with ok: false is not announced as finished', () => {
  it.each([
    ['MCP risk report', McpRisk, 'Generate Report', 'mcpRiskReport', 'MCP risk report failed.'],
    ['AI-SBOM generation', AibomGenerate, 'Generate', 'aibomGenerate', 'AI-SBOM generation: finished with errors.'],
  ] as [string, ComponentType<{ runIds: string[] }>, string, string, string][])('%s', async (name, Panel, button, call, verdict) => {
    answers.set(call, () => Promise.resolve({ ok: false, note: 'refused', generated: 1, failed: 1, errors: ['run_b: no'] }));
    const { container } = render(<Panel runIds={runIds} />);
    for (const field of container.querySelectorAll<HTMLInputElement>('input:not([type="checkbox"]):not([type="radio"]), textarea')) {
      fireEvent.change(field, { target: { value: field.tagName === 'TEXTAREA' ? '{}' : 'x' } });
    }
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: button })); });
    await waitFor(() => expect(said()).toContain(verdict));
    expect(said()).not.toContain(`${name}: finished.`);
  });

  it('capsule migration', async () => {
    answers.set('capsuleMigrate', () => Promise.resolve({ ok: false, note: 'the source is not a v0.1.x capsule' }));
    render(<DatabaseOps />);
    fireEvent.change(screen.getByRole('textbox', { name: 'Source path (v0.1.x capsule directory)' }), { target: { value: '/a' } });
    fireEvent.change(screen.getByRole('textbox', { name: 'Output path (must not already exist)' }), { target: { value: '/b' } });
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Migrate capsule' })); });
    const dialog = screen.getByRole('dialog');
    await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: 'Migrate capsule' })); });
    await waitFor(() => expect(said()).toContain('The capsule was not migrated.'));
    expect(said()).not.toContain('Capsule migration: finished.');
  });
});

describe.each(CASES)('%s panel refused with 403', (_label, Panel, button, name) => {
  it('announces no finish', async () => {
    // Set before the render: a panel that reads when it opens keeps its button busy until
    // that read ends.
    const refused = vi.fn(() => Promise.reject(new ServeApiError(403, 'this token may not do that')));
    otherwise.call = refused;
    const { container } = await act(async () => render(<Panel runIds={runIds} />));
    for (const field of container.querySelectorAll<HTMLInputElement>('input:not([type="checkbox"]):not([type="radio"]), textarea')) {
      fireEvent.change(field, { target: { value: field.tagName === 'TEXTAREA' ? '{}' : 'x' } });
    }
    refused.mockClear();
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: button })); });
    await waitFor(() => expect(refused).toHaveBeenCalled());
    await waitFor(() => expect(said()).not.toContain(`${name}: in progress.`));
    expect(said()).not.toContain(`${name}: finished.`);
  });
});

/** Files whose busy state is announced by something else, or is not an operation. */
const SPOKEN_ELSEWHERE = new Set([
  'diff/runCells.tsx', // a table cell; the Diff view announces the comparison
  'dashboard/tabs/runs/RunList.tsx', // RunsTab announces the start and the verdict
  'dashboard/tabs/runs/RunsSavedViewsBar.tsx', // a read, not an action
  'dashboard/ConnectPanel.tsx', // its own live line
  'dashboard/EvidenceCartPanel.tsx', // its own status lines
  'evidence/ConsentCheck.tsx', // the verdict is a status region
  'evidence/ProvenanceVerify.tsx', // the verdict is a status region
  'evidence/EvidenceDetail.tsx', // the verdict is a status region and takes focus
  'evidence/RunEvidence.tsx', // the result is a status region, "Running…" included
  'evidence/EvidenceViewer.tsx', // showcase page only
  'ui/CommandPalette.tsx', // its own live line
  'ui/ConfirmDialog.tsx', // the caller announces its operation
  'ui/PartNotice.tsx', // the caller's status line says how much is shown
  'capsule/CapsuleInspector.tsx', // loading a view, not an operation
  'registry/RegistryBrowser.tsx', // showcase page only
  'dashboard/tabs/admin/DoctorPanel.tsx', // its own status line
  'dashboard/tabs/infra/BackupCard.tsx', // reads again by itself: every read announced would repeat
  'dashboard/tabs/infra/CollectorCard.tsx', // the same
  'dashboard/tabs/infra/ObjectStoreCard.tsx', // loading a view
  'dashboard/tabs/registry/ApprovalsDialog.tsx', // the registry toasts the outcome
  'dashboard/tabs/registry/AssetList.tsx', // the same
  'dashboard/tabs/registry/SuggestionDraftDialog.tsx', // the same
  'dashboard/tabs/registry/SuggestionsPanels.tsx', // the same
]);

it('every component with a busy button label announces the operation', () => {
  const root = join(__dirname, '../../src/components');
  const busy = /(\b(loading|busy|submitting|assigning|revoking|bulkBusy|downloading|verifying|running)\b[^?\n]{0,40}\? ['"`](…|[A-Za-z][A-Za-z-]+ing\b)|<BusyDots\b)/;
  const files = readdirSync(root, { recursive: true, encoding: 'utf8' }).filter((f) => f.endsWith('.tsx'));
  const silent = files.filter((f) => {
    const path = relative(root, join(root, f));
    const source = readFileSync(join(root, f), 'utf8');
    return busy.test(source) && !SPOKEN_ELSEWHERE.has(path)
      && !source.includes('<OperationStatus') && !source.includes('useMutation');
  });
  expect(silent).toEqual([]);
});
