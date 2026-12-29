/**
 * The five-area navigation behind a layout switch.
 *
 * The classic sidebar stays the default, its saved preferences are read and never written
 * while the five areas are on, and only the new layout moves focus to the view heading.
 */
import { act, cleanup, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useRef, useState } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import AppearancePanel from '@/components/dashboard/AppearancePanel';
import Sidebar from '@/components/dashboard/Sidebar';
import {
  LAYOUT_KEY, readCollapsed, readLayout, setLayout, useViewHeadingFocus, writeCollapsed,
} from '@/lib/layout';
import { ALL_TABS, NAV_DESTINATIONS, TAB_LABEL, TAB_REGISTRY, type Tab } from '@/lib/tabRegistry';

const CLASSIC_PREFERENCES = {
  'novafabric.sidebar-groups': '["Compliance","Platform"]',
  'novafabric.sidebar-collapsed': 'false',
  'novafabric.theme': 'dark',
  'novafabric.accent': 'green',
  'novafabric.density': 'compact',
};

function seedClassic() {
  for (const [k, v] of Object.entries(CLASSIC_PREFERENCES)) localStorage.setItem(k, v);
}

function classicStored() {
  return Object.fromEntries(Object.keys(CLASSIC_PREFERENCES).map((k) => [k, localStorage.getItem(k)]));
}

function sidebar(tab: Tab = 'home', onTabChange: (t: Tab) => void = vi.fn(), collapsed = false) {
  return (
    <Sidebar
      tab={tab}
      onTabChange={onTabChange}
      counts={{}}
      serverInfo={{ version: '0.101.0', base: 'http://localhost:4321' }}
      onDisconnect={vi.fn()}
      collapsed={collapsed}
      onToggleCollapse={vi.fn()}
      autoRefresh={false}
      onAutoRefreshChange={vi.fn()}
      onHelpOpen={vi.fn()}
    />
  );
}

const nav = () => screen.getByRole('navigation');
const area = (name: string) => within(nav()).getByRole('button', { name });
const AREAS = ['Overview', 'Investigate', 'Evidence & Trust', 'Operations', 'Advanced Tools'];

/** The sidebar's row for a view: the only buttons whose title starts with the view's name. */
const rows = (label: string) =>
  within(nav()).queryAllByTitle(new RegExp(`^${label} (—|\\()`));

beforeEach(() => {
  localStorage.clear();
  // jsdom has no matchMedia; the Appearance panel asks it which theme "system" is.
  window.matchMedia = vi.fn().mockReturnValue({ matches: true }) as unknown as typeof window.matchMedia;
});
afterEach(() => {
  cleanup();
  setLayout('classic');
  localStorage.clear();
});

describe('the registry feeds the five areas', () => {
  it('lists the five areas in order with every view exactly once', () => {
    expect(NAV_DESTINATIONS.map((d) => d.label)).toEqual(AREAS);
    const ids = NAV_DESTINATIONS.flatMap((d) => d.items.map((i) => i.id));
    expect([...ids].sort()).toEqual([...ALL_TABS].sort());
  });

  it('puts every Evidence & Trust view, and no other view, under Verify, Govern or Report', () => {
    const bySection = (s: string) => TAB_REGISTRY.filter((t) => t.section === s).map((t) => t.id);
    expect(bySection('Verify')).toEqual(['evidence', 'seal', 'audit']);
    expect(bySection('Govern')).toEqual(['governance', 'risk', 'policy', 'holds', 'compliance']);
    expect(bySection('Report')).toEqual(['reports', 'export']);
    for (const t of TAB_REGISTRY) {
      expect(t.section !== undefined, t.id).toBe(t.destination === 'Evidence & Trust');
    }
  });
});

describe('which layout is on', () => {
  it('is the classic one by default and for any value it does not know', () => {
    expect(readLayout()).toBe('classic');
    localStorage.setItem(LAYOUT_KEY, 'something-else');
    expect(readLayout()).toBe('classic');
    render(sidebar());
    expect(area('Runs & Debug')).toBeInTheDocument();
    expect(within(nav()).queryByRole('button', { name: 'Evidence & Trust' })).not.toBeInTheDocument();
  });

  it('shows the five areas once switched, and the classic groups again after switching back', () => {
    render(sidebar());
    act(() => setLayout('areas'));
    for (const name of AREAS) expect(area(name)).toBeInTheDocument();
    expect(within(nav()).queryByRole('button', { name: 'Runs & Debug' })).not.toBeInTheDocument();
    act(() => setLayout('classic'));
    expect(area('Runs & Debug')).toBeInTheDocument();
  });
});

