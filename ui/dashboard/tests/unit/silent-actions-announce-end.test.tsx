/**
 * These actions said at most that they had started. Their answer appeared on the page, a
 * DENY, a failed import or a failed gate included, and a screen reader heard nothing.
 */
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import type { ReactElement } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const answers = vi.hoisted(() => new Map<string, (...args: unknown[]) => Promise<unknown>>());

vi.mock('@/lib/api', async (orig) => {
  const never = () => new Promise(() => {});
  const any = (name: string): unknown => new Proxy(never, {
    get: (_t, key) => (typeof key === 'string' && key !== 'then' ? any(name === 'reports' ? `reports.${key}` : key) : undefined),
    apply: (_t, _this, args) => (answers.get(name) ?? never)(...(args as [])),
  });
  return { ...(await orig<typeof import('@/lib/api')>()), api: any('api') };
});
vi.mock('@/components/ui/CapabilityGate', async (orig) => ({
  ...(await orig<object>()),
  default: ({ children }: { children: ReactElement }) => children,
}));

vi.mock('@/components/ui/ActionGateNote', async (orig) => ({
  ...(await orig<object>()),
  useActionAvailability: () => ({ enabled: true, reason: null }),
  default: () => null,
  ActionGateNotes: () => null,
}));

import { ToastProvider, useToast } from '@/lib/ToastContext';
import PolicyTab from '@/components/dashboard/tabs/PolicyTab';
import { LineageImportPanel, OpenLineageExportPanel } from '@/components/dashboard/tabs/LineageTab';
import HoldsTab from '@/components/dashboard/tabs/HoldsTab';
import KGAliasPanel from '@/components/dashboard/tabs/kg/KGAliasPanel';
import EntityQueuePanel from '@/components/dashboard/tabs/kg/EntityQueuePanel';
import GdprErasurePanel from '@/components/dashboard/tabs/compliance/GdprErasurePanel';
import ProposalsPanel from '@/components/dashboard/tabs/seal/ProposalsPanel';
import UnloadedRecords from '@/components/dashboard/tabs/runs/UnloadedRecords';
import RiskTab from '@/components/dashboard/tabs/RiskTab';
import SpineTab from '@/components/dashboard/tabs/SpineTab';
import StorageTab from '@/components/dashboard/tabs/StorageTab';
import AuditBundlePanel from '@/components/dashboard/tabs/compliance/AuditBundlePanel';
import AuditCoveragePanel from '@/components/dashboard/tabs/compliance/AuditCoveragePanel';
import RatchetPanel from '@/components/dashboard/tabs/seal/RatchetPanel';
import TrustRadarPanel from '@/components/dashboard/tabs/seal/TrustRadarPanel';
import RedactionXrayPanel from '@/components/dashboard/tabs/seal/RedactionXrayPanel';
import StorageOpsCard from '@/components/dashboard/tabs/infra/StorageOpsCard';
import { TokenRow } from '@/components/dashboard/tabs/admin/TokensPanel';
import EvalTab from '@/components/dashboard/tabs/EvalTab';
import OversightRecordsPanel from '@/components/dashboard/tabs/governance/OversightRecordsPanel';
import RunRecordsPanel from '@/components/evidence/RunRecordsPanel';
import LineageAnalysisPanel from '@/components/dashboard/tabs/kg/LineageAnalysisPanel';
import ReportsTab from '@/components/dashboard/tabs/ReportsTab';

beforeEach(() => { answers.clear(); window.history.replaceState(null, '', '/'); });

const answer = (name: string, value: unknown) => answers.set(name, () => Promise.resolve(value));
const refuse = (name: string, message: string) => answers.set(name, () => Promise.reject(new Error(message)));

/** Everything a screen reader is told politely: the status lines and the announcer. */
const said = () => [...screen.queryAllByRole('status'), ...screen.queryAllByTestId('announcer')]
  .map((n) => n.textContent).join('\n');
const heard = (text: string) => waitFor(() => expect(said()).toContain(text));

const show = async (page: ReactElement) => { await act(async () => { render(<ToastProvider>{page}</ToastProvider>); }); };
const press = async (name: string | RegExp) => {
  await act(async () => { fireEvent.click(screen.getByRole('button', { name })); });
};
const fill = (name: string | RegExp, value: string) => {
  fireEvent.change(screen.getByLabelText(name, { selector: 'input,textarea,select' }), { target: { value } });
};

