/**
 * A check that failed, a broken seal and a missing status are never drawn as a pass.
 */
import { fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { RedactionProof } from '@/lib/api';

const kgAudit = vi.fn();

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: { kgAudit: () => kgAudit() },
}));

import TraceWaterfall from '@/components/capsule/TraceWaterfall';
import KGAuditPanel from '@/components/dashboard/tabs/kg/KGAuditPanel';
import SecretScanPanel from '@/components/dashboard/tabs/runs/SecretScanPanel';
import { spanOutcome } from '@/lib/traceUtils';

beforeEach(() => kgAudit.mockReset());

/** The shape `GET /v1/kg/audit` sends for a graph it could read. */
const AUDIT = {
  ok: true,
  store_health: 'ok',
  db_path: 'kg.kuzu',
  node_agent_count: 2,
  node_model_count: 3,
  edge_calls_count: 4,
  edge_uses_tool_count: 1,
  zero_call_count_edges: { CALLS: 2, USES_TOOL: 1, ROUTES_TO: 0 },
  issues: [] as string[],
};

async function audit(answer: unknown) {
  kgAudit.mockResolvedValue(answer);
  const view = render(<KGAuditPanel />);
  fireEvent.click(screen.getByRole('button', { name: 'Run Audit' }));
  await screen.findByRole('button', { name: 'Run Audit' }); // the answer is in
  return view.container;
}

describe('the KG audit panel', () => {
  it('shows an audit the store could not run as failed, with the reason', async () => {
    const result = await audit({ ok: true, store_health: 'error', error: 'database is locked' });
    expect(result).toHaveTextContent('Audit failed: database is locked');
    expect(result).not.toHaveTextContent('No issues found');
    expect(result).not.toHaveTextContent('Zero-call');
    expect(result.outerHTML).not.toContain('status-success');
  });

  it('counts what the server sends', async () => {
    const result = await audit({ ...AUDIT, issues: ['CALLS: 2 zero-call-count edges'] });
    expect(result).toHaveTextContent('Nodes: 5 | Edges: 5');
    expect(result).toHaveTextContent('Zero-call: 3');
    // The graph store cannot hold an edge without its nodes: no such check is listed.
    expect(result).not.toHaveTextContent('Orphaned');
    expect(result).not.toHaveTextContent('No issues found');
  });

  it('says no issues only when the server sent an empty list', async () => {
    const result = await audit(AUDIT);
    expect(result).toHaveTextContent('No issues found');
    expect(result.outerHTML).toContain('status-success');
  });

  it('does not call a graph with no node free of issues', async () => {
    const result = await audit({
      ...AUDIT, node_agent_count: 0, node_model_count: 0, edge_calls_count: 0,
      edge_uses_tool_count: 0, zero_call_count_edges: {},
    });
    expect(result).toHaveTextContent('The graph holds no node: there was nothing to check');
    expect(result).not.toHaveTextContent('No issues found');
  });

  it('does not turn missing fields into zeros or a pass', async () => {
    const result = await audit({ ok: true, store_health: 'ok' });
    expect(result).toHaveTextContent('Nodes: — | Edges: —');
    expect(result).toHaveTextContent('Zero-call: —');
    expect(result).toHaveTextContent('Issues: unknown');
    expect(result).not.toHaveTextContent('No issues found');
  });
});

const PROOF = {
  proof_id: 'p1', created_at: '2026-12-01T10:00:00Z', chain_hash: 'sha256:0',
  scanner: { name: 's', version: '1', engine: 'e', engine_version: '1' }, packs: [],
  bytes_scanned: 10, bytes_redacted: 0, findings_count: { total: 0, by_severity: {} },
  findings: [],
  targets: [{
    kind: 'file', ref: 'model-calls.jsonl', bytes_scanned: 10, findings_count: 0,
    hash_before_redaction: 'a', hash_after_redaction: 'a',
  }],
} as unknown as RedactionProof;

function scan(extra: Partial<RedactionProof>) {
  return render(
    <SecretScanPanel
      runId="r1" capsulePath="/c/r1" proof={{ ...PROOF, ...extra }} loading={false}
      error={null} onRunRedact={vi.fn()}
    />,
  );
}

describe('the secret scan of one run', () => {
  it.each<[string, Partial<RedactionProof>]>([
    ['a seal that does not verify', { seal_status: 'invalid' }],
    ['files changed after sealing', { seal_status: 'digest_mismatch' }],
    ['a proof the seal does not cover', { proof_not_covered_by_seal: true }],
  ])('is not clean over %s', (_name, extra) => {
    const { container } = scan(extra);
    expect(screen.getByTestId('scan-not-covered')).toBeInTheDocument();
    expect(screen.queryByText('✓ Clean')).toBeNull();
    expect(screen.queryByText('✓ clean')).toBeNull();
    expect(screen.queryByText('No secrets detected in this capsule.')).toBeNull();
    expect(container.innerHTML).not.toContain('status-success');
  });

  it('is clean when the seal has nothing against it', () => {
    scan({ proof_not_covered_by_seal: false });
    expect(screen.getByText('✓ Clean')).toBeInTheDocument();
    expect(screen.getByText('✓ clean')).toBeInTheDocument();
    expect(screen.queryByTestId('scan-not-covered')).toBeNull();
  });
});

describe('a span with no status', () => {
  it.each([undefined, '', {}, { code: 'UNSET' }, 'unset'])('%j is unknown', (status) => {
    expect(spanOutcome(status)).toBe('unknown');
  });

  it('keeps a recorded result', () => {
    expect(spanOutcome('ok')).toBe('ok');
    expect(spanOutcome('success')).toBe('ok');
    expect(spanOutcome({ code: 'OK' })).toBe('ok');
    expect(spanOutcome('error')).toBe('failed');
    expect(spanOutcome({ code: 'ERROR' })).toBe('failed');
  });

  it('is not drawn as a success in the waterfall', () => {
    render(<TraceWaterfall trace={[{ span_id: 'S0', name: 'nova.capture', duration_ms: 5 }]} modelCalls={[]} toolCalls={[]} />);
    expect(screen.getByRole('img', { name: 'Outcome: unknown' })).toBeInTheDocument();
    expect(screen.queryByRole('img', { name: 'Outcome: ok' })).toBeNull();
  });
});
