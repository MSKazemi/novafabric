/**
 * The experimental five-area navigation and what comes with it (lib/tabRegistry.ts says
 * which view is in which area).
 *
 * The classic sidebar is the default. The new layout has its own storage keys: it reads the
 * classic sidebar's width once, as a starting point, and never writes a classic preference.
 */
import { useEffect, useRef, useSyncExternalStore, type RefObject } from 'react';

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
