/**
 * The Infra tab's static card text says only what the product does: no timing, score or test
 * count that no run here produced, and a maturity label from the project's own words instead
 * of "Shipped".
 */
import { act, cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: {
    listRuns: async () => ({ runs: [] }),
    version: async () => ({ capabilities: [] }),
    collectorStatus: async () => ({ detected: false }),
    backupStatus: async () => ({ detected: false, backups: [] }),
    storageStats: async () => ({ configured: false }),
    storageManifestChain: async () => ({ configured: true, available: true, entries: [] }),
  },
}));

import InfraTab from '@/components/dashboard/tabs/InfraTab';
import { COMPONENTS } from '@/components/dashboard/tabs/infra';
import { ToastProvider } from '@/lib/ToastContext';

/** Renders the tab, lets the cards' first reads settle, and returns its text. */
const page = async () => {
  const view = await act(async () => render(<ToastProvider><InfraTab /></ToastProvider>));
  return view.container.textContent ?? '';
};
const card = (title: string) => screen.getByRole('heading', { name: title }).closest('.rounded-lg')!;

afterEach(cleanup);

describe('Infra tab static claims', () => {
  it.each([
    ['a put latency no test measures', /put_capsule p99/],
    ['a rebuild time no run recorded', /0\.77s/],
    ['a conformance score', /\d+\/10\b/],
    ['GCS as a stub', /GCS stub/],
    ['test results as features', /test passes|\b\d+ (lineage )?tests\b|FP rate|row leaks/],
    ['a benchmark harness that is not in the repository', /benchmark harness|nova-lineage-bench/],
    ['"Shipped" as a maturity label', /shipped/i],
    ['a 5-second auto-refresh', /every 5 seconds/],
    ['admin work as CLI-only', /(role assignment\)|admin operations) are CLI-only/i],
    ['time travel as CLI-only', /time-travel query[^.]*CLI-only/i],
    ['enforced container rules the runner does not check', /Anti-patterns enforced/],
    ['screens that exist as missing', /No separate admin UI|hierarchy view is planned/],
  ])('does not show %s', async (_what, claim) => {
    expect(await page()).not.toMatch(claim);
  });

  it.each([
    ['Run Capsule + Capture', 'Works today (runners and proxies experimental)'],
    ['Parent / Child Capsules', 'Experimental'],
    ['NovaSeal Cryptographic Core', 'Experimental'],
    ['Metadata DB (Postgres)', 'Experimental'],
    ['Lineage at Scale (KuzuDB / Federation)', 'Experimental'],
    ['Server Mode (Postgres, OIDC, RBAC)', 'Experimental'],
    ['Policy + Approval Gates', 'Works today (WORM adapters experimental)'],
    ['Standard Eval Suites', 'Works today'],
    ['Docker Runner', 'Experimental'],
    ['Object Capsule Store', 'Experimental'],
    ['Collector — Cluster-Scale Event Ingestion', 'Experimental'],
  ])('labels %s: %s', async (title, maturity) => {
    await page();
    expect([...card(title).querySelectorAll('div')].map((d) => d.textContent)).toContain(maturity);
  });

  it('counts the cards without a dashboard screen as CLI only', async () => {
    const cliOnly = COMPONENTS.filter((c) => c.dashboardUi === null);
    expect(cliOnly.map((c) => c.badge)).toEqual(cliOnly.map(() => 'placeholder'));
    expect(await page()).toContain(`${cliOnly.length} CLI only`);
  });

  it('says what the eval containers need', async () => {
    await page();
    expect(card('Standard Eval Suites').textContent).toMatch(/no image is published/i);
  });
});
