/**
 * A server with no stream tickets is named in words; the list is not also said
 * to be reconnecting.
 */
import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import RunFilters, { type RunFiltersProps } from '@/components/dashboard/tabs/runs/RunFilters';
import { LIVE_UPDATES_UNSUPPORTED } from '@/lib/api';
import { INITIAL_LIVE_TRACKER, type LiveTracker } from '@/lib/freshness';

vi.mock('@/components/dashboard/tabs/runs/RunsSavedViewsBar', () => ({ default: () => null }));

const noop = () => {};
const down: LiveTracker = { ...INITIAL_LIVE_TRACKER, downSince: Date.now() };

function show(extra: Partial<RunFiltersProps>) {
  const props: RunFiltersProps = {
    visibleCount: 1, totalApprox: 1, liveConnected: false, liveTracker: down, refresh: noop,
    search: '', setSearch: noop, statusFilter: 'all', setStatusFilter: noop,
    sort: 'newest' as RunFiltersProps['sort'], setSort: noop,
    since: '', setSince: noop, until: '', setUntil: noop, ...extra,
  };
  return render(<RunFilters {...props} />);
}

const indicator = (c: HTMLElement) => c.querySelector('[data-freshness]');

describe('RunFilters live notice', () => {
  it('says which server version live updates need, instead of reconnecting', () => {
    const { container } = show({ liveNotice: LIVE_UPDATES_UNSUPPORTED });
    expect(screen.getByText('Live updates need server >= 0.114.0')).toBeTruthy();
    expect(indicator(container)).toBeNull();
  });

  it('keeps the freshness words when there is no notice', () => {
    const { container } = show({ liveNotice: null });
    expect(indicator(container)?.getAttribute('data-freshness')).toBe('reconnecting');
  });

  it('still says when the browser is offline', () => {
    const { container } = show({
      liveNotice: LIVE_UPDATES_UNSUPPORTED, liveTracker: { ...down, browserOffline: true },
    });
    expect(indicator(container)?.getAttribute('data-freshness')).toBe('offline');
  });
});
