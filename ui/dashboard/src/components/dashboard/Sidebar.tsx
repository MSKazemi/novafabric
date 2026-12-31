import { useEffect, useRef, useState } from 'react';
import { clsx } from 'clsx';
import AppearancePanel from './AppearancePanel';
import AreaNav from './AreaNav';
import { inStartingOrder, useLayout, useStartingView } from '../../lib/layout';
import Badge from '../ui/primitives/Badge';
import Icon from '../ui/primitives/Icon';
import { NAV_GROUPS, TAB_SHORTCUT, type Tab, type TabEntry } from '../../lib/tabRegistry';

export type { Tab };

interface SidebarProps {
  tab: Tab;
  onTabChange: (t: Tab) => void;
  counts: Partial<Record<Tab, number | string>>;
  serverInfo: { version: string; base: string } | null;
  /** False once the server stops answering; the connection dot turns red. */
  serverReachable?: boolean;
  onDisconnect: () => void;
  collapsed: boolean;
  onToggleCollapse: () => void;
  autoRefresh: boolean;
  onAutoRefreshChange: (v: boolean) => void;
  onHelpOpen: () => void;
}

export default function Sidebar({
  tab, onTabChange, counts, serverInfo, serverReachable = true, onDisconnect,
  collapsed, onToggleCollapse, autoRefresh, onAutoRefreshChange, onHelpOpen,
}: SidebarProps) {
  const [showAppearance, setShowAppearance] = useState(false);
  const gearRef = useRef<HTMLButtonElement>(null);
  const layout = useLayout();
  const startingView = useStartingView();

  const [collapsedGroups, setCollapsedGroups] = useState<Set<string>>(() => {
    // Default: every group collapsed EXCEPT the one holding the tab we open on,
    // so the current location is visible on first load. 29 tabs expanded at once
    // is a wall of links; collapsed groups make the seven areas the thing you
    // scan first.
    //
    // This is a *seed*, not a rule — every group, including the active one,
    // stays freely collapsible afterwards. Forcing the active group open at
    // render time is what turned its header into a dead button.
    const initialDefault = () =>
      new Set(
        NAV_GROUPS.filter((g) => !g.items.some((i) => i.id === tab)).map((g) => g.label),
      );
    try {
      const raw = localStorage.getItem('novafabric.sidebar-groups');
      return raw ? new Set(JSON.parse(raw) as string[]) : initialDefault();
    } catch {
      return initialDefault();
    }
  });

  /**
   * The group the sidebar opened *for* you, rather than one you opened
   * yourself. Only this one is auto-managed: it gets closed again when you
   * navigate out of it, which is what keeps the panel tidy. A group you opened
   * by hand is yours and is never auto-closed.
   */
  const autoOpenedRef = useRef<string | null>(
    NAV_GROUPS.find((g) => g.items.some((i) => i.id === tab))?.label ?? null,
  );

  // Navigation reveals. You can reach a tab without touching the sidebar — a
  // `g x` shortcut, the command palette, a ?tab= deep link — and if its group
  // were closed the sidebar would highlight nothing at all. So arriving at a
  // tab opens its group, and releases the previously auto-opened one.
  //
  const reveal = (save: boolean) => {
    const owner = NAV_GROUPS.find((g) => g.items.some((i) => i.id === tab));
    if (!owner) return;
    const prevAuto = autoOpenedRef.current;
    // A move inside the auto-opened group changes nothing: closing it keeps it closed.
    if (save && prevAuto === owner.label) return;
    setCollapsedGroups(prev => {
      const next = new Set(prev);
      if (prevAuto && prevAuto !== owner.label) next.add(prevAuto);
      next.delete(owner.label);
      if (save) {
        try { localStorage.setItem('novafabric.sidebar-groups', JSON.stringify([...next])); } catch { /* ignore */ }
      }
      return next;
    });
    autoOpenedRef.current = owner.label;
  };

  // Keyed on `tab` alone, deliberately: it runs only when the location actually
  // changes, so collapsing the group you are already in stays collapsed instead
  // of springing back open.
  /** The view the classic list last showed: a move made in the five areas is not in it. */
  const classicTab = useRef(tab);
  useEffect(() => {
    // The five areas write no classic preference, and this is one.
    if (layout !== 'classic') return;
    classicTab.current = tab;
    reveal(true);
  }, [tab]);

  // Coming back from the five areas on another view, its group may be closed: open it on
  // screen only, so that choosing a layout rewrites no saved preference. On the same view
  // nothing moves: a group closed by hand stays closed.
  useEffect(() => {
    if (layout !== 'classic' || classicTab.current === tab) return;
    classicTab.current = tab;
    reveal(false);
  }, [layout]);

  const toggleGroup = (label: string) => {
    // Touching a group by hand takes it out of the sidebar's control.
    if (autoOpenedRef.current === label) autoOpenedRef.current = null;
    setCollapsedGroups(prev => {
      const next = new Set(prev);
      if (next.has(label)) { next.delete(label); } else { next.add(label); }
      try { localStorage.setItem('novafabric.sidebar-groups', JSON.stringify([...next])); } catch { /* ignore */ }
      return next;
    });
  };

  const renderRow = (item: TabEntry) => {
    const active = tab === item.id;
    const count = counts[item.id];
    const shortcut = TAB_SHORTCUT[item.id];
    // The five areas say where a view belongs, so a tag that repeats it (Gov, Reg,
    // hub) is noise there. "exp" stays: it is a warning, not a name.
    const badge = layout === 'classic' || item.badge === 'exp' ? item.badge : undefined;
    return (
      <button
        key={item.id}
        onClick={() => onTabChange(item.id)}
        title={collapsed ? `${item.label} (${shortcut})` : `${item.label} — press ${shortcut}`}
        aria-current={active ? 'page' : undefined}
        className={clsx(
          'w-full flex items-center gap-2.5 px-3 py-2 text-xs transition-colors group',
          active
            ? 'text-[var(--color-text)] bg-[var(--color-bg-raised)]'
            : 'text-[var(--color-text-muted)] hover:text-[var(--color-text)] hover:bg-[var(--color-surface-hover)]',
        )}
      >
        <span
          aria-hidden="true"
          className={clsx(
            'w-4 flex items-center justify-center shrink-0',
            active ? 'text-[var(--color-accent)]' : 'text-[var(--color-text-faint)]',
          )}
        >
          <Icon name={item.id} size={14} />
        </span>
        {!collapsed && (
          <>
            <span className="flex-1 text-left font-medium truncate">{item.label}</span>
            {/* The badge/count and the shortcut hint after it are
                both in flow. The hint used to be absolutely
                positioned at right-2, on top of this slot: it
                covered the badge by 8px on every row that has one,
                at any sidebar width. Now the hint always takes its
                own width (invisible until hover or keyboard focus),
                so the badge stays readable and nothing moves when
                the hint fades in.
                tests/e2e/dashboard-sidebar.spec.ts measures it. */}
            {badge && <Badge className="shrink-0">{badge}</Badge>}
            {count !== undefined && !badge && (
              <span className={clsx(
                'text-2xs font-mono shrink-0 tabular-nums',
                active ? 'text-[var(--color-accent)]' : 'text-[var(--color-text-faint)]',
              )}>
                {count}
              </span>
            )}
            <span
              aria-hidden="true"
              data-shortcut-hint=""
              className="shrink-0 text-2xs text-[var(--color-text-faint)] opacity-0 group-hover:opacity-60 group-focus-visible:opacity-60 font-mono transition-opacity"
            >
              {shortcut}
            </span>
          </>
        )}
      </button>
    );
  };

  return (
    <aside
      aria-label="Dashboard navigation"
      className={clsx(
        'flex flex-col shrink-0 border-r border-[var(--color-border)] bg-[var(--color-bg-sunken)] transition-[width] duration-[var(--duration)] overflow-hidden',
        // w-60 (15rem), not w-52 (13rem): at 13rem long labels ran to the very
        // edge. The hover shortcut hint has its own slot in each row (below), so
        // the width is about label room, not about keeping the hint off the badge.
        collapsed ? 'w-11' : 'w-60',
      )}
    >
      {/* Logo + collapse toggle */}
      <div className={clsx(
        'flex items-center border-b border-[var(--color-border)] shrink-0',
        // Collapsed, the logo and the toggle do not fit side by side: the logo was cut off.
        collapsed ? 'flex-col justify-center gap-1 py-1.5' : 'h-11 justify-between gap-2 px-2',
      )}>
        {collapsed ? (
          <svg viewBox="0 0 32 32" width="22" height="22" fill="none" aria-label="NovaFabric" xmlns="http://www.w3.org/2000/svg" className="shrink-0">
            <rect width="32" height="32" rx="7" fill="#111114"/>
            <polygon points="16,3.5 27.5,10 27.5,22 16,28.5 4.5,22 4.5,10" stroke="#c4f0a8" strokeWidth="1.5" fill="none" strokeLinejoin="round"/>
            <path d="M10 23 L10 9 L22 23 L22 9" stroke="#c4f0a8" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round" fill="none"/>
          </svg>
        ) : (
          <span className="text-2xs font-medium uppercase tracking-widest text-[var(--color-text-faint)] font-mono select-none">
            NovaFabric
          </span>
        )}
        <button
          type="button"
          onClick={onToggleCollapse}
          title={collapsed ? 'Expand sidebar' : 'Collapse sidebar'}
          aria-label={collapsed ? 'Expand sidebar' : 'Collapse sidebar'}
          className="w-6 h-6 flex items-center justify-center rounded text-[var(--color-text-faint)] hover:text-[var(--color-text)] hover:bg-[var(--color-bg-raised)] transition-colors shrink-0"
        >
          <Icon name={collapsed ? 'expand' : 'collapse'} size={13} />
        </button>
      </div>

      {/* Nav items */}
      {layout === 'areas' ? (
        <AreaNav tab={tab} collapsed={collapsed} renderRow={renderRow} onTabChange={onTabChange} />
      ) : (
      <nav className="flex-1 overflow-y-auto py-1" role="navigation">
        {inStartingOrder(NAV_GROUPS, startingView).map((group) => {
          const groupHasActive = group.items.some(i => i.id === tab);
          // Every group collapses, including the one holding the active tab —
          // pinning it open made its header a dead button (you could open a
          // group but never close it). The current location stays discoverable
          // via the marker on the collapsed header instead.
          const groupCollapsed = !collapsed && collapsedGroups.has(group.label);
          return (
            <div key={group.label}>
              {!collapsed && (
                <button
                  type="button"
                  onClick={() => toggleGroup(group.label)}
                  aria-expanded={!groupCollapsed}
                  className="w-full flex items-center justify-between px-3 pt-2.5 pb-0.5 text-2xs font-medium uppercase tracking-wider text-[var(--color-text-faint)] select-none hover:text-[var(--color-text-muted)] transition-colors"
                >
                  <span className="truncate">{group.label}</span>
                  <span aria-hidden="true" className="flex items-center gap-1 font-mono normal-case tracking-normal">
                    {/* "You are here" when the active tab's group is closed. */}
                    {groupCollapsed && groupHasActive && (
                      <span
                        data-testid="group-active-marker"
                        title="Contains the current tab"
                        className="w-1.5 h-1.5 rounded-full bg-[var(--color-accent)] shrink-0"
                      />
                    )}
                    {groupCollapsed && group.items.length}
                    <Icon name="chevron-down" size={10} className={clsx('transition-transform duration-[var(--duration-fast)]', groupCollapsed && '-rotate-90')} />
                  </span>
                </button>
              )}
              {!groupCollapsed && group.items.map(renderRow)}
            </div>
          );
        })}
      </nav>
      )}

      {/* Footer: auto-refresh + server info + help + disconnect */}
      <div className="border-t border-[var(--color-border)] py-2 px-2 space-y-1 shrink-0">
        {/* Auto-refresh toggle */}
        {!collapsed && (
          <label className="flex items-center gap-1.5 px-1 py-1 cursor-pointer select-none">
            <input
              type="checkbox"
              checked={autoRefresh}
              onChange={(e) => onAutoRefreshChange(e.target.checked)}
              className="accent-[var(--color-accent)] w-3 h-3"
            />
            <span className={clsx(
              'text-2xs font-mono transition-colors',
              autoRefresh ? 'text-[var(--color-accent)]' : 'text-[var(--color-text-faint)]',
            )}>
              auto {autoRefresh && '·30s'}
            </span>
          </label>
        )}

        {/* Connection dot when collapsed */}
        {serverInfo && collapsed && (
          <div className="flex justify-center py-1">
            {/* A dot when connected, a cross when not: the difference is not colour alone. */}
            <span
              role="img"
              className={serverReachable
                ? 'w-2 h-2 rounded-full shrink-0 bg-[var(--color-status-success)]'
                : 'text-xs leading-none font-bold shrink-0 text-[var(--color-status-failure)]'}
              aria-label={serverReachable ? 'Connected' : 'Server unreachable'}
              title={`${serverReachable ? 'Connected' : 'Server unreachable'} · ${serverInfo.base}`}
            >
              {serverReachable ? null : '✕'}
            </span>
          </div>
        )}

        {/* Server info */}
        {serverInfo && !collapsed && (
          <div className="px-1 py-1 space-y-0.5">
            <div className="flex items-center gap-1.5">
              <span className={`w-1.5 h-1.5 rounded-full shrink-0 ${serverReachable ? 'bg-[var(--color-status-success)]' : 'bg-[var(--color-status-failure)]'}`} aria-hidden="true" />
              <code className="text-2xs font-mono text-[var(--color-text-faint)] truncate">{serverInfo.base}</code>
            </div>
            {/* min-w-0 + shrink: the sidebar is 13rem, so a long version string
                must not push the badge past the edge (it was clipping). */}
            <div className="pl-3 flex items-center gap-2 min-w-0">
              <span className="text-2xs font-mono text-[var(--color-text-faint)] truncate">
                v{serverInfo.version}
              </span>
              <Badge tone="info" className="shrink-0">exp</Badge>
            </div>
          </div>
        )}

        {/* Help */}
        <button
          onClick={onHelpOpen}
          title="Keyboard shortcuts (?)"
          className={clsx(
            'w-full flex items-center gap-2 px-1 py-1 rounded text-2xs text-[var(--color-text-faint)] hover:text-[var(--color-text-muted)] transition-colors',
            collapsed ? 'justify-center' : '',
          )}
        >
          <span aria-hidden="true" className="shrink-0 text-xs">?</span>
          {!collapsed && <span>Keyboard shortcuts</span>}
        </button>

        {/* Appearance */}
        <button
          ref={gearRef}
          onClick={() => setShowAppearance(v => !v)}
          title="Appearance"
          aria-expanded={showAppearance}
          className={clsx(
            'w-full flex items-center gap-2 px-1 py-1 rounded text-2xs transition-colors',
            showAppearance
              ? 'text-[var(--color-text)] bg-[var(--color-accent-tint)]'
              : 'text-[var(--color-text-faint)] hover:text-[var(--color-text-muted)]',
            collapsed ? 'justify-center' : '',
          )}
        >
          <Icon name="settings" size={12} />
          {!collapsed && <span>Appearance</span>}
        </button>

        {showAppearance && (
          <AppearancePanel
            sidebarCollapsed={collapsed}
            triggerRef={gearRef}
            onClose={() => setShowAppearance(false)}
          />
        )}

        {/* Disconnect */}
        <button
          onClick={onDisconnect}
          title="Disconnect"
          className={clsx(
            'w-full flex items-center gap-2 px-1 py-1 rounded text-2xs text-[var(--color-text-faint)] hover:text-[var(--color-status-failure)] hover:bg-[var(--color-danger-tint)] transition-colors',
            collapsed ? 'justify-center' : '',
          )}
        >
          <Icon name="disconnect" size={12} />
          {!collapsed && <span>Disconnect</span>}
        </button>
      </div>
    </aside>
  );
}
