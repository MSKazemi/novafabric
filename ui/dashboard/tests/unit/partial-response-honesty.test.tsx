/**
 * A failed or partial response is not a success, a verdict or an empty list, and a
 * result is shown only for the run it was asked about.
 */
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import EvidenceTab from '@/components/dashboard/tabs/EvidenceTab';
import CostTab from '@/components/dashboard/tabs/CostTab';
import CapsuleVerifyPanel from '@/components/dashboard/tabs/seal/CapsuleVerifyPanel';
import { api, type CapsuleVerifyResult } from '@/lib/api';

const bundle = { bundle_id: 'b1', run_id: 'r1', timestamp: '', size_bytes: 10, verified: true };

afterEach(() => vi.restoreAllMocks());

describe('evidence list', () => {
  it('says how many bundles are not listed, and counts all of them', async () => {
    vi.spyOn(api, 'listEvidence').mockResolvedValue({ bundles: [bundle], count: 1, total: 450, truncated: true });
    const onCount = vi.fn();
    render(<EvidenceTab onCountChange={onCount} />);
    expect(await screen.findByText(/Showing 1 of 450/)).toBeInTheDocument();
    expect(onCount).toHaveBeenCalledWith(450);
  });

  it('shows no truncation notice for a complete list', async () => {
    vi.spyOn(api, 'listEvidence').mockResolvedValue({ bundles: [bundle], count: 1, total: 1, truncated: false });
    render(<EvidenceTab />);
    await screen.findByRole('button', { name: 'r1: show details for run r1' });
    expect(screen.queryByText(/Showing 1 of/)).not.toBeInTheDocument();
  });

  it('does not call a bundle invalid when the verify request failed', async () => {
    vi.spyOn(api, 'listEvidence').mockResolvedValue({ bundles: [bundle], count: 1, total: 1 });
    vi.spyOn(api, 'verifyEvidence').mockRejectedValue(new Error('503 Service Unavailable'));
    const user = userEvent.setup();
    render(<EvidenceTab />);
    await user.click(await screen.findByRole('button', { name: 'Verify' }));
    expect(await screen.findByText(/Not verified: 503/)).toBeInTheDocument();
    expect(screen.queryByText(/^invalid/)).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Verify' })).toBeEnabled();
  });
});

describe('seal verdict and the run id field', () => {
  it('shows the verdict for the run asked about and hides it for another', async () => {
    const ok: CapsuleVerifyResult = {
      sealed: true, configured: true, signature_ok: true, timestamp_ok: true,
      log_integrity_ok: true, valid: true,
    };
    vi.spyOn(api, 'capsuleVerify').mockResolvedValue(ok);
    const user = userEvent.setup();
    render(<CapsuleVerifyPanel runIds={[]} />);
    const field = screen.getByRole('combobox', { name: 'Run ID' });
    await user.type(field, 'RUNA');
    await user.click(screen.getByRole('button', { name: 'Verify capsule' }));
    expect(await screen.findByTestId('capsule-check-signature')).toBeInTheDocument();
    await user.type(field, 'B');
    expect(screen.queryByTestId('capsule-check-signature')).not.toBeInTheDocument();
  });
});

describe('cost report', () => {
  it('drops the previous report when the next one fails', async () => {
    vi.spyOn(api, 'costPricing').mockResolvedValue({ pricing: [], source: 's', note: '' });
    vi.spyOn(api, 'listRuns').mockRejectedValue(new Error('offline'));
    vi.spyOn(api, 'costReport')
      .mockResolvedValueOnce({ ok: true, backend: 'capsules', run_id: null, days: 7, note: '', totals: { input_tokens: 0, completion_tokens: 0, cost_usd: 0 }, by_model: [] })
      .mockRejectedValueOnce(new Error('404 run not found'));
    const user = userEvent.setup();
    render(<CostTab />);
    expect(await screen.findByText('backend: capsules')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Run report' }));
    expect(await screen.findByText('404 run not found')).toBeInTheDocument();
    expect(screen.queryByText('backend: capsules')).not.toBeInTheDocument();
  });
});