describe('the five areas', () => {
  beforeEach(() => setLayout('areas'));

  it('opens the area of the current view and no other', () => {
    render(sidebar('seal'));
    expect(area('Evidence & Trust')).toHaveAttribute('aria-expanded', 'true');
    expect(rows('Seal')).toHaveLength(1);
    expect(rows('Seal')[0]).toHaveAttribute('aria-current', 'page');
    expect(area('Operations')).toHaveAttribute('aria-expanded', 'false');
    expect(rows('Storage')).toHaveLength(0);
  });

  it('reaches every view once the areas are open', async () => {
    const user = userEvent.setup();
    render(sidebar('home'));
    for (const name of AREAS.slice(1)) await user.click(area(name));
    for (const id of ALL_TABS) expect(rows(TAB_LABEL[id]), id).toHaveLength(1);
  });

  it('splits Evidence & Trust into Verify, Govern and Report', () => {
    render(sidebar('seal'));
    for (const [section, views] of [
      ['Verify', ['Evidence', 'Seal', 'Audit']],
      ['Govern', ['Governance', 'Risk', 'Policy', 'Holds', 'Compliance']],
      ['Report', ['Reports', 'Export']],
    ] as const) {
      const group = within(nav()).getByRole('group', { name: section });
      for (const label of views) {
        expect(within(group).getByTitle(new RegExp(`^${label} —`)), label).toBeInTheDocument();
      }
    }
  });

  it('links Registry from the promotion task under Govern', async () => {
    const user = userEvent.setup();
    const onTabChange = vi.fn();
    render(sidebar('policy', onTabChange));
    const govern = within(nav()).getByRole('group', { name: 'Govern' });
    await user.click(within(govern).getByRole('button', { name: 'Promote in Registry' }));
    expect(onTabChange).toHaveBeenCalledWith('registry');
  });

  it('drops the short tags that repeat a name, and keeps the one that warns', () => {
    render(sidebar('seal'));
    expect(within(rows('Governance')[0]!).queryByText('Gov')).not.toBeInTheDocument();
    expect(within(rows('Seal')[0]!).queryByText('SoD')).not.toBeInTheDocument();
    cleanup();
    render(sidebar('dashboards'));
    expect(within(rows('Dashboards')[0]!).getByText('exp')).toBeInTheDocument();
  });

  it('keeps an area opened by hand after its own views were visited', async () => {
    const user = userEvent.setup();
    const { rerender } = render(sidebar('home'));
    await user.click(area('Operations'));
    rerender(sidebar('storage'));
    rerender(sidebar('runs'));
    expect(area('Operations')).toHaveAttribute('aria-expanded', 'true');
  });

  it('shows the Registry link in the icon rail too, named for a screen reader', async () => {
    const user = userEvent.setup();
    const onTabChange = vi.fn();
    render(sidebar('policy', onTabChange, true));
    const govern = within(nav()).getByRole('group', { name: 'Govern' });
    const link = within(govern).getByRole('button', { name: 'Promote in Registry' });
    expect(link).toHaveAttribute('title', 'Promote in Registry');
    await user.click(link);
    expect(onTabChange).toHaveBeenCalledWith('registry');
  });

  it('keeps an area opened by hand, and marks a closed area that holds the current view', async () => {
    const user = userEvent.setup();
    const { rerender } = render(sidebar('home'));
    await user.click(area('Operations'));
    rerender(sidebar('runs'));
    expect(area('Operations')).toHaveAttribute('aria-expanded', 'true');
    expect(area('Investigate')).toHaveAttribute('aria-expanded', 'true');
    expect(area('Overview')).toHaveAttribute('aria-expanded', 'false');

    expect(area('Investigate')).not.toHaveAccessibleDescription();
    await user.click(area('Investigate'));
    expect(area('Investigate')).toHaveAttribute('aria-expanded', 'false');
    // The dot is also said, and the button keeps its name.
    expect(area('Investigate')).toHaveAccessibleDescription('Contains the current view');
    expect(within(area('Investigate')).getByTestId('group-active-marker')).toBeInTheDocument();

    rerender(sidebar('lineage'));
    expect(area('Investigate')).toHaveAttribute('aria-expanded', 'false');
    rerender(sidebar('seal'));
    rerender(sidebar('diff'));
    expect(area('Investigate')).toHaveAttribute('aria-expanded', 'true');
  });
});