describe('policy', () => {
  it.each([
    [{ allow: false, reason: 'score too low', decision_id: 'd', policy_path: 'p' }, 'Policy check: DENY.'],
    [{ allow: true, reason: '', decision_id: 'd', policy_path: 'p' }, 'Policy check: ALLOW.'],
    [{ allow: false, reason: 'opa binary not found', decision_id: '', policy_path: '' }, 'Policy check: not run, the opa program was not found.'],
  ])('announces the decision of %o', async (decision, verdict) => {
    answer('checkPolicy', decision);
    await show(<PolicyTab />);
    await act(async () => { fireEvent.submit(screen.getByRole('button', { name: /check|evaluate/i }).closest('form')!); });
    await heard(verdict);
  });

  it('announces that the capture level still needs a restart', async () => {
    answer('captureLevelGet', { current_level: 'standard', tiers: { standard: [], forensic: [] }, note: '' });
    answer('captureLevelSet', { instruction: 'export X=1', note: '' });
    await show(<PolicyTab />);
    fill('Change capture level to', 'forensic');
    await press('Set');
    await heard('Capture level forensic: not set yet. A restart is required, and the command is shown.');
  });

  it.each([
    ['PASS: 2/2\n', 'Policy tests passed.'],
    ['', 'Policy tests: no test ran.'],
  ])('announces what a test run with output %j checked', async (output, verdict) => {
    answer('policyTest', { ok: true, exit_code: 0, output });
    await show(<PolicyTab />);
    await press('Run tests');
    await heard(verdict);
  });

  it('announces a signed policy', async () => {
    answer('policySign', { ok: true, version: 3, proposers: [], approvers: [], bypass_valid_hours: 24, policy_db: 'p' });
    await show(<PolicyTab />);
    await press('Sign & Store');
    await press('Sign and replace');
    await heard('Policy signing: stored as version 3.');
  });
});

describe('lineage', () => {
  const imported = { ok: true, imported: 2, skipped: 0, file_count: 1, note: '' };

  it.each([
    [imported, 'Lineage import: successful, 2 imported.'],
    [{ ...imported, ok: false }, 'Lineage import: failed.'],
    [{ ...imported, seal_invalid_runs: ['run_b'] }, 'Lineage import: finished, but not every seal verifies.'],
    [{ ...imported, folders_with_running_capture: ['a', 'b'], folders_unreadable: ['c'] }, 'Lineage import: successful, 2 imported, 3 folders not imported.'],
  ])('announces the result of %o', async (result, verdict) => {
    answer('lineageImport', result);
    await show(<LineageImportPanel runIds={[]} />);
    fill('Capsule path or run ID', 'run_a');
    await press('Import');
    await heard(verdict);
  });

  it.each([
    [{ ok: true, events: [], event_count: 4 }, 'OpenLineage export: 4 events.'],
    [{ ok: false, events: [], event_count: 0, error: 'no lineage' }, 'OpenLineage export: failed. no lineage'],
  ])('announces the export of %o', async (result, verdict) => {
    answer('lineageEmitOpenLineage', result);
    await show(<OpenLineageExportPanel runIds={[]} />);
    fill('Run ID', 'run_a');
    await press('Export events');
    await heard(verdict);
  });
});

it('announces the release of a hold, which the closed dialog cannot', async () => {
  answer('listHolds', { total_active: 1, registries: [{ name: 'main', holds: [{ hold_id: 'hold-1', reason: 'audit', created_at: '2026-01-01T00:00:00', duration_days: null }] }] });
  answer('releaseHold', { audit_recorded: true });
  await show(<HoldsTab refreshTick={0} />);
  await press('release');
  await press('Release hold');
  await heard('Hold hold-1: released.');
});

it.each([
  [{ ok: true }, 'Alias registration: the alias is registered.'],
  [{ ok: false, error: 'already mapped' }, 'Alias registration: failed. already mapped'],
])('announces the alias registration %o', async (result, verdict) => {
  answer('kgAliasRegister', result);
  answer('kgAliasList', { aliases: [] });
  await show(<KGAliasPanel />);
  fill('Alias', 'gpt4');
  fill('Canonical', 'openai/gpt-4');
  fill('Entity type', 'model');
  await press('Register');
  await heard(verdict);
});

