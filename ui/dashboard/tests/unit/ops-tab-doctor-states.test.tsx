/**
 * #312 — the Operations tab must not report what it does not know.
 *
 * `@/lib/api` is NOT mocked: only `fetch` is stubbed.
 */
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import OpsTab from '@/components/dashboard/tabs/OpsTab';

const json = (body: unknown, status = 200) => () => new Response(JSON.stringify(body), { status });
const DAEMON_UP = json({ alive: true });
const REPORT = { ok: true, checks: [{ name: 'capsule_dir', ok: true, detail: '/tmp/c' }] };

function serve(answers: Record<string, () => Response>) {
  vi.stubGlobal('fetch', vi.fn((url: string) => {
    const answer = answers[new URL(url).pathname];
    return answer ? Promise.resolve(answer()) : new Promise<Response>(() => {});
  }));
}

const text = () => document.body.textContent ?? '';
const settled = () => waitFor(() => expect(text()).not.toContain('Running checks'));

beforeEach(() => {
  localStorage.setItem('novafabric.serve-token', 'tok');
  localStorage.setItem('novafabric.serve-base', 'http://127.0.0.1:4321');
});
afterEach(() => {
  localStorage.clear();
  cleanup();
  vi.unstubAllGlobals();
});

describe('when the diagnostic request fails', () => {
  it('says the diagnostics are unavailable and shows no pass count', async () => {
    serve({ '/api/doctor': json({ detail: 'boom' }, 500), '/api/ops/daemon-status': DAEMON_UP });
    render(<OpsTab />);
    await settled();
    expect(screen.getByRole('alert').textContent).toContain('Could not load the diagnostics');
    expect(text()).not.toContain('0/0 ok');
    expect(screen.getByRole('region', { name: 'Local troubleshooting' })).toBeTruthy();
  });

  it('drops the previous report when a refresh fails', async () => {
    let calls = 0;
    serve({
      '/api/doctor': () => (calls++ === 0 ? json(REPORT)() : json({}, 500)()),
      '/api/ops/daemon-status': DAEMON_UP,
    });
    render(<OpsTab />);
    await screen.findByText('capsule_dir');
    fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
    await screen.findByRole('alert');
    expect(screen.queryByText('capsule_dir')).toBeNull();
    expect(text()).not.toContain('1/1 ok');
  });
});

describe('when the report says it failed', () => {
  it('says so even though every listed check passed', async () => {
    serve({ '/api/doctor': json({ ...REPORT, ok: false }), '/api/ops/daemon-status': DAEMON_UP });
    render(<OpsTab />);
    await settled();
    expect(screen.getByRole('alert').textContent).toContain('overall diagnostic check reported a failure');
  });

  it('raises no alert for a healthy report', async () => {
    serve({ '/api/doctor': json(REPORT), '/api/ops/daemon-status': DAEMON_UP });
    render(<OpsTab />);
    await screen.findByText('capsule_dir');
    expect(text()).toContain('1/1 ok');
    expect(screen.queryByRole('alert')).toBeNull();
    expect(screen.getByText('Diagnostics finished: 1 of 1 checks ok.').getAttribute('aria-live')).toBe('polite');
  });

  it('names the failed check in words, not only by its mark', async () => {
    const checks = [...REPORT.checks, { name: 'opa_binary', ok: false, detail: 'not found' }];
    serve({ '/api/doctor': json({ ok: false, checks }), '/api/ops/daemon-status': DAEMON_UP });
    render(<OpsTab />);
    await screen.findByText('Diagnostics finished: 1 of 2 checks ok. Failed: opa_binary.');
    expect(screen.getByText('✗').getAttribute('aria-hidden')).toBe('true');
    expect(screen.getByText('failed')).toBeTruthy();
  });
});

describe('when the daemon status request fails', () => {
  it('reports the status as unknown, not as stopped', async () => {
    serve({ '/api/doctor': json(REPORT), '/api/ops/daemon-status': json({}, 500) });
    render(<OpsTab />);
    await screen.findByText('Status unknown');
    expect(screen.queryByText('Not running')).toBeNull();
  });

  it('still says "Not running" when the server answers that it is not', async () => {
    serve({ '/api/doctor': json(REPORT), '/api/ops/daemon-status': json({ alive: false }) });
    render(<OpsTab />);
    await screen.findByText('Not running');
  });
});

describe('a check that only states a posture', () => {
  it('is shown as information and left out of the ok count', async () => {
    serve({
      '/api/doctor': json({
        ok: true,
        checks: [...REPORT.checks, { name: 'cap003_gdpr_legal_review', ok: true, detail: 'ACTIVE' }],
      }),
      '/api/ops/daemon-status': DAEMON_UP,
    });
    render(<OpsTab />);
    await settled();
    expect(text()).toContain('1/1 ok');
    expect(text()).toContain('1 of 1 checks ok');
    expect(screen.getByText('information')).toBeTruthy();
  });
});
