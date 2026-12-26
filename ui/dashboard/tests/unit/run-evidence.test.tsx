/**
 * Evidence tab, "Evidence of a run": one press reads the seal, the capture's own account and the
 * run's evidence bundle, and says what that proves and what it does not. A check that did not run
 * never reads as passed, and a result belongs to the run it was asked for.
 */
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import EvidenceTab from '@/components/dashboard/tabs/EvidenceTab';
import { TERMINAL_COMMANDS } from '@/lib/evidenceCommands';
import { COMMANDS } from '@/components/dashboard/commands/commandRegistry';
import { api, ServeApiError, type CapsuleVerifyResult, type EvidenceSummary, type VerifyResult } from '@/lib/api';

/** A sealed capsule with a signature that verifies and a signer nobody pinned. */
const SEAL: CapsuleVerifyResult = {
  sealed: true, configured: false, capsule_id: 'c0ffee', valid: true, errors: [],
  signature_ok: true, timestamp_ok: null, timestamp_present: false, timestamp_trust: 'absent',
  log_integrity_ok: true, log_inclusion: 'carried-proof', sealer_log: 'no-log',
  capsule_binding_ok: true, capsule_id_ok: true, manifest_file: 'capsule.yaml',
  manifest_present: true, manifest_ok: true, unsealed_manifests: [], unsealed_refs: [],
  evidence_digests_present: true, evidence_digests_ok: true, binding_errors: [],
  identity_trust: 'self-asserted', signer_subject: 'CN=sealer', not_covered_by_seal: [],
};

/** The same seal checked against anchors the verifier supplied: every check passes. */
const ANCHORED: CapsuleVerifyResult = {
  ...SEAL, configured: true, pae_encoding: 'dsse-v1', signing_intent: null, signing_intent_status: 'signed',
  timestamp_ok: true, timestamp_present: true, timestamp_strict: true, timestamp_trust: 'anchored',
  tsa_chain_checked: true, tsa_chain_ok: true, log_inclusion: 'local-log', sealer_log: 'entry-found',
  log_notes: [], unanchored_claims: [], identity_trust: 'ca-anchored', local_seal_identity: false,
  ca_chain_checked: true, ca_chain_ok: true, capture_tampered: null, special_entries: [],
  capture_incomplete: null, unreadable_lines: 0,
  redaction_proof: { present: true, usable: true, sha256: `sha256:${'a'.repeat(64)}`, findings_total: 0, unsafe_skips: 0 },
  recorded_inputs: { input_files: 1, asset_records: 2 },
};

const assertion = (dropped: Record<string, number> = {}) => ({
  run_id: 'RUN-A', capture_level: 'L2', event_counts: { 'model-calls.jsonl': 3, 'trace.jsonl': 2 },
  dropped_counts: dropped, unreadable_counts: {},
});

const BUNDLE: EvidenceSummary = { bundle_id: 'b-1', run_id: 'RUN-A', timestamp: '2026-12-01T00:00:00Z', size_bytes: 10, verified: true, run_ids: ['RUN-A'] };
const OTHERS: EvidenceSummary = { ...BUNDLE, bundle_id: 'x', run_id: 'OTHER', run_ids: ['OTHER'] };
/** A bundle whose run signature does not verify: the server names it by its file, with no run. */
const UNATTRIBUTED: EvidenceSummary = { ...BUNDLE, bundle_id: 'b-new', run_id: 'b-new', run_ids: [], verified: false };

const BUNDLE_OK: VerifyResult = {
  bundle_id: 'b-1', run_id: 'RUN-A', valid: true, signature_ok: true, timestamp_ok: null,
  log_integrity_ok: null, seal_available: false, errors: [], signer_trust: 'anchored',
  signer_fingerprints: ['sha256:abc'], members_signed: true, unsigned_members: [],
};

