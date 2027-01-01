import { Fragment, useRef, useEffect, useState, useCallback, useMemo, lazy, Suspense } from 'react';
import AuditRecordBanner from './AuditRecordBanner';
import { api, getConnection, clearConnection, disconnect, followOtherTabs, ping, validateToken, onAuthChange, replaceSignIn, setConnection, ServeApiError, signInRefused } from '../../lib/api';
import { isCookieSession } from '../../lib/bearer';
import {
  endBrowserSession, linkRefusal, NEW_LINK_COMMAND, signInFromUrl, signInWithToken, type LinkSignIn,
} from '../../lib/browserSession';
// #283: the launcher checks /api/version before opening a view the server does not mount.
import TopologyLauncher, { requestTopology } from './TopologyLauncher';
import { TabCapabilityGate } from '../ui/CapabilityGate';
import { forgetCapabilities, mayRead, primeCapabilities } from '../../lib/featureGate';
import { ALL_TABS, NAV_DESTINATIONS, NAV_GROUPS, SHORTCUT_TAB, TAB_CAPABILITY, TAB_LABEL, TAB_REGISTRY, TAB_SHORTCUT, type Tab } from '../../lib/tabRegistry';
import {
  inStartingOrder, readCollapsed, readLayout, readStartingView, STARTING_VIEWS, useLayout, useStartingView,
  useViewHeadingFocus, VIEW_HEADING_ID, writeCollapsed,
} from '../../lib/layout';
import Sidebar from './Sidebar';
import ConnectPanel from './ConnectPanel';
import { classifySupportFailure, type ConnectFailure } from '../../lib/supportFailure';
import KeyboardHelp from '../ui/KeyboardHelp';
import { AboutVersions, VersionNotice } from './VersionDiagnostics';
import ErrorBoundary from '../ui/ErrorBoundary';
import CommandPalette, { type Command } from '../ui/CommandPalette';
import { createPaletteSearch } from './commands/paletteSearch';
import { navPaletteCommands } from './paletteCommands';
import { COMPLIANCE_GROUPS } from './tabs/compliance/groups';
import { stripRunsViewParams } from './tabs/runs/viewState';
import { notifyUrlStateChanged, URL_STATE_CHANGED, writeUrlParams } from '../../lib/useUrlState';
import {
  INVESTIGATION_TARGET_TAB, applyInvestigation, type InvestigationLinkContext, type InvestigationTarget,
} from '../../lib/investigationContext';
import { Loading } from './helpers';
import { usePolling } from '../../lib/usePolling';
import { useServerReachable } from '../../lib/useServerReachable';
import { diffHref, parseRunIds, recallDiffPair, type DiffPair } from '../../lib/diffUrlState';
import { dropStoredInputs } from '../../lib/signOutMemory';
import { ToastProvider, useToast } from '../../lib/ToastContext';
import { ignoreSingleKeyShortcut, isTypingTarget, keyboardHelpOpen, modalDialogOpen, singleKeyShortcutsEnabled } from '../../lib/shortcuts';
import { holdBadgeCount } from '../../lib/holdSummary';
import { openIncidentBadge } from './incidents/openBadge';

// Tabs are code-split: each becomes its own chunk, loaded on first navigation
// instead of shipping all ~20 in the initial bundle.
const AnalyticsTab = lazy(() => import('./tabs/AnalyticsTab'));
const DashboardsTab = lazy(() => import('./tabs/DashboardsTab'));
const AlertsTab = lazy(() => import('./tabs/AlertsTab'));
const RunsTab = lazy(() => import('./tabs/RunsTab'));
const RegistryTab = lazy(() => import('./tabs/RegistryTab'));
const LineageTab = lazy(() => import('./tabs/LineageTab'));
const DiffTab = lazy(() => import('./tabs/DiffTab'));
const CaptureTab = lazy(() => import('./tabs/CaptureTab'));
const AuditTab = lazy(() => import('./tabs/AuditTab'));
const HomeTab = lazy(() => import('./tabs/HomeTab'));
const CommandsTab = lazy(() => import('./tabs/CommandsTab'));
const EvidenceTab = lazy(() => import('./tabs/EvidenceTab'));
const HoldsTab = lazy(() => import('./tabs/HoldsTab'));
const PolicyTab = lazy(() => import('./tabs/PolicyTab'));
const SealTab = lazy(() => import('./tabs/SealTab'));
const InfraTab = lazy(() => import('./tabs/InfraTab'));
const AdminTab = lazy(() => import('./tabs/AdminTab'));
const ComplianceTab = lazy(() => import('./tabs/ComplianceTab'));
const GovernanceTab = lazy(() => import('./tabs/GovernanceTab'));
const KGTab = lazy(() => import('./tabs/KGTab'));
const CostTab = lazy(() => import('./tabs/CostTab'));
const SchemaTab = lazy(() => import('./tabs/SchemaTab'));
const ReportsTab = lazy(() => import('./tabs/ReportsTab'));
const ExportCenter = lazy(() => import('./ExportCenter'));
const EvalTab = lazy(() => import('./tabs/EvalTab'));
const RiskTab = lazy(() => import('./tabs/RiskTab'));
const StorageTab = lazy(() => import('./tabs/StorageTab'));
const IncidentsTab = lazy(() => import('./tabs/IncidentsTab'));
const OpsTab = lazy(() => import('./tabs/OpsTab'));
const SpineTab = lazy(() => import('./tabs/SpineTab'));
// First-run guide (#265): its own chunk, loaded only while the store has no runs.
const OnboardingPanel = lazy(() => import('./onboarding/OnboardingPanel'));

