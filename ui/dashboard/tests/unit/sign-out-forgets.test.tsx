/**
 * What the browser keeps when a sign-in ends (#278).
 *
 * The ids of data subjects were stored by the compliance forms and never removed, the
 * id of a person just erased included; Disconnect left the resume list, the evidence
 * cart and the last compared pair; and other tabs went on showing what they had read.
 */
import { act, cleanup, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import DashboardApp from '@/components/dashboard/DashboardApp';
import { useLocalMru } from '@/components/dashboard/tabs/compliance/useLocalMru';
import { BASE_KEY, clearConnection, disconnect, followOtherTabs, getConnection, onAuthChange, setConnection, TOKEN_KEY } from '@/lib/api';
import { rememberDiffPair } from '@/lib/diffUrlState';
import { useEvidenceCart } from '@/lib/evidenceCart';

const SERVER = window.location.origin;
const SESSION = '@cookie:page-key';
const SUBJECT = 'subject-7f3a';
const CART = 'nova.evidenceCart.v1';
const PAIR = 'nova_diff_last';
const RESUME = 'novafabric.resume-items.v2';

const inStorage = () => JSON.stringify([{ ...localStorage }, { ...sessionStorage }]);

function work(): void {
  localStorage.setItem(RESUME, JSON.stringify([{ tab: 'runs', label: 'run-1', meta: '', icon: '' }]));
  sessionStorage.setItem(CART, JSON.stringify([{ kind: 'run', ref: 'run-1', added_at: 't' }]));
  rememberDiffPair({ a: 'run-1', b: 'run-2' });
}

/** What another tab's write or removal looks like here: the change, then the event. */
function fromAnotherTab(key: string, newValue: string | null): void {
  if (newValue === null) localStorage.removeItem(key);
  else localStorage.setItem(key, newValue);
  window.dispatchEvent(new StorageEvent('storage', { key, newValue, storageArea: localStorage }));
}

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  setConnection(SESSION, SERVER);
});
afterEach(() => {
  cleanup();
  clearConnection();
  vi.unstubAllGlobals();
});

describe('recent inputs of the compliance forms', () => {
  it('are suggested again on this page and never stored', () => {
    const first = renderHook(() => useLocalMru('nova-pii-subjects', 2));
    act(() => first.result.current[1]('a'));
    act(() => first.result.current[1](SUBJECT));
    act(() => first.result.current[1]('a'));
    expect(first.result.current[0]).toEqual(['a', SUBJECT]);
    first.unmount();

    expect(renderHook(() => useLocalMru('nova-pii-subjects')).result.current[0]).toEqual(['a', SUBJECT]);
    expect(renderHook(() => useLocalMru('nova-incident-ids')).result.current[0]).toEqual([]);
    expect(inStorage()).not.toContain(SUBJECT);
  });

  it.each([['a Disconnect', disconnect], ['a session that ran out', clearConnection]])(
    'are gone after %s, an answer that arrives later included', (_name, end) => {
      const form = renderHook(() => useLocalMru('nova-pii-subjects'));
      act(() => form.result.current[1]('a'));
      end();
      act(() => form.result.current[1](SUBJECT));
      form.unmount();
      expect(renderHook(() => useLocalMru('nova-pii-subjects')).result.current[0]).toEqual([]);
    });
});

describe('what was worked on', () => {
  it('is removed by Disconnect; settings and saved views stay', () => {
    work();
    localStorage.setItem('novafabric.theme', 'dark');
    localStorage.setItem('nova.savedViews.runs', '[{"name":"mine"}]');
    const cart = renderHook(() => useEvidenceCart());
    expect(cart.result.current.items).toHaveLength(1);

    act(() => disconnect());

    expect(cart.result.current.items).toEqual([]);
    expect(inStorage()).not.toContain('run-1');
    expect({ ...localStorage }).toEqual({
      'novafabric.theme': 'dark',
      'nova.savedViews.runs': '[{"name":"mine"}]',
    });
  });

  it('is kept when a session merely ran out', () => {
    work();
    clearConnection();
    expect(localStorage.getItem(RESUME)).toContain('run-1');
    expect(sessionStorage.getItem(CART)).toContain('run-1');
    expect(sessionStorage.getItem(PAIR)).toContain('run-1');
  });
});

describe('another tab', () => {
  it('that disconnects ends the connection here and removes the work', () => {
    const ended = vi.fn();
    const stops = [onAuthChange(ended), followOtherTabs()];
    work();

    fromAnotherTab('novafabric.disconnected', '1');
    fromAnotherTab('novafabric.disconnected', null);
    expect(ended).not.toHaveBeenCalled();
    fromAnotherTab(TOKEN_KEY, null);
    fromAnotherTab(BASE_KEY, null);

    expect(ended).toHaveBeenCalledTimes(1);
    expect(ended).toHaveBeenCalledWith(true);
    expect(getConnection().token).toBeNull();
    expect(sessionStorage.getItem(CART) ?? '[]').toBe('[]');
    expect(sessionStorage.getItem(PAIR)).toBeNull();
    stops.forEach((stop) => stop());
  });

  it('that signs in again or changes a setting ends nothing here', () => {
    const ended = vi.fn();
    const stops = [onAuthChange(ended), followOtherTabs()];
    fromAnotherTab(BASE_KEY, SERVER);
    fromAnotherTab(TOKEN_KEY, SESSION);
    fromAnotherTab('novafabric.theme', 'dark');
    expect(ended).not.toHaveBeenCalled();
    expect(getConnection().token).toBe(SESSION);
    stops.forEach((stop) => stop());
  });
});

describe('the dashboard', () => {
  const answers: Record<string, unknown> = {
    '/api/health': { ok: true, version: '1.0' },
    '/api/runs': { runs: [], total: 0 },
  };

  beforeEach(() => {
    vi.stubGlobal('fetch', vi.fn((raw: string) => {
      const body = answers[new URL(raw).pathname];
      return body ? Promise.resolve(new Response(JSON.stringify(body))) : new Promise<Response>(() => {});
    }));
  });

  it('removes what an earlier version stored, at start', async () => {
    localStorage.setItem('nova-erasure-subjects', JSON.stringify([SUBJECT]));
    render(<DashboardApp />);
    await screen.findByText('connected');
    expect(inStorage()).not.toContain(SUBJECT);
  });

  it('forgets at Disconnect', async () => {
    render(<DashboardApp />);
    await screen.findByText('connected');
    work();
    fireEvent.click(screen.getByRole('button', { name: /disconnect/i }));
    await screen.findByRole('button', { name: 'Connect →' });
    expect(inStorage()).not.toContain('run-1');
    expect(screen.queryByText(/another tab/)).toBeNull();
  });

  it('goes back to the connect form when another tab disconnects', async () => {
    render(<DashboardApp />);
    await screen.findByText('connected');
    act(() => {
      fromAnotherTab(TOKEN_KEY, null);
      fromAnotherTab(BASE_KEY, null);
    });
    await waitFor(() => expect(screen.getByText(/ended in another tab/)).toBeInTheDocument());
    expect(screen.queryByText('connected')).toBeNull();
  });
});
