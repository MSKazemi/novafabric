/** Issue #276 — a read that failed is said, with a retry; it is never an empty list, a zero or a blank. */
import { act, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const listRuns = vi.fn();
const listEvidence = vi.fn();
const getStats = vi.fn();
const pending = () => new Promise(() => {});
// Home waits for this read before it asks for the evidence counts.
const noVersion = () => Promise.reject(new Error('not stubbed'));

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  // Every call this file does not set stays unanswered.
  api: new Proxy({}, {
    get: (_t, k: string) =>
      ({ listRuns, listEvidence, getStats, serverVersion: noVersion } as Record<string, unknown>)[k] ?? pending,
  }),
  getConnection: () => ({ token: 'tok', base: 'http://nova.test' }),
}));

import HomeTab from '@/components/dashboard/tabs/HomeTab';
import InfraTab from '@/components/dashboard/tabs/InfraTab';
import { resetCapabilityStore } from '@/lib/featureGate';
import { ToastProvider } from '@/lib/ToastContext';
import { useSuggestions } from '@/lib/useSuggestions';
import { resetServerVersionCache } from '@/lib/versionContract';

beforeEach(() => {
  resetServerVersionCache();
  resetCapabilityStore();
  [listRuns, listEvidence, getStats].forEach((f) => f.mockReset().mockImplementation(pending));
});
afterEach(() => { vi.unstubAllGlobals(); });

describe('useSuggestions', () => {
  it('keeps the reason until a retry succeeds', async () => {
    const load = vi.fn().mockRejectedValueOnce(new Error('503')).mockResolvedValue(['a']);
    const { result } = renderHook(() => useSuggestions(load));
    await waitFor(() => expect(result.current.error).toBe('503'));
    expect(result.current.values).toEqual([]);
    act(() => result.current.retry());
    await waitFor(() => expect(result.current.values).toEqual(['a']));
    expect(result.current.error).toBeNull();
  });

  it('an empty answer is not a failure', async () => {
    const { result } = renderHook(() => useSuggestions(async () => []));
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.error).toBeNull();
  });

  it('reads nothing while it is held', async () => {
    const load = vi.fn(async () => ['a']);
    const { rerender, result } = renderHook(({ skip }) => useSuggestions(load, skip), { initialProps: { skip: true } });
    expect(load).not.toHaveBeenCalled();
    rerender({ skip: false });
    await waitFor(() => expect(result.current.values).toEqual(['a']));
  });
});

describe('Infra tab', () => {
  const infra = () => render(<ToastProvider><InfraTab /></ToastProvider>);

  it('says the runs could not be loaded, and a retry clears it', async () => {
    listRuns.mockRejectedValueOnce(new Error('503 Service Unavailable')).mockResolvedValue({ runs: [{ run_id: 'R1' }] });
    infra();
    const notice = await screen.findByTestId('load-failed');
    expect(notice).toHaveTextContent('Could not load run suggestions (503 Service Unavailable)');
    expect(notice).toHaveTextContent('unknown, not none');
    fireEvent.click(screen.getByRole('button', { name: 'Retry loading run suggestions' }));
    await waitFor(() => expect(screen.queryByTestId('load-failed')).toBeNull());
    expect(listRuns).toHaveBeenCalledTimes(2);
  });

  it('says nothing when the store simply holds no runs', async () => {
    listRuns.mockResolvedValue({ runs: [] });
    infra();
    await waitFor(() => expect(listRuns).toHaveBeenCalled());
    await new Promise((r) => setTimeout(r, 0));
    expect(screen.queryByTestId('load-failed')).toBeNull();
  });
});

describe('Home tab', () => {
  it('names each part that failed and does not say "No runs yet."', async () => {
    getStats.mockRejectedValue(new Error('stats down'));
    listRuns.mockRejectedValue(new Error('stats down'));
    listEvidence.mockRejectedValue(new Error('evidence down'));
    vi.stubGlobal('fetch', vi.fn(async () => new Response('{}', { status: 500 })));
    render(<HomeTab onNavigate={() => {}} />);
    await waitFor(() => expect(screen.getAllByTestId('load-failed')).toHaveLength(3));
    const said = screen.getAllByTestId('load-failed').map((n) => n.textContent).join(' ');
    expect(said).toContain('Could not load evidence bundle counts (evidence down)');
    expect(said).toContain('Could not load the 7-day cost summary (HTTP 500). The cost is unknown, not zero.');
    expect(said).toContain('Could not load system health (HTTP 500)');
    expect(await screen.findByText('Status unknown: the server state could not be loaded.')).toBeInTheDocument();
    expect(screen.queryByText('No runs yet.')).toBeNull();
  });

  it('a retry reads that part again', async () => {
    vi.stubGlobal('fetch', vi.fn(pending));
    listEvidence.mockRejectedValueOnce(new Error('evidence down')).mockResolvedValue({ total: 0, count: 0, bundles: [] });
    render(<HomeTab onNavigate={() => {}} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Retry loading evidence bundle counts' }));
    await waitFor(() => expect(screen.queryByTestId('load-failed')).toBeNull());
    expect(listEvidence).toHaveBeenCalledTimes(2);
  });
});
