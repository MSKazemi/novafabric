/**
 * #265 — labelled sample mode. A first-time user with no runs can look around on
 * synthetic runs that are labelled "Sample" everywhere they appear, are never fetched
 * from or sent to the server, never reach the run count, offer no export, and are left
 * in one click.
 */
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const listRuns = vi.fn();
const getStats = vi.fn();

vi.mock('@/lib/api', () => ({
  api: {
    listRuns: (...a: unknown[]) => listRuns(...a),
    getStats: (...a: unknown[]) => getStats(...a),
  },
}));

import OnboardingPanel from '@/components/dashboard/onboarding/OnboardingPanel';
import { SAMPLE_RUNS, isSampleId } from '@/components/dashboard/onboarding/sample/sampleData';

const ULID = /^[0-9A-HJKMNP-TV-Z]{26}$/;

async function enterSampleMode() {
  fireEvent.click(screen.getByRole('button', { name: 'Explore sample data' }));
  return screen.findByTestId('sample-mode');
}

describe('sample data', () => {
  it('marks every record as a sample and uses IDs no real run can have', () => {
    expect(SAMPLE_RUNS.length).toBeGreaterThan(0);
    for (const run of SAMPLE_RUNS) {
      expect(run.sample).toBe(true);
      expect(isSampleId(run.id)).toBe(true);
      expect(run.id).not.toMatch(ULID);
      for (const call of [...run.modelCalls, ...run.toolCalls]) {
        expect(call.sample).toBe(true);
        expect(isSampleId(call.id)).toBe(true);
      }
    }
    expect(isSampleId('01KR5SQZPDGTKE3MDP3ZRX8WP1')).toBe(false);
  });

  it('carries no hash, seal or signature that could be checked as evidence', () => {
    const text = JSON.stringify(SAMPLE_RUNS);
    expect(text).not.toMatch(/sha256|content_hash|seal|signature|dsse/i);
  });

  it('is frozen, so no caller can turn a sample into something else', () => {
    expect(Object.isFrozen(SAMPLE_RUNS)).toBe(true);
    for (const run of SAMPLE_RUNS) {
      expect(Object.isFrozen(run)).toBe(true);
      expect(Object.isFrozen(run.modelCalls)).toBe(true);
      run.modelCalls.forEach((c) => expect(Object.isFrozen(c)).toBe(true));
      run.toolCalls.forEach((c) => expect(Object.isFrozen(c)).toBe(true));
    }
  });
});

