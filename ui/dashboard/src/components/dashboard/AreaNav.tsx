/**
 * The experimental five-area sidebar list. All five areas are always in sight; the one that
 * holds the current view opens by itself. Which view is where comes from lib/tabRegistry.ts,
 * and the rows are drawn by the Sidebar, so a view looks the same in both layouts.
 */
import { useEffect, useState, type ReactNode } from 'react';
import { clsx } from 'clsx';
import Icon, { type IconName } from '../ui/primitives/Icon';
import { inStartingOrder, useStartingView } from '../../lib/layout';
import {
  NAV_DESTINATIONS, TAB_REGISTRY, type Destination, type Section, type Tab, type TabEntry,
} from '../../lib/tabRegistry';

/** Shown in the icon rail only: in the wide sidebar the name says it. */
const AREA_ICON: Record<Destination, IconName> = {
  Overview: 'area-overview',
  Investigate: 'search',
  'Evidence & Trust': 'area-trust',
  Operations: 'area-operations',
  'Advanced Tools': 'area-advanced',
};

const SECTIONS: readonly Section[] = ['Verify', 'Govern', 'Report'];

interface Props {
  tab: Tab;
  collapsed: boolean;
  renderRow: (item: TabEntry) => ReactNode;
  onTabChange: (t: Tab) => void;
}

export default function AreaNav({ tab, collapsed, renderRow, onTabChange }: Props) {
  const current = TAB_REGISTRY.find((t) => t.id === tab)!.destination;
  // What the user opened or closed by hand. An area opened by hand stays open; arriving in
  // one that was closed by hand forgets that, so the current view is in sight.
  const startingView = useStartingView();
  const [byHand, setByHand] = useState<Partial<Record<Destination, boolean>>>({});
  useEffect(() => {
    setByHand((h) => {
      if (h[current] !== false) return h;
      const { [current]: _closed, ...rest } = h;
      return rest;
    });
  }, [current]);

  return (
    <nav className="flex-1 overflow-y-auto py-1" role="navigation">
      {inStartingOrder(NAV_DESTINATIONS, startingView).map(({ label, items }, i) => {
        const open = byHand[label] ?? label === current;
        const listId = `nav-area-${i}`;
        const marker = !open && label === current;
        const noteId = `${listId}-current`;
        return (
          <div key={label} className={clsx(i > 0 && 'border-t border-[var(--color-border)]')}>
            <button
              type="button"
              onClick={() => setByHand((h) => ({ ...h, [label]: !open }))}
              aria-expanded={open}
              aria-controls={open ? listId : undefined}
              aria-label={label}
              aria-describedby={marker ? noteId : undefined}
              title={collapsed ? label : undefined}
              className={clsx(
                'relative w-full flex items-center gap-2 py-2 text-xs font-semibold transition-colors',
                'hover:text-[var(--color-text)] hover:bg-[var(--color-surface-hover)]',
                collapsed ? 'justify-center' : 'px-3 text-left',
                open || label === current ? 'text-[var(--color-text)]' : 'text-[var(--color-text-muted)]',
              )}
            >
              {collapsed ? (
                <Icon name={AREA_ICON[label]} size={16} />
              ) : (
                <>
                  <Icon
                    name="chevron-down"
                    size={12}
                    className={clsx('text-[var(--color-text-faint)] transition-transform duration-[var(--duration-fast)]', !open && '-rotate-90')}
                  />
                  <span className="flex-1 truncate">{label}</span>
                </>
              )}
              {marker && (
                <>
                  <span
                    data-testid="group-active-marker"
                    title="Contains the current view"
                    className={clsx('w-1.5 h-1.5 rounded-full bg-[var(--color-accent)] shrink-0', collapsed && 'absolute right-1.5 top-1.5')}
                  />
                  {/* The button's name is the area; the dot is said as its description. */}
                  <span id={noteId} hidden>Contains the current view</span>
                </>
              )}
            </button>
            {open && (
              // The rule on the left says "these belong to the area above". The rail has no
              // names to tell an area from its views, so there the rule is stronger.
              <div id={listId} className={clsx('pb-1 border-l', collapsed ? 'border-l-2 border-[var(--color-border-strong)]' : 'ml-4 border-[var(--color-border)]')}>
                {label !== 'Evidence & Trust'
                  ? items.map(renderRow)
                  : SECTIONS.map((section) => (
                    <div key={section} role="group" aria-label={section}>
                      {!collapsed && (
                        <p aria-hidden="true" className="px-3 pt-2 pb-0.5 text-2xs font-medium text-[var(--color-text-faint)] select-none">
                          {section}
                        </p>
                      )}
                      {items.filter((t) => t.section === section).map(renderRow)}
                      {TAB_REGISTRY.map(({ id, linkedFrom }) => (
                        linkedFrom?.destination === label && linkedFrom.section === section && (
                          <button
                            key={id}
                            type="button"
                            onClick={() => onTabChange(id)}
                            title={collapsed ? linkedFrom.label : undefined}
                            aria-label={linkedFrom.label}
                            className="w-full flex items-center gap-2.5 px-3 py-2 text-xs text-[var(--color-text-muted)] hover:text-[var(--color-text)] hover:bg-[var(--color-surface-hover)] transition-colors"
                          >
                            <span aria-hidden="true" className="w-4 flex items-center justify-center shrink-0 text-[var(--color-text-faint)]">
                              <Icon name={id} size={14} />
                            </span>
                            {!collapsed && <span className="flex-1 text-left truncate">{linkedFrom.label}</span>}
                          </button>
                        )
                      ))}
                    </div>
                  ))}
              </div>
            )}
          </div>
        );
      })}
    </nav>
  );
}
