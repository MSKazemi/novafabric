/**
 * The experimental five-area navigation and what comes with it (lib/tabRegistry.ts says
 * which view is in which area).
 *
 * The classic sidebar is the default. The new layout has its own storage keys: it reads the
 * classic sidebar's width once, as a starting point, and never writes a classic preference.
 */
import { useEffect, useRef, useSyncExternalStore, type RefObject } from 'react';
import type { Tab } from './tabRegistry';

export type Layout = 'classic' | 'areas';

export const LAYOUT_KEY = 'novafabric.layout';
const COLLAPSED_KEY: Record<Layout, string> = {
  classic: 'novafabric.sidebar-collapsed',
  areas: 'novafabric.layout-areas.sidebar-collapsed',
};
const CHANGED = 'novafabric:layoutchange';

/** The choice of a session whose storage cannot be written: it holds until the reload. */
let unstored: Layout | null = null;

export function readLayout(): Layout {
  if (unstored) return unstored;
  try {
    return localStorage.getItem(LAYOUT_KEY) === 'areas' ? 'areas' : 'classic';
  } catch {
    return 'classic';
  }
}

export function setLayout(layout: Layout): void {
  try {
    if (layout === 'areas') localStorage.setItem(LAYOUT_KEY, layout);
    else localStorage.removeItem(LAYOUT_KEY);
    unstored = null;
  } catch {
    unstored = layout;
  }
  window.dispatchEvent(new Event(CHANGED));
}

function subscribe(onChange: () => void): () => void {
  window.addEventListener(CHANGED, onChange);
  window.addEventListener('storage', onChange); // chosen in another tab
  return () => {
    window.removeEventListener(CHANGED, onChange);
    window.removeEventListener('storage', onChange);
  };
}

export function useLayout(): Layout {
  return useSyncExternalStore(subscribe, readLayout, () => 'classic');
}

/** Whether the sidebar starts as the icon rail. */
export function readCollapsed(layout: Layout): boolean {
  try {
    return (localStorage.getItem(COLLAPSED_KEY[layout]) ?? localStorage.getItem(COLLAPSED_KEY.classic)) === 'true';
  } catch {
    return false;
  }
}

export function writeCollapsed(layout: Layout, collapsed: boolean): void {
  try {
    localStorage.setItem(COLLAPSED_KEY[layout], String(collapsed));
  } catch {
    /* storage unavailable: the width simply does not persist */
  }
}

/**
 * A starting view is a presentation preference: it moves some sidebar sections up and names the
 * screen a bare address opens. It hides no view and grants nothing; the server still decides
 * what may be read. `first` names sections of both layouts.
 */
export type StartingView = 'developer' | 'evidence' | 'operations';

export const STARTING_VIEW_KEY = 'novafabric.starting-view';

export const STARTING_VIEWS: ReadonlyArray<{ id: StartingView; label: string; home: Tab; first: readonly string[] }> = [
  { id: 'developer', label: 'Developer', home: 'runs', first: ['Investigate', 'Runs & Debug'] },
  { id: 'evidence', label: 'Evidence', home: 'evidence', first: ['Evidence & Trust', 'Provenance & Trust', 'Compliance', 'Reports & Export'] },
  { id: 'operations', label: 'Operations', home: 'ops', first: ['Operations', 'Platform'] },
];

/** As `unstored` above; `undefined` means storage is the truth. */
let unstoredView: StartingView | null | undefined;

export function readStartingView(): StartingView | null {
  if (unstoredView !== undefined) return unstoredView;
  try {
    const stored = localStorage.getItem(STARTING_VIEW_KEY);
    return STARTING_VIEWS.find((v) => v.id === stored)?.id ?? null;
  } catch {
    return null;
  }
}

export function setStartingView(view: StartingView | null): void {
  try {
    if (view) localStorage.setItem(STARTING_VIEW_KEY, view);
    else localStorage.removeItem(STARTING_VIEW_KEY);
    unstoredView = undefined;
  } catch {
    unstoredView = view;
  }
  window.dispatchEvent(new Event(CHANGED));
}

export function useStartingView(): StartingView | null {
  return useSyncExternalStore(subscribe, readStartingView, () => null);
}

/** The sections with the starting view's own first. A sort, so none can be added or lost. */
export function inStartingOrder<G extends { label: string }>(groups: readonly G[], view: StartingView | null): G[] {
  const first = STARTING_VIEWS.find((v) => v.id === view)?.first ?? [];
  const place = (g: G) => (first.includes(g.label) ? first.indexOf(g.label) : first.length);
  return [...groups].sort((a, b) => place(a) - place(b));
}

export const VIEW_HEADING_ID = 'view-heading';

/**
 * After a move to another view, put the focus on its heading, so a keyboard or screen-reader
 * user starts where the new content starts. A view that has already taken the focus into its
 * own content keeps it. Nothing moves on the first load.
 */
export function useViewHeadingFocus(
  view: string,
  enabled: boolean,
  heading: RefObject<HTMLElement | null>,
  content: RefObject<HTMLElement | null>,
): void {
  const shown = useRef(view);
  useEffect(() => {
    if (shown.current === view) return;
    shown.current = view;
    if (!enabled || content.current?.contains(document.activeElement)) return;
    heading.current?.focus({ preventScroll: true });
  }, [view, enabled, heading, content]);
}
