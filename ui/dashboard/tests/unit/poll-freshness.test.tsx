/**
 * Issue #282 — polled panels say how current they are, back off after
 * failures, and stale data is never labelled "live".
 */
import { act, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  INITIAL_POLL_TRACKER,
  POLL_BACKOFF_MAX_MS,
  describePollFreshness,
  nextPollDelay,
  pollPhase,
  reducePoll,
  staleAfterMs,
  type PollEvent,
  type PollTracker,
} from '@/lib/pollFreshness';
import PollFreshnessIndicator from '@/components/ui/PollFreshnessIndicator';

const T0 = 1_700_000_000_000;
const I = 15_000;
const run = (events: PollEvent[], from: PollTracker = INITIAL_POLL_TRACKER) => events.reduce(reducePoll, from);
const clock = (ms: number) => `@${ms - T0}`;

describe('nextPollDelay', () => {
  it('is exactly the interval while healthy', () => {
    expect(nextPollDelay(0, I, () => 0)).toBe(I);
    expect(nextPollDelay(0, I, () => 1)).toBe(I);
  });

  it('grows exponentially after consecutive failures, within the jitter window', () => {
    for (const n of [1, 2, 3, 4]) {
      const d = Math.min(I * 2 ** n, POLL_BACKOFF_MAX_MS);
      expect(nextPollDelay(n, I, () => 1)).toBe(d);
      const lo = nextPollDelay(n, I, () => 0);
      expect(lo).toBe(Math.max(I, d / 2));
      const mid = nextPollDelay(n, I, () => 0.5);
      expect(mid).toBeGreaterThanOrEqual(lo);
      expect(mid).toBeLessThanOrEqual(d);
    }
  });

  it('never exceeds the cap, even for absurd failure counts', () => {
    expect(nextPollDelay(10, I, () => 1)).toBe(POLL_BACKOFF_MAX_MS);
    expect(nextPollDelay(5000, I, () => 1)).toBe(POLL_BACKOFF_MAX_MS);
    expect(nextPollDelay(Number.POSITIVE_INFINITY, I, () => 1)).toBe(POLL_BACKOFF_MAX_MS);
    expect(nextPollDelay(Number.NaN, I, () => 1)).toBe(I);
  });

  it('never polls a failing server faster than a healthy one', () => {
    for (const n of [1, 2, 3, 20]) expect(nextPollDelay(n, I, () => 0)).toBeGreaterThanOrEqual(I);
    // An interval above the cap: the cap rises to the interval instead of undercutting it.
    expect(nextPollDelay(3, 10 * 60_000, () => 0)).toBe(10 * 60_000);
  });

  it('treats a broken random source as 0 instead of NaN', () => {
    expect(nextPollDelay(2, I, () => Number.NaN)).toBe(Math.max(I, (I * 4) / 2));
    expect(nextPollDelay(2, I, () => 7)).toBe(I * 4);
  });
});

describe('reducePoll + pollPhase', () => {
  it('starts as connecting and is live after the first success', () => {
    expect(pollPhase(INITIAL_POLL_TRACKER, T0, I)).toBe('connecting');
    const s = run([{ type: 'poll-started' }, { type: 'poll-ok', at: T0 }]);
    expect(pollPhase(s, T0 + 1000, I)).toBe('live');
    expect(s.inFlight).toBe(false);
  });

  it('a failed refresh is "retrying", never "live", and keeps the last success time', () => {
    const s = run([{ type: 'poll-ok', at: T0 }, { type: 'poll-started' }, { type: 'poll-failed', at: T0 + I }]);
    expect(pollPhase(s, T0 + I, I)).toBe('retrying');
    expect(s.lastSuccessAt).toBe(T0);
    expect(s.failures).toBe(1);
    const healed = reducePoll(s, { type: 'poll-ok', at: T0 + 2 * I });
    expect(healed.failures).toBe(0);
    expect(pollPhase(healed, T0 + 2 * I, I)).toBe('live');
  });

  it('data older than the stale window is "not updated since", or "refreshing…" while a poll runs', () => {
    const s = run([{ type: 'poll-ok', at: T0 }]);
    const late = T0 + staleAfterMs(I) + 1;
    expect(pollPhase(s, T0 + staleAfterMs(I), I)).toBe('live');
    expect(pollPhase(s, late, I)).toBe('stale');
    expect(pollPhase(reducePoll(s, { type: 'poll-started' }), late, I)).toBe('refreshing');
  });

  it('offline wins over every other state; paused wins over retrying', () => {
    const failing = run([{ type: 'poll-ok', at: T0 }, { type: 'poll-failed', at: T0 }]);
    expect(pollPhase(reducePoll(failing, { type: 'browser-offline' }), T0, I)).toBe('offline');
    expect(pollPhase(reducePoll(failing, { type: 'paused' }), T0, I)).toBe('paused');
    const back = run([{ type: 'browser-offline' }, { type: 'browser-online' }], failing);
    expect(pollPhase(back, T0, I)).toBe('retrying');
    expect(pollPhase(run([{ type: 'paused' }, { type: 'resumed' }], failing), T0, I)).toBe('retrying');
  });

  it('returns the same object for no-op events (no extra renders)', () => {
    const s = run([{ type: 'paused' }]);
    expect(reducePoll(s, { type: 'paused' })).toBe(s);
    expect(reducePoll(INITIAL_POLL_TRACKER, { type: 'browser-online' })).toBe(INITIAL_POLL_TRACKER);
  });
});

