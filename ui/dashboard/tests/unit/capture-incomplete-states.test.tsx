/**
 * Issue #273 (with #268) — a capture that stopped part way is visible in the
 * dashboard and never reads as a finished, verified run.
 *
 * Acceptance criteria pinned here:
 * - A run is incomplete when the server flags it (`capture_incomplete: true` on
 *   the summary or the detail) or its manifest still carries
 *   `metadata.capture_incomplete`; nothing else makes it so.
 * - The run list row says "Capture incomplete" in text, with the recorded
 *   status for screen readers, and draws no status dot that would read as
 *   "Status: success". A finished run's row is unchanged.
 * - The run detail header and summary say "Capture incomplete", explain it,
 *   and give the CLI check (`nova validate <capsule dir>`, quoted when needed).
 * - The integrity headline and the Trust Center verdict never read "Seal
 *   verified" / "Every check passed." for an incomplete run (nor its shareable
 *   summary); a failed verification still reads as failed.
 */
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { CapsuleVerifyResult, FullCapsule, RunSummary } from '@/lib/api';
import {
  CAPTURE_INCOMPLETE_LABEL, isCaptureIncomplete, validateCommand,
} from '@/components/dashboard/tabs/runs/CaptureIncomplete';
import RunList from '@/components/dashboard/tabs/runs/RunList';
import RunInspector from '@/components/dashboard/tabs/runs/RunInspector';
import { CapsuleSummary, IntegrityPanel, integrityHeadline } from '@/components/dashboard/tabs/runs/ExplorerPanels';
import { buildTrustChecks, trustSummary, trustVerdict } from '@/components/dashboard/trust/checks';
import type { DetailView } from '@/components/dashboard/tabs/runs/types';

const RUN_BASE: RunSummary = {
  run_id: 'run-incomplete-0001', status: 'success', created_at: '2026-12-01T10:00:00Z',
  finished_at: '2026-12-01T10:00:02Z', duration_ms: 2000, exit_code: 0,
  model_call_count: 1, tool_call_count: 0, mutating_tool_count: 0,
  command: ['python', 'agent.py'], novafabric_version: '0.110.0', capsule_path: '/c/run-incomplete-0001',
};
const incompleteRun: RunSummary = { ...RUN_BASE, capture_incomplete: true };
const finishedRun: RunSummary = { ...RUN_BASE, run_id: 'run-finished-0002', capsule_path: '/c/run-finished-0002' };

function capsuleFor(run: RunSummary, over: Partial<FullCapsule> = {}): FullCapsule {
  return {
    run_id: run.run_id, capsule_path: run.capsule_path,
    manifest: { run_id: run.run_id, status: run.status },
    trace: [], model_calls: [], transport_model_calls: [], tool_calls: [],
    lineage: [], assets: [], inputs: [], outputs: [],
    ...over,
  } as FullCapsule;
}

/** Every check ran and passed against anchors the verifier supplied (as trust-checks.test.tsx). */
const ANCHORED: CapsuleVerifyResult = {
  sealed: true, configured: true, capsule_id: 'c0ffee', valid: true, errors: [],
  signature_ok: true, pae_encoding: 'dsse-v1', signing_intent: null, signing_intent_status: 'signed',
  timestamp_ok: true, timestamp_present: true, timestamp_strict: true, timestamp_trust: 'anchored',
  timestamp_gen_time: '2026-11-01T00:00:00Z', tsa_subject: 'CN=Example TSA',
  tsa_chain_checked: true, tsa_chain_ok: true, tsa_chain_reason: 'chain ok',
  log_integrity_ok: true, log_inclusion: 'local-log', sealer_log: 'entry-found', log_notes: [],
  unanchored_claims: [], capsule_binding_ok: true, capsule_id_ok: true,
  manifest_file: 'capsule.yaml', manifest_present: true, manifest_ok: true,
  unsealed_manifests: [], unsealed_refs: [],
  evidence_digests_present: true, evidence_digests_ok: true, binding_errors: [],
  identity_trust: 'ca-anchored', identity_statement: 'chains to an anchor you supplied',
  signer_subject: 'CN=sealer', local_seal_identity: false,
  ca_chain_checked: true, ca_chain_ok: true, ca_chain_reason: 'chain ok',
  capture_tampered: null, special_entries: [],
  not_covered_by_seal: [], capture_incomplete: null, unreadable_lines: 0,
  redaction_proof: { present: true, usable: true, sha256: `sha256:${'a'.repeat(64)}`, findings_total: 0, unsafe_skips: 0 },
  recorded_inputs: { input_files: 1, asset_records: 2 },
};

