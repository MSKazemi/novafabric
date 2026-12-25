/**
 * What people have learned and bookmarked about the 30 views, seen from the outside: the
 * sidebar, the command palette, the keyboard help, the `?tab=` links, the `g` shortcuts,
 * Back and Forward, and that a view's code loads when the view is first opened.
 *
 * The table is written out and nothing is read from the code that declares the views, so
 * a view that is renamed, moved, re-keyed or left out fails here.
 */
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

/** The view modules that were loaded, in order: a stub's factory runs on the first import. */
const { loaded, stub } = vi.hoisted(() => {
  const loaded: string[] = [];
  const stub = (id: string) => {
    loaded.push(id);
    return { default: () => <p data-testid="open-view">{id}</p> };
  };
  return { loaded, stub };
});
vi.mock('@/components/dashboard/tabs/HomeTab', () => stub('home'));
vi.mock('@/components/dashboard/tabs/AnalyticsTab', () => stub('analytics'));
vi.mock('@/components/dashboard/tabs/CostTab', () => stub('cost'));
vi.mock('@/components/dashboard/tabs/DashboardsTab', () => stub('dashboards'));
vi.mock('@/components/dashboard/tabs/RunsTab', () => stub('runs'));
vi.mock('@/components/dashboard/tabs/DiffTab', () => stub('diff'));
vi.mock('@/components/dashboard/tabs/CaptureTab', () => stub('capture'));
vi.mock('@/components/dashboard/tabs/RegistryTab', () => stub('registry'));
vi.mock('@/components/dashboard/tabs/GovernanceTab', () => stub('governance'));
vi.mock('@/components/dashboard/tabs/EvalTab', () => stub('eval'));
vi.mock('@/components/dashboard/tabs/RiskTab', () => stub('risk'));
vi.mock('@/components/dashboard/tabs/PolicyTab', () => stub('policy'));
vi.mock('@/components/dashboard/tabs/HoldsTab', () => stub('holds'));
vi.mock('@/components/dashboard/tabs/LineageTab', () => stub('lineage'));
vi.mock('@/components/dashboard/tabs/KGTab', () => stub('kg'));
vi.mock('@/components/dashboard/tabs/EvidenceTab', () => stub('evidence'));
vi.mock('@/components/dashboard/tabs/SealTab', () => stub('seal'));
vi.mock('@/components/dashboard/tabs/SpineTab', () => stub('spine'));
vi.mock('@/components/dashboard/tabs/AuditTab', () => stub('audit'));
vi.mock('@/components/dashboard/tabs/ComplianceTab', () => stub('compliance'));
vi.mock('@/components/dashboard/tabs/IncidentsTab', () => stub('incidents'));
vi.mock('@/components/dashboard/tabs/SchemaTab', () => stub('schema'));
vi.mock('@/components/dashboard/tabs/InfraTab', () => stub('infra'));
vi.mock('@/components/dashboard/tabs/StorageTab', () => stub('storage'));
vi.mock('@/components/dashboard/tabs/OpsTab', () => stub('ops'));
vi.mock('@/components/dashboard/tabs/AlertsTab', () => stub('alerts'));
vi.mock('@/components/dashboard/tabs/AdminTab', () => stub('admin'));
vi.mock('@/components/dashboard/tabs/CommandsTab', () => stub('commands'));
vi.mock('@/components/dashboard/tabs/ReportsTab', () => stub('reports'));
vi.mock('@/components/dashboard/ExportCenter', () => stub('export'));

import DashboardApp from '@/components/dashboard/DashboardApp';
import { resetCapabilityStore } from '@/lib/featureGate';
import { resetServerVersionCache } from '@/lib/versionContract';

type View = [id: string, label: string, key: string, badge?: string, cli?: string];