interface Answers {
  seal?: CapsuleVerifyResult | Error;
  bundles?: EvidenceSummary[];
  total?: number;
  bundle?: VerifyResult;
  dropped?: Record<string, number>;
  /** What the completeness answer says about the seal it read. */
  brokenSeal?: { seal_status: string; seal_reason: string };
}

function serve({ seal = SEAL, bundles = [BUNDLE], total, bundle = BUNDLE_OK, dropped, brokenSeal }: Answers = {}) {
  return {
    list: vi.spyOn(api, 'listEvidence').mockResolvedValue({
      bundles, count: bundles.length, total: total ?? bundles.length, truncated: (total ?? 0) > bundles.length,
    }),
    seal: vi.spyOn(api, 'capsuleVerify').mockImplementation(async () => {
      if (seal instanceof Error) throw seal;
      return seal;
    }),
    completeness: vi.spyOn(api, 'evidenceCompleteness').mockImplementation(async (run_id) => ({
      ok: true, run_id, assertion: assertion(dropped), ...brokenSeal,
    })),
    bundle: vi.spyOn(api, 'verifyEvidence').mockResolvedValue(bundle),
  };
}

const field = () => screen.getByRole('textbox', { name: 'Run ID' });
const type = (value: string) => fireEvent.change(field(), { target: { value } });
const result = () => screen.getByTestId('run-evidence-result');
const checked = () => waitFor(() => expect(result()).toHaveTextContent('checked at'));
const detail = () => within(screen.getByTestId('run-evidence-detail'));
const row = (name: RegExp) => within(screen.getByRole('list', { name: 'Checks' })).getByRole('button', { name });

async function check(runId = 'RUN-A') {
  render(<EvidenceTab />);
  await screen.findByRole('textbox', { name: 'Run ID' });
  type(runId);
  fireEvent.click(screen.getByRole('button', { name: 'Check this run' }));
}

beforeEach(() => window.history.replaceState({}, '', '/dashboard?tab=evidence'));
afterEach(() => vi.restoreAllMocks());

describe('before a check', () => {
  it('says nothing is checked, and reads nothing about any run', async () => {
    const calls = serve();
    render(<EvidenceTab />);
    await screen.findByRole('textbox', { name: 'Run ID' });
    expect(result()).toHaveTextContent('Not checked yet');
    for (const button of within(screen.getByRole('list', { name: 'Checks' })).getAllByRole('button')) {
      expect(button).toHaveTextContent('Not run');
    }
    expect(screen.getByRole('button', { name: 'Check this run' })).toBeDisabled();
    expect(calls.seal).not.toHaveBeenCalled();
    expect(calls.completeness).not.toHaveBeenCalled();
    expect(calls.bundle).not.toHaveBeenCalled();
  });

  it('starts from the run named in the link', async () => {
    serve();
    window.history.replaceState({}, '', '/dashboard?tab=evidence&run=RUN-Z');
    render(<EvidenceTab />);
    expect(await screen.findByRole('textbox', { name: 'Run ID' })).toHaveValue('RUN-Z');
  });
});

