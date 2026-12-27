/**
 * Starting views (Developer, Evidence, Operations): a stored presentation preference that moves
 * some sidebar sections up and names the first screen. It never adds or removes a view.
 * The first screen itself is covered in a browser by `dashboard-starting-view.spec.ts`.
 */
import { cleanup, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import AppearancePanel from '@/components/dashboard/AppearancePanel';
import { navPaletteCommands } from '@/components/dashboard/paletteCommands';
import Sidebar from '@/components/dashboard/Sidebar';
import {
  inStartingOrder, readStartingView, setLayout, setStartingView, STARTING_VIEW_KEY, STARTING_VIEWS,
} from '@/lib/layout';
import { ALL_TABS, NAV_DESTINATIONS, NAV_GROUPS } from '@/lib/tabRegistry';

const FIRST_IN_CLASSIC = {
  developer: ['Runs & Debug', 'Overview'],
  evidence: ['Provenance & Trust', 'Compliance', 'Reports & Export', 'Overview'],
  operations: ['Platform', 'Overview'],
} as const;

const FIRST_IN_AREAS = {
  developer: ['Investigate', 'Overview'],
  evidence: ['Evidence & Trust', 'Overview'],
  operations: ['Operations', 'Overview'],
} as const;

function sidebar() {
  return (
    <Sidebar
      tab="home"
      onTabChange={vi.fn()}
      counts={{}}
      serverInfo={{ version: '0.101.0', base: 'http://localhost:4321' }}
      onDisconnect={vi.fn()}
      collapsed={false}
      onToggleCollapse={vi.fn()}
      autoRefresh={false}
      onAutoRefreshChange={vi.fn()}
      onHelpOpen={vi.fn()}
    />
  );
}

/** The names of the sidebar's section headers, in the order they are drawn. */
const headers = (labels: readonly string[]) =>
  within(screen.getByRole('navigation')).getAllByRole('button')
    .map((b) => labels.find((l) => b.getAttribute('aria-label') === l || b.textContent?.startsWith(l)))
    .filter(Boolean);

beforeEach(() => {
  localStorage.clear();
  // jsdom has no matchMedia; the Appearance panel asks it which theme "system" is.
  window.matchMedia = vi.fn().mockReturnValue({ matches: true }) as unknown as typeof window.matchMedia;
});
afterEach(() => {
  cleanup();
  setLayout('classic');
  setStartingView(null);
  localStorage.clear();
});

describe('the three starting views', () => {
  it('are Developer, Evidence and Operations, each with its first screen', () => {
    expect(STARTING_VIEWS.map((v) => [v.id, v.label, v.home])).toEqual([
      ['developer', 'Developer', 'runs'],
      ['evidence', 'Evidence', 'evidence'],
      ['operations', 'Operations', 'ops'],
    ]);
  });

  it('name only sections that exist, so a renamed section fails here', () => {
    const known: string[] = [...NAV_GROUPS, ...NAV_DESTINATIONS].map((g) => g.label);
    for (const v of STARTING_VIEWS) for (const label of v.first) expect(known, v.id).toContain(label);
  });

  it('change order only: the same sections with the same views, from every starting view', () => {
    for (const groups of [NAV_GROUPS, NAV_DESTINATIONS]) {
      expect(inStartingOrder(groups, null)).toEqual(groups);
      for (const { id } of STARTING_VIEWS) {
        const ordered = inStartingOrder(groups, id);
        expect(ordered).toHaveLength(groups.length);
        // The very same section objects: nothing is filtered or rebuilt.
        for (const g of groups) expect(ordered, id).toContain(g);
      }
    }
  });

  it('keep every view in the palette', () => {
    for (const { id } of STARTING_VIEWS) {
      const tabs = navPaletteCommands(inStartingOrder(NAV_GROUPS, id), vi.fn())
        .filter((c) => c.id.startsWith('tab:')).map((c) => c.id.slice(4));
      expect([...tabs].sort(), id).toEqual([...ALL_TABS].sort());
    }
  });

  it.each(STARTING_VIEWS.map((v) => v.id))('put their sections first in the classic sidebar: %s', (id) => {
    setStartingView(id);
    render(sidebar());
    const labels = NAV_GROUPS.map((g) => g.label);
    expect(headers(labels).slice(0, FIRST_IN_CLASSIC[id].length)).toEqual(FIRST_IN_CLASSIC[id]);
    expect(headers(labels)).toHaveLength(labels.length);
  });

  it.each(STARTING_VIEWS.map((v) => v.id))('put their area first in the five areas: %s', (id) => {
    setLayout('areas');
    setStartingView(id);
    render(sidebar());
    const labels = NAV_DESTINATIONS.map((g) => g.label);
    expect(headers(labels).slice(0, FIRST_IN_AREAS[id].length)).toEqual(FIRST_IN_AREAS[id]);
    expect(headers(labels)).toHaveLength(labels.length);
  });
});

describe('the stored choice', () => {
  it('is none by default and for a value it does not know', () => {
    expect(readStartingView()).toBeNull();
    localStorage.setItem(STARTING_VIEW_KEY, 'admin');
    expect(readStartingView()).toBeNull();
  });

  it('is one word under its own key, and clearing it removes the key', () => {
    setStartingView('evidence');
    expect(Object.entries(localStorage)).toEqual([[STARTING_VIEW_KEY, 'evidence']]);
    setStartingView(null);
    expect(localStorage).toHaveLength(0);
  });

  it('is chosen under Appearance, where Default is the start', async () => {
    const user = userEvent.setup();
    render(<AppearancePanel sidebarCollapsed={false} triggerRef={{ current: null }} onClose={vi.fn()} />);
    const choice = within(screen.getByRole('group', { name: 'Starting view' }));
    expect(choice.getByRole('button', { name: 'Default' }).getAttribute('aria-pressed')).toBe('true');

    await user.click(choice.getByRole('button', { name: 'Operations' }));
    expect(localStorage.getItem(STARTING_VIEW_KEY)).toBe('operations');
    expect(choice.getByRole('button', { name: 'Operations' }).getAttribute('aria-pressed')).toBe('true');
    expect(localStorage).toHaveLength(1);

    await user.click(choice.getByRole('button', { name: 'Default' }));
    expect(localStorage.getItem(STARTING_VIEW_KEY)).toBeNull();
  });
});