const SIDEBAR: Array<[group: string, views: View[]]> = [
  ['Overview', [
    ['home', 'Home', 'h'],
    ['analytics', 'Analytics', 'a'],
    ['cost', 'Cost', 'x', 'cost'],
    ['dashboards', 'Dashboards', '4', 'exp', 'nova dashboard list'],
  ]],
  ['Runs & Debug', [
    ['runs', 'Runs', 'r'],
    ['diff', 'Diff', 'd'],
    ['capture', 'Capture', 't', 'L·C'],
  ]],
  ['Govern & Promote', [
    ['registry', 'Registry', 'g', undefined, 'nova list'],
    ['governance', 'Governance', 'v', 'Gov'],
    ['eval', 'Eval', 'e', 'eval'],
    ['risk', 'Risk', 'k', 'risk'],
    ['policy', 'Policy', 'p'],
    ['holds', 'Holds', 'z', undefined, 'nova hold list REGISTRY'],
  ]],
  ['Provenance & Trust', [
    ['lineage', 'Lineage', 'l', undefined, 'nova lineage export-graph'],
    ['kg', 'KG', 'n', 'KG'],
    ['evidence', 'Evidence', 'w'],
    ['seal', 'Seal', 's', 'SoD'],
    ['spine', 'Spine', 'y', 'D3'],
    ['audit', 'Audit', 'u'],
  ]],
  ['Compliance', [
    ['compliance', 'Compliance', 'c', 'Reg'],
    ['incidents', 'Incidents', 'i', 'Art73', 'nova incident list'],
    ['schema', 'Schema', 'm', 'spec'],
  ]],
  ['Platform', [
    ['infra', 'Infra', 'f'],
    ['storage', 'Storage', 'b', 'WORM'],
    ['ops', 'Ops', 'o'],
    ['alerts', 'Alerts', 'j', 'ops'],
    ['admin', 'Admin', 'q'],
    ['commands', 'Commands', '1', 'CLI'],
  ]],
  ['Reports & Export', [
    ['reports', 'Reports', '2'],
    ['export', 'Export', '3', 'hub'],
  ]],
];
const VIEWS = SIDEBAR.flatMap(([, views]) => views);

const query = () => window.location.search;
const linkOf = (id: string) => (id === 'home' ? '' : `?tab=${id}`);
const texts = (selector: string, root: ParentNode = document) =>
  [...root.querySelectorAll(selector)].map((e) => (e.textContent ?? '').trim());

/** `id` is the view on the page, the page's title and the current row of the sidebar. */
async function isOpen([id, label]: View): Promise<void> {
  await waitFor(() => expect(texts('[data-testid="open-view"]')).toEqual([id]), { timeout: 10_000 });
  expect(texts('h1')).toEqual([label]);
  expect([...document.querySelectorAll('nav [aria-current="page"]')].map((e) => e.getAttribute('title')?.split(' — ')[0])).toEqual([label]);
}

function press(...keys: string[]): void {
  for (const key of keys) fireEvent.keyDown(document.body, { key });
}

async function open(search = ''): Promise<void> {
  window.history.replaceState({}, '', `/dashboard/${search}`);
  render(<DashboardApp />);
  await screen.findByRole('navigation', {}, { timeout: 10_000 });
}

beforeEach(() => {
  localStorage.setItem('novafabric.serve-token', 'tok');
  localStorage.setItem('novafabric.serve-base', 'http://127.0.0.1:4321');
  localStorage.setItem('novafabric.sidebar-groups', '[]'); // every group open
  Element.prototype.scrollIntoView = vi.fn(); // jsdom has no layout
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
    const path = new URL(String(input), 'http://127.0.0.1:4321').pathname;
    // Runs in the store: without them Home also shows the first-run guide.
    const body = path === '/api/stats' ? { run_count: 2 } : { ok: true, version: '0.0.0' };
    return new Response(JSON.stringify(body), { status: 200 });
  }));
});
afterEach(() => {
  cleanup();
  localStorage.clear();
  sessionStorage.clear();
  resetCapabilityStore();
  resetServerVersionCache();
  vi.unstubAllGlobals();
});

