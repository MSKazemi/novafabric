/**
 * Dashboard views the accessibility spec opens with data in them, next to the
 * empty ones of `views.ts`: a finding that needs a row, a bundle or an open run
 * does not show on an empty page.
 */
import type { Locator, Page } from '@playwright/test';
import type { RouteTable } from './dashboard';

export const WIDE_VIEW_ROUTES: RouteTable = {
  '/api/evidence': {
    body: {
      count: 1, total: 1,
      bundles: [{
        bundle_id: '01MAKFP55EBAKEBDS0TJDZHJ6Y', run_id: '01MAKFP55EBAKEBDS0TJDZHJ6Y',
        timestamp: '2026-07-22T10:00:00Z', size_bytes: 2048, verified: true,
      }],
    },
  },
  '/api/cost/pricing': {
    body: {
      source: 'fixture', note: '',
      pricing: [{ model: 'model-x', input_price_per_1k_usd: 0.001, output_price_per_1k_usd: 0.002, cached_price_per_1k_usd: null }],
    },
  },
};

const HASH = (c: string) => `sha256:${c.repeat(64)}`;

/** One finding in one target, and one clean target: both kinds of row, and a severity badge. */
const redactionProof = (runId: string) => ({
  schema_version: '1', proof_id: 'PROOF-1', capsule_run_id: runId, created_at: '2026-07-22T10:00:00Z',
  scanner: { name: 'nova-redact', version: '0.95.0', engine: 'regex', engine_version: '1' },
  packs: [{ name: 'default', version: '1', rules_count: 12 }],
  targets: [
    { kind: 'file', ref: 'model-calls.jsonl', bytes_scanned: 2048, findings_count: 1, skipped: false, binary: false, hash_before_redaction: HASH('a'), hash_after_redaction: HASH('b') },
    { kind: 'file', ref: 'capsule.yaml', bytes_scanned: 512, findings_count: 0, skipped: false, binary: false, hash_before_redaction: HASH('c'), hash_after_redaction: HASH('c') },
    { kind: 'file', ref: 'outputs/image.bin', bytes_scanned: 0, findings_count: 0, skipped: true, binary: true, hash_before_redaction: HASH('d'), hash_after_redaction: HASH('d') },
  ],
  findings_count: { total: 1, by_severity: { high: 1 } },
  findings: [{
    finding_id: 'F-1', rule_id: 'generic-api-key', rule_version: '1', pack: 'default', severity: 'high',
    target_kind: 'file', target_ref: 'model-calls.jsonl', byte_offset: 120, byte_length: 40,
    match_hash: HASH('e'), redaction_strategy: 'mask', replacement: '[REDACTED]',
  }],
  bytes_scanned: 2560, bytes_redacted: 40, chain_hash: HASH('f'),
});

/** `POST /verify` for a seal that holds, by a signer nobody vouches for. */
const SEAL_RESULT = {
  sealed: true, configured: false, capsule_id: 'c0ffee', valid: true, errors: [],
  signature_ok: true, pae_encoding: 'dsse-v1', signing_intent: null, signing_intent_status: 'signed',
  timestamp_ok: null, timestamp_present: false, timestamp_strict: false, timestamp_trust: 'absent',
  log_integrity_ok: true, log_inclusion: 'carried-proof', sealer_log: 'no-log', log_notes: [],
  unanchored_claims: ['identity-self-asserted', 'log-head-unanchored'],
  capsule_binding_ok: true, capsule_id_ok: true, manifest_file: 'capsule.yaml',
  manifest_present: true, manifest_ok: true, unsealed_manifests: [], unsealed_refs: [],
  evidence_digests_present: true, evidence_digests_ok: true, binding_errors: [],
  identity_trust: 'self-asserted', identity_statement: 'proves the holder of this key signed',
  signer_subject: 'CN=sealer', local_seal_identity: true,
  ca_chain_checked: false, ca_chain_ok: null, ca_chain_reason: null,
  tsa_chain_checked: false, tsa_chain_ok: null, tsa_chain_reason: null,
  capture_tampered: null, special_entries: [],
};

const replayCall = (over: Record<string, unknown>) => ({
  stream: 'model', provenance: 'served', placeholder: null, call_id: 'MC-1', name: 'model-x',
  provider: 'provider-x', surface: null, mutation_class: null, ...over,
});

/** A run a strict replay refuses, with one recorded replay that has a call of each provenance. */
const replayability = (runId: string) => ({
  run_id: runId, current_error: null, recorded: null, recorded_state: 'absent', recorded_error: null,
  current: {
    schema: 'novafabric.replayability/1', classifier_version: '0.109.0', replayable: 'partial', strict_mocked: 'refuse',
    refusal: { type: 'ModelSurfaceNotServable', message: '1 model call not servable' },
    reexecution: { reexecutable: true, source: 'command', guard: null },
    model_calls: { recorded: 2, servable: 1, not_servable: 1, live: 0, covered: 0 },
    tool_calls: { recorded: 1, servable: 1, not_servable: 0 },
    reasons: [{
      code: 'model_surface_not_servable', count: 1, refuses_strict: true, summary: '1 model call not servable',
      detail: 'replay cannot serve provider-y', by_system: { 'provider-y': { count: 1, hosts: ['api.example.com'] } },
    }],
  },
  dashboard_modes: { forensic: true, dry_run: true, semantic: true, exact: true, mocked: false, intervention: false },
  recorded_replays: [{
    replay_id: 'RP-1', replay_dir: '/replays/RP-1', mode: 'mocked', status: 'success',
    start_time: '2026-07-22T10:00:00Z', end_time: '2026-07-22T10:00:02Z', exit_code: 0, divergence_reason: null,
    fidelity: { verdict: 'diverged', checks: [{ name: 'live_calls', equal: false }, { name: 'exit_code', equal: true }] },
    counts: { model_calls_mocked: 1, tool_calls_mocked: 1, model_calls_live: 1 },
    calls: [
      replayCall({}),
      replayCall({ call_id: 'm-live', provenance: 'live', placeholder: 'live', name: null }),
      replayCall({ stream: 'tool', call_id: 'TC-1', name: 'fetch', provider: null, mutation_class: 'read' }),
      replayCall({ stream: 'tool', call_id: 't-2', provenance: 'refused', placeholder: 'refused', name: 'delete_file', provider: null }),
      replayCall({ stream: 'tool', call_id: 't-3', provenance: 'unmatched', placeholder: 'unmatched', name: 'write', provider: null }),
    ],
    calls_state: 'present', calls_not_listed: 0, calls_error: null,
  }],
  recorded_replays_not_listed: 0, recorded_replays_error: null,
});

