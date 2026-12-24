/**
 * #312 — which support guidance each connection failure really selects.
 *
 * `@/lib/api` is NOT mocked: only `fetch` is stubbed, so every state here is
 * produced by the same code that produces it in the browser.
 */
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import DashboardApp from '@/components/dashboard/DashboardApp';
import DoctorPanel from '@/components/dashboard/tabs/admin/DoctorPanel';
import { api } from '@/lib/api';

const TOKEN_KEY = 'novafabric.serve-token';
const DENIED = 'did not accept this session token';
const FORBIDDEN = 'refused this request (HTTP 403)';
const TIMEOUT = 'did not answer in time';
const DISCONNECTED = 'The dashboard is not connected';

type Answer = Response | 'hang' | 'hang-body';

/** A request that never answers, but gives up when its signal does, like real fetch. */
function never<T>(signal?: AbortSignal | null): Promise<T> {
  return new Promise<T>((_resolve, reject) => {
    signal?.addEventListener('abort', () => reject(signal.reason));
  });
}

/** Answer by path; a path with no answer stays pending, so unrelated views just load. */
function serve(answers: Record<string, () => Answer>) {
  vi.stubGlobal('fetch', vi.fn((url: string, init?: RequestInit) => {
    const answer = answers[new URL(url).pathname]?.() ?? 'hang';
    if (answer === 'hang') return never<Response>(init?.signal);
    if (answer === 'hang-body') {
      return Promise.resolve({ ok: true, status: 200, json: () => never(init?.signal) } as Response);
    }
    return Promise.resolve(answer);
  }));
}

const ok = (body: unknown = {}) => () => new Response(JSON.stringify(body), { status: 200 });
const status = (code: number) => () => new Response('{}', { status: code });
const UP = { '/api/health': ok({ ok: true, version: '0.0.0' }) };
const HEALTHY = { ...UP, '/api/runs': ok() };

const help = () => screen.getByRole('region', { name: 'Local troubleshooting' });
const findHelp = () => screen.findByRole('region', { name: 'Local troubleshooting' });

/** What a sign-in leaves behind: the page key of a cookie session. */
const SESSION = '@cookie:page-key';

function storeSession() {
  localStorage.setItem(TOKEN_KEY, SESSION);
  localStorage.setItem('novafabric.serve-base', 'http://127.0.0.1:4321');
}

function submitToken() {
  fireEvent.change(screen.getByPlaceholderText('paste token from terminal'), { target: { value: 'tok-SECRET-123' } });
  fireEvent.click(screen.getByRole('button', { name: 'Connect →' }));
}

const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });

beforeEach(() => localStorage.clear());
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe('a token the server no longer accepts', () => {
  it('gives denied-token guidance when a connected session expires', async () => {
    storeSession();
    let expired = false;
    // The dashboard signs out only when the authenticated probe is refused as well.
    const refused = () => (expired ? status(401)() : 'hang' as const);
    serve({ ...HEALTHY, '/api/doctor': refused, '/api/version': refused });
    render(<DashboardApp />);
    await screen.findByText('connected');

    expired = true;
    await act(async () => { await api.doctor().catch(() => undefined); });

    expect(await findHelp()).toHaveTextContent(DENIED);
    expect(help()).not.toHaveTextContent(DISCONNECTED);
    expect(screen.getByText(/Session expired/)).toBeInTheDocument();
  });

  it('gives denied-token guidance when a reload finds the stored token stale', async () => {
    storeSession();
    serve({ ...UP, '/api/runs': status(401) });
    render(<DashboardApp />);
    expect(await findHelp()).toHaveTextContent(DENIED);
    expect(screen.getByText(/Your dashboard session ended/)).toBeInTheDocument();
  });

  it('gives denied-token guidance when a typed token is rejected', async () => {
    serve({ ...UP, '/api/runs': status(401) });
    render(<DashboardApp />);
    submitToken();
    expect(await findHelp()).toHaveTextContent(DENIED);
    // Announced, and read again with the field it is about.
    expect(screen.getByRole('alert')).toHaveTextContent('token rejected');
    const token = screen.getByLabelText('Session token');
    expect(token).toHaveAccessibleName('Session token');
    expect(token).toHaveAccessibleDescription(/\.serve-token.*token rejected/);
  });
});

describe('a request the server refuses with 403', () => {
  it('does not call the token expired or the server unreachable on reload', async () => {
    storeSession();
    serve({ ...UP, '/api/runs': status(403) });
    render(<DashboardApp />);
    expect(await findHelp()).toHaveTextContent(FORBIDDEN);
    expect(help()).not.toHaveTextContent(DENIED);
    expect(screen.queryByText(/Could not reach the server/)).toBeNull();
    expect(localStorage.getItem(TOKEN_KEY)).toBe(SESSION);
  });

  it('gives the same guidance for a typed token', async () => {
    serve({ ...UP, '/api/runs': status(403) });
    render(<DashboardApp />);
    submitToken();
    expect(await findHelp()).toHaveTextContent(FORBIDDEN);
  });
});