describe('entity queue', () => {
  beforeEach(() => {
    answer('kgEntityQueueStats', { ok: true, pending: 1, approved: 0, rejected: 0 });
    answer('kgEntityQueueList', { items: [{ item_id: 'item-1', alias: 'a', entity_type: 'model' }] });
  });

  it('keeps and announces the rejection after the queue is read again', async () => {
    answer('kgEntityQueueReject', {});
    await show(<EntityQueuePanel />);
    await press('Refresh');
    await press('Reject');
    await heard('Rejected item-1');
  });

  it('keeps the empty status line in the accessibility tree', async () => {
    await show(<EntityQueuePanel />);
    const line = screen.getAllByRole('status').find((n) => n.tagName === 'P');
    expect(line?.className).toContain('empty:sr-only');
    expect(line?.className).not.toContain('empty:hidden');
  });

  it('announces a refused approval', async () => {
    refuse('kgEntityQueueApprove', 'not allowed');
    await show(<EntityQueuePanel />);
    await press('Refresh');
    fill('Canonical to approve for item-1', 'x');
    await press('Approve');
    await heard('Error: not allowed');
  });
});

it('announces what the erasure status check found', async () => {
  answer('erasureStatus', { cap003_enabled: false, requests: [], unreadable: 2 });
  await show(<GdprErasurePanel runIds={[]} />);
  await press('Check Status');
  await heard('Erasure status: no requests listed, 2 cannot be read.');
});

describe('seal proposals', () => {
  it('announces how many were loaded', async () => {
    answer('sealListProposals', []);
    await show(<ProposalsPanel runIds={[]} />);
    fill('Capsule ID', 'run_a');
    await press('Load proposals');
    await heard('Proposals: none found.');
  });

  it('says a failed load as an alert', async () => {
    refuse('sealListProposals', 'forbidden');
    await show(<ProposalsPanel runIds={[]} />);
    fill('Capsule ID', 'run_a');
    await press('Load proposals');
    expect((await screen.findByRole('alert')).textContent).toContain('forbidden');
  });
});

it('announces the last part of a long run, when the notice goes away', () => {
  const capsule = (held: number) => ({ capsule_path: '/c', record_totals: { events: 2 }, events: Array(held).fill({}) });
  const rest = { loading: true, error: null, changed: false, seeking: false, step: 1, onLoad: () => {} };
  const { rerender } = render(<UnloadedRecords capsule={capsule(1) as never} rest={rest} />);
  rerender(<UnloadedRecords capsule={capsule(2) as never} rest={{ ...rest, loading: false, step: 0 }} />);
  expect(screen.queryByTestId('records-not-loaded')).toBeNull();
  expect(said()).toContain('More records: finished.');
});

describe('risk checks', () => {
  async function check(button: string) {
    await show(<RiskTab />);
    fill('Run ID', 'run_a');
    await press(button);
  }

  it.each([
    ['Assure', 'assureRun', { ok: true, overall_status: 'FAIL', fail_count: 1, results: [] }, 'Assurance checks: FAIL.'],
    ['Scan secrets', 'scanSecrets', { ok: true, findings: [], findings_count: { total: 2 }, fail_on: 'low', triggered: true, triggered_count: 2 }, 'Secret scan: FAIL, 2 findings, 2 at or above low.'],
    ['Diagnose', 'diagnose', { ok: true, attribution: {} }, 'Failure attribution: finished.'],
    ['Classify', 'classifyFromCapsule', { result: {} }, 'Risk-tier classification: finished.'],
  ])('announces the end of %s', async (button, call, result, verdict) => {
    answer(call, result);
    await check(button);
    await heard(verdict);
  });
});

