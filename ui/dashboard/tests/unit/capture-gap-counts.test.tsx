/**
 * A call count of 0 from a capture that could not record calls reads as "no call
 * was made". Where the server sends `capture_gaps`, the run list row and the run
 * summary say that calls were not captured, or that the count may be low.
 */
import { cleanup, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { FullCapsule, RunSummary } from '@/lib/api';
import RunList from '@/components/dashboard/tabs/runs/RunList';
import { callGapReason } from '@/components/dashboard/tabs/runs/captureGaps';
import { CapsuleSummary } from '@/components/dashboard/tabs/runs/ExplorerPanels';

// The list is virtualised: jsdom gives it no size of its own.
beforeEach(() => {
  vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(600);
  vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(1024);
  vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockReturnValue(40);
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const run = (over: Partial<RunSummary> = {}): RunSummary => ({
  run_id: 'run-gap-0001', status: 'success', created_at: '2026-12-01T10:00:00Z',
  finished_at: '2026-12-01T10:00:02Z', duration_ms: 2000, exit_code: 0,
  model_call_count: 0, tool_call_count: 0, mutating_tool_count: 0,
  command: ['python', 'agent.py'], novafabric_version: '0.0.0', capsule_path: '/c/run-gap-0001',
  ...over,
});

async function row(summary: RunSummary): Promise<HTMLElement> {
  const { container } = render(
    <RunList
      visibleRuns={[summary]} loadedCount={1} totalApprox={1}
      selected={null} onSelect={() => {}} checkedIds={[]} setCheckedIds={() => {}}
      compareA={null} setCompareA={() => {}} costMap={{}} validationStates={{}}
      onValidate={() => {}} onAction={() => {}} onShowSecrets={() => {}}
      hasMore={false} loadingMore={false} loadMore={() => {}}
    />,
  );
  await waitFor(() => expect(container.querySelector('[data-index="0"]')).not.toBeNull());
  return container.querySelector<HTMLElement>('[data-index="0"]')!;
}

function summaryFacts(summary: RunSummary, capsule: Partial<FullCapsule> = {}) {
  render(
    <CapsuleSummary
      run={summary}
      capsule={{
        run_id: summary.run_id, capsule_path: summary.capsule_path, manifest: { run_id: summary.run_id },
        trace: [], model_calls: [], transport_model_calls: [], tool_calls: [],
        lineage: [], assets: [], inputs: [], outputs: [], ...capsule,
      } as FullCapsule}
      onAction={() => {}}
    />,
  );
  const fact = (label: string) => screen.getByText(label, { selector: 'dt' }).nextElementSibling!.textContent;
  return { model: fact('Model calls'), tool: fact('Tool calls') };
}

const NOT_CAPTURED = { wire_capture: 'unavailable' };

describe('call counts of a run with a capture gap', () => {
  it('says in the run list that calls were not captured, not 0', async () => {
    const element = await row(run({ capture_gaps: NOT_CAPTURED }));
    expect(element).toHaveTextContent('calls not captured');
    expect(element).not.toHaveTextContent('0m · 0t');
  });

  it('keeps recorded counts and says they may be low', async () => {
    const element = await row(run({ model_call_count: 3, tool_call_count: 1, capture_gaps: { in_pod_capsule_sync: 'failed' } }));
    expect(element).toHaveTextContent('3m · 1t, may be partial');
  });

  it.each([
    ['no gap', undefined],
    ['a gap that concerns no call record', { workload_output: 'incomplete' }],
  ])('shows the plain counts with %s', async (_, capture_gaps) => {
    const element = await row(run({ capture_gaps }));
    expect(element).toHaveTextContent('0m · 0t');
    expect(element).not.toHaveTextContent(/captured|partial/);
  });

  it('says in the run summary that calls were not captured', () => {
    expect(summaryFacts(run(), { capture_gaps: NOT_CAPTURED })).toEqual({ model: 'not captured', tool: 'not captured' });
  });

  it('says in the run summary that a recorded count may be low', () => {
    const facts = summaryFacts(run({ model_call_count: 2, capture_gaps: NOT_CAPTURED }), {
      model_calls: undefined, tool_calls: undefined,
    });
    expect(facts).toEqual({ model: '2 (may be partial)', tool: 'not captured' });
  });

  it('shows 0 where nothing is missing', () => {
    expect(summaryFacts(run())).toEqual({ model: '0', tool: '0' });
  });
});

const NOT_CHECKED = { manifest: 'not-checked' };

describe('call counts of a run whose manifest was not checked', () => {
  it('says so in the run list, not 0', async () => {
    const element = await row(run({ capture_gaps: NOT_CHECKED }));
    expect(element).toHaveTextContent('calls not checked');
    expect(element).not.toHaveTextContent('0m · 0t');
  });

  it('keeps recorded counts and says they were not checked', async () => {
    const element = await row(run({ model_call_count: 3, tool_call_count: 1, capture_gaps: NOT_CHECKED }));
    expect(element).toHaveTextContent('3m · 1t, not checked');
  });

  it('says so in the run summary', () => {
    const facts = summaryFacts(run({ model_call_count: 2, capture_gaps: NOT_CHECKED }), {
      model_calls: undefined, tool_calls: undefined,
    });
    expect(facts).toEqual({ model: '2 (not checked)', tool: 'not checked' });
  });
});

describe('a lost capture-health report', () => {
  it('counts as a call gap', () => {
    expect(callGapReason({ capture_health: 'not-written' })).toContain('capture_health: not-written');
  });
});
