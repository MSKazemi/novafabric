/**
 * The request classifier and log behind the real-browser network gate
 * (`tests/e2e/network-requests.spec.ts`, issue #261).
 *
 * The browser spec needs Chromium; this file checks, in vitest and without a
 * browser, the part that decides whether a request counts as "external": the
 * classifier fails closed (an unparseable URL is external), a different port,
 * host or scheme is a different origin, and the tab list the spec walks is the
 * sidebar's own list.
 */
import { describe, expect, it } from 'vitest';
import { ALL_TABS } from '@/components/dashboard/Sidebar';
import {
  DASHBOARD_TAB_IDS,
  NetworkLog,
  classifyRequest,
} from '../e2e/fixtures/network';

const APP = 'http://127.0.0.1:4329';

describe('classifyRequest', () => {
  it('treats the app origin as app, with any path and query', () => {
    expect(classifyRequest(`${APP}/dashboard?tab=runs`, APP)).toBe('app');
    expect(classifyRequest(`${APP}/api/runs/search?limit=50`, APP)).toBe('app');
    expect(classifyRequest(`${APP}/_astro/index.abc.js`, APP)).toBe('app');
  });

  it('treats data:, blob: and about: as inline (nothing leaves the browser)', () => {
    expect(classifyRequest('data:image/png;base64,AAAA', APP)).toBe('inline');
    expect(classifyRequest('blob:http://127.0.0.1:4329/1f2e', APP)).toBe('inline');
    expect(classifyRequest('about:blank', APP)).toBe('inline');
  });

  it('treats another host, port or scheme as external', () => {
    expect(classifyRequest('https://example.com/x.js', APP)).toBe('external');
    expect(classifyRequest('http://127.0.0.1:9999/api/runs', APP)).toBe('external');
    expect(classifyRequest('https://127.0.0.1:4329/dashboard', APP)).toBe('external');
    expect(classifyRequest('http://localhost:4329/dashboard', APP)).toBe('external');
    // A look-alike host that merely starts with the app's host.
    expect(classifyRequest('http://127.0.0.1:4329.evil.test/x', APP)).toBe('external');
    expect(classifyRequest('http://127.0.0.1:4329@evil.test/x', APP)).toBe('external');
  });

  it('maps a same-host websocket to the app origin and another host to external', () => {
    expect(classifyRequest('ws://127.0.0.1:4329/api/stream', APP)).toBe('app');
    expect(classifyRequest('ws://evil.test/api/stream', APP)).toBe('external');
    expect(classifyRequest('wss://127.0.0.1:4329/api/stream', APP)).toBe('external');
  });

  it('fails closed on a URL it cannot parse', () => {
    expect(classifyRequest('not a url', APP)).toBe('external');
    expect(classifyRequest('', APP)).toBe('external');
    expect(classifyRequest('//cdn.example.com/lib.js', APP)).toBe('external');
  });

  it('fails closed on a protocol it does not know', () => {
    expect(classifyRequest('ftp://127.0.0.1:4329/x', APP)).toBe('external');
    expect(classifyRequest('file:///etc/passwd', APP)).toBe('external');
  });
});

describe('NetworkLog', () => {
  it('starts empty', () => {
    const log = new NetworkLog(APP);
    expect(log.summary()).toEqual({ total: 0, app: 0, api: 0, inline: 0, external: [] });
  });

  it('counts app, api, inline and external requests separately', () => {
    const log = new NetworkLog(APP);
    log.record(`${APP}/dashboard`);
    log.record(`${APP}/_astro/a.js`);
    log.record(`${APP}/api/runs`);
    log.record(`${APP}/api/runs/search?cursor=50`);
    log.record('data:text/plain,hi');
    log.record('https://cdn.example.com/lib.js');
    expect(log.summary()).toEqual({
      total: 6,
      app: 4,
      api: 2,
      inline: 1,
      external: ['https://cdn.example.com/lib.js'],
    });
  });

  it('lists an external URL once per request, never hiding a repeat', () => {
    const log = new NetworkLog(APP);
    log.record('https://a.test/x');
    log.record('https://a.test/x');
    expect(log.summary().external).toEqual(['https://a.test/x', 'https://a.test/x']);
  });

  it('keeps no query string or fragment in the external list (it may carry a token)', () => {
    const log = new NetworkLog(APP);
    log.record('https://a.test/x?token=secret#frag');
    expect(log.summary().external).toEqual(['https://a.test/x']);
  });

  it('keeps a request it could not parse, without echoing it', () => {
    const log = new NetworkLog(APP);
    log.record('not a url?token=secret');
    expect(log.summary().external).toEqual(['(unparseable URL)']);
  });

  it('resets between measurements', () => {
    const log = new NetworkLog(APP);
    log.record('https://a.test/x');
    log.reset();
    expect(log.summary().total).toBe(0);
  });
});

describe('DASHBOARD_TAB_IDS', () => {
  it('is the sidebar tab list, so the spec visits every tab', () => {
    expect([...DASHBOARD_TAB_IDS].sort()).toEqual([...ALL_TABS].sort());
  });
});
