/**
 * A sealed capsule cannot be redacted from the dashboard: rewriting its redaction
 * proof would break the seal. The server marks such runs `sealed: true`; both
 * redact buttons are then disabled and say why.
 */
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { api, type CapsuleVerifyResult, type RedactionProof, type RunSummary } from '@/lib/api';
import CapsuleVerifyPanel from '@/components/dashboard/tabs/seal/CapsuleVerifyPanel';
import { buildTrustChecks, trustVerdict } from '@/components/dashboard/trust/checks';
import RunList from '@/components/dashboard/tabs/runs/RunList';
import SecretScanPanel from '@/components/dashboard/tabs/runs/SecretScanPanel';
import { SEALED_REDACT_REASON, UNSEALED_REDACT_NOTE } from '@/components/dashboard/tabs/runs/SealedRedact';

const RUN: RunSummary = {
  run_id: 'run-sealed-0001', status: 'success', created_at: '2026-12-01T10:00:00Z',
  finished_at: '2026-12-01T10:00:02Z', duration_ms: 2000, exit_code: 0,
  model_call_count: 1, tool_call_count: 0, mutating_tool_count: 0,
  command: ['python', 'agent.py'], novafabric_version: '0.113.0', capsule_path: '/c/run-sealed-0001',
};

const PROOF = {
  proof_id: 'p1', created_at: '2026-12-01T10:00:00Z', chain_hash: 'sha256:0',
  scanner: { name: 's', version: '1', engine: 'e', engine_version: '1' }, packs: [],
  bytes_scanned: 0, bytes_redacted: 0, findings_count: { total: 0, by_severity: {} },
  findings: [], targets: [],
} as unknown as RedactionProof;

function renderList(run: RunSummary, onAction = vi.fn()) {
  render(
    <RunList
      visibleRuns={[run]} loadedCount={1} totalApprox={1} selected={run} onSelect={vi.fn()}
      checkedIds={[]} setCheckedIds={vi.fn()} compareA={null} setCompareA={vi.fn()}
      costMap={{}} validationStates={{}} onValidate={vi.fn()} onAction={onAction}
      onShowSecrets={vi.fn()} hasMore={false} loadingMore={false} loadMore={vi.fn()}
    />,
  );
  return onAction;
}

function panel(sealed: boolean, proof: RedactionProof | null, error: string | null = null) {
  const onRunRedact = vi.fn();
  render(
    <SecretScanPanel
      runId={RUN.run_id} capsulePath={RUN.capsule_path} proof={proof} loading={false}
      error={error} sealed={sealed} onRunRedact={onRunRedact}
    />,
  );
  return onRunRedact;
}

describe('the run list redact button', () => {
  // jsdom lays nothing out: give the virtualised list a height so it draws rows.
  beforeEach(() => {
    vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(600);
    vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(1024);
    vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockReturnValue(40);
  });
  afterEach(() => vi.restoreAllMocks());

  it('is disabled for a sealed run and gives the reason', async () => {
    const onAction = renderList({ ...RUN, sealed: true });
    const button = await screen.findByRole('button', { name: 'redact' });
    expect(button).toBeDisabled();
    expect(button).toHaveAttribute('title', SEALED_REDACT_REASON);
    await userEvent.click(button);
    expect(onAction).not.toHaveBeenCalled();
  });

  it('badges a run whose seal is invalid and keeps redact disabled', async () => {
    renderList({ ...RUN, seal_invalid: true });
    expect(screen.getByText('seal invalid')).toBeInTheDocument();
    expect(await screen.findByRole('button', { name: 'redact' })).toBeDisabled();
  });

  it('works for a run that is not flagged as sealed', async () => {
    const onAction = renderList(RUN);
    await userEvent.click(await screen.findByRole('button', { name: 'redact' }));
    expect(onAction).toHaveBeenCalledWith(RUN, 'redact');
  });
});

describe('the secrets panel', () => {
  it('disables the rescan button of a sealed run and shows the reason', () => {
    panel(true, PROOF);
    expect(screen.getByRole('button', { name: /re-scan/i })).toBeDisabled();
    expect(screen.getByText(SEALED_REDACT_REASON)).toBeInTheDocument();
  });

  it('disables "Run redact now" of a sealed run with no proof', () => {
    panel(true, null, '404 not found');
    expect(screen.getByRole('button', { name: /run redact now/i })).toBeDisabled();
    expect(screen.getByText(SEALED_REDACT_REASON)).toBeInTheDocument();
  });

  it('leaves an unsealed run alone', async () => {
    const onRunRedact = panel(false, PROOF);
    await userEvent.click(screen.getByRole('button', { name: /re-scan/i }));
    expect(onRunRedact).toHaveBeenCalled();
    expect(screen.queryByText(SEALED_REDACT_REASON)).not.toBeInTheDocument();
  });
});

describe('a capsule whose seal was removed on purpose', () => {
  beforeEach(() => {
    vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(600);
    vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(1024);
    vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockReturnValue(40);
  });
  afterEach(() => vi.restoreAllMocks());

  it('has a badge in the run list, and redact says what it acts on', async () => {
    const onAction = renderList({ ...RUN, unsealed: true });
    const button = await screen.findByRole('button', { name: 'redact' });
    expect(screen.getByText('unsealed')).toBeInTheDocument();
    expect(button).toBeEnabled();
    expect(button).toHaveAttribute('title', UNSEALED_REDACT_NOTE);
    await userEvent.click(button);
    expect(onAction).toHaveBeenCalled();
  });

  it('is noted in the secrets panel', () => {
    render(
      <SecretScanPanel
        runId={RUN.run_id} capsulePath={RUN.capsule_path} proof={PROOF} loading={false}
        error={null} unsealed onRunRedact={vi.fn()}
      />,
    );
    expect(screen.getByRole('button', { name: /re-scan/i })).toBeEnabled();
    expect(screen.getByText(UNSEALED_REDACT_NOTE)).toBeInTheDocument();
  });

  it('gets a verdict and a badge, not "not sealed"', async () => {
    const result = {
      sealed: false, unsealed: true, configured: null,
      message: 'The seal was removed on purpose; this capsule is not verified.',
    } as unknown as CapsuleVerifyResult;
    const verdict = trustVerdict(result, buildTrustChecks(result));
    expect(verdict.headline).toBe('Unsealed: nothing about this capsule is verified.');
    expect(verdict.tone).toBe('neutral');

    vi.spyOn(api, 'capsuleVerify').mockResolvedValue(result);
    render(<CapsuleVerifyPanel runIds={[]} />);
    await userEvent.type(screen.getByLabelText('Run ID'), 'run-1{Enter}');
    expect(await screen.findByText('unsealed')).toBeInTheDocument();
    expect(screen.queryByText(/^Not sealed/)).not.toBeInTheDocument();
  });

  it('keeps "not sealed" for a capsule that never had a seal', () => {
    const result = { sealed: false, message: 'm' } as unknown as CapsuleVerifyResult;
    expect(trustVerdict(result, buildTrustChecks(result)).headline)
      .toBe('Not sealed: nothing about this capsule is verified.');
  });
});
