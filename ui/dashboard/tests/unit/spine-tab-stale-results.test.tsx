/**
 * Accountability Spine tab:
 * - energy, ledger and safety-case results stayed on screen, unlabelled, after the Run ID
 *   field changed, so one run's ledger verdict sat beside another run's safety case;
 * - only the first 20 energy receipts were listed and the rest were dropped silently.
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const getRunEnergy = vi.fn();
const getRunLedger = vi.fn();
const getRunSafetyCase = vi.fn();

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: {
    getRunEnergy: (...a: unknown[]) => getRunEnergy(...a),
    getRunLedger: (...a: unknown[]) => getRunLedger(...a),
    getRunSafetyCase: (...a: unknown[]) => getRunSafetyCase(...a),
  },
}));

import SpineTab from '@/components/dashboard/tabs/SpineTab';

function receipt(i: number) {
  return {
    action_ref: { kind: `action-${i}`, id: `id-${i}` },
    measurement_source: 'rapl',
    confidence: 'measured',
    measured_joules: i,
  };
}

function ledgerOk() {
  return { ok: true, status: 'OK', exit_code: 0, reasons: [], stream_verdicts: {} };
}

function safetyCase() {
  return {
    template_id: 'clymer-generic-v0',
    top_claim_id: 'C-root',
    case_hash: 'sha256:abc',
    residual_risk: null,
    nodes: [
      { node_type: 'claim', id: 'C-root', statement: 'Root claim', backing_state: 'UNSUPPORTED' },
    ],
  };
}

beforeEach(() => {
  getRunEnergy.mockReset();
  getRunLedger.mockReset();
  getRunSafetyCase.mockReset();
  window.history.replaceState(null, '', '/');
});

describe('SpineTab results follow the Run ID field', () => {
  it('names the run on each card and hides them when the field names another run', async () => {
    getRunEnergy.mockResolvedValue({ receipts: [], conservation: null });
    getRunLedger.mockResolvedValue(ledgerOk());
    getRunSafetyCase.mockResolvedValue(safetyCase());
    render(<SpineTab />);
    const input = screen.getByPlaceholderText('01JABC…');

    fireEvent.change(input, { target: { value: 'run-A' } });
    fireEvent.click(screen.getByRole('button', { name: 'Load evidence' }));
    await waitFor(() => expect(getRunLedger).toHaveBeenCalledWith('run-A'));
    expect(await screen.findByText('no energy receipts')).toBeTruthy();
    expect((await screen.findAllByText('· run run-A')).length).toBe(2);

    // Another run: run-A's energy and ledger must not stay beside run-B's safety case.
    fireEvent.change(input, { target: { value: 'run-B' } });
    expect(screen.queryByText('· run run-A')).toBeNull();
    expect(screen.queryByText('no energy receipts')).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'Build safety-case' }));
    await waitFor(() => expect(getRunSafetyCase).toHaveBeenCalledWith('run-B'));
    expect(await screen.findByText('Root claim')).toBeTruthy();
    expect(screen.getByText('· run run-B')).toBeTruthy();
    expect(screen.queryByText('· run run-A')).toBeNull();

    // Back to run-A: its evidence (still the last loaded) is shown again, labelled.
    fireEvent.change(input, { target: { value: 'run-A' } });
    expect(screen.getAllByText('· run run-A').length).toBe(2);
    expect(screen.queryByText('Root claim')).toBeNull();
  });

  it('shows nothing before any load', () => {
    render(<SpineTab />);
    expect(screen.queryByText(/· run /)).toBeNull();
  });
});

describe('SpineTab energy receipts', () => {
  it('says how many receipts it did not list', async () => {
    getRunEnergy.mockResolvedValue({ receipts: Array.from({ length: 25 }, (_, i) => receipt(i)), conservation: null });
    getRunLedger.mockResolvedValue(ledgerOk());
    render(<SpineTab />);
    fireEvent.change(screen.getByPlaceholderText('01JABC…'), { target: { value: 'run-A' } });
    fireEvent.click(screen.getByRole('button', { name: 'Load evidence' }));
    expect(await screen.findByText('showing the first 20 of 25 receipts')).toBeTruthy();
    expect(screen.getByText('action-19')).toBeTruthy();
    expect(screen.queryByText('action-20')).toBeNull();
  });

  it('adds no note when every receipt is listed', async () => {
    getRunEnergy.mockResolvedValue({ receipts: Array.from({ length: 20 }, (_, i) => receipt(i)), conservation: null });
    getRunLedger.mockResolvedValue(ledgerOk());
    render(<SpineTab />);
    fireEvent.change(screen.getByPlaceholderText('01JABC…'), { target: { value: 'run-A' } });
    fireEvent.click(screen.getByRole('button', { name: 'Load evidence' }));
    expect(await screen.findByText('action-19')).toBeTruthy();
    expect(screen.queryByText(/showing the first/)).toBeNull();
  });
});

describe('SpineTab ledger checkpoint', () => {
  const load = async (status: string, reason: string) => {
    getRunEnergy.mockResolvedValue({ receipts: [], conservation: null });
    getRunLedger.mockResolvedValue({ ok: false, status, exit_code: 10, reasons: [reason], stream_verdicts: {} });
    render(<SpineTab />);
    fireEvent.change(screen.getByPlaceholderText('01JABC…'), { target: { value: 'run-A' } });
    fireEvent.click(screen.getByRole('button', { name: 'Load evidence' }));
    expect(await screen.findByText(`· ${reason}`)).toBeTruthy();
  };

  it('says an unreadable checkpoint could not be read, not that there is none', async () => {
    await load('CHECKPOINT_UNREADABLE', 'the checkpoint cannot be read');
    expect(screen.getByText('the checkpoint could not be read — nothing was verified')).toBeTruthy();
    expect(screen.queryByText(/no checkpoint to verify against/)).toBeNull();
  });

  it('says a run without a checkpoint is not anchored', async () => {
    await load('NO_CHECKPOINT', 'no checkpoint at .ledger/checkpoint.json');
    expect(screen.getByText('not anchored — no checkpoint to verify against')).toBeTruthy();
    expect(screen.queryByText(/could not be read/)).toBeNull();
  });
});

