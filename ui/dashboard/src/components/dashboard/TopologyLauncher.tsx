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
 * See `topologyUrl()` for how the viewer gets the token.
 */
import { useCallback, useEffect, useId, useRef, useState } from 'react';
import { getConnection } from '../../lib/api';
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

/**
 * The URL that opens the topology viewer for this connection (#278).
 *
 * Same origin as this page (the bundled case: `nova serve` serves both): no token in
 * the URL, because the viewer reads this dashboard's stored connection itself. Another
 * origin cannot read that storage, so the token goes along once as `?token=`; the
 * viewer strips it from the address bar and keeps it for the tab's reloads.
 */
export function topologyUrl(conn: { token: string | null; base: string }, pageOrigin: string): string {
  const origin = serverOrigin(conn.base, pageOrigin);
  if (origin === pageOrigin || !conn.token) return `${origin}/topology/`;
  return `${origin}/topology/?token=${encodeURIComponent(conn.token)}`;
}

export function openTopologyWindow(): void {
  window.open(topologyUrl(getConnection(), window.location.origin), '_blank', 'noopener,noreferrer');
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
  const stateRef = useRef(state);
  stateRef.current = state;
  const dialogRef = useRef<HTMLDivElement>(null);
  const buttonRef = useRef<HTMLButtonElement>(null);
  const titleId = useId();
  const bodyId = useId();

  const launch = useCallback(() => {
    if (isUnavailable(stateRef.current)) setOpen(true);
    else openTopologyWindow();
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