describe('describePollFreshness', () => {
  const now = T0 + 3 * 60_000;

  it('labels every non-current phase with when the data is from', () => {
    expect(describePollFreshness('retrying', T0, now, I, clock).label).toBe('update failed — showing data from @0');
    expect(describePollFreshness('offline', T0, now, I, clock).label).toBe('offline — showing data from @0');
    expect(describePollFreshness('paused', T0, now, I, clock).label).toBe('paused — showing data from @0');
    expect(describePollFreshness('stale', T0, now, I, clock).label).toBe('not updated since @0');
    expect(describePollFreshness('retrying', null, now, I, clock).label).toBe('update failed — no data loaded yet');
  });

  it('only the live phase has the ok tone; failures are bad', () => {
    expect(describePollFreshness('live', T0, now, I, clock).tone).toBe('ok');
    for (const p of ['retrying', 'offline', 'stale'] as const) {
      expect(describePollFreshness(p, T0, now, I, clock).tone).toBe('bad');
    }
    expect(describePollFreshness('paused', T0, now, I, clock).tone).toBe('pending');
  });

  it('puts the ageing text in the detail, not the label', () => {
    const f = describePollFreshness('live', T0, now, I, clock);
    expect(f.label).toBe('live');
    expect(f.detail).toBe('last updated 3 min ago');
    expect(f.title).toContain('every 15 s');
  });
});

describe('PollFreshnessIndicator', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(T0);
  });
  afterEach(() => vi.useRealTimers());

  it('puts the state word in a polite live region and the age outside it', () => {
    const s = run([{ type: 'poll-ok', at: T0 }]);
    const { container } = render(
      <PollFreshnessIndicator tracker={s} intervalMs={I} subject="Alerts" clock={clock} tickMs={5000} />,
    );
    const region = screen.getByRole('status');
    expect(region).toHaveAttribute('aria-live', 'polite');
    expect(region).toHaveTextContent('Alerts: live');
    expect(region).not.toHaveTextContent('last updated');
    expect(container).toHaveTextContent('last updated less than a minute ago');
  });

  it('ages a silent panel into "not updated since …" on its own tick', () => {
    const s = run([{ type: 'poll-ok', at: T0 }]);
    const { container } = render(
      <PollFreshnessIndicator tracker={s} intervalMs={I} clock={clock} tickMs={5000} />,
    );
    expect(container.querySelector('[data-freshness]')).toHaveAttribute('data-freshness', 'live');
    act(() => { vi.advanceTimersByTime(staleAfterMs(I) + 5000); });
    expect(screen.getByRole('status')).toHaveTextContent('not updated since @0');
    expect(container.querySelector('[data-freshness]')).toHaveAttribute('data-freshness', 'stale');
  });

  it('does not change the announced words while a failing panel keeps failing', () => {
    let s = run([{ type: 'poll-ok', at: T0 }, { type: 'poll-failed', at: T0 + I }]);
    const { rerender } = render(<PollFreshnessIndicator tracker={s} intervalMs={I} clock={clock} />);
    const first = screen.getByRole('status').textContent;
    s = run([{ type: 'poll-started' }, { type: 'poll-failed', at: T0 + 3 * I }], s);
    rerender(<PollFreshnessIndicator tracker={s} intervalMs={I} clock={clock} />);
    expect(screen.getByRole('status').textContent).toBe(first);
  });
});
