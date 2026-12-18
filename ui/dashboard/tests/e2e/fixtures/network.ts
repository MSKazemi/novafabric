/**
 * Network-request measurement for the real-browser gate (issue #261).
 *
 * The dashboard is served by `nova serve` and must work with no internet: every
 * request the page makes goes to the origin it was loaded from (or is a
 * `data:` / `blob:` URL that never leaves the browser). `classifyRequest` is
 * the one place that decides that, and it fails closed: a URL it cannot parse,
 * or a scheme it does not know, is external.
 *
 * Counts only, no wall-clock times. This file imports only types from
 * `@playwright/test`, so vitest (`tests/unit/network-requests.test.ts`) can
 * test the classifier and the log without a browser.
 */
import type { Page } from '@playwright/test';

export type RequestKind = 'app' | 'inline' | 'external';

/** The sidebar's tab ids, one per tab; a vitest guard compares this list with `ALL_TABS`. */
export const DASHBOARD_TAB_IDS = [
  'home', 'analytics', 'cost', 'dashboards',
  'runs', 'diff', 'capture',
  'registry', 'governance', 'eval', 'risk', 'policy', 'holds',
  'lineage', 'kg', 'evidence', 'seal', 'spine', 'audit',
  'compliance', 'incidents', 'schema',
  'infra', 'storage', 'ops', 'alerts', 'admin', 'commands',
  'reports', 'export',
] as const;

/**
 * Where does a request go? `appOrigin` is the origin the dashboard was loaded
 * from (for example `http://127.0.0.1:4329`).
 *
 * - `app`: same scheme, host and port; a `ws:` / `wss:` URL on that host counts
 *   as the `http:` / `https:` origin it upgrades from.
 * - `inline`: `data:`, `blob:` and `about:` URLs (nothing is sent anywhere).
 * - `external`: everything else, including anything that does not parse.
 */
export function classifyRequest(url: string, appOrigin: string): RequestKind {
  let parsed: URL;
  try {
    parsed = new URL(url);
  } catch {
    return 'external';
  }
  switch (parsed.protocol) {
    case 'data:':
    case 'blob:':
    case 'about:':
      return 'inline';
    case 'http:':
    case 'https:':
      return parsed.origin === appOrigin ? 'app' : 'external';
    case 'ws:':
      return `http://${parsed.host}` === appOrigin ? 'app' : 'external';
    case 'wss:':
      return `https://${parsed.host}` === appOrigin ? 'app' : 'external';
    default:
      return 'external';
  }
}

export interface NetworkSummary {
  total: number;
  /** Same-origin requests (pages, assets and `/api/`). */
  app: number;
  /** The same-origin requests whose path starts with `/api/`. */
  api: number;
  /** `data:` / `blob:` / `about:` requests. */
  inline: number;
  /** One entry per external request: origin and path only, never a query string or fragment. */
  external: string[];
}

/** Every request a page makes, classified as it is recorded. */
export class NetworkLog {
  private total = 0;
  private app = 0;
  private api = 0;
  private inline = 0;
  private external: string[] = [];

  constructor(private readonly appOrigin: string) {}

  record(url: string): void {
    this.total += 1;
    switch (classifyRequest(url, this.appOrigin)) {
      case 'app':
        this.app += 1;
        if (new URL(url).pathname.startsWith('/api/')) this.api += 1;
        break;
      case 'inline':
        this.inline += 1;
        break;
      default:
        this.external.push(redact(url));
    }
  }

  reset(): void {
    this.total = this.app = this.api = this.inline = 0;
    this.external = [];
  }

  summary(): NetworkSummary {
    return {
      total: this.total,
      app: this.app,
      api: this.api,
      inline: this.inline,
      external: [...this.external],
    };
  }
}

/** Origin and path of a URL; the query and fragment may carry a token, so they are dropped. */
function redact(url: string): string {
  try {
    const u = new URL(url);
    return `${u.origin === 'null' ? u.protocol : u.origin}${u.pathname}`;
  } catch {
    return '(unparseable URL)';
  }
}

/**
 * Record every request `page` makes, and abort the external ones, so the gate
 * stays hermetic: a stray external request neither leaves the machine nor
 * depends on the runner's network. The request event fires before the route
 * decides, so an aborted request is still counted.
 *
 * Call before the first navigation. `appOrigin` is the preview server's origin
 * (`new URL(baseURL).origin`).
 */
export async function watchNetwork(page: Page, appOrigin: string): Promise<NetworkLog> {
  const log = new NetworkLog(appOrigin);
  page.on('request', (request) => log.record(request.url()));
  await page.context().route(
    (url) => classifyRequest(url.href, appOrigin) === 'external',
    (route) => route.abort('blockedbyclient'),
  );
  return log;
}