describe('isCaptureIncomplete', () => {
  it('reads the server flag on the summary or the detail, or the manifest marker', () => {
    expect(isCaptureIncomplete(incompleteRun)).toBe(true);
    expect(isCaptureIncomplete(finishedRun, capsuleFor(finishedRun, { capture_incomplete: true }))).toBe(true);
    expect(isCaptureIncomplete(finishedRun, capsuleFor(finishedRun, {
      manifest: { run_id: 'x', metadata: { capture_incomplete: 'capsule finalization had not completed' } },
    }))).toBe(true);
  });

  it('is false for a finished run, an older server, and a falsy marker', () => {
    expect(isCaptureIncomplete(finishedRun, capsuleFor(finishedRun))).toBe(false);
    expect(isCaptureIncomplete(null, null)).toBe(false);
    expect(isCaptureIncomplete({ capture_incomplete: false })).toBe(false);
    expect(isCaptureIncomplete(finishedRun, capsuleFor(finishedRun, {
      manifest: { metadata: { capture_incomplete: '' } },
    }))).toBe(false);
  });
});

describe('validateCommand', () => {
  it('names the capsule directory, quoted for a shell when it needs it', () => {
    expect(validateCommand('/c/run-1')).toBe('nova validate /c/run-1');
    expect(validateCommand("/home/a/my capsules/it's")).toBe("nova validate '/home/a/my capsules/it'\\''s'");
    expect(validateCommand('')).toBe('nova validate <capsule_dir>');
    expect(validateCommand('~/runs/run-1')).toBe('nova validate ~/runs/run-1');
    expect(validateCommand('~/my runs/run-1')).toBe("nova validate ~/'my runs/run-1'");
  });
});

describe('Run list row', () => {
  beforeEach(() => {
    vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(600);
    vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(1024);
    vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockReturnValue(40);
  });
  afterEach(() => vi.restoreAllMocks());

  function renderList(runs: RunSummary[]) {
    return render(
      <RunList
        visibleRuns={runs} loadedCount={runs.length} totalApprox={runs.length}
        selected={null} onSelect={() => {}} checkedIds={[]} setCheckedIds={() => {}}
        compareA={null} setCompareA={() => {}} costMap={{}} validationStates={{}}
        onValidate={() => {}} onAction={() => {}} onShowSecrets={() => {}}
        hasMore={false} loadingMore={false} loadMore={() => {}}
      />,
    );
  }

  it('says "Capture incomplete" in text and never "Status: success" for an incomplete run', async () => {
    const { container } = renderList([incompleteRun, finishedRun]);
    await waitFor(() => expect(container.querySelectorAll('[data-index]').length).toBe(2));
    const incompleteRow = container.querySelector<HTMLElement>('[data-index="0"]')!;
    const finishedRow = container.querySelector<HTMLElement>('[data-index="1"]')!;

    const badge = within(incompleteRow).getByTestId('capture-incomplete-badge');
    expect(badge).toHaveTextContent(CAPTURE_INCOMPLETE_LABEL);
    // Screen readers hear the recorded status only next to the incomplete state.
    expect(badge).toHaveTextContent('recorded status: success; not a finished capture');
    expect(within(incompleteRow).queryByRole('img', { name: 'Status: success' })).toBeNull();
    expect(incompleteRow).toHaveAttribute('data-capture-incomplete', 'true');

    expect(within(finishedRow).queryByTestId('capture-incomplete-badge')).toBeNull();
    expect(within(finishedRow).getByRole('img', { name: 'Status: success' })).toBeInTheDocument();
    expect(finishedRow).not.toHaveAttribute('data-capture-incomplete');
  });
});

