/** A run's cost that leaves calls out is shown as a lower bound, never as the whole cost. */
import { render, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import type { RunSummary } from '@/lib/api';
import RunList from '@/components/dashboard/tabs/runs/RunList';

// jsdom lays nothing out, and a virtualized list with no height renders no rows.
beforeEach(() => {
  vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(600);
  vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(1024);
  vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockReturnValue(40);
});
afterEach(() => vi.restoreAllMocks());

it.each([
  [1, '≥ $0.500000'],
  [0, '$0.500000'],
])('with %i unpriced call(s) the cost reads %s', async (unpriced_calls, shown) => {
  const run = {
    run_id: 'run-1', status: 'success', created_at: '2026-11-27T10:00:00Z', exit_code: 0,
    model_call_count: 2, tool_call_count: 0, command: ['python'], capsule_path: '/c/run-1',
  } as unknown as RunSummary;
  const cost = { input_tokens: 10, output_tokens: 5, cost_usd: 0.5, calls: 2, unpriced_calls };
  const { container } = render(
    <RunList
      visibleRuns={[run]}
      loadedCount={1}
      totalApprox={1}
      selected={null}
      onSelect={() => {}}
      checkedIds={[]}
      setCheckedIds={() => {}}
      compareA={null}
      setCompareA={() => {}}
      costMap={{ 'run-1': cost }}
      validationStates={{}}
      onValidate={() => {}}
      onAction={() => {}}
      onShowSecrets={() => {}}
      hasMore={false}
      loadingMore={false}
      loadMore={() => {}}
    />,
  );
  await waitFor(() => expect(container.querySelector('[data-index="0"]')).not.toBeNull());
  const cell = Array.from(container.querySelectorAll('span[title]'))
    .find((s) => s.textContent?.includes('$'));
  expect(cell?.textContent?.trim()).toBe(shown);
});
