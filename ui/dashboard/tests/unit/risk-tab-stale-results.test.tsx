/**
 * Risk & Assurance tab:
 * - a failed vocabulary read rendered "No vocabularies loaded." (an error read as empty);
 * - a check's result stayed on screen, unlabelled, after the Run ID field changed, so a
 *   result for the previous run sat beside the new run's results.
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const governanceVocabularies = vi.fn();
const scanSecrets = vi.fn();

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: {
    governanceVocabularies: (...a: unknown[]) => governanceVocabularies(...a),
    scanSecrets: (...a: unknown[]) => scanSecrets(...a),
    assureRun: vi.fn(),
    diagnose: vi.fn(),
    classifyFromCapsule: vi.fn(),
  },
}));

import RiskTab from '@/components/dashboard/tabs/RiskTab';

function scanResult(runId: string, total: number) {
  return {
    ok: true, run_id: runId,
    findings_count: { total },
    findings: [],
    fail_on: null, triggered: false, triggered_count: 0,
  };
}

beforeEach(() => {
  governanceVocabularies.mockReset();
  scanSecrets.mockReset();
  window.history.replaceState(null, '', '/');
});

describe('RiskTab vocabularies', () => {
  it('a failed read says it failed, never "No vocabularies loaded."', async () => {
    governanceVocabularies.mockRejectedValue(new Error('503 Service Unavailable'));
    render(<RiskTab />);
    expect(await screen.findByText('Could not load the vocabularies')).toBeTruthy();
    expect(screen.getByRole('alert')).toHaveTextContent('503 Service Unavailable');
    expect(screen.queryByText('No vocabularies loaded.')).toBeNull();
  });

  it('an ok:false body is a failure too', async () => {
    governanceVocabularies.mockResolvedValue({ ok: false, vocabularies: [] });
    render(<RiskTab />);
    expect(await screen.findByText(/Could not load the vocabularies/)).toBeTruthy();
    expect(screen.queryByText('No vocabularies loaded.')).toBeNull();
  });

  it('a good empty answer still says none are loaded', async () => {
    governanceVocabularies.mockResolvedValue({ ok: true, vocabularies: [] });
    render(<RiskTab />);
    await waitFor(() => expect(governanceVocabularies).toHaveBeenCalled());
    expect(await screen.findByText('No vocabularies loaded.')).toBeTruthy();
    expect(screen.queryByText(/Could not load the vocabularies/)).toBeNull();
  });
});

describe('RiskTab results follow the Run ID field', () => {
  it('names the run on the card and hides it when the field names another run', async () => {
    governanceVocabularies.mockResolvedValue({ ok: true, vocabularies: [] });
    scanSecrets.mockResolvedValue(scanResult('run-A', 0));
    render(<RiskTab />);
    const input = screen.getByPlaceholderText('01JABC…');

    fireEvent.change(input, { target: { value: 'run-A' } });
    fireEvent.click(screen.getByRole('button', { name: 'Scan secrets' }));
    await waitFor(() => expect(scanSecrets).toHaveBeenCalledWith('run-A'));
    expect(await screen.findByText('· run run-A')).toBeTruthy();
    expect(screen.getByText('0 findings')).toBeTruthy();

    // The field now names another run: run-A's verdict must not stay on screen.
    fireEvent.change(input, { target: { value: 'run-B' } });
    expect(screen.queryByText('· run run-A')).toBeNull();
    expect(screen.queryByText('0 findings')).toBeNull();

    // Back to run-A: its result is still the right one to show.
    fireEvent.change(input, { target: { value: 'run-A' } });
    expect(screen.getByText('· run run-A')).toBeTruthy();
  });
});