describe('the classic preferences', () => {
  it('are not written by switching, or by moving around in the five areas', async () => {
    seedClassic();
    const user = userEvent.setup();
    const { rerender } = render(sidebar('home'));
    await user.click(screen.getByRole('button', { name: 'Appearance' }));
    await user.click(screen.getByRole('button', { name: 'Five areas' }));
    expect(localStorage.getItem(LAYOUT_KEY)).toBe('areas');

    for (const name of ['Investigate', 'Operations']) await user.click(area(name));
    rerender(sidebar('seal'));
    rerender(sidebar('storage'));
    writeCollapsed('areas', true);

    expect(classicStored()).toEqual(CLASSIC_PREFERENCES);
  });

  it('open the group of the current view on the way back, without being rewritten', () => {
    seedClassic();
    const { rerender } = render(sidebar('home'));
    act(() => setLayout('areas'));
    // Storage is in 'Platform', which the saved preference holds closed.
    rerender(sidebar('storage'));
    act(() => setLayout('classic'));
    expect(area('Platform')).toHaveAttribute('aria-expanded', 'true');
    expect(rows('Storage')).toHaveLength(1);
    expect(classicStored()).toEqual(CLASSIC_PREFERENCES);
  });

  it('leave a group closed by hand when the view did not change in between', async () => {
    const user = userEvent.setup();
    render(sidebar('home'));
    await user.click(area('Overview'));
    expect(area('Overview')).toHaveAttribute('aria-expanded', 'false');
    const saved = localStorage.getItem('novafabric.sidebar-groups');

    act(() => setLayout('areas'));
    act(() => setLayout('classic'));

    expect(area('Overview')).toHaveAttribute('aria-expanded', 'false');
    expect(localStorage.getItem('novafabric.sidebar-groups')).toBe(saved);
  });

  it('lets the classic layout be chosen again from the same place', async () => {
    const user = userEvent.setup();
    const trigger = { current: null };
    setLayout('areas');
    render(<AppearancePanel sidebarCollapsed={false} triggerRef={trigger} onClose={vi.fn()} />);
    expect(screen.getByRole('button', { name: 'Five areas' })).toHaveAttribute('aria-pressed', 'true');
    await user.click(screen.getByRole('button', { name: 'Classic' }));
    expect(readLayout()).toBe('classic');
    expect(screen.getByRole('button', { name: 'Classic' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByText(/experimental/i)).toBeInTheDocument();
  });

  it('seed the sidebar width of the five areas until it is changed there', () => {
    localStorage.setItem('novafabric.sidebar-collapsed', 'true');
    expect(readCollapsed('areas')).toBe(true);
    writeCollapsed('areas', false);
    expect(readCollapsed('areas')).toBe(false);
    expect(readCollapsed('classic')).toBe(true);
    expect(localStorage.getItem('novafabric.sidebar-collapsed')).toBe('true');
  });
});

function Harness({ enabled, viewFocuses = false }: { enabled: boolean; viewFocuses?: boolean }) {
  const [view, setView] = useState('home');
  const heading = useRef<HTMLHeadingElement>(null);
  const content = useRef<HTMLDivElement>(null);
  useViewHeadingFocus(view, enabled, heading, content);
  return (
    <>
      <button type="button" onClick={() => setView('runs')}>go</button>
      <h1 ref={heading} tabIndex={-1}>{view}</h1>
      <div ref={content}>
        {view === 'runs' && viewFocuses && <input aria-label="search" ref={(el) => el?.focus()} />}
      </div>
    </>
  );
}

describe('focus after navigation', () => {
  it('goes to the view heading, but not on the first load', async () => {
    const user = userEvent.setup();
    render(<Harness enabled />);
    expect(document.body).toHaveFocus();
    await user.click(screen.getByRole('button', { name: 'go' }));
    expect(screen.getByRole('heading')).toHaveFocus();
  });

  it('stays where it was in the classic layout', async () => {
    const user = userEvent.setup();
    render(<Harness enabled={false} />);
    await user.click(screen.getByRole('button', { name: 'go' }));
    expect(screen.getByRole('button', { name: 'go' })).toHaveFocus();
  });

  it('is left with a view that takes it itself', async () => {
    const user = userEvent.setup();
    render(<Harness enabled viewFocuses />);
    await user.click(screen.getByRole('button', { name: 'go' }));
    expect(screen.getByRole('textbox', { name: 'search' })).toHaveFocus();
  });
});