describe('OnboardingPanel sample mode', () => {
  const fetchSpy = vi.fn(async () => { throw new Error('sample mode must not call fetch'); });

  beforeEach(() => {
    listRuns.mockReset().mockResolvedValue({ runs: [], count: 0, total: 0, capsule_dir: '/tmp/capsules' });
    getStats.mockReset();
    fetchSpy.mockClear();
    vi.stubGlobal('fetch', fetchSpy);
  });
  afterEach(() => vi.unstubAllGlobals());

  it('shows a named banner region that says the data is synthetic', async () => {
    render(<OnboardingPanel onRunsFound={() => {}} onNavigate={() => {}} />);
    await enterSampleMode();
    // The visible "Sample" tag in the heading is aria-hidden, so the name is not "Sample Sample mode…".
    const banner = screen.getByRole('region', { name: 'Sample mode: synthetic data, not your runs' });
    expect(within(banner).getByText(/not counted in any dashboard statistic/)).toBeTruthy();
    expect(within(banner).getByText(/cannot be exported/)).toBeTruthy();
    expect(within(banner).getByRole('button', { name: 'Leave sample mode' })).toBeTruthy();
    // Focus moves to the banner so assistive technology announces the mode first.
    await waitFor(() => expect(document.activeElement).toBe(within(banner).getByRole('heading', { level: 2 })));
  });

  it('tags every sample run and every call row with a "Sample" text label', async () => {
    render(<OnboardingPanel onRunsFound={() => {}} onNavigate={() => {}} />);
    await enterSampleMode();

    const items = within(screen.getByTestId('sample-run-list')).getAllByRole('listitem');
    expect(items).toHaveLength(SAMPLE_RUNS.length);
    items.forEach((li) => expect(within(li).getByText('Sample')).toBeTruthy());

    for (const run of SAMPLE_RUNS) {
      fireEvent.click(screen.getByRole('button', { name: new RegExp(run.id) }));
      const detail = screen.getByTestId('sample-run-detail');
      expect(within(within(detail).getByRole('heading', { level: 3 })).getByText('Sample')).toBeTruthy();
      expect(within(detail).getByText(run.id, { selector: 'span' })).toBeTruthy();
      const rows = within(detail).getAllByRole('row').filter((r) => within(r).queryAllByRole('columnheader').length === 0);
      expect(rows).toHaveLength(run.modelCalls.length + run.toolCalls.length);
      rows.forEach((row) => expect(within(row).getByText('Sample')).toBeTruthy());
      expect(within(detail).getByText(/no seal and no signature/)).toBeTruthy();
    }
  });

  it('never reads from or reports to the server, so samples cannot reach real statistics', async () => {
    const onRunsFound = vi.fn();
    render(<OnboardingPanel onRunsFound={onRunsFound} onNavigate={() => {}} />);
    await waitFor(() => expect(listRuns).toHaveBeenCalledTimes(1));
    await enterSampleMode();
    for (const run of SAMPLE_RUNS) fireEvent.click(screen.getByRole('button', { name: new RegExp(run.id) }));
    expect(listRuns).toHaveBeenCalledTimes(1);
    expect(getStats).not.toHaveBeenCalled();
    expect(fetchSpy).not.toHaveBeenCalled();
    expect(onRunsFound).not.toHaveBeenCalled();
  });

  it('offers no export, download, evidence, seal or verify action', async () => {
    render(<OnboardingPanel onRunsFound={() => {}} onNavigate={() => {}} />);
    const mode = await enterSampleMode();
    const actions = [...within(mode).queryAllByRole('button'), ...within(mode).queryAllByRole('link')];
    for (const el of actions) {
      expect(el.textContent ?? '').not.toMatch(/export|download|evidence|bundle|cart|seal|sign|verify|replay/i);
    }
    expect(within(mode).queryByRole('link')).toBeNull();
  });

  it('never presents a sample as captured, verified, valid, signed, sealed or trusted, for any run', async () => {
    const CLAIM = /\b(verified|valid|validated|signed|sealed|trusted|authentic|genuine|real capture)\b/i;
    render(<OnboardingPanel onRunsFound={() => {}} onNavigate={() => {}} />);
    const mode = await enterSampleMode();
    for (const run of SAMPLE_RUNS) {
      fireEvent.click(screen.getByRole('button', { name: new RegExp(run.id) }));
      expect(within(screen.getByTestId('sample-run-detail')).getByText(run.id, { selector: 'span' })).toBeTruthy();
      const names = [...mode.querySelectorAll('[aria-label], [title]')]
        .map((el) => `${el.getAttribute('aria-label') ?? ''} ${el.getAttribute('title') ?? ''}`);
      expect([mode.textContent ?? '', ...names].join(' ')).not.toMatch(CLAIM);
      // What verification there is says, in words, that there is none.
      expect(within(mode).getByText(/Sample data has no capsule on disk, no seal and no signature/)).toBeTruthy();
    }
  });

  it('hides the capture guide while in sample mode, so no sample mixes with real-run controls', async () => {
    render(<OnboardingPanel onRunsFound={() => {}} onNavigate={() => {}} />);
    await enterSampleMode();
    expect(screen.queryByTestId('onboarding-panel')).toBeNull();
    expect(screen.queryByRole('button', { name: 'Check for runs' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Copy capture command' })).toBeNull();
  });

  it('leaves in one click, restores the guide with its state, and returns focus', async () => {
    render(<OnboardingPanel onRunsFound={() => {}} onNavigate={() => {}} />);
    fireEvent.change(screen.getByLabelText('Command to capture'), { target: { value: 'python my_agent.py' } });
    await enterSampleMode();

    fireEvent.click(screen.getByRole('button', { name: 'Leave sample mode' }));

    expect(screen.queryByTestId('sample-mode')).toBeNull();
    expect(screen.queryByText('Sample')).toBeNull();
    expect(screen.queryByText(/sample-run-/)).toBeNull();
    expect(screen.getByRole('region', { name: 'Capture your first run' })).toBeTruthy();
    expect((screen.getByLabelText('Command to capture') as HTMLInputElement).value).toBe('python my_agent.py');
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Explore sample data' })));
  });
});