/** Deep-link the active tab so it is shareable / survives reload. */
function writeTabParam(t: Tab): void {
  try {
    const p = new URLSearchParams(window.location.search);
    // The sessions and drift views are part of the Runs and Diff tabs: choosing the tab
    // again must leave them.
    const leftSubView = p.get('sub') === 'sessions' || p.get('sub') === 'drift';
    // With a starting view a bare address opens that view's screen, so Home is named.
    if (t === 'home' && !readStartingView()) p.delete('tab'); else p.set('tab', t);
    // Sub-navigation belongs to the tab that opened it — carrying ?sub= across
    // a tab switch would deep-link a group the new tab does not have.
    p.delete('sub');
    p.delete('records');
    // So do the entity a palette entry chose in Registry or Incidents.
    p.delete('asset');
    p.delete('incident');
    // Same rule for the Runs view's state (ADR-0232 D2): it describes the Runs
    // tab, and a link to another tab must not carry it along.
    if (t !== 'runs') stripRunsViewParams(p);
    const qs = p.toString();
    window.history.replaceState({}, '', `${window.location.pathname}${qs ? `?${qs}` : ''}${window.location.hash}`);
    if (leftSubView) notifyUrlStateChanged();
  } catch { /* ignore */ }
}

/** The tab the address bar names: a comparison's run ids mean Diff, else `?tab=`, else Home. */
function tabFromUrl(): Tab {
  if (typeof window === 'undefined') return 'home';
  const p = new URLSearchParams(window.location.search);
  if (p.get('run_ids') || (p.get('run_a') && p.get('run_b'))) return 'diff';
  const t = p.get('tab');
  if (t && (ALL_TABS as readonly string[]).includes(t)) return t as Tab;
  return 'home';
}

/** A link that names one of these opens what it did before there were starting views. */
const RUN_PARAMS = ['run', 'run_ids', 'run_a', 'run_b'];

/**
 * The view of this page load. A bare address opens the starting view's first screen and then
 * names it, so that reload and Back agree with what is shown.
 */
function firstTab(): Tab {
  const home = STARTING_VIEWS.find((v) => v.id === readStartingView())?.home;
  const named = tabFromUrl();
  if (!home || named !== 'home') return named;
  const params = new URLSearchParams(window.location.search);
  if (['tab', ...RUN_PARAMS].some((name) => params.has(name))) return named;
  writeUrlParams({ tab: home }, 'replace');
  return home;
}

export default function DashboardApp() {
  return (
    <ToastProvider>
      <AuditRecordBanner />
      <DashboardInner />
    </ToastProvider>
  );
}

