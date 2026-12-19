/**
 * A result that left capsules out says how many and which, wherever it is shown:
 * the query panel, the runs filter bar and a dashboard widget.
 */
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import UnusableCapsulesNotice from '@/components/ui/UnusableCapsulesNotice';
import FilterBar from '@/components/dashboard/tabs/runs/FilterBar';
import { CustomQueryPanel } from '@/components/dashboard/tabs/AnalyticsTab';
import { api, type FilterRunsResult, type QueryPanelResult } from '@/lib/api';

const SKIPPED = { total: 1, capsule_ids: ['bad-bare'] };
const TEXT = /1 unusable capsule was skipped and is not in this result: bad-bare/;

vi.mock('@/components/ui/CapabilityGate', () => ({
  default: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));

afterEach(() => vi.restoreAllMocks());

describe('UnusableCapsulesNotice', () => {
  it('renders nothing without the field', () => {
    const { container } = render(<UnusableCapsulesNotice block={undefined} />);
    expect(container).toBeEmptyDOMElement();
  });

  it('says how many ids are not listed', () => {
    render(<UnusableCapsulesNotice block={{ total: 102, capsule_ids: ['a', 'b'] }} />);
    expect(screen.getByRole('alert').textContent).toContain(
      '102 unusable capsules were skipped and are not in this result: a, b and 100 more',
    );
  });
});

describe('where results are shown', () => {
  it('the runs filter bar', () => {
    const result: FilterRunsResult = {
      filter: 'status:success', scope: 'node', where: '', cli_equivalent: 'nova query',
      matched: 0, truncated: false, complete: false, incomplete_reasons: [],
      since: '', until: '', items: [], unusable_capsules: SKIPPED,
    };
    render(
      <FilterBar value="status:success" onApply={() => {}} scope="node" onScopeChange={() => {}}
        result={result} loading={false} error={null} />,
    );
    expect(screen.getByRole('alert').textContent).toMatch(TEXT);
  });

  it('the query panel', async () => {
    const result: QueryPanelResult = {
      schema_version: '0.1.0', generated_at: '', query: {},
      time_window: { since: '', until: '' }, columns: ['count()'], rows: [{ 'count()': 1 }],
      row_count: 1, truncated: false,
      index: { engine: 'sqlite', built_at: '', capsule_count: 1 },
      cli_equivalent: 'nova query', unusable_capsules: SKIPPED,
    };
    vi.spyOn(api, 'runQuery').mockResolvedValue(result);
    render(<CustomQueryPanel />);
    await userEvent.click(screen.getByRole('button', { name: 'Run query' }));
    expect((await screen.findByRole('alert')).textContent).toMatch(TEXT);
  });
});