describe('Run detail', () => {
  function renderDetail(run: RunSummary, capsule: FullCapsule, detailView: DetailView = 'events') {
    return render(
      <RunInspector
        selected={run} capsule={capsule} detailError={null} runs={[run]} isDistributed={false}
        detailView={detailView} setDetailView={() => {}} replayResult={null}
        secretsState={null} childrenState={null} forensicsState={null}
        onSelect={() => {}} onAction={() => {}}
      />,
    );
  }

  it('shows the state in the header, explains it and gives the nova validate check', () => {
    renderDetail(incompleteRun, capsuleFor(incompleteRun, { capture_incomplete: true }));
    // The header (next to the run id) and the summary's Status both say it.
    const badges = screen.getAllByTestId('capture-incomplete-badge');
    const inHeader = badges.find(b => b.closest('header') !== null);
    expect(inHeader).toBeDefined();
    expect(inHeader!).toHaveTextContent(CAPTURE_INCOMPLETE_LABEL);
    expect(inHeader!.closest('header')).toHaveTextContent('run-incomplete-0001');

    const notice = screen.getByRole('region', { name: /Capture incomplete: this capsule is not a complete record/ });
    expect(notice).toHaveTextContent('metadata.capture_incomplete');
    expect(notice).toHaveTextContent('The recorded status success is the workload');
    expect(within(notice).getByTestId('capture-incomplete-command')).toHaveTextContent(
      'nova validate /c/run-incomplete-0001',
    );
    expect(within(notice).getByRole('button', { name: /^Copy/ })).toBeInTheDocument();
  });

  it('the summary status reads "Capture incomplete", not a plain success', () => {
    render(<CapsuleSummary run={incompleteRun} capsule={capsuleFor(incompleteRun)} onAction={() => {}} />);
    const summary = screen.getByRole('region', { name: 'Run summary' });
    expect(within(summary).getByTestId('capture-incomplete-badge')).toBeInTheDocument();
  });

  it('a finished run shows none of it', () => {
    renderDetail(finishedRun, capsuleFor(finishedRun));
    expect(screen.queryByTestId('capture-incomplete-badge')).toBeNull();
    expect(screen.queryByTestId('capture-incomplete-notice')).toBeNull();
  });

  it('detects the manifest marker even when the summary row carries no flag', () => {
    renderDetail(finishedRun, capsuleFor(finishedRun, {
      manifest: { run_id: finishedRun.run_id, status: 'success', metadata: { capture_incomplete: 'note' } },
    }));
    expect(screen.getByTestId('capture-incomplete-notice')).toBeInTheDocument();
  });
});

describe('No "verified" headline for an incomplete run', () => {
  const CHECKS = [
    { label: 'DSSE signature', ok: true },
    { label: 'RFC 3161 timestamp', ok: true },
    { label: 'Merkle log inclusion', ok: true },
  ];

  it('integrityHeadline: verified becomes capture-incomplete; a failure stays a failure', () => {
    expect(integrityHeadline(ANCHORED, CHECKS).kind).toBe('verified');
    const h = integrityHeadline(ANCHORED, CHECKS, true);
    expect(h.kind).toBe('capture-incomplete');
    expect(h.text).not.toMatch(/Seal verified/);
    const failed = { ...ANCHORED, valid: false, signature_ok: false };
    expect(integrityHeadline(failed, [{ label: 'DSSE signature', ok: false }], true).kind).toBe('failed');
  });

  it('trustVerdict and the shareable summary never say every check passed', () => {
    const checks = buildTrustChecks(ANCHORED);
    expect(trustVerdict(ANCHORED, checks).headline).toBe('Every check passed.');
    const v = trustVerdict(ANCHORED, checks, { captureIncomplete: true });
    expect(v.headline).toMatch(/^Capture incomplete/);
    expect(v.tone).not.toBe('passed');
    expect(trustSummary('R1', ANCHORED, true)).toContain('Verdict: Capture incomplete');
    expect(trustSummary('R1', ANCHORED, true)).not.toContain('Every check passed.');
    const failed = { ...ANCHORED, valid: false };
    expect(trustVerdict(failed, buildTrustChecks(failed), { captureIncomplete: true }).tone).toBe('failed');
  });

  it('IntegrityPanel states the incomplete capture before and after a passing verification', async () => {
    const user = userEvent.setup();
    render(<IntegrityPanel runId="R1" verify={async () => ANCHORED} capsulePath="/c/R1" captureIncomplete />);
    expect(screen.getByTestId('integrity-capture-incomplete')).toHaveTextContent('Capture incomplete.');
    await user.click(screen.getByRole('button', { name: 'Verify seal' }));
    const verdict = await screen.findByTestId('integrity-verdict');
    expect(verdict).toHaveAttribute('data-headline', 'capture-incomplete');
    expect(verdict).not.toHaveTextContent('Seal verified');
    expect(screen.getByTestId('trust-verdict')).toHaveTextContent('Capture incomplete');
    expect(screen.getByTestId('trust-verdict')).not.toHaveTextContent('Every check passed.');
  });
});
