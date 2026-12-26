/**
 * The views of the console: the one list the sidebar, the command palette, the `g`
 * shortcuts, the keyboard help, the page title, `?tab=` and the capability gate read.
 *
 * - `id` is FROZEN: `?tab=` links and commandParity.json name it.
 * - `shortcut` is the key after `g`. It belongs to the view, not to its place, so
 *   moving a line never changes a key.
 * - `group` is the section of the sidebar. Sections appear in the order of their
 *   first view, views in the order of this list.
 * - `destination` is the view's place in the five-area navigation (an experimental
 *   layout, lib/layout.ts). `section` splits Evidence & Trust, the longest area.
 * - `linkedFrom` adds a link to the view in another area, where a task needs it.
 * - `gate` is the server capability that the view's main read needs. A view without
 *   one is never gated here (runs, home and the rest keep their own error handling;
 *   KG is gated inside KGTab, because only its store panels need the route).
 *
 * How a view is drawn, and the lazy import of its code, stay in DashboardApp.
 *
 * Keep `{ id: '…', label: '…'` at the start of each line: the command parity guard
 * (tests/serve/test_command_parity_classification.py) and the dashboard audit
 * (tests/live/audit-report.ts) read this file as text.
 */
import type { GatedFeature } from './featureGate';

export type Destination = 'Overview' | 'Investigate' | 'Evidence & Trust' | 'Operations' | 'Advanced Tools';

export type Section = 'Verify' | 'Govern' | 'Report';

interface TabFields {
  label: string;
  /** Short tag at the end of the sidebar row. */
  badge?: string;
  shortcut: string;
  group: string;
  destination: Destination;
  section?: Section;
  linkedFrom?: { destination: Destination; section: Section; label: string };
  gate?: GatedFeature;
}

const TABS = [
  { id: 'home', label: 'Home', shortcut: 'h', group: 'Overview', destination: 'Overview' },
  { id: 'analytics', label: 'Analytics', shortcut: 'a', group: 'Overview', destination: 'Overview', gate: { capability: 'analytics' } },
  { id: 'cost', label: 'Cost', badge: 'cost', shortcut: 'x', group: 'Overview', destination: 'Overview' },
  { id: 'dashboards', label: 'Dashboards', badge: 'exp', shortcut: '4', group: 'Overview', destination: 'Overview', gate: { capability: 'dashboards', cli: 'nova dashboard list' } },

  { id: 'runs', label: 'Runs', shortcut: 'r', group: 'Runs & Debug', destination: 'Investigate' },
  { id: 'diff', label: 'Diff', shortcut: 'd', group: 'Runs & Debug', destination: 'Investigate' },
  { id: 'capture', label: 'Capture', badge: 'L·C', shortcut: 't', group: 'Runs & Debug', destination: 'Operations' },

  { id: 'registry', label: 'Registry', shortcut: 'g', group: 'Govern & Promote', destination: 'Advanced Tools', linkedFrom: { destination: 'Evidence & Trust', section: 'Govern', label: 'Promote in Registry' }, gate: { capability: 'registry', cli: 'nova list' } },
  { id: 'governance', label: 'Governance', badge: 'Gov', shortcut: 'v', group: 'Govern & Promote', destination: 'Evidence & Trust', section: 'Govern' },
  { id: 'eval', label: 'Eval', badge: 'eval', shortcut: 'e', group: 'Govern & Promote', destination: 'Investigate' },
  { id: 'risk', label: 'Risk', badge: 'risk', shortcut: 'k', group: 'Govern & Promote', destination: 'Evidence & Trust', section: 'Govern' },
  { id: 'policy', label: 'Policy', shortcut: 'p', group: 'Govern & Promote', destination: 'Evidence & Trust', section: 'Govern' },
  { id: 'holds', label: 'Holds', shortcut: 'z', group: 'Govern & Promote', destination: 'Evidence & Trust', section: 'Govern', gate: { capability: 'holds', cli: 'nova hold list REGISTRY' } },

  { id: 'lineage', label: 'Lineage', shortcut: 'l', group: 'Provenance & Trust', destination: 'Investigate', gate: { capability: 'lineage', cli: 'nova lineage export-graph' } },
  { id: 'kg', label: 'KG', badge: 'KG', shortcut: 'n', group: 'Provenance & Trust', destination: 'Advanced Tools' },
  { id: 'evidence', label: 'Evidence', shortcut: 'w', group: 'Provenance & Trust', destination: 'Evidence & Trust', section: 'Verify', gate: { capability: 'evidence' } },
  { id: 'seal', label: 'Seal', badge: 'SoD', shortcut: 's', group: 'Provenance & Trust', destination: 'Evidence & Trust', section: 'Verify' },
  { id: 'spine', label: 'Spine', badge: 'D3', shortcut: 'y', group: 'Provenance & Trust', destination: 'Advanced Tools' },
  { id: 'audit', label: 'Audit', shortcut: 'u', group: 'Provenance & Trust', destination: 'Evidence & Trust', section: 'Verify' },

  { id: 'compliance', label: 'Compliance', badge: 'Reg', shortcut: 'c', group: 'Compliance', destination: 'Evidence & Trust', section: 'Govern' },
  { id: 'incidents', label: 'Incidents', badge: 'Art73', shortcut: 'i', group: 'Compliance', destination: 'Operations', gate: { capability: 'incidents', cli: 'nova incident list' } },
  { id: 'schema', label: 'Schema', badge: 'spec', shortcut: 'm', group: 'Compliance', destination: 'Advanced Tools' },

  { id: 'infra', label: 'Infra', shortcut: 'f', group: 'Platform', destination: 'Operations' },
  { id: 'storage', label: 'Storage', badge: 'WORM', shortcut: 'b', group: 'Platform', destination: 'Operations' },
  { id: 'ops', label: 'Ops', shortcut: 'o', group: 'Platform', destination: 'Operations' },
  { id: 'alerts', label: 'Alerts', badge: 'ops', shortcut: 'j', group: 'Platform', destination: 'Operations', gate: { capability: 'alerts' } },
  { id: 'admin', label: 'Admin', shortcut: 'q', group: 'Platform', destination: 'Operations' },
  { id: 'commands', label: 'Commands', badge: 'CLI', shortcut: '1', group: 'Platform', destination: 'Advanced Tools' },

  { id: 'reports', label: 'Reports', shortcut: '2', group: 'Reports & Export', destination: 'Evidence & Trust', section: 'Report', gate: { capability: 'reports' } },
  { id: 'export', label: 'Export', badge: 'hub', shortcut: '3', group: 'Reports & Export', destination: 'Evidence & Trust', section: 'Report' },
] as const satisfies ReadonlyArray<TabFields & { id: string }>;