function DashboardInner() {
  const { toast } = useToast();
  // Connection
  const [connected, setConnected] = useState(false);
  const [bootError, setBootError] = useState<ConnectFailure | null>(null);
  const [serverInfo, setServerInfo] = useState<{ version: string; base: string } | null>(null);

  const serverReachable = useServerReachable(serverInfo?.base ?? null);

  // Layout
  const [tab, setTab] = useState<Tab>(firstTab);
  const [diffIds, setDiffIds] = useState<string[]>(() => {
    if (typeof window === 'undefined') return [];
    const ids = parseRunIds(window.location.search);
    if (ids.length > 0) return ids;
    const p = new URLSearchParams(window.location.search);
    const a = p.get('run_a');
    const b = p.get('run_b');
    return a && b ? [a, b] : [];
  });
  // #276: Back and Forward move between history entries of different tabs. A
  // several-run comparison follows the address: they bring its runs back, and
  // leaving it for a pair forgets them. A pair is the Diff tab's own.
  useEffect(() => {
    const syncRuns = () => {
      const ids = parseRunIds(window.location.search);
      setDiffIds(prev => (ids.length > 2 ? ids : prev.length > 2 ? [] : prev));
    };
    // One handler for both: the Diff tab must never open before it has its runs.
    const onPop = () => { syncRuns(); setTab(tabFromUrl()); };
    window.addEventListener('popstate', onPop);
    window.addEventListener(URL_STATE_CHANGED, syncRuns);
    return () => {
      window.removeEventListener('popstate', onPop);
      window.removeEventListener(URL_STATE_CHANGED, syncRuns);
    };
  }, []);
  const layout = useLayout();
  const startingView = useStartingView();
  const headingRef = useRef<HTMLHeadingElement>(null);
  const viewRef = useRef<HTMLDivElement>(null);
  useViewHeadingFocus(tab, layout === 'areas', headingRef, viewRef);
  const current = TAB_REGISTRY.find(t => t.id === tab)!;
  const [sidebarCollapsed, setSidebarCollapsed] = useState<boolean>(() => readCollapsed(readLayout()));
  // Each layout has its own width. A narrow window keeps the width it shows.
  const widthOf = useRef(layout);
  useEffect(() => {
    if (widthOf.current === layout) return;
    widthOf.current = layout;
    if (window.matchMedia?.('(max-width: 1023px)').matches) return;
    setSidebarCollapsed(readCollapsed(layout));
  }, [layout]);

  // Narrow viewports: auto-collapse the sidebar to the icon rail (the user's
  // explicit expand still wins for the session — this only fires on crossing
  // the breakpoint). First responsive affordance for <1024px windows.
  useEffect(() => {
    if (typeof window.matchMedia !== 'function') return;
    const mq = window.matchMedia('(max-width: 1023px)');
    const apply = (matches: boolean) => { if (matches) setSidebarCollapsed(true); };
    apply(mq.matches);
    const onChange = (e: MediaQueryListEvent) => apply(e.matches);
    mq.addEventListener('change', onChange);
    return () => mq.removeEventListener('change', onChange);
  }, []);
  const [showHelp, setShowHelp] = useState(false);
  const [showPalette, setShowPalette] = useState(false);
  // The form the palette opened last, for the announcement of the view.
  const [openedForm, setOpenedForm] = useState<string | null>(null);
  useEffect(() => { if (tab !== 'commands') setOpenedForm(null); }, [tab]);

  // Refresh
  const [autoRefresh, setAutoRefresh] = useState(false);
  const [refreshTick, setRefreshTick] = useState(0);

  // Sidebar counts
  // A string is a lower bound ("3+"): the list it was counted from was capped.
  const [counts, setCounts] = useState<Partial<Record<Tab, number | string>>>({});
  // Store-wide run count from /api/stats — not the Runs tab's (possibly filtered)
  // count. `null` = refused or unknown, which must not read as "no runs".
  const [storeRunCount, setStoreRunCount] = useState<number | null>(null);

  // Auto-refresh polling — visibility-aware: pauses while the tab is hidden,
  // refreshes immediately on return (no background full-table query storms).
  usePolling(() => setRefreshTick(t => t + 1), 30000, autoRefresh);

  // Set by a connect from the form, so a slower startup attempt does not report over it.
  const connectedByHand = useRef(false);

  // Reduce the diff session entry to its two ids at start, whichever tab opens.
  useEffect(() => { recallDiffPair(); dropStoredInputs(); }, []);

  // Nothing read under one sign-in may show under the next.
  const endView = useCallback(() => {
    setConnected(false);
    setServerInfo(null);
    setCounts({});
    setStoreRunCount(null);
  }, []);

  // Initial connect / token-from-URL
  useEffect(() => {
    (async () => {
      let link: LinkSignIn = { kind: 'none' };
      try {
        link = await signInFromUrl(window.location.origin, getConnection().token ?? '');
        if (link.kind === 'connected') {
          (link.switched ? replaceSignIn : setConnection)(link.token, window.location.origin);
        }
      } catch {
        // Blocked storage or history: go on with what is stored.
      }
      // Reading the connection removes a token that an earlier version stored.
      let { token, base } = getConnection();
      if (token && !isCookieSession(token)) {
        const kept = await signInWithToken(base, token);
        if (connectedByHand.current) return;
        if (isCookieSession(kept)) {
          setConnection(kept, base);
          token = kept;
        }
      }
      if (!token) {
        const refusal = linkRefusal(link);
        if (refusal && !connectedByHand.current) {
          setBootError({ message: refusal, kind: 'unauthorized' });
        }
        return;
      }
      try {
        const h = await ping(base);
        await validateToken(base, token);
        if (connectedByHand.current) return;
        setServerInfo({ version: h.version, base });
        setConnected(true);
      } catch (e) {
        // Only a 401 means the token is bad. A server that is briefly down, or a network
        // error on reload, must not delete a good token (review frontend-dashboard-18).
        if (connectedByHand.current) return;
        const kind = classifySupportFailure(e);
        const reason = e instanceof Error ? e.message : String(e);
        // A cookie session survives a reload; a token held in memory does not.
        const stored = isCookieSession(token);
        const retry = `check that \`nova serve\` is running, then ${stored ? 'reload' : 'connect again'}.`;
        const kept = stored ? 'Your sign-in was kept — ' : '';
        let message = `Could not reach the server at ${base} (${reason}). ${kept}${retry}`;
        if (e instanceof ServeApiError && e.status === 401) {
          clearConnection();
          message = linkRefusal(link) ?? (isCookieSession(token)
            ? `Your dashboard session ended. Run \`${NEW_LINK_COMMAND}\` for a new link, or paste the token: cat "\${NOVAFABRIC_HOME:-$HOME/.novafabric}/.serve-token"`
            : 'Token rejected — get the current token from the terminal: cat "${NOVAFABRIC_HOME:-$HOME/.novafabric}/.serve-token"');
        } else if (kind === 'forbidden') {
          message = `The server at ${base} refused the request (HTTP 403).${stored ? ' Your sign-in was kept.' : ''}`;
        } else if (kind === 'timeout') {
          message = `No answer from ${base}: ${reason}. ${kept}${retry}`;
        }
        setBootError({ message, kind });
      }
    })();

    const unsubscribe = onAuthChange((elsewhere) => {
      endView();
      if (elsewhere) {
        const message = 'The connection was ended in another tab. Connect again to go on.';
        setBootError(prev => prev ?? { message, kind: 'unauthorized' });
        return;
      }
      setBootError({ message: 'Session expired — please reconnect with the current token.', kind: 'unauthorized' });
    });
    const unfollow = followOtherTabs();
    return () => { unsubscribe(); unfollow(); };
  }, [endView]);

  // #283: start the one /api/version read as soon as we are connected, so it has
  // usually answered before a gated view mounts (they wait for it, bounded).
  // Disconnected: forget it, the next credential may hold another scope.
  useEffect(() => {
    if (connected) primeCapabilities();
    else forgetCapabilities();
  }, [connected]);

  // A count read before an outage is not known to hold any more: it is not shown.
  const hadOutage = useRef(false);
  useEffect(() => {
    if (serverReachable) return;
    hadOutage.current = true;
    setCounts({});
  }, [serverReachable]);

  // Populate sidebar counts on connect, and again when the server is back after an outage.
  // A list this server does not serve is not asked for: no badge.
  useEffect(() => {
    if (!connected || !serverReachable) return;
    let live = true;
    const read = () => Promise.all([
      api.getStats().catch(() => null),
      mayRead('holds').then(ok => (ok ? api.listHolds() : null)).catch(() => null),
      mayRead('incidents').then(ok => (ok ? api.incidentList() : null)).catch(() => null),
    ]).then(([stats, holds, incidents]) => {
      if (!live) return; // signed out meanwhile
      setStoreRunCount(typeof stats?.run_count === 'number' ? stats.run_count : null);
      setCounts(prev => ({
        ...prev,
        // A refused run count (ADR-0234 D2) shows no badge rather than a wrong one.
        runs: stats?.run_count ?? undefined,
        registry: stats?.asset_count,
        holds: holds ? holdBadgeCount(holds) : undefined,
        // `ok: false` carries an empty list: no badge, not a count of zero.
        incidents: incidents?.ok === false || !incidents?.incidents ? undefined
          : openIncidentBadge(incidents.incidents, (incidents as { truncated?: unknown }).truncated),
      }));
    });
    // After an outage the server may be a new process that knows no sign-in from before. Ask
    // that first: a badge read it refused would end the sign-in ahead of the view's own reads.
    if (!hadOutage.current) void read();
    else void signInRefused().then(refused => {
      if (refused || !live) return;
      hadOutage.current = false;
      return read();
    });
    return () => { live = false; };
  }, [connected, serverReachable]);

  // Keyboard shortcuts. Navigation uses stable mnemonic `g`-sequences
  // (g h → Home, g r → Runs, …) declared per view in lib/tabRegistry.ts — reordering
  // the sidebar no longer silently remaps anything (the old scheme was
  // positional 1–9).
  useEffect(() => {
    let gArmed = false;
    let gTimer: ReturnType<typeof setTimeout> | undefined;
    const disarm = () => {
      gArmed = false;
      if (gTimer) clearTimeout(gTimer);
    };
    function onKey(e: KeyboardEvent) {
      // Cmd/Ctrl+K opens the command palette from anywhere, even inside inputs, but not over
      // another dialog: a jump to another view would throw that dialog away, and with it a
      // token that is shown only once. The help overlay holds nothing to lose.
      if ((e.metaKey || e.ctrlKey) && (e.key === 'k' || e.key === 'K')) {
        e.preventDefault();
        const overDialog = modalDialogOpen() && !keyboardHelpOpen();
        setShowPalette(p => !p && !overDialog);
        return;
      }
      if (isTypingTarget(e.target)) return;
      if (e.key === 'Escape') { setShowHelp(false); return; }
      // Inside the keyboard-help overlay only `?` (and Escape, above) act: it
      // closes the overlay. g…/r/j/k must not reach the page behind it.
      if (e.key === '?' && !e.metaKey && !e.ctrlKey && !e.altKey && keyboardHelpOpen()) {
        disarm();
        if (singleKeyShortcutsEnabled()) setShowHelp(false);
        return;
      }
      // Single printable keys: not while a modifier is held, a modal dialog is
      // open, or the user turned them off (WCAG 2.1.4 — see lib/shortcuts.ts).
      if (ignoreSingleKeyShortcut(e)) { disarm(); return; }
      if (gArmed) {
        disarm();
        const target = SHORTCUT_TAB[e.key.toLowerCase()];
        // Deep-link like a click does — a keyboard jump must be shareable too.
        if (target) { e.preventDefault(); setTab(target); writeTabParam(target); }
        return;
      }
      if (e.key === 'g') {
        gArmed = true;
        gTimer = setTimeout(disarm, 1000);
        return;
      }
      if (e.key === '?') { setShowHelp(h => !h); return; }
      if (e.key === 'r') { setRefreshTick(t => t + 1); return; }
    }
    window.addEventListener('keydown', onKey);
    return () => { disarm(); window.removeEventListener('keydown', onKey); };
  }, []);

  const handleCompareTo = useCallback((ids: string[]) => {
    setDiffIds(ids);
    setTab('diff');
    // #280: the button that asked for the comparison leaves with the Runs view;
    // move focus into the main region so it does not fall to <body>.
    document.getElementById('main-content')?.focus({ preventScroll: true });
    try {
      const p = new URLSearchParams(window.location.search);
      p.set('run_ids', ids.join(','));
      p.delete('run_a');
      p.delete('run_b');
      window.history.replaceState({}, '', `${window.location.pathname}?${p.toString()}${window.location.hash}`);
    } catch { /* ignore */ }
  }, []);

  useEffect(() => {
    if (tab !== 'diff') {
      setDiffIds([]);
      try {
        const p = new URLSearchParams(window.location.search);
        if (p.has('run_ids') || p.has('run_a') || p.has('run_b')) {
          p.delete('run_ids');
          p.delete('run_a');
          p.delete('run_b');
          const qs = p.toString();
          window.history.replaceState({}, '', `${window.location.pathname}${qs ? `?${qs}` : ''}${window.location.hash}`);
        }
      } catch { /* ignore */ }
    }
  }, [tab]);

  const flash = useCallback((tone: 'success' | 'error' | 'info', text: string) => {
    toast(tone, text);
  }, [toast]);

  const handleDisconnect = useCallback(() => {
    const { token, base } = getConnection();
    if (token && isCookieSession(token)) void endBrowserSession(base, token);
    disconnect();
    endView();
  }, [endView]);

  const handleTabChange = useCallback((t: Tab) => {
    setTab(t);
    writeTabParam(t);
  }, []);

  // A palette entry for an asset or incident: its tab selects the id named in the URL.
  const handleOpenEntity = useCallback((t: 'registry' | 'incidents', id: string) => {
    handleTabChange(t);
    const p = new URLSearchParams(window.location.search);
    p.set(t === 'registry' ? 'asset' : 'incident', id);
    window.history.replaceState({}, '', `${window.location.pathname}?${p.toString()}${window.location.hash}`);
    notifyUrlStateChanged();
  }, [handleTabChange]);

  // A palette entry for a `nova` command that has no screen: its form in the Commands tab.
  const handleOpenCommandForm = useCallback((command: string) => {
    handleTabChange('commands');
    writeUrlParams({ cmd: command, cmdview: null, cov: null, covfam: null, covq: null }, 'replace');
    notifyUrlStateChanged();
    setOpenedForm(command);
  }, [handleTabChange]);

  // #255 — open a view of the shared investigation context (selected run + event).
  // Run search must select the exact entity, not only navigate to the Runs tab.
  // It replaces the current entry, as a tab switch does (ADR-0232 D2), unless the
  // caller asks for a history entry so that Back returns to where it was (#276).
  const handleOpenInvestigation = useCallback((
    target: InvestigationTarget, ctx: InvestigationLinkContext, opts?: { newEntry?: boolean },
  ) => {
    try {
      // Validate before touching the tab or the URL: an unusable ID changes nothing.
      applyInvestigation(new URLSearchParams(), target, ctx);
      // A copy of the current entry: the writes below replace it, the original stays.
      if (opts?.newEntry) window.history.pushState({}, '', window.location.href);
      // The tab switch strips the state of the tab being left (ADR-0232 D2); the
      // investigation keys are then written onto what remains.
      handleTabChange(INVESTIGATION_TARGET_TAB[target]);
      const p = applyInvestigation(new URLSearchParams(window.location.search), target, ctx);
      window.history.replaceState({}, '', `${window.location.pathname}?${p.toString()}${window.location.hash}`);
      // replaceState does not fire popstate; the destination tab may already be mounted.
      notifyUrlStateChanged();
    } catch {
      flash('error', 'Could not open the selected run. Try opening it from Runs.');
    }
  }, [handleTabChange, flash]);
  const handleOpenRun = useCallback(
    (runId: string) => {
      // Another run is a history entry, as it is from the list; the open one again is not.
      const p = new URLSearchParams(window.location.search);
      const open = p.get('tab') === 'runs' && p.get('run') === runId;
      handleOpenInvestigation('run', { runId }, { newEntry: !open });
    },
    [handleOpenInvestigation],
  );
  // Home's "Open": the palette's route to the run. The button leaves with Home, so
  // focus moves to the main region.
  const handleOpenFromHome = useCallback((runId: string) => {
    handleOpenRun(runId);
    document.getElementById('main-content')?.focus({ preventScroll: true });
  }, [handleOpenRun]);
  // #276: an evidence link in an alert's triage panel, in a comparison, or from an open run
  // to its evidence or a comparison, is a journey the operator returns from. The view holding the link closes, so focus moves to the main region (#280).
  const handleOpenFromAlert = useCallback((target: InvestigationTarget, ctx: InvestigationLinkContext) => {
    handleOpenInvestigation(target, ctx, { newEntry: true });
    document.getElementById('main-content')?.focus({ preventScroll: true });
  }, [handleOpenInvestigation]);

  // An open run's links. Leaving for Evidence or Diff keeps an entry, so Back returns to
  // the run and the event that were being read; Lineage carries both along itself.
  const handleOpenFromRun = useCallback((target: InvestigationTarget, ctx: InvestigationLinkContext) => {
    if (target === 'lineage') handleOpenInvestigation(target, ctx);
    else handleOpenFromAlert(target, ctx);
  }, [handleOpenInvestigation, handleOpenFromAlert]);

  // The comparison of a run and its replay (#269): a history entry, so Back returns to the
  // replay workspace. The Diff tab reads the pair from the URL when it opens.
  const handleCompareReplay = useCallback((pair: DiffPair) => {
    const href = diffHref(pair);
    if (href === null) return;
    window.history.pushState({}, '', `${href}${window.location.hash}`);
    setTab('diff');
    document.getElementById('main-content')?.focus({ preventScroll: true });
  }, []);

  // Stable per-section callbacks — created once, never recreated, so tabs don't
  // loop when onCountChange is in their useCallback deps.
  const stableCountHandlers = useMemo<Record<Tab, (n: number | string | undefined) => void>>(() => {
    return Object.fromEntries(
      // `undefined` removes the badge: a count that is not known is not shown.
      ALL_TABS.map(t => [t, (n: number | string | undefined) => setCounts(prev => ({ ...prev, [t]: n }))])
    ) as Record<Tab, (n: number | string | undefined) => void>;
  // setCounts is stable (from useState), ALL_TABS is a module-level constant
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  const handleCountChange = useCallback((section: Tab) => stableCountHandlers[section], [stableCountHandlers]);

  // Command-palette entries: jump to any view + global actions.
  const paletteCommands = useMemo<Command[]>(() => {
    // Each view's entry shows its CLI equivalent where one exists (#283).
    const groups = inStartingOrder(layout === 'areas' ? NAV_DESTINATIONS : NAV_GROUPS, startingView);
    const navCommands: Command[] = navPaletteCommands(groups, (t) => { setTab(t); writeTabParam(t); });
    // Compliance sub-groups are deep-linkable — surface them in the palette.
    const complianceCommands: Command[] = COMPLIANCE_GROUPS.map(g => ({
      id: `compliance:${g.value}`,
      label: `Compliance › ${g.label}`,
      group: 'Compliance',
      keywords: `compliance ${g.value}`,
      run: () => {
        setTab('compliance');
        try {
          const p = new URLSearchParams(window.location.search);
          p.set('tab', 'compliance');
          p.set('sub', g.value);
          window.history.replaceState({}, '', `${window.location.pathname}?${p.toString()}${window.location.hash}`);
        } catch { /* ignore */ }
      },
    }));
    const actions: Command[] = [
      { id: 'act:refresh', label: 'Refresh data', group: 'Action', keywords: 'reload', run: () => setRefreshTick(t => t + 1) },
      { id: 'act:help', label: 'Keyboard shortcuts', group: 'Action', keywords: 'help keys', run: () => setShowHelp(true) },
      { id: 'act:topology', label: 'Open Live Topology', group: 'Action', keywords: 'graph network', run: requestTopology },
      { id: 'act:disconnect', label: 'Disconnect', group: 'Action', keywords: 'logout sign out', run: handleDisconnect },
    ];
    return [...navCommands, ...complianceCommands, ...actions];
  }, [handleDisconnect, layout, startingView]);

  // Live entity search for the palette: jump to any run / asset / incident by id.
  // Rebuilt on each opening, so what it has read lasts no longer than the palette.
  const paletteSearch = useMemo(
    () => createPaletteSearch(handleOpenRun, handleOpenEntity),
    [showPalette, handleOpenRun, handleOpenEntity],
  );

  const paletteIndex = useCallback(
    () => import('./commands/paletteIndex').then((m) => m.createCommandIndex(handleTabChange, handleOpenCommandForm)),
    [handleTabChange, handleOpenCommandForm],
  );

  if (!connected) {
    return (
      <ConnectPanel
        onConnected={(info) => { connectedByHand.current = true; setServerInfo(info); setConnected(true); setBootError(null); }}
        bootError={bootError}
        setBootError={setBootError}
      />
    );
  }

  return (
    <div className="flex h-screen overflow-hidden bg-[var(--color-bg)]">
      {/* Skip link (WCAG 2.4.1): the sidebar holds ~30 controls before the view. */}
      <a
        href="#main-content"
        className="sr-only focus:not-sr-only focus:fixed focus:top-2 focus:left-2 focus:z-[200] focus:px-3 focus:py-2 focus:rounded focus:bg-[var(--color-bg-raised)] focus:text-[var(--color-text)] focus:border focus:border-[var(--color-accent)] text-xs"
      >
        Skip to main content
      </a>
      {/* Announces the current view after any navigation (sidebar, g-shortcut,
          palette, deep link). Mounted with the initial text, so it is silent on load. */}
      <p className="sr-only" aria-live="polite" aria-atomic="true">
        {`${TAB_LABEL[tab] ?? tab} view${tab === 'commands' && openedForm ? `, form for ${openedForm}` : ''}`}
      </p>
      <Sidebar
        tab={tab}
        onTabChange={handleTabChange}
        counts={counts}
        serverInfo={serverInfo}
        serverReachable={serverReachable}
        onDisconnect={handleDisconnect}
        collapsed={sidebarCollapsed}
        onToggleCollapse={() => setSidebarCollapsed(c => {
          const next = !c;
          writeCollapsed(layout, next);
          return next;
        })}
        autoRefresh={autoRefresh}
        onAutoRefreshChange={setAutoRefresh}
        onHelpOpen={() => setShowHelp(true)}
      />

      <main id="main-content" tabIndex={-1} className="flex-1 overflow-y-auto flex flex-col focus:outline-none">
        {/* Breadcrumb top bar. It wraps: on a phone "server unreachable" left no room for the view's name. */}
        <div className="flex flex-wrap items-center justify-between px-4 py-1.5 border-b border-[var(--color-border)] bg-[var(--color-bg)] shrink-0 gap-x-4 gap-y-1">
          <div className="flex items-center gap-1.5 min-w-0 max-w-full">
            {/* Five areas: where the view is, as the sidebar says it. */}
            {(layout === 'areas' ? [current.destination, current.section] : ['NovaFabric']).map((crumb) => crumb && (
              <Fragment key={crumb}>
                <span className={`text-2xs font-mono text-[var(--color-text-faint)] select-none ${layout === 'areas' ? 'min-w-0 truncate' : 'shrink-0'}`}>{crumb}</span>
                <span className="text-[var(--color-border-strong)] shrink-0" aria-hidden="true">/</span>
              </Fragment>
            ))}
            {/* The page's one h1: the current view. Tabs title their panels with h2. */}
            <h1
              id={VIEW_HEADING_ID}
              ref={headingRef}
              tabIndex={-1}
              className={`${layout === 'areas' ? 'text-sm shrink-0' : 'text-xs truncate'} font-semibold text-[var(--color-text)] rounded-sm focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-accent)]`}
            >
              {TAB_LABEL[tab] ?? tab}
            </h1>
          </div>
          <div className="flex items-center gap-3 shrink-0">
            {serverInfo && (
              <span role="status" className="flex items-center gap-1 text-2xs font-mono text-[var(--color-text-faint)]">
                <span className={`w-1.5 h-1.5 rounded-full shrink-0 ${serverReachable ? 'bg-[var(--color-status-success)]' : 'bg-[var(--color-status-failure)]'}`} aria-hidden="true" />
                {serverReachable ? 'connected' : 'server unreachable'}
              </span>
            )}
            <TopologyLauncher />
          </div>
        </div>
        {/* Non-blocking: explains a dashboard/server version difference (#263). */}
        <VersionNotice />
        <div ref={viewRef} className="p-4 flex-1">
          {/* key={tab} remounts a fresh boundary + suspense on each navigation,
              so a crashed/loading tab never blocks switching away. */}
          <ErrorBoundary key={tab} label={`The ${TAB_LABEL[tab] ?? tab} view hit an error.`}>
            <Suspense fallback={<Loading />}>
            {/* #283: a tab whose route the server does not mount says so instead of failing. */}
            <TabCapabilityGate gate={TAB_CAPABILITY[tab]}>
          {tab === 'home' && storeRunCount === 0 && (
            // Own boundary: loading the guide's chunk must not blank the Home tab.
            <Suspense fallback={null}>
              <OnboardingPanel
                onNavigate={handleTabChange}
                onRunsFound={(n) => { setStoreRunCount(n); setCounts(prev => ({ ...prev, runs: n })); }}
              />
            </Suspense>
          )}
          {tab === 'home' && (
            <HomeTab onNavigate={handleTabChange} onOpenRun={handleOpenFromHome} serverReachable={serverReachable} />
          )}
          {tab === 'analytics' && <AnalyticsTab />}
          {tab === 'dashboards' && <DashboardsTab refreshTick={refreshTick} />}
          {tab === 'runs' && (
            <RunsTab
              onFlash={flash}
              refreshTick={refreshTick}
              onCountChange={handleCountChange('runs')}
              onNavigate={handleTabChange}
              onCompareTo={handleCompareTo}
              onCompareReplay={handleCompareReplay}
              onInvestigate={handleOpenFromRun}
            />
          )}
          {tab === 'registry' && (
            <RegistryTab
              onFlash={flash}
              refreshTick={refreshTick}
              onCountChange={handleCountChange('registry')}
              onNavigate={handleTabChange}
            />
          )}
          {tab === 'lineage' && (
            <LineageTab
              refreshTick={refreshTick}
              onCountChange={handleCountChange('lineage')}
              onInvestigate={handleOpenInvestigation}
            />
          )}
          {tab === 'diff' && <DiffTab initialIds={diffIds.length > 0 ? diffIds : undefined} onOpenInvestigation={handleOpenFromAlert} />}
          {tab === 'capture' && <CaptureTab />}
          {tab === 'evidence' && <EvidenceTab onNavigate={handleTabChange} onCountChange={handleCountChange('evidence')} onInvestigate={handleOpenInvestigation} />}
          {tab === 'audit' && (
            <AuditTab
              refreshTick={refreshTick}
              onCountChange={handleCountChange('audit')}
            />
          )}
          {tab === 'holds' && (
            <HoldsTab
              refreshTick={refreshTick}
              onCountChange={handleCountChange('holds')}
            />
          )}
          {tab === 'policy' && <PolicyTab />}
          {tab === 'seal' && <SealTab />}
          {tab === 'governance' && <GovernanceTab />}
          {tab === 'kg' && <KGTab />}
          {tab === 'cost' && <CostTab />}
          {tab === 'schema' && <SchemaTab />}
          {tab === 'compliance' && <ComplianceTab />}
          {tab === 'infra' && <InfraTab serverReachable={serverReachable} />}
          {tab === 'commands' && <CommandsTab />}
          {tab === 'admin' && <AdminTab serverReachable={serverReachable} />}
          {tab === 'reports' && <ReportsTab />}
          {tab === 'export' && <ExportCenter onNavigate={handleTabChange} />}
          {tab === 'eval' && <EvalTab onOpenForm={handleOpenCommandForm} />}
          {tab === 'risk' && <RiskTab onNavigate={handleTabChange} />}
          {tab === 'storage' && <StorageTab serverReachable={serverReachable} />}
          {tab === 'incidents' && <IncidentsTab serverReachable={serverReachable} onCountChange={handleCountChange('incidents')} />}
          {tab === 'spine' && <SpineTab onNavigate={handleTabChange} />}
          {tab === 'ops' && <OpsTab serverReachable={serverReachable} />}
          {tab === 'alerts' && <AlertsTab onInvestigate={handleOpenFromAlert} />}
            </TabCapabilityGate>
            </Suspense>
          </ErrorBoundary>
        </div>
      </main>

      {/* Command palette (Cmd/Ctrl+K) */}
      {showPalette && (
        <CommandPalette commands={paletteCommands} onClose={() => setShowPalette(false)} search={paletteSearch} index={paletteIndex} />
      )}

      {/* Keyboard help overlay */}
      {showHelp && (
        <KeyboardHelp
          onClose={() => setShowHelp(false)}
          about={<AboutVersions />}
          tabShortcuts={TAB_REGISTRY.map(t => ({ key: TAB_SHORTCUT[t.id], label: t.label }))}
        />
      )}
    </div>
  );
}
