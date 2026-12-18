/**
 * A secret scan never reads as clean over files the seal does not cover: the
 * redaction proof says nothing about a file added after it was sealed.
 */
import { fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const scanSecrets = vi.fn();

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: {
    governanceVocabularies: vi.fn().mockResolvedValue({ ok: true, vocabularies: [] }),
    scanSecrets: (...a: unknown[]) => scanSecrets(...a),
  },
}));

import RiskTab from '@/components/dashboard/tabs/RiskTab';
import { ScanSecretsPanel } from '@/components/dashboard/tabs/runs/ParityPanels';

const ADDED = 'outputs/planted-after-seal.txt';

function result(added: string[], failOn: string | null = null, tampered: string[] = []) {
  return {
    ok: true, run_id: 'r1', findings_count: { total: 0 }, findings: [],
    fail_on: failOn, triggered: failOn !== null && tampered.length > 0, triggered_count: 0,
    proof_not_covered_by_seal: false, outside_seal_files: added, tampered_files: tampered,
    not_scanned: [],
  };
}

async function scanInRiskTab() {
  render(<RiskTab />);
  fireEvent.change(screen.getByPlaceholderText('01JABC…'), { target: { value: 'r1' } });
  fireEvent.click(screen.getByRole('button', { name: 'Scan secrets' }));
  return screen.findByText('0 findings');
}

beforeEach(() => {
  scanSecrets.mockReset();
  window.history.replaceState(null, '', '/');
});

describe('a secret scan over a capsule with files added after sealing', () => {
  it('names them in the Risk tab and is not shown as a success', async () => {
    scanSecrets.mockResolvedValue(result([ADDED]));
    const count = await scanInRiskTab();
    expect(screen.getByTestId('scan-not-covered').textContent).toContain(ADDED);
    expect(count.className).not.toContain('status-success');
  });

  it('stays a success when every file is covered', async () => {
    scanSecrets.mockResolvedValue(result([]));
    const count = await scanInRiskTab();
    expect(screen.queryByTestId('scan-not-covered')).toBeNull();
    expect(count.className).toContain('status-success');
  });

  it('never says Clean in the Runs panel', async () => {
    scanSecrets.mockResolvedValue(result([ADDED], 'info', ['model-calls.jsonl']));
    render(<ScanSecretsPanel runIds={['r1']} />);
    fireEvent.change(screen.getByLabelText('Run ID'), { target: { value: 'r1' } });
    fireEvent.click(screen.getByRole('button', { name: 'Scan' }));
    const notes = (await screen.findByTestId('scan-not-covered')).textContent;
    expect(notes).toContain(ADDED);
    expect(notes).toContain('Tampered, changed since sealing (1): model-calls.jsonl');
    expect(screen.queryByText('✓ Clean')).toBeNull();
    expect(screen.getByText(/FAIL — the seal does not vouch for everything/)).toBeTruthy();
  });
});