export type Tab = (typeof TABS)[number]['id'];

export interface TabEntry extends TabFields {
  id: Tab;
}

export interface NavGroup {
  label: string;
  items: TabEntry[];
}

export const TAB_REGISTRY: readonly TabEntry[] = TABS;

export const ALL_TABS: readonly Tab[] = TAB_REGISTRY.map((t) => t.id);

/** The sidebar's sections. */
export const NAV_GROUPS: readonly NavGroup[] = [...new Set(TAB_REGISTRY.map((t) => t.group))].map((label) => ({
  label, items: TAB_REGISTRY.filter((t) => t.group === label),
}));

/** The five areas of the experimental layout, in the order they are shown. */
export const NAV_DESTINATIONS: ReadonlyArray<{ label: Destination; items: TabEntry[] }> = (
  ['Overview', 'Investigate', 'Evidence & Trust', 'Operations', 'Advanced Tools'] as const
).map((label) => ({ label, items: TAB_REGISTRY.filter((t) => t.destination === label) }));

function byTab<T>(value: (t: TabEntry) => T): Record<Tab, T> {
  return Object.fromEntries(TAB_REGISTRY.map((t) => [t.id, value(t)])) as Record<Tab, T>;
}

export const TAB_LABEL = byTab((t) => t.label);

/** What to press, e.g. 'g h'. */
export const TAB_SHORTCUT = byTab((t) => `g ${t.shortcut}`);

/** The gated views only. */
export const TAB_CAPABILITY: Readonly<Record<string, GatedFeature>> = Object.fromEntries(
  TAB_REGISTRY.flatMap((t) => (t.gate ? [[t.id, t.gate]] : [])),
);

/** The key after `g` → its view. */
export const SHORTCUT_TAB: Readonly<Partial<Record<string, Tab>>> = Object.fromEntries(
  TAB_REGISTRY.map((t) => [t.shortcut, t.id]),
);