describe('one press', () => {
  it('reads the seal, the capture account and the newest bundle of the run', async () => {
    const older = { ...BUNDLE, bundle_id: 'b-0' };
    const calls = serve({ bundles: [BUNDLE, older, OTHERS] });
    await check();
    await waitFor(() => expect(row(/Evidence bundle/)).toHaveTextContent('Passed'));
    expect(calls.seal).toHaveBeenCalledWith('RUN-A');
    expect(calls.completeness).toHaveBeenCalledWith('RUN-A');
    expect(calls.bundle.mock.calls).toEqual([['b-1']]);
    // The signer is not pinned: partly established, and never a pass.
    expect(row(/Seal/)).toHaveTextContent('Partly established');
    expect(result()).toHaveTextContent('the signer is not trusted');
    expect(result()).toHaveTextContent('Proves: The files the seal lists are unchanged since they were signed.');
    expect(result()).toHaveTextContent('Does not prove: That what was recorded is true');
    expect(result()).toHaveTextContent('Who signed it');
    // The capture's own counts are a claim, not a check.
    expect(row(/Completeness/)).toHaveTextContent('Claimed');
    expect(new URLSearchParams(window.location.search).get('run')).toBe('RUN-A');
  });

  it('shows what was checked and the command that repeats it', async () => {
    serve();
    await check();
    expect(await screen.findByTestId('trust-checks')).toBeInTheDocument();
    fireEvent.click(row(/Completeness/));
    expect(detail().getByText('nova evidence completeness RUN-A')).toBeInTheDocument();
    expect(detail().getByText(/5 records counted/)).toBeInTheDocument();
    fireEvent.click(row(/Evidence bundle/));
    expect(detail().getByText("nova verify '<bundle>.zip'")).toBeInTheDocument();
    expect(detail().getByText('sha256:abc')).toBeInTheDocument();
  });

  it('says so when capture counted drops', async () => {
    serve({ dropped: { 'trace.jsonl': 4 } });
    await check();
    await waitFor(() => expect(row(/Completeness/)).toHaveTextContent('Gaps counted'));
    expect(result()).toHaveTextContent('4 records');
  });

  it('puts a failed seal first', async () => {
    serve({ seal: { ...SEAL, valid: false, signature_ok: false, errors: ['bad signature'] } });
    await check();
    await waitFor(() => expect(result()).toHaveTextContent('Do not hand this over: the seal check failed'));
    expect(row(/Seal/)).toHaveTextContent('Failed');
    expect(result()).not.toHaveTextContent('unchanged since they were signed');
  });

  it('puts a failed bundle first', async () => {
    serve({ bundle: { ...BUNDLE_OK, valid: false, errors: ['digest mismatch'] } });
    await check();
    await waitFor(() => expect(result()).toHaveTextContent('the evidence bundle check failed'));
    expect(row(/Evidence bundle/)).toHaveTextContent('Failed');
  });

  it('does not call an unsealed run checked', async () => {
    serve({ seal: { sealed: false, configured: false } });
    await check();
    await waitFor(() => expect(result()).toHaveTextContent('Not sealed: nothing about this run is checked'));
    expect(row(/Seal/)).toHaveTextContent('Not sealed');
    expect(result()).not.toHaveTextContent('unchanged since they were signed');
  });

  it.each([
    ['a refusal', new ServeApiError(403, 'missing scope'), 'Not permitted'],
    ['a server without the route', new ServeApiError(404, 'Not Found'), 'Not available here'],
    ['an unknown run', new ServeApiError(404, "run 'RUN-A' not found"), 'Could not check'],
  ])('names %s as that, never as a pass', async (_what, error, word) => {
    serve({ seal: error });
    await check();
    await waitFor(() => expect(row(/Seal/)).toHaveTextContent(word));
    expect(row(/Seal/)).not.toHaveTextContent('Passed');
    expect(result()).not.toHaveTextContent('unchanged since they were signed');
  });

  it('offers to export when the run has no bundle', async () => {
    const calls = serve({ bundles: [] });
    await check();
    await waitFor(() => expect(row(/Evidence bundle/)).toHaveTextContent('None yet'));
    fireEvent.click(row(/Evidence bundle/));
    expect(detail().getByText(/This run has no evidence bundle yet/)).toBeInTheDocument();
    expect(detail().getByText(/^nova export-evidence /)).toBeInTheDocument();
    expect(detail().getByRole('link', { name: 'Run' })).toHaveAttribute('href', expect.stringContaining('run=RUN-A'));
    expect(calls.bundle).not.toHaveBeenCalled();
  });
});

