/**
 * A check that did not run is neither a pass nor a failure. The server reports
 * `log_integrity_ok: false` with `log_inclusion: "not-checked"` when there is no
 * inclusion proof and no log, and `nova verify` does not fail on that.
 */
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { IntegrityPanel } from '@/components/dashboard/tabs/runs/ExplorerPanels';
import CapsuleVerifyPanel from '@/components/dashboard/tabs/seal/CapsuleVerifyPanel';
import { api, type CapsuleVerifyResult } from '@/lib/api';
import { buildTrustChecks, trustVerdict } from '@/components/dashboard/trust/checks';

const NO_LOG_PROOF: CapsuleVerifyResult = {
  sealed: true, configured: false, signature_ok: true, timestamp_ok: null,
  timestamp_trust: 'absent', log_integrity_ok: false, log_inclusion: 'not-checked', valid: true,
};

const WHY_LOG = /carries no inclusion proof and no available log holds its entry/;
const WHY_TIME = /No RFC 3161 token in the capsule/;

afterEach(() => vi.restoreAllMocks());

describe('Integrity panel summary', () => {
  it('shows an inclusion check that did not run as not checked, with why, and does not fail the run', async () => {
    const user = userEvent.setup();
    render(<IntegrityPanel runId="R1" verify={async () => NO_LOG_PROOF} />);
    await user.click(screen.getByRole('button', { name: 'Verify seal' }));
    const headline = await screen.findByTestId('integrity-verdict');
    expect(headline).not.toHaveTextContent('FAILED');
    expect(headline).toHaveAttribute('data-headline', 'partial');
    const row = screen.getByTestId('integrity-summary-log-inclusion');
    expect(row).toHaveTextContent('not checked');
    expect(row).toHaveTextContent(WHY_LOG);
    expect(row).not.toHaveTextContent('failed');
    expect(screen.getByTestId('integrity-summary-timestamp-token')).toHaveTextContent(WHY_TIME);
  });
});

describe('Seal tab capsule verify', () => {
  async function verifyRun() {
    vi.spyOn(api, 'capsuleVerify').mockResolvedValue(NO_LOG_PROOF);
    const user = userEvent.setup();
    render(<CapsuleVerifyPanel runIds={[]} />);
    await user.type(screen.getByRole('combobox', { name: 'Run ID' }), '01KRK8');
    await user.click(screen.getByRole('button', { name: 'Verify capsule' }));
    await screen.findByTestId('capsule-check-log-inclusion');
  }

  it('says NOT CHECKED and why, never FAIL or OK', async () => {
    await verifyRun();
    const log = screen.getByTestId('capsule-check-log-inclusion');
    expect(log).toHaveTextContent('NOT CHECKED');
    expect(log).toHaveTextContent(WHY_LOG);
    expect(log).not.toHaveTextContent(/FAIL|OK/);
    expect(screen.getByTestId('capsule-check-timestamp-token')).toHaveTextContent(WHY_TIME);
  });

  it('gives a nova verify command that takes the capsule directory, not the run id', async () => {
    await verifyRun();
    expect(screen.getByText('nova verify <capsule_dir>')).toBeInTheDocument();
    expect(screen.queryByText(/nova verify 01KRK8/)).not.toBeInTheDocument();
  });
});

// `sealed: false` here does not say the run was never sealed: the record that could say is unusable.
describe('an unseal record that cannot be used', () => {
  const UNUSABLE: CapsuleVerifyResult = {
    sealed: false, configured: null, unseal_record_unusable: true,
    message: 'unseal-record.json cannot be used; this capsule is not verified.',
  };
  const NOT_CHECKED = 'Not checked: the unseal record cannot be used';

  it('reads "not checked" in the capsule explorer: summary, verdict and every row', async () => {
    const user = userEvent.setup();
    render(<IntegrityPanel runId="R1" verify={async () => UNUSABLE} />);
    await user.click(screen.getByRole('button', { name: 'Verify seal' }));
    expect(await screen.findByTestId('integrity-verdict')).toHaveTextContent(NOT_CHECKED);
    expect(screen.getByTestId('integrity-verdict')).toHaveTextContent(UNUSABLE.message!);
    expect(screen.getByTestId('trust-verdict')).toHaveTextContent(NOT_CHECKED);
    expect(screen.getByTestId('trust-check-signature')).toHaveTextContent(NOT_CHECKED);
    expect(document.body.textContent).not.toContain('Not sealed');
    expect(document.body.textContent).not.toContain('there is nothing to check');
  });

  it('reads "not checked" in the Seal tab panel', async () => {
    vi.spyOn(api, 'capsuleVerify').mockResolvedValue(UNUSABLE);
    const user = userEvent.setup();
    render(<CapsuleVerifyPanel runIds={[]} />);
    await user.type(screen.getByRole('combobox', { name: 'Run ID' }), '01KRK8');
    await user.click(screen.getByRole('button', { name: 'Verify capsule' }));
    expect(await screen.findByText(new RegExp(NOT_CHECKED))).toHaveTextContent(UNUSABLE.message!);
    expect(document.body.textContent).not.toContain('Not sealed');
  });
});

describe('a seal the log holds and the capsule no longer has', () => {
  const GONE: CapsuleVerifyResult = {
    sealed: false, configured: null, tampered: true, seal_logged_and_gone: true,
    message: 'run R1 was sealed (the NovaSeal log holds its seal), but .seal/ is gone.',
  };
  const SAID = 'A seal was logged for this run and is gone';

  it('is a failed verdict', () => {
    expect(trustVerdict(GONE, buildTrustChecks(GONE))).toMatchObject({ tone: 'failed', headline: `${SAID}.` });
  });

  it('is said in the capsule explorer: summary, verdict and every row', async () => {
    const user = userEvent.setup();
    render(<IntegrityPanel runId="R1" verify={async () => GONE} />);
    await user.click(screen.getByRole('button', { name: 'Verify seal' }));
    expect(await screen.findByTestId('integrity-verdict')).toHaveTextContent(SAID);
    expect(screen.getByTestId('integrity-verdict')).toHaveTextContent(GONE.message!);
    expect(screen.getByTestId('trust-verdict')).toHaveTextContent(SAID);
    expect(screen.getByTestId('trust-check-signature')).toHaveTextContent(SAID);
    expect(document.body.textContent).not.toContain('Not sealed');
    expect(document.body.textContent).not.toContain('there is nothing to check');
  });

  it('is said in the Seal tab panel', async () => {
    vi.spyOn(api, 'capsuleVerify').mockResolvedValue(GONE);
    const user = userEvent.setup();
    render(<CapsuleVerifyPanel runIds={[]} />);
    await user.type(screen.getByRole('combobox', { name: 'Run ID' }), '01KRK8');
    await user.click(screen.getByRole('button', { name: 'Verify capsule' }));
    expect(await screen.findByText(new RegExp(SAID))).toHaveTextContent(GONE.message!);
    expect(document.body.textContent).not.toContain('Not sealed');
  });

  it('is not claimed for a finding that cannot tell whether there was a seal', () => {
    const cannotTell: CapsuleVerifyResult = { sealed: false, configured: null, tampered: true };
    expect(trustVerdict(cannotTell, buildTrustChecks(cannotTell)).headline).not.toContain(SAID);
  });
});