describe('spine', () => {
  async function load(button: string) {
    await show(<SpineTab />);
    fill('Run ID', 'run_a');
    await press(button);
  }

  it('announces both energy and ledger', async () => {
    answer('getRunEnergy', { conservation: null, receipts: [] });
    answer('getRunLedger', { status: 'TAMPERED', exit_code: 1, reasons: [], stream_verdicts: {} });
    await load('Load evidence');
    await heard('Energy: unmeasurable. Ledger check: TAMPERED.');
  });

  const claim = (id: string, backing_state: string) => ({ id, node_type: 'claim', backing_state });

  it.each([
    [[claim('c1', 'SUPPORTED'), claim('c2', 'UNSUPPORTED'), claim('c3', 'CONTESTED'), claim('c4', 'CONTESTED')], 'Safety case: 4 claims, 1 unsupported, 2 contested.'],
    [[claim('c1', 'SUPPORTED')], 'Safety case: 1 claim, all supported.'],
    [[claim('c1', 'UNKNOWN')], 'Safety case: 1 claim, 1 unknown.'],
    [[], 'Safety case: no claims.'],
  ])('announces which claims of the safety case are not supported', async (nodes, verdict) => {
    answer('getRunSafetyCase', { template_id: 't', case_hash: 'h', nodes });
    await load('Build safety-case');
    await heard(verdict);
  });
});

describe('storage', () => {
  it('announces the WORM check', async () => {
    answer('storageValidate', { ok: true, endpoint: null, bucket: 'b' });
    await show(<StorageTab />);
    await press('Validate WORM setup');
    await heard('WORM setup check: valid.');
  });

  it('announces an inspection', async () => {
    answer('storageInspect', { run_id: 'run_a', audit_object_key: 'a', pii_object_key: null, cap003_enabled: false, note: '' });
    await show(<StorageTab />);
    fill('Run ID', 'run_a');
    await press('Inspect storage');
    await heard('Storage inspection: finished.');
  });
});

it.each([
  [{ ok: true, profile: 'p', report_id: 'r', overall_score: 0.5, filename: 'b.zip', content_base64: '', size_bytes: 1 }, 'Audit bundle: generated with a score of 50.0%.'],
])('announces the audit bundle', async (result, verdict) => {
  answer('auditBundle', result);
  await show(<AuditBundlePanel />);
  await press('Generate bundle');
  await heard(verdict);
});

it.each([
  [false, 'Audit coverage: gate failed, score 40.0%.'],
  [true, 'Audit coverage: gate passed, score 40.0%.'],
])('announces the coverage gate (%s)', async (passed, verdict) => {
  answer('auditCoverage', {
    profile: 'p', overall_score: 0.4, threshold: 0.8, threshold_met: passed, gate_passed: passed, capsule_count: 0,
    total_controls: 0, covered_controls: 0, partial_controls: 0, missing_controls: 0, coverages: [],
  });
  await show(<AuditCoveragePanel />);
  await press('Check coverage');
  await heard(verdict);
});

it.each([
  [{ ok: true, state: { epoch: 4 } }, 'Ratchet status: epoch 4.'],
  [{ ok: true }, 'Ratchet status: no state for this node.'],
])('announces the ratchet status %o', async (result, verdict) => {
  answer('ratchetStatus', result);
  await show(<RatchetPanel />);
  fill('Node ID', 'node-a');
  await press('Status');
  await heard(verdict);
});

it('announces the trust radar verdict', async () => {
  answer('getRunTrustRadar', { verdict: 'fail', axes: [] });
  await show(<TrustRadarPanel runIds={[]} />);
  fill('Run ID for the trust radar', 'run_a');
  await press('Plot radar');
  await heard('Trust radar: fail.');
});

it('announces the redaction X-ray', async () => {
  answer('getRunRedactionXray', { fields: [], counts: {}, coverage: 0 });
  await show(<RedactionXrayPanel runIds={[]} />);
  fill('Run ID for the redaction X-ray', 'run_a');
  await press('Scan fields');
  await heard('Redaction X-ray: no scan metadata for this capsule.');
});

it.each<[string, ReactElement, string, string]>([
  ['trust radar', <TrustRadarPanel runIds={[]} />, 'Run ID for the trust radar', 'Plot radar: in progress.'],
  ['redaction X-ray', <RedactionXrayPanel runIds={[]} />, 'Run ID for the redaction X-ray', 'Scan fields: in progress.'],
])('announces that the %s started from the Enter key, once', async (_name, panel, field, announcement) => {
  const calls = vi.fn(() => new Promise(() => {}));
  answers.set('getRunTrustRadar', calls);
  answers.set('getRunRedactionXray', calls);
  await show(panel);
  const input = screen.getByLabelText(field, { selector: 'input' });
  await act(async () => { fireEvent.keyDown(input, { key: 'Enter' }); });
  expect(calls).not.toHaveBeenCalled();
  fill(field, 'run_a');
  await act(async () => { fireEvent.keyDown(input, { key: 'Enter' }); });
  await heard(announcement);
  // Enter while it runs starts nothing more, as the busy button does not.
  await act(async () => { fireEvent.keyDown(input, { key: 'Enter' }); });
  expect(calls).toHaveBeenCalledTimes(1);
});

