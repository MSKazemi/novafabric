/**
 * The top bar's "connected" was set once at connect time and never checked
 * again, so it stayed green after `nova serve` died.
 */
import { act, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import DashboardApp from '@/components/dashboard/DashboardApp';

describe('top bar connection indicator', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    localStorage.clear();
    localStorage.setItem('novafabric.serve-token', 'good-token');
    localStorage.setItem('novafabric.serve-base', 'http://127.0.0.1:4321');
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });

  it('stops saying connected when the server dies, and says it again when it returns', async () => {
    let alive = true;
    vi.stubGlobal('fetch', vi.fn(async () => {
      if (!alive) throw new TypeError('Failed to fetch');
      return new Response(JSON.stringify({ ok: true, version: '0.0.0' }), { status: 200 });
    }));
    render(<DashboardApp />);
    await advance(100);
    expect(screen.getByText('connected')).toBeTruthy();

    alive = false;
    await advance(15_000);
    expect(screen.queryByText('connected')).toBeNull();
    expect(screen.getByText('server unreachable')).toBeTruthy();

    alive = true;
    await advance(120_000);
    expect(screen.getByText('connected')).toBeTruthy();
    expect(screen.queryByText('server unreachable')).toBeNull();
  });
});