describe('the 30 views', () => {
  // First in the file: a module that is loaded stays loaded for the tests after it.
  it('g and its key open each view, put its id in the address and load its code then', { timeout: 60_000 }, async () => {
    expect(new Set(VIEWS.map(([id]) => id)).size).toBe(30);
    await open();
    const entries = window.history.length;
    for (const [n, view] of VIEWS.entries()) {
      if (view[0] !== 'home') press('g', view[2]);
      await isOpen(view);
      expect(query()).toBe(linkOf(view[0]));
      expect(loaded).toEqual(VIEWS.slice(0, n + 1).map(([id]) => id));
    }
    // A jump rewrites the current entry; it does not fill the history.
    expect(window.history.length).toBe(entries);
  });

  it('each ?tab= link opens its own view, and an unknown one opens Home', { timeout: 60_000 }, async () => {
    for (const view of VIEWS) {
      await open(`?tab=${view[0]}`);
      await isOpen(view);
      cleanup();
    }
    await open('?tab=not-a-view');
    await isOpen(VIEWS[0]);
  });

  it('Back and Forward walk through the views that were opened by link', { timeout: 60_000 }, async () => {
    await open();
    for (const [id] of VIEWS.slice(1)) window.history.pushState({}, '', `/dashboard/?tab=${id}`);
    const step = async (move: () => void, view: View) => {
      await act(async () => { move(); });
      await waitFor(() => expect(query()).toBe(linkOf(view[0])));
      await isOpen(view);
    };
    for (const view of VIEWS.slice(0, -1).reverse()) await step(() => window.history.back(), view);
    for (const view of VIEWS.slice(1)) await step(() => window.history.forward(), view);
  });

  it('the sidebar lists them in this order, with these groups, names, badges and shortcuts', async () => {
    await open();
    const shown = [...document.querySelectorAll('nav > div')].map((group) => {
      const [header, ...rows] = [...group.querySelectorAll('button')];
      return [header.textContent?.trim(), rows.map((row) => ({
        text: [...row.querySelectorAll(':scope > span')].map((s) => s.textContent).filter(Boolean),
        title: row.getAttribute('title'),
      }))];
    });
    expect(shown).toEqual(SIDEBAR.map(([group, views]) => [group, views.map(([, label, key, badge]) => ({
      text: [label, ...(badge ? [badge] : []), `g ${key}`],
      title: `${label} — press g ${key}`,
    }))]));
  });

  it('a click on a row opens its view and puts its id in the address', { timeout: 60_000 }, async () => {
    await open('?tab=policy');
    for (const [group, views] of SIDEBAR) {
      for (const view of views) {
        const row = () => document.querySelector(`nav button[title="${view[1]} — press g ${view[2]}"]`);
        // The group of the view that is left closes by itself.
        if (!row()) fireEvent.click([...document.querySelectorAll('nav button[aria-expanded="false"]')].find((b) => b.textContent?.startsWith(group))!);
        fireEvent.click(row()!);
        await isOpen(view);
        expect(query()).toBe(linkOf(view[0]));
      }
    }
  });

  it('the palette offers them first, in the same order, with the group and the nova command', async () => {
    await open();
    fireEvent.keyDown(document.body, { key: 'k', ctrlKey: true });
    const options = [...(await screen.findByRole('dialog', { name: 'Command palette' })).querySelectorAll('[role="option"]')];
    expect(options.slice(0, 30).map((o) => texts(':scope > span', o))).toEqual(
      SIDEBAR.flatMap(([group, views]) => views.map(([, label, , , cli]) => [label, ...(cli ? [`CLI: ${cli}`] : []), group])),
    );
  });

  it('the keyboard help lists every g shortcut in the same order', async () => {
    await open();
    press('?');
    const help = await screen.findByRole('dialog', { name: 'Keyboard shortcuts' });
    const rows = [...help.querySelectorAll('li')].map((li) => texts(':scope > span', li)).filter(([key]) => /^g .$/.test(key));
    expect(rows).toEqual(VIEWS.map(([, label, key]) => [`g ${key}`, label]));
  });
});