describe('a bundle that may be this run’s and could not be attributed', () => {
  it('is all clear only when there is no such bundle', async () => {
    serve({ seal: ANCHORED, bundles: [OTHERS, BUNDLE] });
    await check();
    await checked();
    expect(row(/Evidence bundle/)).toHaveTextContent('Passed');
    expect(result()).toHaveAttribute('data-tone', 'success');
  });

  it.each([
    ['one with no verified run signature', UNATTRIBUTED],
    ['a failed one signed for other runs, which may hold more', { ...OTHERS, verified: false }],
  ])('keeps an older good bundle from passing: %s', async (_what, newer) => {
    serve({ seal: ANCHORED, bundles: [newer, BUNDLE] });
    await check();
    await checked();
    expect(row(/Evidence bundle/)).toHaveTextContent('Partly established');
    expect(result()).toHaveTextContent('could not be attributed');
    expect(result()).toHaveAttribute('data-tone', 'pending');
  });

  it('is never reported as no bundle at all', async () => {
    const calls = serve({ seal: ANCHORED, bundles: [UNATTRIBUTED] });
    await check();
    await checked();
    expect(row(/Evidence bundle/)).toHaveTextContent('Cannot tell');
    expect(result()).not.toHaveTextContent('no evidence bundle yet');
    expect(result()).toHaveAttribute('data-tone', 'pending');
    fireEvent.click(row(/Evidence bundle/));
    expect(detail().getByText(/could not be attributed/)).toBeInTheDocument();
    expect(detail().queryByText(/no evidence bundle yet/)).toBeNull();
    expect(calls.bundle).not.toHaveBeenCalled();
  });

  it('finds a bundle of several runs by the runs it signs', async () => {
    const calls = serve({ bundles: [{ ...BUNDLE, bundle_id: 'set', run_id: 'set', run_ids: ['RUN-B', 'RUN-A'] }] });
    await check();
    await checked();
    expect(calls.bundle).toHaveBeenCalledWith('set');
    expect(row(/Evidence bundle/)).toHaveTextContent('Passed');
  });
});

describe('a cut bundle list', () => {
  it('states neither absence nor a total', async () => {
    serve({ seal: ANCHORED, bundles: [OTHERS], total: 900 });
    await check();
    await checked();
    expect(row(/Evidence bundle/)).toHaveTextContent('List cut');
    expect(result()).not.toHaveTextContent('no evidence bundle yet');
    expect(result()).toHaveTextContent('list of bundles was cut');
    expect(result()).toHaveAttribute('data-tone', 'pending');
    fireEvent.click(row(/Evidence bundle/));
    expect(detail().getByText(/list of bundles was cut/i)).toBeInTheDocument();
    expect(detail().queryByText(/no evidence bundle yet|of 900/i)).toBeNull();
  });

  it('states no success and counts no bundles of the run', async () => {
    serve({ seal: ANCHORED, bundles: [BUNDLE, { ...BUNDLE, bundle_id: 'b-0' }], total: 900 });
    await check();
    await checked();
    expect(row(/Evidence bundle/)).toHaveTextContent('Partly established');
    expect(result()).toHaveTextContent('list of bundles was cut');
    expect(result()).toHaveAttribute('data-tone', 'pending');
    fireEvent.click(row(/Evidence bundle/));
    expect(detail().getByText(/the newest listed/)).toBeInTheDocument();
    expect(detail().queryByText(/newest of 2|of 900/)).toBeNull();
  });
});

