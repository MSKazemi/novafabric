/**
 * Live-topology launcher (#283).
 *
 * The header button and the command palette's "Open Live Topology" both open
 * `/topology/` in a new tab. That page needs routes `nova serve` mounts only
 * with `--topology`; without them it loads and then fails on every call. When
 * the server's `/api/version` says the `topology` capability is not served,
 * launching shows the shared "not available here" state under the button
 * instead — the reason and the exact flag — and opens nothing.
 *
 * `unknown` (a server without /api/version, a failed read) opens the page as
 * before: no older server loses the view.
 *
 * The button is rendered only once connected, so its `/api/version` read
 * carries the token. The palette reaches it through `requestTopology()`.
 * See `openTopologyWindow()` for how the viewer gets the token.
 */
import { useCallback, useEffect, useId, useRef, useState } from 'react';
import { getConnection, mintTopologyCredential } from '../../lib/api';
import { isCookieSession } from '../../lib/bearer';
import {
  FEATURE_CAPABILITY,
  isUnavailable,
  unavailableProps,
  useCapabilityState,
  type CapabilityState,
} from '../../lib/featureGate';
import FeatureUnavailable from '../ui/FeatureUnavailable';
import Icon from '../ui/primitives/Icon';

export const TOPOLOGY_EVENT = 'novafabric:launch-topology';

/** The origin of `base`; an empty base is this page, an unparsable one is used as written. */
function serverOrigin(base: string, pageOrigin: string): string {
  if (!base) return pageOrigin;
  try {
    return new URL(base).origin;
  } catch {
    return base.replace(/\/$/, '');
  }
}

/** The URL of the topology viewer. It never carries the token (#278). */
export function topologyUrl(base: string, pageOrigin: string): string {
  return `${serverOrigin(base, pageOrigin)}/topology/`;
}

/** The messages of the token hand-off; `packages/nova-dashboard` declares the same two. */
export const TOPOLOGY_READY = 'novafabric:topology-ready';
export const TOPOLOGY_TOKEN = 'novafabric:topology-token';

/** After this long without a request, say the viewer did not ask. */
const HANDOFF_QUIET_MS = 15_000;

/** A viewer tab this page opened on another origin, and may still be asked by. */
interface OpenViewer {
  viewer: Window;
  origin: string;
  quiet?: ReturnType<typeof setTimeout>;
}

/** Closed tabs are dropped on each open, so this holds the open ones only. */
const openViewers = new Set<OpenViewer>();

/**
 * Answer a viewer's request for a token: only a tab this page opened, only while
 * it shows the origin it was opened at, and only to that origin. It asks again on
 * every reload, so the answer comes from the connection as it is then: nothing
 * once disconnected or connected to another server.
 *
 * What the viewer gets is never this page's own token: the server mints a read-only
 * credential that ends after a few minutes (`mintTopologyCredential`). When it
 * cannot (a server older than that route, or a token that may not mint) the viewer
 * gets nothing and says its token is missing.
 */
function onViewerMessage(e: MessageEvent): void {
  if ((e.data as { type?: unknown } | null)?.type !== TOPOLOGY_READY) return;
  for (const entry of openViewers) {
    if (e.source !== entry.viewer || e.origin !== entry.origin) continue;
    clearTimeout(entry.quiet);
    const { token, base } = getConnection();
    if (!token || serverOrigin(base, window.location.origin) !== entry.origin) continue;
    void mintTopologyCredential()
      .then(({ token: viewerToken }) => {
        if (entry.viewer.closed) return;
        // Still the server this viewer was opened for?
        const now = getConnection();
        if (!now.token || serverOrigin(now.base, window.location.origin) !== entry.origin) return;
        entry.viewer.postMessage({ type: TOPOLOGY_TOKEN, token: viewerToken }, entry.origin);
      })
      .catch(() => undefined);
    return;
  }
}

function handOverToken(viewer: Window, origin: string, onQuiet?: () => void): void {
  for (const entry of openViewers) {
    if (entry.viewer.closed) openViewers.delete(entry);
  }
  const entry: OpenViewer = { viewer, origin };
  entry.quiet = setTimeout(() => {
    if (!viewer.closed) onQuiet?.();
  }, HANDOFF_QUIET_MS);
  openViewers.add(entry);
  window.addEventListener('message', onViewerMessage); // added once, however often called
}

/**
 * Open the topology viewer in a new tab.
 *
 * A cookie session on the same origin as this page (the bundled case: `nova serve`
 * serves both): the viewer reads this dashboard's stored connection itself. Where it
 * cannot (another origin, or a token held in memory only), the viewer keeps a link
 * to this tab, asks it for a token and is answered by `postMessage` with a read-only
 * credential that ends after minutes, never this page's own token; it is never part
 * of a URL, and the viewer keeps it in memory only, so this tab has to stay open for a
 * reload of that one to work (a reload asks again, which is also how it gets a new
 * one once the first has ended).
 * `onQuiet` is called when such a viewer does not ask (its server is older than this
 * hand-off).
 */
export function openTopologyWindow(onQuiet?: (origin: string) => void): void {
  const { token, base } = getConnection();
  const pageOrigin = window.location.origin;
  const origin = serverOrigin(base, pageOrigin);
  const url = topologyUrl(base, pageOrigin);
  // Only a cookie session is in storage, where a viewer on this origin finds it.
  if (!token || (origin === pageOrigin && isCookieSession(token))) {
    window.open(url, '_blank', 'noopener,noreferrer');
    return;
  }
  const viewer = window.open(url, '_blank');
  if (viewer) handOverToken(viewer, origin, () => onQuiet?.(origin));
}