describe('storage operations card', () => {
  it.each([
    [{ ok: true, result: {} }, 'Storage validation: passed.'],
    [{ ok: false, error: 'no lock' }, 'Storage validation: failed. no lock'],
  ])('announces the validation %o', async (result, verdict) => {
    answer('storageValidate', result);
    await show(<StorageOpsCard runIds={[]} />);
    await press('Validate');
    await heard(verdict);
  });

  it('announces an inspection', async () => {
    answer('storageInspect', { audit_object_key: 'a', pii_object_key: null, note: '' });
    await show(<StorageOpsCard runIds={[]} />);
    fill('Run ID to inspect the dual-object split', 'run_a');
    await press('Inspect');
    await heard('Storage split inspection: finished.');
  });
});

it('announces a revoked token', async () => {
  answer('revokeToken', {});
  const token = { label: 'ci', fingerprint: 'abc', created_at: '', revoked: false };
  await show(<table><tbody><TokenRow token={token} onRevoked={() => {}} /></tbody></table>);
  await press('revoke');
  answers.set('revokeToken', () => new Promise((r) => setTimeout(() => r({}), 50)));
  await press('Revoke');
  expect(said().match(/in progress/g)).toHaveLength(1);
  expect(said()).toContain('Revoke token: in progress.');
  await heard('Token ci: revoked.');
});

it('announces the suites read again, and nothing when the page opens', async () => {
  answer('evalSuites', { suites: [] });
  await show(<EvalTab />);
  expect(said()).not.toContain('Eval suites');
  await press('Refresh suites');
  await heard('Eval suites: none listed.');
});

it.each([
  ['oversight records', () => <OversightRecordsPanel runIds={[]} />, /^Run ID/, 'Read records', 'Oversight records: read.'],
  ['the records of a run', () => <RunRecordsPanel />, /ID of the run/, 'Read record', 'Record of the run: read.'],
])('announces that %s were read', async (_what, page, field, button, verdict) => {
  answer('getRunManifest', { run_id: 'run_a', capsule_path: '/c' });
  await show(page());
  fill(field, 'run_a');
  await press(button);
  await heard(verdict);
});

it.each([
  [{ ok: true, findings: [] }, 'Lineage scan: no unusual edge found.'],
  [{ ok: true, findings: [{ finding_id: 'f', subject_ref: 'spkg:edge:a->b', score: 1, method: 'm', detector_id: 'd', explanation: {} }] }, 'Lineage scan: 1 unusual edge found.'],
])('announces the lineage scan %o', async (result, verdict) => {
  answer('kgDetect', result);
  await show(<LineageAnalysisPanel runIds={[]} />);
  fill('Run', 'run_a');
  await press('Scan');
  await heard(verdict);
});

it('reads the same sentence again when it is announced again', async () => {
  function Say() {
    const { announce } = useToast();
    return <button type="button" onClick={() => announce('Trust radar: fail.')}>say</button>;
  }
  await show(<Say />);
  await press('say');
  const first = screen.getByText('Trust radar: fail.');
  await press('say');
  // A live region says what is added to it: the same text has to be a new node.
  expect(screen.getByText('Trust radar: fail.')).not.toBe(first);
});

describe('report downloads', () => {
  beforeEach(() => {
    URL.createObjectURL = vi.fn(() => 'blob:x');
    URL.revokeObjectURL = vi.fn();
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
    answers.set('reports.catalog', () => Promise.resolve({ reports: [] }));
  });

  it.each(['CSV', 'JSON', 'HTML', 'PDF'])('announces the start and the end of the %s download', async (format) => {
    answers.set('reports.fetch', () => new Promise((r) => setTimeout(() => r({ columns: [], rows: [], count: 0 }), 30)));
    answers.set('reports.export', () => new Promise((r) => setTimeout(() => r(new Blob()), 30)));
    await show(<ReportsTab />);
    await press(format);
    expect(said()).toContain(`${format} report: in progress.`);
    await heard(`${format} report: download started.`);
  });
});