describe('a server that does not answer', () => {
  it.each([
    ['the health read', {}, 30],
    ['the health response body', { '/api/health': () => 'hang-body' as const }, 30],
    ['the token check', UP, 300],
  ])('gives timeout guidance on reload when %s hangs, and keeps the token', async (_what, answers, seconds) => {
    vi.useFakeTimers();
    storeSession();
    serve(answers);
    render(<DashboardApp />);

    await advance(seconds * 1000 - 1_000);
    expect(screen.queryByRole('region', { name: 'Local troubleshooting' })).toBeNull();
    await advance(1_000);

    expect(help()).toHaveTextContent(TIMEOUT);
    expect(screen.getByText(new RegExp(`No answer from .*within ${seconds} s.*Your sign-in was kept`))).toBeInTheDocument();
    expect(localStorage.getItem(TOKEN_KEY)).toBe(SESSION);
  });

  it('gives timeout guidance for a typed token and lets the user retry', async () => {
    vi.useFakeTimers();
    serve({});
    render(<DashboardApp />);
    submitToken();
    await advance(30_000);
    expect(help()).toHaveTextContent(TIMEOUT);
    expect(screen.getByRole('button', { name: 'Connect →' })).toBeEnabled();
  });

  it('says it is connecting, keeps the button focusable, and sends one attempt', async () => {
    vi.useFakeTimers();
    serve({});
    render(<DashboardApp />);
    const button = screen.getByRole('button', { name: 'Connect →' });
    fireEvent.change(screen.getByPlaceholderText('paste token from terminal'), { target: { value: 'tok-SECRET-123' } });
    button.focus();
    fireEvent.click(button);
    await advance(0);
    expect(button).toHaveTextContent('Connecting…');
    expect(button).toBeEnabled();
    expect(button).toHaveAttribute('aria-disabled', 'true');
    expect(screen.getByText('Connecting to the server.')).toHaveAttribute('aria-live', 'polite');

    const sent = vi.mocked(fetch).mock.calls.length;
    fireEvent.submit(button.closest('form')!);
    await advance(0);
    expect(vi.mocked(fetch).mock.calls.length).toBe(sent);

    await advance(30_000);
    expect(button).toHaveFocus();
    expect(button).not.toHaveAttribute('aria-disabled');
    expect(screen.queryByText('Connecting to the server.')).toBeNull();
  });

  it('shows no stale startup timeout after a connect from the form succeeded', async () => {
    vi.useFakeTimers();
    storeSession();
    let up = false;
    serve({
      '/api/health': () => (up ? UP['/api/health']() : 'hang'),
      '/api/runs': ok(),
      '/api/session': ok({ page_key: 'page-key' }),
    });
    render(<DashboardApp />);
    up = true;
    submitToken();
    await advance(0);
    expect(screen.getByText('connected')).toBeInTheDocument();

    await advance(30_000);
    fireEvent.click(screen.getByRole('button', { name: /disconnect/i }));
    await advance(0);

    expect(screen.getByRole('button', { name: 'Connect →' })).toBeInTheDocument();
    expect(screen.queryByText(/No answer from/)).toBeNull();
  });

  it.each(['hang', 'hang-body'] as const)('gives timeout guidance when the doctor request stalls (%s)', async (stall) => {
    vi.useFakeTimers();
    storeSession();
    serve({ '/api/doctor': () => stall });
    render(<DoctorPanel />);
    fireEvent.click(screen.getByRole('button', { name: 'nova doctor' }));
    await advance(30_000);
    expect(help()).toHaveTextContent(TIMEOUT);
    expect(screen.getByRole('button', { name: 'nova doctor' })).toBeEnabled();
  });

  it('puts no deadline on other doctor readers, so a slow server still reports its extras', async () => {
    vi.useFakeTimers();
    storeSession();
    serve({});
    let settled = false;
    void api.doctor().finally(() => { settled = true; });
    await advance(120_000);
    expect(settled).toBe(false);
  });
});

describe('failures that are neither', () => {
  it('keeps the disconnected guidance for a network error', async () => {
    storeSession();
    vi.stubGlobal('fetch', vi.fn(async () => { throw new TypeError('Failed to fetch'); }));
    render(<DashboardApp />);
    await waitFor(() => expect(help()).toHaveTextContent(DISCONNECTED));
  });

  it('keeps the health guidance when the doctor request fails with a 500', async () => {
    storeSession();
    serve({ '/api/doctor': status(500) });
    render(<DoctorPanel />);
    fireEvent.click(screen.getByRole('button', { name: 'nova doctor' }));
    expect(await findHelp()).toHaveTextContent('A health check failed or could not complete');
  });
});