describe('a seal that is gone or broken', () => {
  it.each([
    ['tampered', { tampered: true }],
    ['inconsistent', { unsealed: true, inconsistent: true }],
  ])('shows an unsealed %s run as a failure, with the server’s words', async (_what, flags) => {
    const message = 'The seal of this run was removed and no record explains it.';
    serve({ seal: { sealed: false, configured: null, message, ...flags } });
    await check();
    await checked();
    expect(row(/Seal/)).toHaveTextContent('Failed');
    expect(result()).toHaveTextContent('Do not hand this over: the seal check failed');
    expect(result()).toHaveTextContent(message);
    expect(result()).toHaveAttribute('data-tone', 'failure');
  });

  // `sealed: false` also answers a record the server could not use: it does not know whether there was a seal.
  it('does not say there is no seal when the unseal record cannot be used', async () => {
    const message = 'The record of the removal is damaged.';
    serve({ seal: { sealed: false, configured: null, unseal_record_unusable: true, message } });
    await check();
    await checked();
    expect(result()).toHaveTextContent('Not checked: the unseal record cannot be used');
    expect(result()).not.toHaveTextContent('Not sealed');
    expect(result()).toHaveTextContent(message);
    expect(result()).toHaveAttribute('data-tone', 'pending');
    expect(row(/Seal/)).toHaveTextContent('Could not check');
    expect(row(/Seal/)).not.toHaveTextContent('Not sealed');
  });

  it.each(['invalid', 'digest_mismatch'])(
    'does not read counts over a broken seal as a claim: %s', async (seal_status) => {
      serve({ seal: ANCHORED, brokenSeal: { seal_status, seal_reason: 'trace.jsonl changed' } });
      await check();
      await checked();
      expect(row(/Completeness/)).toHaveTextContent('Seal broken');
      expect(result()).toHaveTextContent('Do not hand this over');
      expect(result()).toHaveAttribute('data-tone', 'failure');
      fireEvent.click(row(/Completeness/));
      expect(detail().getByText(/trace\.jsonl changed/)).toBeInTheDocument();
    });
});

describe('a server that does not answer', () => {
  afterEach(() => vi.useRealTimers());

  it.each(['seal', 'list'] as const)('times the %s read out and offers a retry', async (which) => {
    const calls = serve();
    calls[which].mockImplementation(() => new Promise<never>(() => {}));
    render(<EvidenceTab />);
    await screen.findByRole('textbox', { name: 'Run ID' });
    type('RUN-A');
    vi.useFakeTimers();
    fireEvent.click(screen.getByRole('button', { name: 'Check this run' }));
    await act(async () => { await vi.advanceTimersByTimeAsync(61_000); });
    const name = which === 'seal' ? /Seal/ : /Evidence bundle/;
    expect(row(name)).toHaveTextContent('Could not check');
    fireEvent.click(row(name));
    // The tab's own list shares the list call, so count from here.
    const before = calls[which].mock.calls.length;
    fireEvent.click(detail().getByRole('button', { name: /^Retry loading/ }));
    expect(calls[which]).toHaveBeenCalledTimes(before + 1);
  });
});

describe('a result belongs to its run', () => {
  it('leaves when another run id is typed', async () => {
    serve();
    await check();
    await waitFor(() => expect(row(/Seal/)).toHaveTextContent('Partly established'));
    type('RUN-B');
    expect(result()).toHaveTextContent('Not checked yet');
    expect(row(/Seal/)).toHaveTextContent('Not run');
    expect(screen.queryByTestId('trust-checks')).toBeNull();
  });

  it('never shows a late answer under another run id', async () => {
    const calls = serve();
    let settle: (v: CapsuleVerifyResult) => void = () => {};
    calls.seal.mockImplementation(() => new Promise((r) => { settle = r; }));
    await check();
    await waitFor(() => expect(calls.seal).toHaveBeenCalled());
    type('RUN-B');
    await act(async () => { settle(SEAL); });
    expect(result()).toHaveTextContent('Not checked yet');
    expect(row(/Seal/)).toHaveTextContent('Not run');
  });
});