/** One run with a call of each kind, and what each of its views reads. */
export function capsuleRoutes(runId: string): RouteTable {
  return {
    [`/api/runs/${runId}/verify`]: { body: SEAL_RESULT },
    [`/api/runs/${runId}/redaction-proof`]: { body: redactionProof(runId) },
    [`/api/runs/${runId}/replayability`]: { body: replayability(runId) },
    [`/api/runs/${runId}/run-lineage`]: {
      body: {
        ok: true, run_id: runId, edge_types_filter: null, count: 2,
        edges: [
          { source_run_id: runId, target_run_id: 'run-002', edge_type: 'spawned' },
          { source_run_id: 'run-003', target_run_id: runId, edge_type: 'contains' },
        ],
      },
    },
    [`/api/runs/${runId}/forensics-timeline`]: {
      body: {
        incident_id: runId, honesty_line: 'Rebuilt from recorded timestamps.', source_checks: [],
        events: [
          { ts: '2026-01-01T10:00:00Z', source_capsule: runId, seq: 0, kind: 'model_call', detail: 'model-x' },
          { ts: '2026-01-01T10:00:01Z', source_capsule: runId, seq: 1, kind: 'tool_call', detail: 'fetch' },
        ],
        gaps: ['no end time recorded for TC-1'],
      },
    },
    [`/api/runs/${runId}`]: {
      body: {
        run_id: runId,
        capsule_path: `/capsules/${runId}`,
        manifest: { run_id: runId, status: 'success' },
        capsule_yaml: `run_id: ${runId}\n`,
        model_calls: [{ model_call_id: 'MC-1', 'gen_ai.request.model': 'model-x', status: 'success', started_at: '2026-01-01T10:00:00.000+00:00', latency_ms: 100 }],
        tool_calls: [{ tool_call_id: 'TC-1', tool_name: 'fetch', status: 'success', started_at: '2026-01-01T10:00:01.000+00:00' }],
        trace: [{ span_id: 's1', name: 'root', started_at: '2026-01-01T10:00:00Z', duration_ms: 400 }],
      },
    },
  };
}

/** `open`: what to press before the panel with the data shows. */
export const WIDE_VIEWS: Array<{ query: string; open?: (page: Page) => Promise<void>; ready: (page: Page) => Locator }> = [
  { query: 'tab=registry', ready: (p) => p.getByRole('region', { name: 'Asset spec' }) },
  { query: 'tab=capture', ready: (p) => p.getByRole('heading', { level: 2, name: 'Capture from your terminal' }) },
  { query: 'tab=policy', ready: (p) => p.getByRole('heading', { level: 2, name: 'Policy Test Suite' }) },
  { query: 'tab=seal', ready: (p) => p.getByRole('heading', { level: 2, name: 'NovaSeal Maker-Checker' }) },
  { query: 'tab=cost', ready: (p) => p.getByRole('region', { name: 'Price table' }) },
  { query: 'tab=evidence', ready: (p) => p.getByRole('columnheader', { name: 'Download' }) },
  { query: 'tab=runs&run=run-001', ready: (p) => p.getByRole('heading', { level: 2, name: 'run-001' }) },
  { query: 'tab=runs&run=run-001&view=trace', ready: (p) => p.getByRole('heading', { level: 2, name: 'run-001' }) },
  {
    query: 'tab=runs&run=run-001&view=events&event=tool:TC-1',
    ready: (p) => p.getByRole('region', { name: 'Event detail' }).getByText('TC-1').first(),
  },
  {
    query: 'tab=runs&run=run-001&view=integrity',
    open: (p) => p.getByRole('button', { name: 'Verify seal' }).click(),
    ready: (p) => p.getByRole('list', { name: 'Verification checks' }),
  },
  {
    query: 'tab=runs&run=run-001&view=lineage',
    ready: (p) => p.getByRole('region', { name: 'Lineage neighbours' }).getByRole('button', { name: 'run-003' }),
  },
  { query: 'tab=runs&run=run-001&view=secrets', ready: (p) => p.getByText('generic-api-key') },
  { query: 'tab=runs&run=run-001&view=forensics', ready: (p) => p.getByText('Rebuilt from recorded timestamps.') },
  {
    query: 'tab=runs&run=run-001&view=replay-modes',
    ready: (p) => p.getByRole('table').getByText('delete_file'),
  },
];