/**
 * Ask the mounted launcher to open the view (or explain why it cannot).
 * Falls back to opening the page when no launcher is mounted to answer.
 */
export function requestTopology(): void {
  const ev = new CustomEvent(TOPOLOGY_EVENT, { cancelable: true });
  // A launcher that handles the request cancels the event.
  if (window.dispatchEvent(ev)) openTopologyWindow();
}

/** Header button title for the current state — words, not colour. */
export function topologyButtonTitle(state: CapabilityState): string {
  return isUnavailable(state)
    ? 'Live Topology is not available on this server — show why'
    : 'Open Live Topology view in a new tab';
}

export default function TopologyLauncher() {
  const state = useCapabilityState(FEATURE_CAPABILITY.liveTopology.capability);
  const [open, setOpen] = useState(false);
  const [quietOrigin, setQuietOrigin] = useState<string | null>(null);
  const stateRef = useRef(state);
  stateRef.current = state;
  const dialogRef = useRef<HTMLDivElement>(null);
  const buttonRef = useRef<HTMLButtonElement>(null);
  const titleId = useId();
  const bodyId = useId();

  const launch = useCallback(() => {
    setQuietOrigin(null);
    if (isUnavailable(stateRef.current)) setOpen(true);
    else openTopologyWindow(setQuietOrigin);
  }, []);

  useEffect(() => {
    const onRequest = (e: Event) => {
      e.preventDefault();
      launch();
    };
    window.addEventListener(TOPOLOGY_EVENT, onRequest);
    return () => window.removeEventListener(TOPOLOGY_EVENT, onRequest);
  }, [launch]);

  useEffect(() => {
    // The explanation appears because someone asked for the view: focus the
    // dialog itself, so a screen reader reads its name and the explanation
    // (aria-labelledby / aria-describedby) before reaching Dismiss.
    if (open) dialogRef.current?.focus();
  }, [open]);

  const close = useCallback(() => {
    setOpen(false);
    buttonRef.current?.focus();
  }, []);

  const unavailable = isUnavailable(state);
  useEffect(() => {
    // The server became able to serve it (e.g. a later read): drop the stale
    // explanation, and keep focus on the launcher rather than losing it.
    if (open && !unavailable) {
      const hadFocus = dialogRef.current?.contains(document.activeElement) ?? false;
      setOpen(false);
      if (hadFocus) buttonRef.current?.focus();
    }
  }, [open, unavailable]);

  return (
    <div className="relative">
      <button
        ref={buttonRef}
        type="button"
        onClick={launch}
        title={topologyButtonTitle(state)}
        aria-expanded={unavailable ? open : undefined}
        aria-haspopup={unavailable ? 'dialog' : undefined}
        className="flex items-center gap-1.5 px-2.5 py-1 rounded border border-[var(--color-border)] text-2xs font-mono text-[var(--color-text-muted)] hover:text-[var(--color-text)] hover:border-[var(--color-accent)] hover:bg-[var(--color-accent-tint)] transition-colors"
      >
        <Icon name="topology" size={12} />
        <span>Topology</span>
        {unavailable ? (
          <span className="sr-only">(not available on this server — shows why)</span>
        ) : (
          <>
            <Icon name="external" size={11} />
            <span className="sr-only">(opens in a new tab)</span>
          </>
        )}
      </button>
      {quietOrigin && (
        <div
          role="status"
          data-testid="topology-handoff-quiet"
          className="absolute right-0 top-full mt-1 z-40 w-[28rem] max-w-[calc(100vw-2rem)] rounded border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-2 shadow-lg space-y-1.5 text-2xs font-mono text-[var(--color-text)]"
        >
          <p>
            The viewer opened at {quietOrigin} did not ask this dashboard for the token. If it
            says the token is missing, that server is older than this dashboard: open Topology
            from its own dashboard.
          </p>
          <button
            type="button"
            onClick={() => setQuietOrigin(null)}
            className="text-2xs font-mono text-[var(--color-text-muted)] underline hover:text-[var(--color-text)]"
          >
            Dismiss
          </button>
        </div>
      )}
      {open && isUnavailable(state) && (
        <div
          ref={dialogRef}
          role="dialog"
          aria-modal="false"
          aria-labelledby={titleId}
          aria-describedby={bodyId}
          tabIndex={-1}
          data-testid="topology-unavailable"
          className="absolute focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-accent)] right-0 top-full mt-1 z-40 w-[28rem] max-w-[calc(100vw-2rem)] rounded border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-2 shadow-lg space-y-1.5"
          onKeyDown={(e) => {
            if (e.key === 'Escape') {
              e.stopPropagation();
              close();
            }
          }}
        >
          <p id={titleId} className="sr-only">
            Live topology is not available on this server
          </p>
          <div id={bodyId}>
            <FeatureUnavailable {...unavailableProps(FEATURE_CAPABILITY.liveTopology, state)} />
          </div>
          <button
            type="button"
            onClick={close}
            className="text-2xs font-mono text-[var(--color-text-muted)] underline hover:text-[var(--color-text)]"
          >
            Dismiss
          </button>
        </div>
      )}
    </div>
  );
}