describe('control bindings', () => {
  it('run on request, and name the profile', async () => {
    serve();
    const bind = vi.spyOn(api, 'evidenceBind').mockResolvedValue({
      ok: true, run_id: 'RUN-A', profile: 'nist-ai-rmf', count: 7, bindings: [],
    });
    await check();
    expect(bind).not.toHaveBeenCalled();
    fireEvent.click(row(/Control bindings/));
    fireEvent.click(screen.getByRole('button', { name: /^Bind/ }));
    expect(await screen.findByText(/7 bindings against/)).toBeInTheDocument();
    expect(bind).toHaveBeenCalledWith('RUN-A');
    type('RUN-B');
    expect(screen.queryByText(/7 bindings against/)).toBeNull();
  });

  it('are cleared by checking the run again', async () => {
    serve();
    const bind = vi.spyOn(api, 'evidenceBind').mockResolvedValue({
      ok: true, run_id: 'RUN-A', profile: 'nist-ai-rmf', count: 7, bindings: [],
    });
    await check();
    await checked();
    fireEvent.click(row(/Control bindings/));
    fireEvent.click(screen.getByRole('button', { name: /^Bind/ }));
    expect(await screen.findByText(/7 bindings against/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Check again' }));
    await checked();
    expect(screen.queryByText(/7 bindings against/)).toBeNull();
    expect(row(/Control bindings/)).toHaveTextContent('Not run');
    expect(bind).toHaveBeenCalledTimes(1);
  });

  it('never show an answer asked before the run was checked again', async () => {
    serve();
    let late: (v: Awaited<ReturnType<typeof api.evidenceBind>>) => void = () => {};
    vi.spyOn(api, 'evidenceBind').mockImplementation(() => new Promise((r) => { late = r; }));
    await check();
    await checked();
    fireEvent.click(row(/Control bindings/));
    fireEvent.click(screen.getByRole('button', { name: /^Bind/ }));
    fireEvent.click(screen.getByRole('button', { name: 'Check again' }));
    await act(async () => { late({ ok: true, run_id: 'RUN-A', profile: 'nist-ai-rmf', count: 7, bindings: [] }); });
    expect(screen.queryByText(/7 bindings against/)).toBeNull();
    expect(row(/Control bindings/)).toHaveTextContent('Not run');
  });

  it('keep the keyboard focus while they run, and run once', async () => {
    serve();
    const bind = vi.spyOn(api, 'evidenceBind').mockImplementation(() => new Promise<never>(() => {}));
    await check();
    fireEvent.click(row(/Control bindings/));
    const button = screen.getByRole('button', { name: /^Bind/ });
    button.focus();
    fireEvent.click(button);
    // Disabled would drop the focus to the page in a browser.
    expect(button).not.toBeDisabled();
    expect(button).toHaveAttribute('aria-disabled', 'true');
    expect(button).toHaveFocus();
    fireEvent.click(button);
    expect(bind).toHaveBeenCalledTimes(1);
  });
});

describe('commands that run in a terminal', () => {
  const family = COMMANDS.filter((c) => c.name.startsWith('nova evidence '));
  const ON_SCREEN = ['nova evidence completeness', 'nova evidence bind'];

  it('cover every other command of the family', () => {
    expect(TERMINAL_COMMANDS.map((c) => c.name).sort())
      .toEqual(family.map((c) => c.name).filter((n) => !ON_SCREEN.includes(n)).sort());
  });

  it('give a reason, and write only flags the command has, with every required one', () => {
    for (const entry of TERMINAL_COMMANDS) {
      const fields = family.find((c) => c.name === entry.name)!.fields;
      const line = entry.line('RUN-A');
      expect(line.startsWith(entry.name), line).toBe(true);
      expect(entry.reason.length, entry.name).toBeGreaterThan(20);
      const written = line.match(/--[a-z-]+/g) ?? [];
      const known = fields.map((f) => f.flag ?? f.label);
      for (const flag of written) expect(known, `${entry.name}: ${flag}`).toContain(flag);
      for (const f of fields.filter((x) => x.required && (x.flag ?? x.label).startsWith('--'))) {
        expect(written, `${entry.name} needs ${f.flag ?? f.label}`).toContain(f.flag ?? f.label);
      }
    }
  });

  it('are shown with their reason and a copy button', async () => {
    serve();
    render(<EvidenceTab />);
    await screen.findByRole('textbox', { name: 'Run ID' });
    for (const entry of TERMINAL_COMMANDS) {
      expect(screen.getByText(entry.line(''))).toBeInTheDocument();
      expect(screen.getByRole('button', { name: `Copy ${entry.line('')}` })).toBeInTheDocument();
    }
    expect(screen.getAllByText('Copy only.')).toHaveLength(TERMINAL_COMMANDS.length);
  });
});
